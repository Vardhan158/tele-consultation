"""Unit tests for WebRTC join concurrency, token grace handoff, expiry, ended sessions, and room isolation."""
from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.modules.consultation import doctor_routes, signaling, video_routes


class _Collection:
    def __init__(self, docs: list[dict] | None = None):
        self.docs = [dict(d) for d in (docs or [])]

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for k, v in query.items():
            if k == "$or":
                if not any(_Collection._matches(doc, sub) for sub in v):
                    return False
                continue
            val = doc.get(k)
            if isinstance(v, dict):
                if "$exists" in v:
                    if (k in doc) != bool(v["$exists"]):
                        return False
                if "$in" in v:
                    if val not in v["$in"]:
                        return False
                if "$lte" in v:
                    target = v["$lte"]
                    if val is None:
                        return False
                    val_cmp = val.isoformat() if hasattr(val, "isoformat") and isinstance(target, str) else val
                    target_cmp = target.isoformat() if hasattr(target, "isoformat") and isinstance(val_cmp, str) else target
                    if not (val_cmp <= target_cmp):
                        return False
                if "$gt" in v:
                    target = v["$gt"]
                    if val is None:
                        return False
                    val_cmp = val.isoformat() if hasattr(val, "isoformat") and isinstance(target, str) else val
                    target_cmp = target.isoformat() if hasattr(target, "isoformat") and isinstance(val_cmp, str) else target
                    if not (val_cmp > target_cmp):
                        return False
            else:
                if val != v:
                    return False
        return True

    async def find_one(self, query: dict, projection=None, sort=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    async def find_one_and_update(self, query: dict, update: dict, return_document=None):
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                doc.update(update.get("$set", {}))
                for k in update.get("$unset", {}):
                    doc.pop(k, None)
                self.docs[idx] = doc
                return dict(doc)
        return None

    async def insert_one(self, doc: dict):
        self.docs.append(dict(doc))
        return SimpleNamespace(acknowledged=True)

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                doc.update(update.get("$set", {}))
                self.docs[idx] = doc
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:
            new_doc = {k: v for k, v in query.items() if not isinstance(v, dict)}
            new_doc.update(update.get("$set", {}))
            self.docs.append(new_doc)
        return SimpleNamespace(matched_count=0, modified_count=0)

    def find(self, query: dict | None = None, projection=None):
        matched = [dict(d) for d in self.docs if self._matches(d, query or {})]

        class _Cursor:
            def __init__(self, items):
                self._items = items

            def sort(self, *args, **kwargs):
                return self

            def limit(self, *args, **kwargs):
                return self

            async def to_list(self, length=None):
                return list(self._items[:length] if length is not None else self._items)

            def __aiter__(self):
                self._it = iter(self._items)
                return self

            async def __anext__(self):
                try:
                    return next(self._it)
                except StopIteration as exc:
                    raise StopAsyncIteration from exc

        return _Cursor(matched)


class _DB:
    def __init__(self, seed: dict[str, list[dict]]):
        self._cols = {k: _Collection(v) for k, v in seed.items()}

    def __getitem__(self, name: str) -> _Collection:
        return self._cols.setdefault(name, _Collection())


def _seed_consult_db(now: datetime) -> tuple[_DB, str, str]:
    pat_sess = "pat-sess-raw"
    doc_sess = "doc-sess-raw"
    db = _DB({
        "users": [
            {"id": "pat-1", "tenant_id": "1", "role": "patient", "active": True},
            {"id": "doc-u-1", "tenant_id": "1", "role": "doctor", "active": True},
            {"id": "pat-other", "tenant_id": "1", "role": "patient", "active": True},
        ],
        "patients": [
            {"id": "pat-1", "user_id": "pat-1", "tenant_id": "1"},
            {"id": "pat-other", "user_id": "pat-other", "tenant_id": "1"},
        ],
        "doctors": [
            {
                "id": "doc-1",
                "user_id": "doc-u-1",
                "tenant_id": "1",
                "active": True,
                "approval_status": "approved",
                "approved_for_consultation": True,
                "suspended": False,
            }
        ],
        "user_sessions": [
            {"id": "us-p", "tenant_id": "1", "user_id": "pat-1", "token_hash": hashlib.sha256(pat_sess.encode()).hexdigest(), "expires_at": now + timedelta(hours=2)},
            {"id": "us-d", "tenant_id": "1", "user_id": "doc-u-1", "token_hash": hashlib.sha256(doc_sess.encode()).hexdigest(), "expires_at": now + timedelta(hours=2)},
            {"id": "us-o", "tenant_id": "1", "user_id": "pat-other", "token_hash": hashlib.sha256(b"other-sess-raw").hexdigest(), "expires_at": now + timedelta(hours=2)},
        ],
        "appointments": [
            {
                "id": "apt-live-1",
                "tenant_id": "1",
                "patient_id": "pat-1",
                "doctor_id": "doc-1",
                "status": "confirmed",
                "payment_status": "captured",
                "starts_at": (now - timedelta(minutes=5)).isoformat(),
                "ends_at": (now + timedelta(minutes=25)).isoformat(),
            },
            {
                "id": "apt-live-2",
                "tenant_id": "1",
                "patient_id": "pat-other",
                "doctor_id": "doc-1",
                "status": "confirmed",
                "payment_status": "captured",
                "starts_at": (now - timedelta(minutes=5)).isoformat(),
                "ends_at": (now + timedelta(minutes=25)).isoformat(),
            },
        ],
        "payments": [
            {"id": "pay-1", "tenant_id": "1", "appointment_id": "apt-live-1", "status": "captured"},
        ],
        "video_sessions": [],
    })
    return db, pat_sess, doc_sess


@pytest.mark.asyncio
async def test_concurrent_and_duplicate_join_keeps_tokens_valid_for_signaling(monkeypatch) -> None:
    now = datetime.now(UTC)
    db, pat_sess, doc_sess = _seed_consult_db(now)
    settings = get_settings()
    monkeypatch.setattr(settings, "mongodb_enabled", True)
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    doc_principal = Principal(user_id="doc-u-1", tenant_id="1", roles=frozenset({"doctor"}), permissions=frozenset({"consultation:admit"}))
    pat_principal = Principal(user_id="pat-1", tenant_id="1", roles=frozenset({"patient"}), permissions=frozenset({"consultation:join"}))

    # Simulate simultaneous patient + doctor join AND duplicate doctor join
    p_res, d_res1, d_res2 = await asyncio.gather(
        video_routes.join_waiting_room("apt-live-1", None, pat_principal),
        doctor_routes.doctor_join_consultation("apt-live-1", doc_principal),
        doctor_routes.doctor_join_consultation("apt-live-1", doc_principal),
    )

    # Both the latest and immediately superseded in-flight doctor tokens must authenticate within the grace window
    doc_env = {"asgi.scope": {"headers": [(b"cookie", f"teleconsult_session={doc_sess}".encode())]}}
    pat_env = {"asgi.scope": {"headers": [(b"cookie", f"teleconsult_session={pat_sess}".encode())]}}

    s1, _, r1, _ = await signaling._load_context(doc_env, {"consultationToken": d_res1["token"], "appointmentId": "apt-live-1"})
    s2, _, r2, _ = await signaling._load_context(doc_env, {"consultationToken": d_res2["token"], "appointmentId": "apt-live-1"})
    sp, _, rp, _ = await signaling._load_context(pat_env, {"consultationToken": p_res.token, "appointmentId": "apt-live-1"})

    assert (r1, r2, rp) == ("doctor", "doctor", "patient")
    assert s1.appointment_id == s2.appointment_id == sp.appointment_id == "apt-live-1"


@pytest.mark.asyncio
async def test_signaling_rejects_expired_tokens_ended_sessions_and_unauthorized_rooms(monkeypatch) -> None:
    now = datetime.now(UTC)
    db, pat_sess, doc_sess = _seed_consult_db(now)
    settings = get_settings()
    monkeypatch.setattr(settings, "mongodb_enabled", True)
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    doc_principal = Principal(user_id="doc-u-1", tenant_id="1", roles=frozenset({"doctor"}), permissions=frozenset({"consultation:admit"}))
    pat_principal = Principal(user_id="pat-1", tenant_id="1", roles=frozenset({"patient"}), permissions=frozenset({"consultation:join"}))

    d_res = await doctor_routes.doctor_join_consultation("apt-live-1", doc_principal)
    p_res = await video_routes.join_waiting_room("apt-live-1", None, pat_principal)

    doc_env = {"asgi.scope": {"headers": [(b"cookie", f"teleconsult_session={doc_sess}".encode())]}}
    pat_env = {"asgi.scope": {"headers": [(b"cookie", f"teleconsult_session={pat_sess}".encode())]}}
    other_env = {"asgi.scope": {"headers": [(b"cookie", b"teleconsult_session=other-sess-raw")]}}

    # Wrong appointment ID rejected
    with pytest.raises(ValueError, match="does not match consultation token"):
        await signaling._load_context(doc_env, {"consultationToken": d_res["token"], "appointmentId": "apt-live-2"})

    # Different user trying to use patient token rejected
    with pytest.raises(ValueError, match="not assigned"):
        await signaling._load_context(other_env, {"consultationToken": p_res.token, "appointmentId": "apt-live-1"})

    # Role mismatch (patient cookie presenting doctor token) rejected
    with pytest.raises(ValueError, match="role does not match"):
        await signaling._load_context(pat_env, {"consultationToken": d_res["token"], "appointmentId": "apt-live-1"})

    # Expired consultation token rejected
    db["video_sessions"].docs[0]["doctor_token_expires_at"] = (now - timedelta(seconds=5)).isoformat()
    with pytest.raises(ValueError, match="expired"):
        await signaling._load_context(doc_env, {"consultationToken": d_res["token"], "appointmentId": "apt-live-1"})

    # Restore token expiry and mark consultation ended -> both signaling & new /join rejected
    db["video_sessions"].docs[0]["doctor_token_expires_at"] = (now + timedelta(minutes=10)).isoformat()
    db["video_sessions"].docs[0]["status"] = "completed"
    with pytest.raises(ValueError, match="already ended"):
        await signaling._load_context(doc_env, {"consultationToken": d_res["token"], "appointmentId": "apt-live-1"})

    with pytest.raises(HTTPException) as exc:
        await doctor_routes.doctor_join_consultation("apt-live-1", doc_principal)
    assert exc.value.status_code == 409

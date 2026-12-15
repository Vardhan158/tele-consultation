"""Regression tests for Checkpoint 1: Authentication and Support Staff Session Revocation."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz import policy
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.main import app
from teleconsult.modules.admin import secops_dashboard_routes, support_dashboard_routes
from teleconsult.modules.consultation import signaling
from teleconsult.modules.identity import auth_routes
from teleconsult.modules.insurance import routes as insurance_routes
from teleconsult.modules.notifications import admin_routes as notif_admin_routes
from teleconsult.modules.tenancy import clinic_admin_routes


def _make_request(*, cookies: dict[str, str] | None = None, headers: dict[str, str] | None = None) -> Request:
    raw_headers: list[tuple[bytes, bytes]] = []
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_str.encode()))
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode(), v.encode()))
    return Request({"type": "http", "headers": raw_headers})


class _InMemoryCollection:
    def __init__(self, initial: list[dict] | None = None):
        self.docs: list[dict] = [dict(d) for d in (initial or [])]

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for k, v in query.items():
            if k == "$or":
                if not any(_InMemoryCollection._matches(doc, sub) for sub in v):
                    return False
                continue
            if k == "$and":
                if not all(_InMemoryCollection._matches(doc, sub) for sub in v):
                    return False
                continue
            val = doc.get(k)
            if isinstance(v, dict):
                if "$exists" in v:
                    exists = k in doc
                    if exists != bool(v["$exists"]):
                        return False
                if "$gt" in v:
                    target = v["$gt"]
                    if val is None:
                        return False
                    val_cmp = val.isoformat() if hasattr(val, "isoformat") and isinstance(target, str) else val
                    target_cmp = target.isoformat() if hasattr(target, "isoformat") and isinstance(val_cmp, str) else target
                    try:
                        if not (val_cmp > target_cmp):
                            return False
                    except TypeError:
                        return False
                if "$ne" in v and val == v["$ne"]:
                    return False
                if "$in" in v and val not in v["$in"]:
                    return False
            else:
                if val != v:
                    return False
        return True

    async def find_one(self, query: dict, sort=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    async def insert_one(self, doc: dict):
        self.docs.append(dict(doc))
        return SimpleNamespace(acknowledged=True)

    async def update_one(self, query: dict, update: dict):
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                for k, v in update.get("$set", {}).items():
                    doc[k] = v
                self.docs[idx] = doc
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def update_many(self, query: dict, update: dict):
        count = 0
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                for k, v in update.get("$set", {}).items():
                    doc[k] = v
                self.docs[idx] = doc
                count += 1
        return SimpleNamespace(matched_count=count, modified_count=count)

    async def delete_one(self, query: dict):
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                self.docs.pop(idx)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)


class _InMemoryDB:
    def __init__(self, collections: dict[str, list[dict]] | None = None):
        self.cols: dict[str, _InMemoryCollection] = {
            name: _InMemoryCollection(docs) for name, docs in (collections or {}).items()
        }

    def __getitem__(self, name: str) -> _InMemoryCollection:
        if name not in self.cols:
            self.cols[name] = _InMemoryCollection()
        return self.cols[name]


@pytest.mark.asyncio
async def test_auth_me_returns_401_on_invalid_revoked_or_deactivated_session(monkeypatch) -> None:
    now = datetime.now(UTC)
    valid_raw = "valid-token-123"
    revoked_raw = "revoked-token-456"
    expired_raw = "expired-token-789"
    deactivated_raw = "deactivated-token-000"

    db = _InMemoryDB({
        "users": [
            {"id": "u-active", "tenant_id": "1", "full_name": "Active Agent", "email": "active@test.local", "role": "support", "active": True, "verified_at": now},
            {"id": "u-inactive", "tenant_id": "1", "full_name": "Inactive Agent", "email": "inactive@test.local", "role": "support", "active": False, "verified_at": now},
        ],
        "user_sessions": [
            {"id": "s1", "tenant_id": "1", "user_id": "u-active", "token_hash": auth_routes.token_hash(valid_raw), "expires_at": now + timedelta(hours=4)},
            {"id": "s2", "tenant_id": "1", "user_id": "u-active", "token_hash": auth_routes.token_hash(revoked_raw), "revoked_at": now, "expires_at": now + timedelta(hours=4)},
            {"id": "s3", "tenant_id": "1", "user_id": "u-active", "token_hash": auth_routes.token_hash(expired_raw), "expires_at": now - timedelta(minutes=5)},
            {"id": "s4", "tenant_id": "1", "user_id": "u-inactive", "token_hash": auth_routes.token_hash(deactivated_raw), "expires_at": now + timedelta(hours=4)},
        ],
    })
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _self: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        # Unauthenticated check (no cookie) -> 200 {"authenticated": False}
        anon = await client.get("/api/v1/auth/me")
        assert anon.status_code == 200
        assert anon.json() == {"authenticated": False}

        # Valid session -> 200 authenticated
        ok = await client.get("/api/v1/auth/me", cookies={"teleconsult_session": valid_raw})
        assert ok.status_code == 200
        assert ok.json()["authenticated"] is True
        assert ok.json()["user_id"] == "u-active"

        # Invalid/forged cookie -> 401
        forged = await client.get("/api/v1/auth/me", cookies={"teleconsult_session": "forged-cookie"})
        assert forged.status_code == 401

        # Revoked session -> 401
        revoked = await client.get("/api/v1/auth/me", cookies={"teleconsult_session": revoked_raw})
        assert revoked.status_code == 401

        # Expired session -> 401
        expired = await client.get("/api/v1/auth/me", cookies={"teleconsult_session": expired_raw})
        assert expired.status_code == 401

        # Deactivated user with unrevoked session -> 401 (HTTPException must NOT be swallowed)
        deact = await client.get("/api/v1/auth/me", cookies={"teleconsult_session": deactivated_raw})
        assert deact.status_code == 401


@pytest.mark.asyncio
async def test_policy_and_route_guards_reject_invalid_cookies_without_synthetic_fallback(monkeypatch) -> None:
    now = datetime.now(UTC)
    inactive_raw = "inactive-user-token"
    pwd_change_raw = "pwd-change-token"
    db = _InMemoryDB({
        "users": [
            {"id": "u-deact", "tenant_id": "1", "role": "patient", "active": False},
            {"id": "u-pwd", "tenant_id": "1", "role": "support", "active": True, "must_change_password": True},
        ],
        "user_sessions": [
            {"id": "s1", "tenant_id": "1", "user_id": "u-deact", "token_hash": auth_routes.token_hash(inactive_raw), "expires_at": now + timedelta(hours=2)},
            {"id": "s2", "tenant_id": "1", "user_id": "u-pwd", "token_hash": auth_routes.token_hash(pwd_change_raw), "expires_at": now + timedelta(hours=2)},
        ],
    })
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _self: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)
    monkeypatch.setattr(get_settings(), "environment", "dev")
    monkeypatch.setattr(get_settings(), "mongodb_enabled", True)

    # policy.get_principal must NEVER fall back to synthetic patient on invalid cookie or missing auth
    with pytest.raises(HTTPException) as exc_invalid:
        await policy.get_principal(_make_request(cookies={"teleconsult_session": "bad-cookie"}))
    assert exc_invalid.value.status_code == 401

    with pytest.raises(HTTPException) as exc_bearer:
        await policy.get_principal(_make_request(headers={"Authorization": "Bearer bad-bearer"}))
    assert exc_bearer.value.status_code == 401

    with pytest.raises(HTTPException) as exc_anon:
        await policy.get_principal(_make_request())
    assert exc_anon.value.status_code == 401

    with pytest.raises(HTTPException) as exc_deact:
        await policy.get_principal(_make_request(cookies={"teleconsult_session": inactive_raw}))
    assert exc_deact.value.status_code == 403

    with pytest.raises(HTTPException) as exc_pwd:
        await policy.get_principal(_make_request(cookies={"teleconsult_session": pwd_change_raw}))
    assert exc_pwd.value.status_code == 403

    # All module-specific dependencies must reject invalid cookies with 401 (no synthetic fallback)
    for dep in (
        support_dashboard_routes.support_agent,
        secops_dashboard_routes.secops_user,
        clinic_admin_routes.clinic_admin,
        insurance_routes.clinic_admin_dep,
        notif_admin_routes.clinic_admin_dep,
    ):
        with pytest.raises(HTTPException) as exc:
            await dep(_make_request(cookies={"teleconsult_session": "revoked-or-forged"}))
        assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_support_staff_deactivation_reset_and_deletion_revoke_all_sessions_and_tokens(monkeypatch) -> None:
    now = datetime.now(UTC)
    db = _InMemoryDB({
        "users": [
            {"id": "admin-1", "tenant_id": "1", "clinic_id": "clinic-a", "role": "clinic_admin", "email": "admin@test.local", "password_hash": auth_routes.password_hash("AdminPass#123")},
            {"id": "sup-1", "tenant_id": "1", "clinic_id": "clinic-a", "role": "support", "full_name": "Agent One", "email": "sup1@test.local", "active": True, "password_hash": auth_routes.password_hash("OldPass#1234")},
        ],
        "user_sessions": [
            # Intentionally no clinic_id (matches /auth/login schema)
            {"id": "sess-1", "tenant_id": "1", "user_id": "sup-1", "token_hash": "hash-1", "expires_at": now + timedelta(hours=8)},
            {"id": "sess-2", "tenant_id": "1", "user_id": "sup-1", "token_hash": "hash-2", "expires_at": now + timedelta(hours=8)},
        ],
        "refresh_tokens": [
            {"id": "ref-1", "tenant_id": "1", "user_id": "sup-1", "token_hash": "rhash-1"},
        ],
        "recovery_tokens": [
            {"id": "rec-1", "user_id": "sup-1", "used_at": None},
        ],
    })
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _self: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)
    ws_disconnect = AsyncMock()
    monkeypatch.setattr(signaling, "disconnect_user_sessions", ws_disconnect)

    principal = clinic_admin_routes.MongoPrincipal(user_id="admin-1", tenant_id="1", role="clinic_admin", clinic_id="clinic-a")

    # 1. Deactivate -> revokes all user_sessions, refresh_tokens, recovery_tokens, and WS sessions
    await clinic_admin_routes.update_support_staff(
        "sup-1",
        clinic_admin_routes.SupportStaffStatusUpdate(active=False),
        principal=principal,
    )
    assert all("revoked_at" in s for s in db["user_sessions"].docs)
    assert all("revoked_at" in r for r in db["refresh_tokens"].docs)
    assert all(r["used_at"] is not None for r in db["recovery_tokens"].docs)
    ws_disconnect.assert_awaited_once_with("sup-1")

    # 2. Seed fresh session & reactivate + reset password -> revokes fresh session too
    await db["user_sessions"].insert_one({"id": "sess-3", "tenant_id": "1", "user_id": "sup-1", "token_hash": "hash-3", "expires_at": now + timedelta(hours=8)})
    await clinic_admin_routes.update_support_staff(
        "sup-1",
        clinic_admin_routes.SupportStaffStatusUpdate(active=True, password="NewTemp#Password99"),
        principal=principal,
    )
    sess3 = await db["user_sessions"].find_one({"id": "sess-3"})
    assert "revoked_at" in sess3
    sup_doc = await db["users"].find_one({"id": "sup-1"})
    assert sup_doc["must_change_password"] is True

    # 3. Seed fresh session & delete support staff -> revokes session before deleting user
    await db["user_sessions"].insert_one({"id": "sess-4", "tenant_id": "1", "user_id": "sup-1", "token_hash": "hash-4", "expires_at": now + timedelta(hours=8)})
    await clinic_admin_routes.delete_support_staff("sup-1", principal=principal)
    sess4 = await db["user_sessions"].find_one({"id": "sess-4"})
    assert "revoked_at" in sess4
    assert await db["users"].find_one({"id": "sup-1"}) is None


@pytest.mark.asyncio
async def test_websocket_signaling_enforces_session_validity_and_account_status(monkeypatch) -> None:
    now = datetime.now(UTC)
    import hashlib
    pat_token = "ws-pat-token-123"
    active_sess = "ws-active-sess"
    expired_sess = "ws-expired-sess"

    db = _InMemoryDB({
        "users": [
            {"id": "pat-1", "tenant_id": "1", "role": "patient", "active": False},
        ],
        "appointments": [
            {"id": "apt-1", "tenant_id": "1", "patient_id": "pat-1", "status": "confirmed"},
        ],
        "video_sessions": [
            {
                "id": "vses-1",
                "tenant_id": "1",
                "appointment_id": "apt-1",
                "patient_token_hash": hashlib.sha256(pat_token.encode()).hexdigest(),
                "status": "waiting",
            }
        ],
        "user_sessions": [
            {"id": "s1", "tenant_id": "1", "user_id": "pat-1", "token_hash": hashlib.sha256(active_sess.encode()).hexdigest(), "expires_at": now + timedelta(hours=1)},
            {"id": "s2", "tenant_id": "1", "user_id": "pat-1", "token_hash": hashlib.sha256(expired_sess.encode()).hexdigest(), "expires_at": now - timedelta(minutes=1)},
        ],
    })
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _self: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    # Expired session rejected
    with pytest.raises(ValueError, match="invalid or expired"):
        await signaling._load_context(
            {"asgi.scope": {"headers": [(b"cookie", f"teleconsult_session={expired_sess}".encode())]}},
            {"consultationToken": pat_token, "appointmentId": "apt-1"},
        )

    # Deactivated account rejected even with unrevoked session
    with pytest.raises(ValueError, match="deactivated"):
        await signaling._load_context(
            {"asgi.scope": {"headers": [(b"cookie", f"teleconsult_session={active_sess}".encode())]}},
            {"consultationToken": pat_token, "appointmentId": "apt-1"},
        )

    # Test disconnect_user_sessions tears down active socket SIDs
    signaling._rooms["consultation:apt-1"] = {"sid-1"}
    monkeypatch.setattr(signaling.sio, "get_session", AsyncMock(return_value={"user_id": "pat-1"}))
    disc = AsyncMock()
    monkeypatch.setattr(signaling.sio, "disconnect", disc)
    await signaling.disconnect_user_sessions("pat-1")
    disc.assert_awaited_once_with("sid-1")
    signaling._rooms.clear()

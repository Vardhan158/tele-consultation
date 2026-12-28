from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb import client as mongo_client
from teleconsult.main import app
from teleconsult.modules.identity import auth_routes as auth_routes_mod
from teleconsult.modules.identity.auth_routes import token_hash
from tests.unit.test_doctor_registration_and_verification import MockDatabase, MockMongoCollection


class _TokenCapableCollection(MockMongoCollection):
    async def insert_one(self, doc):
        row = dict(doc)
        row.setdefault("_id", f"mock-{len(self._data) + 1}")
        self._data.append(row)
        return row

    async def update_one(self, query, update, upsert=False):
        for doc in self._data:
            if _matches_query(doc, query):
                for k, v in (update.get("$set") or {}).items():
                    doc[k] = v
                for k, v in (update.get("$inc") or {}).items():
                    doc[k] = (doc.get(k) or 0) + v
                return
        if upsert:
            row = {**query, **(update.get("$set") or {})}
            row.setdefault("_id", f"mock-{len(self._data) + 1}")
            self._data.append(row)

    async def update_many(self, query, update):
        for doc in self._data:
            if _matches_query(doc, query):
                for k, v in (update.get("$set") or {}).items():
                    doc[k] = v
                for k, v in (update.get("$inc") or {}).items():
                    doc[k] = (doc.get(k) or 0) + v

    async def find_one(self, query=None, projection=None, sort=None):
        query = query or {}
        matches = []
        for doc in self._data:
            if not _matches_query(doc, query):
                continue
            matches.append(doc)
        if not matches:
            return None
        if sort:
            field, direction = sort[0]
            matches.sort(key=lambda d: d.get(field) or datetime.min.replace(tzinfo=UTC), reverse=(direction < 0))
        return dict(matches[0])

    async def delete_many(self, query):
        self._data = [d for d in self._data if not _matches_query(d, query)]


def _matches_query(doc: dict, query: dict) -> bool:
    for key, val in query.items():
        if key == "$or":
            if not any(_matches_query(doc, branch) for branch in val):
                return False
            continue
        if isinstance(val, dict):
            if "$gt" in val:
                cur = doc.get(key)
                cmp_val = val["$gt"]
                if cur is None or type(cur) is not type(cmp_val) or not (cur > cmp_val):
                    return False
            elif "$in" in val:
                if doc.get(key) not in val["$in"]:
                    return False
            else:
                return False
        else:
            if doc.get(key) != val:
                return False
    return True


def _setup_mock_auth_db(monkeypatch):
    users_col = _TokenCapableCollection([])
    patients_col = _TokenCapableCollection([])
    consents_col = _TokenCapableCollection([])
    tokens_col = _TokenCapableCollection([])
    sessions_col = _TokenCapableCollection([])

    audit_col = _TokenCapableCollection([])

    db = MockDatabase({
        "users": users_col,
        "patients": patients_col,
        "consents": consents_col,
        "recovery_tokens": tokens_col,
        "user_sessions": sessions_col,
        "audit_logs": audit_col,
    })

    settings = get_settings()
    monkeypatch.setattr(settings, "mongodb_enabled", True)
    monkeypatch.setattr(settings, "environment", "dev")
    monkeypatch.setattr(settings, "rate_limiting_enabled", False)
    monkeypatch.setattr(type(mongo_client.mongo_database), "enabled", property(lambda _self: True))
    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: db)

    sent_codes: list[tuple[str, str]] = []

    async def fake_send_verification(email: str, code: str) -> None:
        sent_codes.append((email, code))

    monkeypatch.setattr(auth_routes_mod, "send_verification_email", fake_send_verification)
    return db, sent_codes


@pytest.mark.asyncio
async def test_otp_valid_invalid_reused_flow(monkeypatch):
    db, sent_codes = _setup_mock_auth_db(monkeypatch)
    monkeypatch.setenv("E2E_OTP", "123456")

    reg_payload = {
        "full_name": "OTP Test Patient",
        "email": "otp-flow@teleconsult.local",
        "mobile_number": "9876543210",
        "password": "StrongPassword123!",
        "confirm_password": "StrongPassword123!",
        "terms_version": "v1.0",
        "terms_accepted": True,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        reg_res = await client.post("/auth/register", json=reg_payload)
        assert reg_res.status_code == 201
        assert sent_codes == [("otp-flow@teleconsult.local", "123456")]

        # Invalid OTP rejected (400) and attempts incremented
        bad_res = await client.post(
            "/auth/verify-email",
            json={"email": "otp-flow@teleconsult.local", "code": "000000"},
        )
        assert bad_res.status_code == 400
        assert db["recovery_tokens"]._data[0]["attempts"] == 1
        assert db["recovery_tokens"]._data[0]["used_at"] is None

        # Valid OTP accepted (200) and marks token used
        ok_res = await client.post(
            "/auth/verify-email",
            json={"email": "otp-flow@teleconsult.local", "code": "123456"},
        )
        assert ok_res.status_code == 200
        assert ok_res.json()["status"] == "authenticated"
        assert db["recovery_tokens"]._data[0]["used_at"] is not None

        # Reused OTP rejected (400)
        reuse_res = await client.post(
            "/auth/verify-email",
            json={"email": "otp-flow@teleconsult.local", "code": "123456"},
        )
        assert reuse_res.status_code == 400


@pytest.mark.asyncio
async def test_otp_expired_rejected(monkeypatch):
    db, _ = _setup_mock_auth_db(monkeypatch)
    now = datetime.now(UTC)
    user_id = "user-expired-otp"
    db["users"]._data.append({
        "id": user_id,
        "tenant_id": get_settings().default_tenant_id,
        "email": "expired-otp@teleconsult.local",
        "full_name": "Expired OTP User",
        "role": "patient",
        "verified_at": None,
    })
    db["recovery_tokens"]._data.append({
        "id": "tok-exp",
        "user_id": user_id,
        "token_hash": token_hash("654321"),
        "expires_at": now - timedelta(minutes=1),
        "used_at": None,
        "attempts": 0,
        "created_at": now - timedelta(minutes=11),
    })

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        exp_res = await client.post(
            "/auth/verify-email",
            json={"email": "expired-otp@teleconsult.local", "code": "654321"},
        )
    assert exp_res.status_code == 400


@pytest.mark.asyncio
async def test_production_environment_ignores_e2e_otp(monkeypatch):
    _, sent_codes = _setup_mock_auth_db(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "brevo_api_key", "dummy-key")
    monkeypatch.setattr(settings, "brevo_sender_email", "noreply@teleconsult.local")
    monkeypatch.setenv("E2E_OTP", "123456")
    monkeypatch.setattr(auth_routes_mod.secrets, "randbelow", lambda _: 777777)

    reg_payload = {
        "full_name": "Prod Security Check",
        "email": "prod-check@teleconsult.local",
        "mobile_number": "9876543211",
        "password": "StrongPassword123!",
        "confirm_password": "StrongPassword123!",
        "terms_version": "v1.0",
        "terms_accepted": True,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        res = await client.post("/auth/register", json=reg_payload)

    assert res.status_code == 201
    assert sent_codes == [("prod-check@teleconsult.local", "777777")]

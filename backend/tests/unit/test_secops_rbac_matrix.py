"""Unit tests for SecOps RBAC across all 13 roles, platform_support, insurance admin dep, and tenant scoping."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz import policy
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.main import app
from teleconsult.modules.admin import secops_dashboard_routes
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.modules.insurance import routes as insurance_routes

ALL_13_ROLES = (
    "patient",
    "doctor",
    "clinic_admin",
    "admin",
    "platform_admin",
    "support",
    "support_supervisor",
    "refund_supervisor",
    "supervisor",
    "finance",
    "secops",
    "security_ops",
    "security_operations",
)
SECOPS_ROLES = frozenset({"secops", "security_ops", "security_operations"})
CLINIC_ADMIN_ROLES = frozenset({"clinic_admin", "admin", "platform_admin"})


class _FakeCollection:
    def __init__(self, docs: list[dict] | None = None):
        self.docs = list(docs or [])

    def _matches(self, doc: dict, query: dict) -> bool:
        for k, v in query.items():
            if k == "$or":
                if not any(self._matches(doc, sub) for sub in v):
                    return False
            elif k == "$and":
                if not all(self._matches(doc, sub) for sub in v):
                    return False
            elif isinstance(v, dict):
                val = doc.get(k)
                if "$exists" in v:
                    exists = k in doc
                    if bool(v["$exists"]) != exists:
                        return False
                if "$gt" in v:
                    if val is None or str(val) <= str(v["$gt"]):
                        return False
                if "$in" in v:
                    if val not in v["$in"]:
                        return False
                if "$nin" in v:
                    if val in v["$nin"]:
                        return False
                if "$regex" in v:
                    import re
                    flags = re.IGNORECASE if "i" in str(v.get("$options", "")) else 0
                    if not re.search(v["$regex"], str(val or ""), flags):
                        return False
            else:
                if doc.get(k) != v:
                    return False
        return True

    async def find_one(self, query: dict, projection: dict | None = None):
        for d in self.docs:
            if self._matches(d, query):
                return dict(d)
        return None

    async def insert_one(self, doc: dict):
        self.docs.append(dict(doc))
        return SimpleNamespace(acknowledged=True)

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        for d in self.docs:
            if self._matches(d, query):
                d.update(update.get("$set", {}))
                for k in update.get("$unset", {}):
                    d.pop(k, None)
                return SimpleNamespace(acknowledged=True, modified_count=1)
        if upsert:
            new_doc = {}
            for k, v in query.items():
                if not k.startswith("$") and not isinstance(v, dict):
                    new_doc[k] = v
            new_doc.update(update.get("$set", {}))
            self.docs.append(new_doc)
        return SimpleNamespace(acknowledged=True, modified_count=0)

    async def update_many(self, query: dict, update: dict):
        count = 0
        for d in self.docs:
            if self._matches(d, query):
                d.update(update.get("$set", {}))
                count += 1
        return SimpleNamespace(acknowledged=True, modified_count=count)

    async def count_documents(self, query: dict) -> int:
        return sum(1 for d in self.docs if self._matches(d, query))

    def find(self, query: dict | None = None, projection: dict | None = None):
        matched = [dict(d) for d in self.docs if self._matches(d, query or {})]

        class _Cursor:
            def __init__(self, items):
                self._items = items

            def sort(self, *args, **kwargs):
                return self

            def skip(self, n: int):
                self._items = self._items[n:]
                return self

            def limit(self, n: int):
                self._items = self._items[:n]
                return self

            def __aiter__(self):
                self._it = iter(self._items)
                return self

            async def __anext__(self):
                try:
                    return next(self._it)
                except StopIteration as exc:
                    raise StopAsyncIteration from exc

        return _Cursor(matched)


class _FakeDB:
    def __init__(self, seed: dict[str, list[dict]]):
        self._cols = {k: _FakeCollection(v) for k, v in seed.items()}

    def __getitem__(self, name: str) -> _FakeCollection:
        return self._cols.setdefault(name, _FakeCollection())

    async def command(self, name: str):
        return {"ok": 1}


def _make_request(*, token: str | None = None) -> Request:
    headers = []
    if token:
        headers.append((b"cookie", f"teleconsult_session={token}".encode("latin-1")))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": headers,
    }
    return Request(scope)


def _seed_roles_db() -> tuple[_FakeDB, dict[str, str]]:
    now = datetime.now(UTC)
    exp = now + timedelta(hours=4)
    users = []
    sessions = []
    tokens: dict[str, str] = {}
    for role in (*ALL_13_ROLES, "platform_support"):
        uid = f"user-{role}"
        raw = f"tok-{role}"
        tokens[role] = raw
        users.append({
            "id": uid,
            "user_id": uid,
            "tenant_id": "1",
            "role": role,
            "active": True,
            "must_change_password": False,
        })
        sessions.append({
            "id": f"sess-{role}",
            "tenant_id": "1",
            "user_id": uid,
            "token_hash": token_hash(raw),
            "expires_at": exp,
            "mfa_verified": True,
        })
    return _FakeDB({"users": users, "user_sessions": sessions}), tokens


@pytest.mark.asyncio
async def test_secops_user_allows_only_secops_roles_across_all_13_roles_and_platform_support(monkeypatch) -> None:
    db, tokens = _seed_roles_db()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)
    get_settings.cache_clear()

    for role, raw in tokens.items():
        req = _make_request(token=raw)
        if role in SECOPS_ROLES:
            principal = await secops_dashboard_routes.secops_user(req)
            assert principal.role == role
            assert "security:audit:read" in principal.permissions
        else:
            with pytest.raises(HTTPException) as exc:
                await secops_dashboard_routes.secops_user(req)
            assert exc.value.status_code == 403, f"Role {role} should get 403 on secops_user"


@pytest.mark.asyncio
async def test_secops_privileged_user_enforces_mfa_step_up(monkeypatch) -> None:
    now = datetime.now(UTC)
    raw_unverified = "tok-secops-unverified"
    raw_verified = "tok-secops-verified"
    db = _FakeDB({
        "users": [
            {"id": "sec-mfa", "tenant_id": "1", "role": "secops", "active": True, "must_change_password": False, "mfa_enabled": True},
        ],
        "user_sessions": [
            {"id": "s1", "tenant_id": "1", "user_id": "sec-mfa", "token_hash": token_hash(raw_unverified), "expires_at": now + timedelta(hours=2), "mfa_verified": False},
            {"id": "s2", "tenant_id": "1", "user_id": "sec-mfa", "token_hash": token_hash(raw_verified), "expires_at": now + timedelta(hours=2), "mfa_verified": True},
        ],
        "secops_backups": [
            {"id": "BKP-MFA-1", "backup_id": "BKP-MFA-1", "tenant_id": "1", "status": "SUCCESS", "size_mb": 100.0, "created_at": now},
        ],
        "secops_recovery_requests": [
            {"id": "REC-MFA-1", "request_id": "REC-MFA-1", "tenant_id": "1", "requested_by": "other-secops", "approval_status": "PENDING_APPROVAL", "created_at": now},
        ],
    })
    monkeypatch.setenv("MONGODB_ENABLED", "true")
    monkeypatch.setenv("MONGODB_REPOSITORIES_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    with pytest.raises(HTTPException) as exc:
        await secops_dashboard_routes.secops_privileged_user(_make_request(token=raw_unverified))
    assert exc.value.status_code == 403

    principal = await secops_dashboard_routes.secops_privileged_user(_make_request(token=raw_verified))
    assert principal.user_id == "sec-mfa"

    # Every privileged SecOps HTTP endpoint (including provider maintenance & backup verification)
    # must deny unverified MFA sessions with 403 while permitting MFA-verified sessions.
    privileged_calls = [
        ("POST", "/api/v1/secops-dashboard/security/action", {"action": "clear_ip_block", "reason": "MFA step-up check"}),
        ("POST", "/api/v1/secops-dashboard/audit/export", {}),
        ("POST", "/api/v1/secops-dashboard/providers/maintenance", {"provider_key": "razorpay", "status": "Maintenance", "maintenance_reason": "Planned maintenance"}),
        ("POST", "/api/v1/secops-dashboard/backups/trigger", {}),
        ("POST", "/api/v1/secops-dashboard/backups/BKP-MFA-1/verify", {}),
        ("POST", "/api/v1/secops-dashboard/backups/recovery-requests", {"target_service": "MongoDB", "recovery_point": "2026-12-28T00:00:00Z", "target_environment": "Staging", "reason": "DR drill test", "expected_impact": "None"}),
        ("PATCH", "/api/v1/secops-dashboard/backups/recovery-requests/REC-MFA-1", {"approval_status": "APPROVED"}),
        ("PATCH", "/api/v1/secops-dashboard/alerts/rules", {"latency_threshold_ms": 400.0, "error_rate_threshold_pct": 1.5, "failed_logins_threshold": 8}),
    ]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        for method, path, body in privileged_calls:
            denied = await client.request(method, path, json=body, cookies={"teleconsult_session": raw_unverified})
            assert denied.status_code == 403, f"Unverified MFA allowed on {method} {path}: {denied.status_code}"
            allowed = await client.request(method, path, json=body, cookies={"teleconsult_session": raw_verified})
            assert allowed.status_code == 200, f"Verified MFA failed on {method} {path}: {allowed.status_code} {allowed.text}"


@pytest.mark.asyncio
async def test_insurance_clinic_admin_dep_excludes_secops_and_support_roles(monkeypatch) -> None:
    db, tokens = _seed_roles_db()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    for role, raw in tokens.items():
        req = _make_request(token=raw)
        if role in CLINIC_ADMIN_ROLES:
            principal = await insurance_routes.clinic_admin_dep(req)
            assert principal.role == role
        else:
            with pytest.raises(HTTPException) as exc:
                await insurance_routes.clinic_admin_dep(req)
            assert exc.value.status_code == 403, f"Role {role} should get 403 on insurance clinic_admin_dep"


@pytest.mark.asyncio
async def test_policy_get_principal_scopes_platform_support_without_patient_permissions(monkeypatch) -> None:
    db, tokens = _seed_roles_db()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    principal = await policy.get_principal(_make_request(token=tokens["platform_support"]))
    assert principal.roles == frozenset({"platform_support"})
    assert principal.permissions == frozenset({"support:read:scoped"})
    assert "patient:profile:read" not in principal.permissions
    assert "appointment:create" not in principal.permissions
    assert "secops:read" not in principal.permissions
    assert "clinic:admin" not in principal.permissions
    assert "refund:approve" not in principal.permissions


@pytest.mark.asyncio
async def test_secops_http_endpoints_and_dual_mount_enforce_rbac_and_tenant_isolation(monkeypatch) -> None:
    now = datetime.now(UTC)
    exp = now + timedelta(hours=4)
    db, tokens = _seed_roles_db()
    # Add Tenant B SecOps user + tenant-scoped provider override & backup
    raw_secops_b = "tok-secops-b"
    await db["users"].insert_one({
        "id": "user-secops-b",
        "user_id": "user-secops-b",
        "tenant_id": "tenant-b",
        "role": "secops",
        "active": True,
        "must_change_password": False,
    })
    await db["user_sessions"].insert_one({
        "id": "sess-secops-b",
        "tenant_id": "tenant-b",
        "user_id": "user-secops-b",
        "token_hash": token_hash(raw_secops_b),
        "expires_at": exp,
        "mfa_verified": True,
    })
    await db["users"].insert_one({
        "id": "victim-tenant-b",
        "tenant_id": "tenant-b",
        "role": "patient",
        "active": True,
    })
    await db["secops_backups"].insert_one({
        "id": "BKP-TENANT-B",
        "backup_id": "BKP-TENANT-B",
        "tenant_id": "tenant-b",
        "service": "MongoDB Atlas Cluster",
        "status": "SUCCESS",
        "verification_status": "PENDING",
        "artifact_verified": False,
        "size_mb": 200.0,
        "created_at": now - timedelta(hours=2),
    })
    await db["secops_recovery_requests"].insert_one({
        "id": "REC-SELF-1",
        "request_id": "REC-SELF-1",
        "tenant_id": "1",
        "requested_by": "user-secops",
        "approval_status": "PENDING_APPROVAL",
        "created_at": now,
    })

    monkeypatch.setenv("MONGODB_ENABLED", "true")
    monkeypatch.setenv("MONGODB_REPOSITORIES_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        for role, raw in tokens.items():
            for path in (
                "/api/v1/secops-dashboard/health-overview",
                "/api/v1/secops/api/v1/secops-dashboard/health-overview",
                "/api/v1/secops-dashboard/security/events",
                "/api/v1/secops-dashboard/audit-logs",
                "/api/v1/secops-dashboard/providers",
                "/api/v1/secops-dashboard/backups",
                "/api/v1/secops-dashboard/alerts",
            ):
                res = await client.get(path, cookies={"teleconsult_session": raw})
                if role in SECOPS_ROLES:
                    assert res.status_code == 200, f"{role} failed on {path}: {res.text}"
                else:
                    assert res.status_code == 403, f"{role} got {res.status_code} on {path}"

        # Tenant isolation: Tenant B SecOps writes provider maintenance -> Tenant 1 does not see it
        maint = await client.post(
            "/api/v1/secops-dashboard/providers/maintenance",
            cookies={"teleconsult_session": raw_secops_b},
            json={
                "provider_key": "razorpay",
                "status": "Maintenance",
                "maintenance_reason": "Tenant B isolated window",
            },
        )
        assert maint.status_code == 200

        prov_a = await client.get("/api/v1/secops-dashboard/providers", cookies={"teleconsult_session": tokens["secops"]})
        razorpay_a = next(p for p in prov_a.json()["providers"] if p["provider_key"] == "razorpay")
        assert razorpay_a["status"] == "Operational"

        # Tenant isolation: Tenant 1 SecOps cannot lock Tenant B user
        lock_res = await client.post(
            "/api/v1/secops-dashboard/security/action",
            cookies={"teleconsult_session": tokens["secops"]},
            json={"user_id": "victim-tenant-b", "action": "lock_account", "reason": "Cross-tenant test"},
        )
        assert lock_res.status_code == 404

        # Tenant isolation: Tenant 1 verifying BKP-TENANT-B must not mutate Tenant B's doc
        ver_res = await client.post(
            "/api/v1/secops-dashboard/backups/BKP-TENANT-B/verify",
            cookies={"teleconsult_session": tokens["secops"]},
        )
        assert ver_res.status_code == 200
        bkp_b_after = await db["secops_backups"].find_one({"tenant_id": "tenant-b", "id": "BKP-TENANT-B"})
        assert bkp_b_after["artifact_verified"] is False
        assert bkp_b_after["verification_status"] == "PENDING"

        # Two-person recovery approval: requester cannot approve own request
        self_approve = await client.patch(
            "/api/v1/secops-dashboard/backups/recovery-requests/REC-SELF-1",
            cookies={"teleconsult_session": tokens["secops"]},
            json={"approval_status": "APPROVED"},
        )
        assert self_approve.status_code == 403

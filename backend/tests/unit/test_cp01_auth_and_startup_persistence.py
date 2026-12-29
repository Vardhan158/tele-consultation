"""CP01 regression tests: Authentication, Credential Security, MFA, and Startup Persistence."""
from __future__ import annotations

import base64
import asyncio
import hashlib
import hmac
import inspect
import secrets
import struct
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import Settings, get_settings
from teleconsult.kernel.authz import policy
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.kernel.mongodb.in_memory import InMemoryDatabase, seed_enterprise_defaults
from teleconsult.kernel.mongodb.schema import (
    _provision_admin_if_missing,
    ensure_clinic_seeded,
)
from teleconsult.main import app
from teleconsult.modules.admin import secops_dashboard_routes
from teleconsult.modules.identity import auth_routes


def _totp_now(secret: str) -> str:
    key = base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    counter = int(datetime.now(UTC).timestamp()) // 30
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return str((struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


def test_schema_contains_no_hardcoded_admin_password_fallbacks() -> None:
    seed_src = inspect.getsource(ensure_clinic_seeded)
    prov_src = inspect.getsource(_provision_admin_if_missing)
    assert "AdminPassword123!" not in seed_src
    assert "PlatformPassword123!" not in seed_src
    assert "AdminPassword123!" not in prov_src
    assert "PlatformPassword123!" not in prov_src


def test_production_settings_reject_inmemory_uri_and_guard_seed_enterprise_defaults(monkeypatch) -> None:
    prod_mem = Settings(
        environment="production",
        mongodb_enabled=True,
        mongodb_uri="memory",
        razorpay_key_id="rzp_live_123",
        razorpay_key_secret="secret_123",  # noqa: S106
    )
    with pytest.raises(RuntimeError, match="MONGODB_URI"):
        prod_mem.validate_production_configuration()


@pytest.mark.asyncio
async def test_ensure_clinic_seeded_never_overwrites_existing_admin_credentials_or_settings_across_restarts(
    monkeypatch,
) -> None:
    db = InMemoryDatabase()
    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "dev")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "tenant-cp01")
    monkeypatch.setenv("CLINIC_ADMIN_EMAIL", "admin-init@example.test")
    monkeypatch.setenv("CLINIC_ADMIN_PASSWORD", "BootstrapAdmin#2026")
    monkeypatch.setenv("PLATFORM_ADMIN_EMAIL", "platform-init@example.test")
    monkeypatch.setenv("PLATFORM_ADMIN_PASSWORD", "BootstrapPlatform#2026")
    get_settings.cache_clear()

    # 1. Initial startup provisions missing records
    await ensure_clinic_seeded(db)
    admin = await db["users"].find_one({"tenant_id": "tenant-cp01", "email": "admin-init@example.test"})
    platform = await db["users"].find_one({"tenant_id": "tenant-cp01", "email": "platform-init@example.test"})
    assert admin is not None and platform is not None
    assert auth_routes.password_matches("BootstrapAdmin#2026", admin["password_hash"])
    assert auth_routes.password_matches("BootstrapPlatform#2026", platform["password_hash"])

    # 2. Simulate admin password rotation, custom user ID/verification/MFA state, and saved clinic settings
    rotated_admin_hash = auth_routes.password_hash("RotatedAdminPass#991")
    rotated_platform_hash = auth_routes.password_hash("RotatedPlatformPass#992")
    custom_verified_at = datetime(2025, 1, 15, 12, 0, tzinfo=UTC)
    await db["users"].update_one(
        {"tenant_id": "tenant-cp01", "email": "admin-init@example.test"},
        {
            "$set": {
                "id": "custom-admin-id-1",
                "user_id": "custom-admin-id-1",
                "full_name": "Chief Clinic Admin",
                "password_hash": rotated_admin_hash,
                "verified_at": custom_verified_at,
                "mfa_enabled": True,
            }
        },
    )
    await db["users"].update_one(
        {"tenant_id": "tenant-cp01", "email": "platform-init@example.test"},
        {"$set": {"password_hash": rotated_platform_hash}},
    )
    await db["clinic_settings"].update_one(
        {"tenant_id": "tenant-cp01"},
        {
            "$set": {
                "clinic_name": "Saved Specialty Clinic",
                "timezone": "America/New_York",
                "cancellation_deadline_hours": 12,
                "prescriptions_enabled": False,
                "operating_hours": "Mon-Fri 09:00-17:00 EST",
            }
        },
    )
    await db["clinics"].update_one(
        {"tenant_id": "tenant-cp01"},
        {"$set": {"name": "Saved Specialty Clinic", "clinic_name": "Saved Specialty Clinic", "timezone": "America/New_York"}},
    )

    # 3. Simulate 3 consecutive server restarts, even with changed bootstrap env passwords
    monkeypatch.setenv("CLINIC_ADMIN_PASSWORD", "NewEnvAttempt#111")
    monkeypatch.setenv("PLATFORM_ADMIN_PASSWORD", "NewEnvAttempt#222")
    for _ in range(3):
        await ensure_clinic_seeded(db)

    admin_after = await db["users"].find_one({"tenant_id": "tenant-cp01", "email": "admin-init@example.test"})
    platform_after = await db["users"].find_one({"tenant_id": "tenant-cp01", "email": "platform-init@example.test"})
    settings_after = await db["clinic_settings"].find_one({"tenant_id": "tenant-cp01"})
    clinic_after = await db["clinics"].find_one({"tenant_id": "tenant-cp01"})

    assert admin_after["id"] == "custom-admin-id-1"
    assert admin_after["full_name"] == "Chief Clinic Admin"
    assert admin_after["password_hash"] == rotated_admin_hash
    assert admin_after["verified_at"] == custom_verified_at
    assert admin_after["mfa_enabled"] is True
    assert platform_after["password_hash"] == rotated_platform_hash

    assert settings_after["clinic_name"] == "Saved Specialty Clinic"
    assert settings_after["timezone"] == "America/New_York"
    assert settings_after["cancellation_deadline_hours"] == 12
    assert settings_after["prescriptions_enabled"] is False
    assert clinic_after["clinic_name"] == "Saved Specialty Clinic"
    assert clinic_after["timezone"] == "America/New_York"

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_production_provisioning_skips_missing_env_and_rejects_placeholder_passwords(monkeypatch) -> None:
    db = InMemoryDatabase()
    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "production")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "tenant-prod-1")
    monkeypatch.delenv("CLINIC_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("CLINIC_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("PLATFORM_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("PLATFORM_ADMIN_PASSWORD", raising=False)
    get_settings.cache_clear()


    # Must not create fallback admin accounts when env vars are absent
    await ensure_clinic_seeded(db)
    assert await db["users"].count_documents({}) == 0

    # Must refuse known insecure placeholder password when provisioning a brand-new prod admin
    monkeypatch.setenv("CLINIC_ADMIN_EMAIL", "prod-admin@example.test")
    monkeypatch.setenv("CLINIC_ADMIN_PASSWORD", "AdminPassword123!")
    with pytest.raises(RuntimeError, match="insecure placeholder password"):
        await ensure_clinic_seeded(db)

    # Strong production password succeeds idempotently
    monkeypatch.setenv("CLINIC_ADMIN_PASSWORD", "Str0ngProdAdm!n#2026")
    await ensure_clinic_seeded(db)
    created = await db["users"].find_one({"tenant_id": "tenant-prod-1", "email": "prod-admin@example.test"})
    assert created is not None and created["role"] == "clinic_admin"

    # Once account exists, even if placeholder env var lingers later, existing account is never overwritten or failed
    monkeypatch.setenv("CLINIC_ADMIN_PASSWORD", "AdminPassword123!")
    await ensure_clinic_seeded(db)
    unchanged = await db["users"].find_one({"tenant_id": "tenant-prod-1", "email": "prod-admin@example.test"})
    assert auth_routes.password_matches("Str0ngProdAdm!n#2026", unchanged["password_hash"])

    with pytest.raises(RuntimeError, match="seed_enterprise_defaults"):
        await seed_enterprise_defaults(db)

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_admin_provisioning_collisions_concurrency_and_identity_preservation(monkeypatch) -> None:
    """Bootstrap must never take over an existing identity or mutate it on restart."""
    db = InMemoryDatabase()
    tenant_id = "tenant-provisioning"
    old_clinic_hash = auth_routes.password_hash("ExistingPatient#2026")
    old_doctor_hash = auth_routes.password_hash("ExistingDoctor#2026")
    await db["users"].insert_many([
        {"id": "patient-1", "tenant_id": tenant_id, "email": "clinic-admin@example.test",
         "role": "patient", "password_hash": old_clinic_hash, "full_name": "Existing Patient", "active": True},
        {"id": "doctor-1", "tenant_id": tenant_id, "email": "platform-admin@example.test",
         "role": "doctor", "password_hash": old_doctor_hash, "full_name": "Existing Doctor", "active": True},
        {"id": "fixed-clinic-id", "tenant_id": tenant_id, "email": "original-admin@example.test",
         "role": "clinic_admin", "password_hash": auth_routes.password_hash("OriginalAdmin#2026"),
         "full_name": "Original Admin", "active": True},
    ])

    common = {
        "db": db, "tenant_id": tenant_id, "user_id": "fixed-clinic-id",
        "password": "NewAdmin#2026", "full_name": "Should Not Replace",
        "mobile_number": "+910000000000", "role": "clinic_admin", "is_prod": False,
        "now_dt": datetime.now(UTC),
    }
    # Patient/doctor email collisions and a changed administrator email must
    # preserve the pre-existing account rather than overwrite or duplicate it.
    await _provision_admin_if_missing(**common, email="clinic-admin@example.test")
    await _provision_admin_if_missing(**{**common, "user_id": "fixed-platform-id", "role": "platform_admin"}, email="platform-admin@example.test")
    await _provision_admin_if_missing(**common, email="changed-admin@example.test")

    assert await db["users"].count_documents({"tenant_id": tenant_id, "email": "clinic-admin@example.test"}) == 1
    assert await db["users"].count_documents({"tenant_id": tenant_id, "email": "platform-admin@example.test"}) == 1
    patient = await db["users"].find_one({"id": "patient-1"})
    doctor = await db["users"].find_one({"id": "doctor-1"})
    assert patient["role"] == "patient" and patient["password_hash"] == old_clinic_hash
    assert doctor["role"] == "doctor" and doctor["password_hash"] == old_doctor_hash

    # Repeated concurrent startup calls must converge to one identity and
    # retain its original password, role, and account ID.
    await asyncio.gather(*[
        _provision_admin_if_missing(**common, email="original-admin@example.test")
        for _ in range(25)
    ])
    matches = await db["users"].find({"tenant_id": tenant_id, "id": "fixed-clinic-id"}).to_list(None)
    assert len(matches) == 1
    assert matches[0]["role"] == "clinic_admin"
    assert auth_routes.password_matches("OriginalAdmin#2026", matches[0]["password_hash"])

    get_settings.cache_clear()

@pytest.mark.asyncio
async def test_auth_lifecycle_login_logout_change_password_recovery_and_restart_persistence(
    monkeypatch,
) -> None:
    db = InMemoryDatabase()
    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "dev")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "tenant-life")
    monkeypatch.setenv("RATE_LIMITING_ENABLED", "false")
    monkeypatch.setenv("CLINIC_ADMIN_EMAIL", "clinic-adm@example.test")
    monkeypatch.setenv("CLINIC_ADMIN_PASSWORD", "InitClinicAdm#2026")
    monkeypatch.delenv("PLATFORM_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("PLATFORM_ADMIN_PASSWORD", raising=False)
    get_settings.cache_clear()

    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    await ensure_clinic_seeded(db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        # 1. Normalized email login works
        login1 = await client.post(
            "/api/v1/auth/login",
            json={"email": "  CLINIC-ADM@example.test ", "password": "InitClinicAdm#2026"},
        )
        assert login1.status_code == 200
        tok1 = login1.json()["token"]
        client.cookies.clear()

        # Second concurrent session
        login2 = await client.post(
            "/api/v1/auth/login",
            json={"email": "clinic-adm@example.test", "password": "InitClinicAdm#2026"},
        )
        assert login2.status_code == 200
        tok2 = login2.json()["token"]
        client.cookies.clear()

        # 2. Change password revokes other sessions and keeps current session active
        chg = await client.post(
            "/api/v1/auth/change-password",
            headers={"Authorization": f"Bearer {tok1}"},
            json={"current_password": "InitClinicAdm#2026", "new_password": "UpdatedAdm!n#2027"},
        )
        assert chg.status_code == 200

        # Other session tok2 is revoked
        me2 = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok2}"})
        assert me2.status_code == 401
        # Current session tok1 remains valid
        me1 = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok1}"})
        assert me1.status_code == 200

        # 3. Logout revokes tok1
        lo = await client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {tok1}"})
        assert lo.status_code == 204
        me1_after = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok1}"})
        assert me1_after.status_code == 401

        # 4. Restart simulation MUST preserve UpdatedAdm!n#2027
        await ensure_clinic_seeded(db)
        old_pwd_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "clinic-adm@example.test", "password": "InitClinicAdm#2026"},
        )
        assert old_pwd_login.status_code == 401
        new_pwd_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "clinic-adm@example.test", "password": "UpdatedAdm!n#2027"},
        )
        assert new_pwd_login.status_code == 200
        active_tok = new_pwd_login.json()["token"]
        client.cookies.clear()

        # 5. Password recovery reset (single-use + strength + session revocation + restart persistence)
        raw_reset = "reset-tok-" + secrets.token_urlsafe(16)
        adm_user = await db["users"].find_one({"tenant_id": "tenant-life", "email": "clinic-adm@example.test"})
        await db["recovery_tokens"].insert_one({
            "id": "rec-1",
            "user_id": adm_user["id"],
            "token_hash": auth_routes.token_hash(raw_reset),
            "expires_at": datetime.now(UTC) + timedelta(minutes=15),
            "used_at": None,
            "attempts": 0,
            "created_at": datetime.now(UTC),
        })

        # Weak password rejected
        weak_reset = await client.post(
            "/api/v1/auth/recovery/reset",
            json={"token": raw_reset, "password": "weakpass"},
        )
        assert weak_reset.status_code == 422

        # Strong password succeeds & revokes active_tok
        ok_reset = await client.post(
            "/api/v1/auth/recovery/reset",
            json={"token": raw_reset, "password": "RecoveredAdm!n#2028"},
        )
        assert ok_reset.status_code == 200
        assert (await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {active_tok}"})).status_code == 401

        # Token cannot be replayed
        replay_reset = await client.post(
            "/api/v1/auth/recovery/reset",
            json={"token": raw_reset, "password": "AnotherAdm!n#2029"},
        )
        assert replay_reset.status_code == 400

        # Restart again preserves recovered password
        await ensure_clinic_seeded(db)
        rec_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "clinic-adm@example.test", "password": "RecoveredAdm!n#2028"},
        )
        assert rec_login.status_code == 200

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_privileged_mfa_enforcement_and_iso_restricted_until(monkeypatch) -> None:
    now = datetime.now(UTC)
    secops_secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
    recovery_code = "SECOPS-REC-9988"
    db = InMemoryDatabase()
    await db["users"].insert_many([
        {
            "id": "secops-mfa-1",
            "tenant_id": "1",
            "full_name": "SecOps Analyst",
            "email": "secops-mfa@example.test",
            "password_hash": auth_routes.password_hash("SecOpsStrong#2026"),
            "role": "secops",
            "active": True,
            "verified_at": now,
            "mfa_enabled": True,
            "mfa_secret": secops_secret,
            "mfa_recovery_code_hashes": [hashlib.sha256(recovery_code.encode()).hexdigest()],
        },
        {
            "id": "restricted-iso-1",
            "tenant_id": "1",
            "full_name": "Restricted User",
            "email": "restricted@example.test",
            "password_hash": auth_routes.password_hash("ValidPass#2026"),
            "role": "patient",
            "active": True,
            "verified_at": now,
            "restricted_until": (now + timedelta(hours=1)).isoformat(),
        },
    ])

    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "dev")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "1")
    monkeypatch.setenv("RATE_LIMITING_ENABLED", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        # Restricted ISO timestamp returns 423 cleanly (no TypeError 500)
        res_locked = await client.post(
            "/api/v1/auth/login",
            json={"email": "restricted@example.test", "password": "ValidPass#2026"},
        )
        assert res_locked.status_code == 423

        # SecOps with mfa_enabled=True CANNOT bypass MFA on login
        no_mfa = await client.post(
            "/api/v1/auth/login",
            json={"email": "secops-mfa@example.test", "password": "SecOpsStrong#2026"},
        )
        assert no_mfa.status_code == 401
        assert "mfa" in no_mfa.json()["detail"].lower()

        # Recovery code login works once, sets mfa_verified=False (no step-up bypass)
        rec_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "secops-mfa@example.test", "password": "SecOpsStrong#2026", "recovery_code": recovery_code},
        )
        assert rec_login.status_code == 200
        rec_tok = rec_login.json()["token"]
        priv_denied = await client.post(
            "/api/v1/secops-dashboard/backups/trigger",
            headers={"Authorization": f"Bearer {rec_tok}"},
        )
        assert priv_denied.status_code == 403

        # Reusing consumed recovery code fails
        replay_rec = await client.post(
            "/api/v1/auth/login",
            json={"email": "secops-mfa@example.test", "password": "SecOpsStrong#2026", "recovery_code": recovery_code},
        )
        assert replay_rec.status_code == 401

        # Valid TOTP login grants mfa_verified=True and permits privileged actions
        totp_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "secops-mfa@example.test", "password": "SecOpsStrong#2026", "mfa_code": _totp_now(secops_secret)},
        )
        assert totp_login.status_code == 200
        totp_tok = totp_login.json()["token"]
        priv_ok = await client.post(
            "/api/v1/secops-dashboard/backups/trigger",
            headers={"Authorization": f"Bearer {totp_tok}"},
        )
        assert priv_ok.status_code == 200

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_dev_otp_and_email_fallback_blocked_in_production(monkeypatch) -> None:
    db = InMemoryDatabase()
    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "Production")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "1")
    monkeypatch.setenv("RATE_LIMITING_ENABLED", "false")
    monkeypatch.setenv("E2E_OTP", "999999")
    monkeypatch.setenv("BREVO_API_KEY", "")
    monkeypatch.setenv("BREVO_SENDER_EMAIL", "")
    monkeypatch.setenv("EMAIL_FROM", "")
    get_settings.cache_clear()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    with pytest.raises(HTTPException) as exc:
        await auth_routes.send_brevo_email("user@example.test", "Subject", "Body")
    assert exc.value.status_code == 503

    # Even when Brevo credentials ARE set in production, E2E_OTP must never be used
    monkeypatch.setenv("BREVO_API_KEY", "xkeysib-prod-configured")
    monkeypatch.setenv("BREVO_SENDER_EMAIL", "noreply@example.test")
    get_settings.cache_clear()

    sent_codes: list[str] = []

    async def _capture_email(email: str, code: str) -> None:
        sent_codes.append(code)

    monkeypatch.setattr(auth_routes, "send_verification_email", _capture_email)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        reg = await client.post(
            "/api/v1/auth/register",
            json={
                "full_name": "Prod Patient",
                "email": "prod-patient@example.test",
                "mobile_number": "9876543210",
                "password": "StrongPatient#2026",
                "confirm_password": "StrongPatient#2026",
                "terms_version": "v1.0",
                "terms_accepted": True,
            },
        )
        assert reg.status_code == 201
        assert len(sent_codes) == 1
        assert sent_codes[0] != "999999"

        # E2E_OTP must be rejected
        bad_verify = await client.post(
            "/api/v1/auth/verify-email",
            json={"email": "prod-patient@example.test", "code": "999999"},
        )
        assert bad_verify.status_code == 400

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_all_workspace_roles_authenticate_and_preserve_authorization(monkeypatch) -> None:
    now = datetime.now(UTC)
    db = InMemoryDatabase()
    roles = [
        "patient",
        "doctor",
        "clinic_admin",
        "platform_admin",
        "platform_support",
        "refund_supervisor",
        "secops",
        "support",
        "support_supervisor",
    ]
    for idx, role in enumerate(roles):
        await db["users"].insert_one({
            "id": f"ws-user-{idx}",
            "user_id": f"ws-user-{idx}",
            "tenant_id": "1",
            "full_name": f"Workspace {role}",
            "email": f"{role}@example.test",
            "mobile_number": f"900000000{idx}",
            "password_hash": auth_routes.password_hash(f"WorkspacePass#{idx}99"),
            "role": role,
            "active": True,
            "verified_at": now,
            "mfa_enabled": False,
        })
    await db["doctors"].insert_one({
        "id": "ws-user-1",
        "user_id": "ws-user-1",
        "tenant_id": "1",
        "full_name": "Workspace doctor",
        "approval_status": "approved",
        "active": True,
    })

    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "dev")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "1")
    monkeypatch.setenv("RATE_LIMITING_ENABLED", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        for idx, role in enumerate(roles):
            client.cookies.clear()
            res = await client.post(
                "/api/v1/auth/login",
                json={"email": f"{role}@example.test", "password": f"WorkspacePass#{idx}99"},
            )
            assert res.status_code == 200, f"Login failed for {role}: {res.text}"
            tok = res.json()["token"]
            client.cookies.clear()
            assert res.json()["role"] == role

            me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
            assert me.status_code == 200
            assert me.json()["authenticated"] is True
            assert me.json()["role"] == role

            # Verify RBAC route isolation across SecOps and Clinic Admin boundaries
            secops_probe = await client.get(
                "/api/v1/secops-dashboard/health-overview",
                headers={"Authorization": f"Bearer {tok}"},
            )
            if role == "secops":
                assert secops_probe.status_code == 200
            else:
                assert secops_probe.status_code == 403

            admin_probe = await client.get(
                "/admin/settings",
                headers={"Authorization": f"Bearer {tok}"},
            )
            if role in {"clinic_admin", "platform_admin"}:
                assert admin_probe.status_code == 200
            else:
                assert admin_probe.status_code == 403

    # Verify policy and secops_dashboard_routes stay unused/unchanged for X-Dev headers in prod
    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "production")
    get_settings.cache_clear()
    with pytest.raises(HTTPException) as exc:
        await policy.get_principal(
            secops_dashboard_routes.Request({"type": "http", "headers": [(b"x-dev-admin-id", b"evil")]})
        )
    assert exc.value.status_code == 401

    get_settings.cache_clear()

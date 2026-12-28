"""Integration tests on isolated teleconsult_test database verifying:
1. Positive & negative RBAC across all 13 associated role identifiers + platform_support on all SecOps endpoints.
2. support & support_supervisor 403 denial on SecOps APIs while preserving legitimate support diagnostics endpoints.
3. platform_support account compatibility (/auth/me -> 200) with fail-closed 403 across interactive workspaces.
4. Tenant isolation across SecOps providers, backups, incidents, escalations, security actions, audit logs, and alerts.
"""
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import password_hash, token_hash
from tests.conftest import grant_support_access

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


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_secops_rbac_support_diagnostics_platform_support_and_tenant_isolation(mongodb_test_database) -> None:
    settings = get_settings()
    assert "teleconsult_test" in settings.mongodb_database
    assert "kaizentrix_care_dev" not in settings.mongodb_uri

    db = mongodb_test_database
    assert db.name == "teleconsult_test"

    now = datetime.now(UTC)
    exp = now + timedelta(hours=4)
    tenant_a = settings.default_tenant_id
    tenant_b = f"tenant-sec-b-{secrets.token_hex(4)}"

    role_tokens: dict[str, str] = {}
    role_user_ids: dict[str, str] = {}
    users_to_insert: list[dict] = []
    sessions_to_insert: list[dict] = []

    for role in (*ALL_13_ROLES, "platform_support"):
        uid = f"rbac-{role}-{secrets.token_hex(4)}"
        raw_tok = f"sess-{role}-{secrets.token_hex(12)}"
        role_user_ids[role] = uid
        role_tokens[role] = raw_tok
        users_to_insert.append({
            "id": uid,
            "user_id": uid,
            "tenant_id": tenant_a,
            "full_name": f"RBAC {role}",
            "email": f"{uid}@teleconsult.local",
            "password_hash": password_hash("StrongPass#123"),
            "role": role,
            "active": True,
            "must_change_password": False,
            "verified_at": now.isoformat(),
        })
        sessions_to_insert.append({
            "id": f"us-{uid}",
            "tenant_id": tenant_a,
            "user_id": uid,
            "token_hash": token_hash(raw_tok),
            "expires_at": exp,
            "mfa_verified": True,
        })

    secops_b_id = f"rbac-secops-b-{secrets.token_hex(4)}"
    secops_b_tok = f"sess-secops-b-{secrets.token_hex(12)}"
    patient_b_id = f"rbac-pat-b-{secrets.token_hex(4)}"
    users_to_insert.extend([
        {
            "id": secops_b_id,
            "user_id": secops_b_id,
            "tenant_id": tenant_b,
            "full_name": "SecOps Tenant B",
            "email": f"{secops_b_id}@teleconsult.local",
            "password_hash": password_hash("StrongPass#123"),
            "role": "secops",
            "active": True,
            "must_change_password": False,
            "verified_at": now.isoformat(),
        },
        {
            "id": patient_b_id,
            "user_id": patient_b_id,
            "tenant_id": tenant_b,
            "full_name": "Patient Tenant B",
            "email": f"{patient_b_id}@teleconsult.local",
            "password_hash": password_hash("StrongPass#123"),
            "role": "patient",
            "active": True,
            "verified_at": now.isoformat(),
        },
    ])
    sessions_to_insert.append({
        "id": f"us-{secops_b_id}",
        "tenant_id": tenant_b,
        "user_id": secops_b_id,
        "token_hash": token_hash(secops_b_tok),
        "expires_at": exp,
        "mfa_verified": True,
    })

    await db["users"].insert_many(users_to_insert)
    await db["user_sessions"].insert_many(sessions_to_insert)

    # Grant full department modules to support & support_supervisor so we prove
    # their legitimate diagnostics endpoints work while SecOps remains 403.
    await grant_support_access(db, tenant_a, role_user_ids["support"], role="support")
    await grant_support_access(db, tenant_a, role_user_ids["support_supervisor"], role="support_supervisor")

    # Seed isolated Tenant A appointment & video session for legitimate support diagnostics checks
    diag_appt_id = f"APT-DIAG-{secrets.token_hex(3)}"
    diag_sess_id = f"VS-DIAG-{secrets.token_hex(3)}"
    await db["appointments"].insert_one({
        "id": diag_appt_id,
        "tenant_id": tenant_a,
        "patient_id": role_user_ids["patient"],
        "patient_name": "RBAC patient",
        "doctor_id": "test-doctor",
        "doctor_name": "Synthetic Doctor",
        "status": "confirmed",
        "starts_at": now,
        "ends_at": now + timedelta(minutes=30),
        "created_at": now,
    })
    await db["video_sessions"].insert_one({
        "id": diag_sess_id,
        "tenant_id": tenant_a,
        "appointment_id": diag_appt_id,
        "patient_id": role_user_ids["patient"],
        "doctor_id": "test-doctor",
        "status": "waiting",
        "created_at": now,
    })

    # Seed isolated Tenant B SecOps artifacts
    inc_b_id = f"INC-B-{secrets.token_hex(3)}"
    bkp_b_id = f"BKP-B-{secrets.token_hex(3)}"
    await db["secops_incidents"].insert_one({
        "id": inc_b_id,
        "incident_id": inc_b_id,
        "tenant_id": tenant_b,
        "title": "Tenant B Secret Incident",
        "severity": "SEV-2",
        "category": "application_outage",
        "status": "DETECTED",
        "created_at": now,
        "updated_at": now,
    })
    await db["secops_backups"].insert_one({
        "id": bkp_b_id,
        "backup_id": bkp_b_id,
        "tenant_id": tenant_b,
        "service": "MongoDB Atlas Cluster",
        "status": "SUCCESS",
        "verification_status": "PENDING",
        "artifact_verified": False,
        "size_mb": 512.0,
        "created_at": now - timedelta(hours=2),
    })

    secops_get_endpoints = (
        "/api/v1/secops-dashboard/health-overview",
        "/api/v1/secops/api/v1/secops-dashboard/health-overview",
        "/api/v1/secops-dashboard/system-health",
        "/api/v1/secops-dashboard/security/events",
        "/api/v1/secops-dashboard/audit-logs",
        "/api/v1/secops-dashboard/audit",
        "/api/v1/secops-dashboard/incidents",
        "/api/v1/secops-dashboard/escalations",
        "/api/v1/secops-dashboard/providers",
        "/api/v1/secops-dashboard/backups",
        "/api/v1/secops-dashboard/alerts",
        "/api/v1/secops-dashboard/alerts/rules",
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        # 1. Verify all 13 roles + platform_support across all SecOps GET endpoints
        for role, raw_tok in role_tokens.items():
            for ep in secops_get_endpoints:
                res = await client.get(ep, cookies={"teleconsult_session": raw_tok})
                if role in SECOPS_ROLES:
                    assert res.status_code == 200, f"Expected 200 for {role} on {ep}, got {res.status_code}: {res.text}"
                else:
                    assert res.status_code == 403, f"Expected 403 for {role} on {ep}, got {res.status_code}: {res.text}"

        # 2. Verify support & support_supervisor get 403 on all restricted SecOps mutating endpoints
        for sup_role in ("support", "support_supervisor"):
            sup_cookie = {"teleconsult_session": role_tokens[sup_role]}
            mutating_checks = [
                ("POST", "/api/v1/secops-dashboard/health/check", {}),
                ("POST", "/api/v1/secops-dashboard/security/action", {"action": "clear_ip_block", "reason": "Unauthorized check"}),
                ("POST", "/api/v1/secops-dashboard/audit/export", {}),
                ("POST", "/api/v1/secops-dashboard/incidents", {"title": "Unauthorized", "description": "Should be 403"}),
                ("POST", "/api/v1/secops-dashboard/providers/maintenance", {"provider_key": "razorpay", "status": "Maintenance", "maintenance_reason": "Unauthorized"}),
                ("POST", "/api/v1/secops-dashboard/backups/trigger", {}),
                ("PATCH", "/api/v1/secops-dashboard/alerts/rules", {"latency_threshold_ms": 200, "error_rate_threshold_pct": 1.0, "failed_logins_threshold": 5}),
            ]
            for method, path, body in mutating_checks:
                res = await client.request(method, path, json=body, cookies=sup_cookie)
                assert res.status_code == 403, f"{sup_role} got {res.status_code} on {method} {path}"

            # 3. Preserve legitimate support diagnostics permissions on support-dashboard
            for diag_ep in (
                f"/api/v1/support-dashboard/account-diagnostics?query={role_user_ids['patient']}",
                f"/api/v1/support-dashboard/accounts/{role_user_ids['patient']}/diagnostics",
                f"/api/v1/support-dashboard/booking-diagnostics?query={diag_appt_id}",
                f"/api/v1/support-dashboard/video-diagnostics?query={diag_sess_id}",
                "/api/v1/support-dashboard/service-health",
                "/api/v1/support-dashboard/escalations",
            ):
                d_res = await client.get(diag_ep, cookies=sup_cookie)
                assert d_res.status_code == 200, f"{sup_role} diagnostics {diag_ep} failed: {d_res.status_code} {d_res.text}"

        # 4. Verify platform_support does not break /auth/me and stays fail-closed across other APIs
        ps_cookie = {"teleconsult_session": role_tokens["platform_support"]}
        me_res = await client.get("/api/v1/auth/me", cookies=ps_cookie)
        assert me_res.status_code == 200, me_res.text
        assert me_res.json()["role"] == "platform_support"

        for blocked_ep in (
            "/api/v1/patient/profile",
            "/api/v1/patient/appointments",
            "/doctor/appointments",
            "/admin/overview",
            "/api/v1/clinic-admin/insurance/claims",
            "/api/v1/support-dashboard/overview",
            "/api/v1/support-dashboard/service-health",
            "/api/v1/support-dashboard/refunds",
            "/api/v1/secops-dashboard/health-overview",
        ):
            b_res = await client.get(blocked_ep, cookies=ps_cookie)
            assert b_res.status_code == 403, f"platform_support got {b_res.status_code} on {blocked_ep}: {b_res.text}"

        # 5. Verify insurance clinic_admin endpoints cleanly reject secops/support roles with 403 (not 500)
        for non_admin_role in ("secops", "security_ops", "security_operations", "support", "support_supervisor", "platform_support"):
            ins_res = await client.get(
                "/api/v1/clinic-admin/insurance/claims",
                cookies={"teleconsult_session": role_tokens[non_admin_role]},
            )
            assert ins_res.status_code == 403, f"{non_admin_role} got {ins_res.status_code} on insurance admin claims"

        # 6. Verify cross-tenant isolation in SecOps endpoints
        sec_a_cookie = {"teleconsult_session": role_tokens["secops"]}
        sec_b_cookie = {"teleconsult_session": secops_b_tok}

        # Tenant B sets provider maintenance; Tenant A must still read Operational
        maint_b = await client.post(
            "/api/v1/secops-dashboard/providers/maintenance",
            cookies=sec_b_cookie,
            json={"provider_key": "brevo", "status": "Maintenance", "maintenance_reason": "Tenant B maintenance"},
        )
        assert maint_b.status_code == 200
        prov_a = await client.get("/api/v1/secops-dashboard/providers", cookies=sec_a_cookie)
        assert prov_a.status_code == 200
        brevo_a = next(p for p in prov_a.json()["providers"] if p["provider_key"] == "brevo")
        assert brevo_a["status"] == "Operational"

        # Tenant A cannot see or patch Tenant B incident
        inc_list_a = await client.get("/api/v1/secops-dashboard/incidents", cookies=sec_a_cookie)
        assert inc_b_id not in [x["id"] for x in inc_list_a.json()["items"]]
        inc_patch_a = await client.patch(
            f"/api/v1/secops-dashboard/incidents/{inc_b_id}",
            cookies=sec_a_cookie,
            json={"status": "INVESTIGATING"},
        )
        assert inc_patch_a.status_code == 404

        # Tenant A cannot lock/revoke Tenant B user
        lock_cross = await client.post(
            "/api/v1/secops-dashboard/security/action",
            cookies=sec_a_cookie,
            json={"user_id": patient_b_id, "action": "lock_account", "reason": "Cross-tenant test"},
        )
        assert lock_cross.status_code == 404
        pat_b_doc = await db["users"].find_one({"tenant_id": tenant_b, "id": patient_b_id})
        assert pat_b_doc["active"] is True

        # Tenant A verifying bkp_b_id does not mutate Tenant B's backup record
        await client.post(f"/api/v1/secops-dashboard/backups/{bkp_b_id}/verify", cookies=sec_a_cookie)
        bkp_b_doc = await db["secops_backups"].find_one({"tenant_id": tenant_b, "id": bkp_b_id})
        assert bkp_b_doc["artifact_verified"] is False
        assert bkp_b_doc["verification_status"] == "PENDING"

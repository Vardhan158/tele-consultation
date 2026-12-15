"""Integration tests for Checkpoint 10 — Dynamic SLA Management and Business Hours on MongoDB Atlas."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp10-e2e"
OTHER_TENANT = "tenant-cp10-isolated"
STAFF_PASSWORD = "CP10Password123!"  # noqa: S105


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint10_dynamic_sla_management_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient_id = f"pat-cp10-{sfx}"
    agent_id = f"agent-cp10-{sfx}"
    supervisor_id = f"sup-cp10-{sfx}"

    admin_id = f"admin-cp10-{sfx}"

    # 1. Setup users in MongoDB
    await db["users"].insert_many([
        {
            "id": patient_id,
            "user_id": patient_id,
            "tenant_id": TEST_TENANT,
            "full_name": "CP10 Patient Requester",
            "email": f"patient-{sfx}@teleconsult.local",
            "role": "patient",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": agent_id,
            "user_id": agent_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Agent CP10 {sfx}",
            "email": f"agent-{sfx}@teleconsult.local",
            "role": "support",
            "active": True,
            "created_at": now,
        },
        {
            "id": supervisor_id,
            "user_id": supervisor_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Supervisor CP10 {sfx}",
            "email": f"sup-{sfx}@teleconsult.local",
            "role": "support_supervisor",
            "active": True,
            "created_at": now,
        },
        {
            "id": admin_id,
            "user_id": admin_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Admin CP10 {sfx}",
            "email": f"admin-{sfx}@teleconsult.local",
            "role": "clinic_admin",
            "active": True,
            "created_at": now,
        },
    ])
    await grant_support_access(db, TEST_TENANT, agent_id, role="support")
    await grant_support_access(db, TEST_TENANT, supervisor_id, role="support_supervisor")

    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="https://test") as patient_client,
        AsyncClient(transport=transport, base_url="https://test") as agent_client,
        AsyncClient(transport=transport, base_url="https://test") as supervisor_client,
        AsyncClient(transport=transport, base_url="https://test") as admin_client,
    ):
        sess_pat = f"sess-pat-{sfx}"
        sess_agent = f"sess-agent-{sfx}"
        sess_sup = f"sess-sup-{sfx}"
        sess_admin = f"sess-admin-{sfx}"

        await db["user_sessions"].insert_many([
            {"id": sess_pat, "tenant_id": TEST_TENANT, "user_id": patient_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_agent, "tenant_id": TEST_TENANT, "user_id": agent_id, "token_hash": token_hash(sess_agent), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_sup, "tenant_id": TEST_TENANT, "user_id": supervisor_id, "token_hash": token_hash(sess_sup), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_admin, "tenant_id": TEST_TENANT, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        ])

        patient_client.cookies.set("teleconsult_session", sess_pat)
        agent_client.cookies.set("teleconsult_session", sess_agent)
        supervisor_client.cookies.set("teleconsult_session", sess_sup)
        admin_client.cookies.set("teleconsult_session", sess_admin)

        # 2. Ordinary Agent trying to update SLA policy is rejected (403)
        bad_cfg = await agent_client.patch(
            "/api/v1/support-dashboard/sla-config",
            json={"business_hours_enabled": True},
        )
        assert bad_cfg.status_code == 403

        # 3. Authorized Admin configures SLA policy with Business Hours, targets, and pause rules
        cfg_res = await admin_client.patch(
            "/api/v1/support-dashboard/sla-config",
            json={
                "business_hours_enabled": True,
                "timezone": "Asia/Kolkata",
                "start_time": "09:00",
                "end_time": "18:00",
                "working_days": [1, 2, 3, 4, 5],
                "holidays": ["2026-12-25"],
                "at_risk_threshold_pct": 80.0,
                "at_risk_threshold_minutes": 60,
                "targets": {
                    "urgent": {"first_response_hours": 1.0, "resolution_hours": 2.0},
                    "high": {"first_response_hours": 2.0, "resolution_hours": 4.0},
                    "medium": {"first_response_hours": 4.0, "resolution_hours": 12.0},
                    "low": {"first_response_hours": 8.0, "resolution_hours": 24.0},
                },
            },
        )
        assert cfg_res.status_code == 200, cfg_res.text
        assert cfg_res.json()["business_hours_enabled"] is True

        # 4. Patient creates ticket -> SLA snapshot and deadlines calculated
        create_res = await patient_client.post(
            "/api/v1/support-access/tickets",
            json={
                "category": "technical",
                "priority": "urgent",
                "subject": f"Urgent WebRTC error {sfx}",
                "description": "Call fails to connect.",
            },
        )
        assert create_res.status_code == 201, create_res.text
        ticket = create_res.json()
        ticket_id = ticket["id"]
        assert ticket["sla"]["status"] in {"within_sla", "on_track"}
        assert ticket["sla"]["hours_target"] == 2.0

        # 5. Staff Agent sends a public reply -> qualifying first response recorded
        reply_res = await supervisor_client.post(
            f"/api/v1/support-dashboard/tickets/{ticket_id}/replies",
            json={"message": "We have identified the network issue and are applying a fix."},
        )
        assert reply_res.status_code == 200, reply_res.text
        updated_t1 = reply_res.json()
        assert updated_t1["sla"]["first_response_at"] is not None
        assert updated_t1["sla"]["first_response_status"] == "met"

        # 6. Status transitioned to WAITING_FOR_USER -> SLA timer PAUSED
        pause_res = await supervisor_client.patch(
            f"/api/v1/support-dashboard/tickets/{ticket_id}",
            json={"status": "waiting_for_user", "reason": "Awaiting patient client logs."},
        )
        assert pause_res.status_code == 200, pause_res.text
        assert pause_res.json()["sla"]["is_paused"] is True
        assert pause_res.json()["sla"]["status"] == "paused"

        # 7. Status transitioned back to IN_PROGRESS -> SLA timer RESUMED
        resume_res = await supervisor_client.patch(
            f"/api/v1/support-dashboard/tickets/{ticket_id}",
            json={"status": "in_progress", "reason": "Patient provided logs."},
        )
        assert resume_res.status_code == 200, resume_res.text
        assert resume_res.json()["sla"]["is_paused"] is False

        # 8. Background SLA evaluator tick -> scans active tickets, emits at-risk / breach alerts without duplicate notifications
        eval_res = await supervisor_client.post("/api/v1/support-dashboard/sla/evaluate")
        assert eval_res.status_code == 200
        assert "scanned_count" in eval_res.json()

        # 9. Supervisor checks department SLA performance metrics endpoint
        perf_res = await supervisor_client.get("/api/v1/support-dashboard/sla-performance")
        assert perf_res.status_code == 200
        perf = perf_res.json()
        assert perf["is_configured"] is True
        assert "first_response" in perf
        assert "resolution" in perf
        assert perf["first_response"]["completed"] == 1
        assert perf["first_response"]["met"] == 1
        assert perf["first_response"]["compliance_pct"] == 100.0

        # 10. Audit logs verified in MongoDB
        audit_count = await db["audit_logs"].count_documents({"action": "support.sla_config.updated"})
        assert audit_count >= 1

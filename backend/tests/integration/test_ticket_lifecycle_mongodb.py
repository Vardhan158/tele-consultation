"""Integration tests for Checkpoint 9 — Ticket Lifecycle and Resolution Confirmation on MongoDB Atlas."""

import secrets
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp9-e2e"
OTHER_TENANT = "tenant-cp9-isolated"
STAFF_PASSWORD = "CP9Password123!"  # noqa: S105


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint9_ticket_lifecycle_and_resolution_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient_id = f"pat-cp9-{sfx}"
    other_patient_id = f"pat-cp9-other-{sfx}"
    agent_id = f"agent-cp9-{sfx}"
    supervisor_id = f"sup-cp9-{sfx}"

    # Setup users in MongoDB
    await db["users"].insert_many([
        {
            "id": patient_id,
            "user_id": patient_id,
            "tenant_id": TEST_TENANT,
            "full_name": "CP9 Patient Requester",
            "email": f"patient-{sfx}@teleconsult.local",
            "mobile_number": f"+9198{secrets.token_hex(4)[:8]}",
            "role": "patient",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": other_patient_id,
            "user_id": other_patient_id,
            "tenant_id": OTHER_TENANT,
            "full_name": "CP9 Cross Tenant Patient",
            "email": f"other-patient-{sfx}@teleconsult.local",
            "mobile_number": f"+9198{secrets.token_hex(4)[:8]}",
            "role": "patient",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": agent_id,
            "user_id": agent_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Agent CP9 {sfx}",
            "email": f"agent-{sfx}@teleconsult.local",
            "role": "support",
            "max_active_tickets": 1,  # Capacity set to 1 for reopen capacity test
            "active": True,
            "created_at": now,
        },
        {
            "id": supervisor_id,
            "user_id": supervisor_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Supervisor CP9 {sfx}",
            "email": f"sup-{sfx}@teleconsult.local",
            "role": "support_supervisor",
            "active": True,
            "created_at": now,
        },
    ])
    await grant_support_access(db, TEST_TENANT, agent_id, role="support")
    await grant_support_access(db, TEST_TENANT, supervisor_id, role="support_supervisor")

    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="https://test") as patient_client,
        AsyncClient(transport=transport, base_url="https://test") as other_patient_client,
        AsyncClient(transport=transport, base_url="https://test") as agent_client,
        AsyncClient(transport=transport, base_url="https://test") as supervisor_client,
    ):
        # Authenticate sessions via cookies / session tokens
        sess_pat = f"sess-pat-{sfx}"
        sess_agent = f"sess-agent-{sfx}"
        sess_sup = f"sess-sup-{sfx}"
        sess_other = f"sess-other-{sfx}"

        from datetime import timedelta

        from teleconsult.modules.identity.auth_routes import token_hash
        await db["user_sessions"].insert_many([
            {"id": sess_pat, "tenant_id": TEST_TENANT, "user_id": patient_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_agent, "tenant_id": TEST_TENANT, "user_id": agent_id, "token_hash": token_hash(sess_agent), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_sup, "tenant_id": TEST_TENANT, "user_id": supervisor_id, "token_hash": token_hash(sess_sup), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_other, "tenant_id": OTHER_TENANT, "user_id": other_patient_id, "token_hash": token_hash(sess_other), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        ])

        patient_client.cookies.set("teleconsult_session", sess_pat)
        agent_client.cookies.set("teleconsult_session", sess_agent)
        supervisor_client.cookies.set("teleconsult_session", sess_sup)
        other_patient_client.cookies.set("teleconsult_session", sess_other)

        # 1. Patient creates a support ticket
        create_res = await patient_client.post(
            "/api/v1/support-access/tickets",
            json={
                "category": "video_connection",
                "priority": "high",
                "subject": f"Video camera issue {sfx}",
                "description": "Camera feed is black inside consulting room.",
            },
        )
        assert create_res.status_code == 201, create_res.text
        ticket = create_res.json()
        ticket_id = ticket["id"]
        assert ticket["status"] == "open"
        assert ticket["version"] == 1

        # 2. Cross-tenant isolation check: Other tenant patient cannot access ticket (404)
        cross_res = await other_patient_client.get(f"/api/v1/support-access/tickets/{ticket_id}")
        assert cross_res.status_code == 404

        # 3. Agent assigns ticket to self
        assign_res = await supervisor_client.patch(
            f"/api/v1/support-dashboard/tickets/{ticket_id}",
            json={"assigned_to": agent_id},
        )
        assert assign_res.status_code == 200, assign_res.text
        assert assign_res.json()["assigned_to"] == agent_id

        # 4. Agent transitions ticket to WAITING_FOR_USER without reason -> 422
        bad_wait = await agent_client.patch(
            f"/api/v1/support-dashboard/tickets/{ticket_id}",
            json={"status": "waiting_for_user"},
        )
        assert bad_wait.status_code == 422

        # Agent transitions ticket to WAITING_FOR_USER with valid reason -> 200
        good_wait = await agent_client.patch(
            f"/api/v1/support-dashboard/tickets/{ticket_id}",
            json={"status": "waiting_for_user", "reason": "Please check if camera permission is enabled in browser settings."},
        )
        assert good_wait.status_code == 200
        assert good_wait.json()["status"] == "waiting_for_user"

        # 5. Patient replies -> status automatically returns to IN_PROGRESS
        reply_res = await patient_client.post(
            f"/api/v1/support-access/tickets/{ticket_id}/replies",
            json={"message": "I checked permissions and refreshed, camera works now."},
        )
        assert reply_res.status_code == 200
        assert reply_res.json()["status"] == "in_progress"

        # 6. Agent tries to RESOLVE without summary -> 422
        bad_resolve = await agent_client.patch(
            f"/api/v1/support-dashboard/tickets/{ticket_id}",
            json={"status": "resolved", "resolution_summary": "ok"},
        )
        assert bad_resolve.status_code == 422

        # Agent RESOLVES ticket with valid resolution summary
        good_resolve = await agent_client.post(
            f"/api/v1/support-dashboard/tickets/{ticket_id}/resolve",
            json={"resolution_summary": "Resolved after verifying browser media permissions and clearing cache."},
        )
        assert good_resolve.status_code == 200
        assert good_resolve.json()["status"] == "resolved"
        assert good_resolve.json()["resolution_summary"] == "Resolved after verifying browser media permissions and clearing cache."

        # 7. Agent tries to CLOSE ticket directly -> 403 Forbidden (ordinary agents cannot close)
        agent_close = await agent_client.post(
            f"/api/v1/support-dashboard/tickets/{ticket_id}/close",
            json={"reason": "Agent closing ticket"},
        )
        assert agent_close.status_code == 403

        # 8. Patient ACCEPTS resolution -> ticket transitions to CLOSED
        accept_res = await patient_client.post(
            f"/api/v1/support-access/tickets/{ticket_id}/accept-resolution",
            json={"note": "Confirmed working on my side. Thank you!"},
        )
        assert accept_res.status_code == 200
        assert accept_res.json()["status"] == "closed"
        assert accept_res.json()["resolution_accepted"] is True

        # 9. Patient REOPENS closed ticket -> ticket transitions to REOPENED
        reopen_res = await patient_client.post(
            f"/api/v1/support-access/tickets/{ticket_id}/reopen",
            json={"reason": "Camera feed started flickering again during session."},
        )
        assert reopen_res.status_code == 200
        reopened_ticket = reopen_res.json()
        assert reopened_ticket["status"] == "reopened"
        assert reopened_ticket["reopened_count"] == 1
        assert len(reopened_ticket["resolutions"]) == 1

        # 10. Verify MongoDB persistence & immutable audit history
        db_ticket = await db["support_tickets"].find_one({"tenant_id": TEST_TENANT, "id": ticket_id})
        assert db_ticket is not None
        assert db_ticket["status"] == "reopened"
        assert len(db_ticket["history"]) >= 5

        events = await db["support_ticket_events"].find({"tenant_id": TEST_TENANT, "ticket_id": ticket_id}).to_list(100)
        assert len(events) >= 5

        audits = await db["audit_logs"].find({"tenant_id": TEST_TENANT, "target_id": ticket_id}).to_list(100)
        assert len(audits) >= 3

"""Integration tests for Checkpoint 16 — Real-Time Support Communication & Notifications on MongoDB Atlas."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.services import support_events as events
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp16-e2e"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint16_realtime_notifications_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient_id = f"pat-cp16-{sfx}"
    agent_id = f"agent-cp16-{sfx}"
    supervisor_id = f"sup-cp16-{sfx}"
    ticket_id = f"SUP-CP16-{sfx.upper()}"

    # Seed Users
    await db["users"].insert_many([
        {"id": patient_id, "user_id": patient_id, "tenant_id": TEST_TENANT, "full_name": f"Patient CP16 {sfx}", "email": f"pat16-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": agent_id, "user_id": agent_id, "tenant_id": TEST_TENANT, "full_name": f"Agent CP16 {sfx}", "email": f"agent16-{sfx}@teleconsult.local", "role": "support", "active": True, "created_at": now},
        {"id": supervisor_id, "user_id": supervisor_id, "tenant_id": TEST_TENANT, "full_name": f"Supervisor CP16 {sfx}", "email": f"sup16-{sfx}@teleconsult.local", "role": "clinic_admin", "active": True, "created_at": now},
    ])
    await grant_support_access(db, TEST_TENANT, agent_id, role="support")
    await grant_support_access(db, TEST_TENANT, supervisor_id, role="clinic_admin")

    # 1. Publish Real-Time Support Event (State Committed First)
    evt = await events.publish_support_event(
        db,
        tenant_id=TEST_TENANT,
        event_type="support.ticket.created",
        ticket_id=ticket_id,
        actor_id=patient_id,
        department_id="dept-fin-01",
        payload={"subject": "Realtime Test Ticket", "category": "billing"},
    )
    assert evt is not None
    assert evt["event_type"] == "support.ticket.created"

    # Verify event stored in MongoDB
    evt_doc = await db["support_ticket_events"].find_one({"tenant_id": TEST_TENANT, "id": evt["id"]})
    assert evt_doc is not None

    # 2. Create Persistent User Notification
    notif = await events.create_user_notification(
        db,
        tenant_id=TEST_TENANT,
        recipient_id=agent_id,
        notif_type="ticket_assignment",
        title=f"New Ticket Assigned #{ticket_id}",
        message="A new billing enquiry requires your response.",
        ticket_id=ticket_id,
    )
    assert notif is not None
    assert notif["recipient_id"] == agent_id

    # 3. Deduplication Test: Attempt duplicate creation with same sla_dedup_id
    dedup_id = f"sla-dedup-{sfx}"
    n1 = await events.create_user_notification(db, TEST_TENANT, agent_id, "sla_warning", "SLA Warning", "Response due soon", ticket_id, dedup_id)
    n2 = await events.create_user_notification(db, TEST_TENANT, agent_id, "sla_warning", "SLA Warning", "Response due soon", ticket_id, dedup_id)
    assert n1["id"] == n2["id"]  # Returns exact same notification document!

    # 4. Multi-Session Notification Read State Test via HTTP Client
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as agent_client:
        sess_ag = f"sess-ag16-{sfx}"
        await db["user_sessions"].insert_one({"id": sess_ag, "tenant_id": TEST_TENANT, "user_id": agent_id, "token_hash": token_hash(sess_ag), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now})
        agent_client.cookies.set("teleconsult_session", sess_ag)

        # Mark notification as read
        read_res = await agent_client.post(f"/api/v1/notifications/{notif['id']}/read")
        assert read_res.status_code in {200, 204}, read_res.text

        # Verify read state in MongoDB
        notif_doc = await db["notifications"].find_one({"tenant_id": TEST_TENANT, "id": notif["id"]})
        assert notif_doc["read"] is True or notif_doc.get("read_at") is not None

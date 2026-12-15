"""Integration tests for Checkpoint 19 — Human-Supervised AI Assistance on MongoDB Atlas."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.services import ai_assistance
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp19-e2e"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint19_ai_assistance_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient_id = f"pat-cp19-{sfx}"
    agent_id = f"agent-cp19-{sfx}"
    supervisor_id = f"sup-cp19-{sfx}"
    ticket_id = f"SUP-CP19-{sfx.upper()}"

    # Seed Users
    await db["users"].insert_many([
        {"id": patient_id, "user_id": patient_id, "tenant_id": TEST_TENANT, "full_name": f"Patient CP19 {sfx}", "email": f"pat19-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": agent_id, "user_id": agent_id, "tenant_id": TEST_TENANT, "full_name": f"Agent CP19 {sfx}", "email": f"agent19-{sfx}@teleconsult.local", "role": "support", "active": True, "created_at": now},
        {"id": supervisor_id, "user_id": supervisor_id, "tenant_id": TEST_TENANT, "full_name": f"Supervisor CP19 {sfx}", "email": f"sup19-{sfx}@teleconsult.local", "role": "clinic_admin", "active": True, "created_at": now},
    ])
    await grant_support_access(db, TEST_TENANT, agent_id, role="support")
    await grant_support_access(db, TEST_TENANT, supervisor_id, role="clinic_admin")

    # Seed Ticket with Public Reply and Internal Staff Note
    await db["support_tickets"].insert_one({
        "id": ticket_id,
        "ticket_id": ticket_id,
        "tenant_id": TEST_TENANT,
        "requester_id": patient_id,
        "patient_id": patient_id,
        "requester_name": f"Patient CP19 {sfx}",
        "subject": "WebRTC Video Drop during Consultation",
        "description": "Video call disconnected after 2 minutes with media error.",
        "category": "technical",
        "priority": "high",
        "status": "open",
        "replies": [
            {"id": "r1", "author_id": patient_id, "author_name": "Patient", "message": "Video dropped unexpectedly.", "internal_only": False},
            {"id": "r2", "author_id": agent_id, "author_name": "Support Agent", "message": "SECRET INTERNAL NOTE: Checking signaling log", "internal_only": True},
        ],
        "created_at": now.isoformat(),
    })

    # 1. Test AI Ticket Triage
    triage = await ai_assistance.suggest_ticket_triage(db, TEST_TENANT, "Video Drop Issue", "Call disconnected with WebRTC error")
    assert triage["suggested_category"] == "technical"
    assert triage["suggested_priority"] == "high"
    assert "suggestion_source" in triage

    # 2. Test Staff vs Requester Ticket Summarization (Internal Note Confidentiality)
    staff_summary = await ai_assistance.summarize_ticket(db, TEST_TENANT, ticket_id, is_staff=True)
    assert staff_summary["is_staff_view"] is True
    assert staff_summary["message_count_summarized"] == 2

    patient_summary = await ai_assistance.summarize_ticket(db, TEST_TENANT, ticket_id, is_staff=False)
    assert patient_summary["is_staff_view"] is False
    assert patient_summary["message_count_summarized"] == 1  # Internal note omitted!
    assert "SECRET INTERNAL NOTE" not in patient_summary["summary"]

    # 3. Test Grounded Suggested Reply Generation
    reply_draft = await ai_assistance.generate_suggested_reply(db, TEST_TENANT, ticket_id, intent="troubleshooting")
    assert reply_draft["ticket_id"] == ticket_id
    assert "suggested_reply" in reply_draft

    # 4. Test AI Suggestion Record Creation & Governance Lifecycle (ACCEPT / REJECT)
    sug = await ai_assistance.create_ai_suggestion_record(db, TEST_TENANT, ticket_id, "classification", triage)
    assert sug["status"] == "PENDING_REVIEW"

    reviewed = await ai_assistance.review_ai_suggestion(
        db, TEST_TENANT, sug["id"], reviewer_id=supervisor_id, action="ACCEPT"
    )
    assert reviewed["status"] == "ACCEPTED"
    assert reviewed["reviewer_id"] == supervisor_id
    assert reviewed["reviewed_at"] is not None

    # 5. HTTP Endpoints Integration Test
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as sup_client:
        sess_sup = f"sess-sup19-{sfx}"
        await db["user_sessions"].insert_one({"id": sess_sup, "tenant_id": TEST_TENANT, "user_id": supervisor_id, "token_hash": token_hash(sess_sup), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now})
        sup_client.cookies.set("teleconsult_session", sess_sup)

        # AI Config Endpoint
        cfg_res = await sup_client.get("/api/v1/support-dashboard/ai-config")
        assert cfg_res.status_code == 200, cfg_res.text
        assert cfg_res.json()["provider"] == "rules_engine"

        # AI Triage Endpoint
        tr_res = await sup_client.post(f"/api/v1/support-dashboard/tickets/{ticket_id}/ai-triage")
        assert tr_res.status_code == 200, tr_res.text
        assert tr_res.json()["status"] == "PENDING_REVIEW"

        # AI Analytics Endpoint
        an_res = await sup_client.get("/api/v1/support-dashboard/ai-analytics")
        assert an_res.status_code == 200, an_res.text
        assert "acceptance_rate_pct" in an_res.json()

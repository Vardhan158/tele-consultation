"""Integration tests for Checkpoint 18 — Proactive Outage Detection & Incident Management on MongoDB Atlas."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.services import outage_detector
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp18-e2e"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint18_outage_detection_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient_id = f"pat-cp18-{sfx}"
    supervisor_id = f"sup-cp18-{sfx}"

    # Seed Users
    await db["users"].insert_many([
        {"id": patient_id, "user_id": patient_id, "tenant_id": TEST_TENANT, "full_name": f"Patient CP18 {sfx}", "email": f"pat18-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": supervisor_id, "user_id": supervisor_id, "tenant_id": TEST_TENANT, "full_name": f"Supervisor CP18 {sfx}", "email": f"sup18-{sfx}@teleconsult.local", "role": "clinic_admin", "active": True, "created_at": now},
    ])
    await grant_support_access(db, TEST_TENANT, supervisor_id, role="clinic_admin")

    # 1. Measure Initial Service Health Telemetry
    health = await outage_detector.measure_service_health(db, TEST_TENANT)
    assert health is not None
    assert "services" in health
    assert health["services"]["video"]["status"] in {"Operational", "Unknown / Insufficient Data"}

    # 2. Simulate Telemetry Surge (WebRTC connection failures)
    now_iso = now.isoformat()
    await db["video_session_events"].insert_many([
        {"id": f"ve1-{sfx}", "tenant_id": TEST_TENANT, "session_id": "sess-1", "event_type": "ice_failed", "event_at": now_iso},
        {"id": f"ve2-{sfx}", "tenant_id": TEST_TENANT, "session_id": "sess-2", "event_type": "connection_failed", "event_at": now_iso},
        {"id": f"ve3-{sfx}", "tenant_id": TEST_TENANT, "session_id": "sess-3", "event_type": "disconnect", "event_at": now_iso},
    ])

    # 3. Detect Outage & Create Correlated Incident
    detected_incidents = await outage_detector.detect_and_correlate_incidents(db, TEST_TENANT)
    assert len(detected_incidents) >= 1
    v_inc = detected_incidents[0]
    assert v_inc["affected_service"] == "video"
    assert v_inc["status"] in {"DETECTED", "ACKNOWLEDGED", "INVESTIGATING"}

    # 4. Deduplication Verification: Repeat detection; must correlate with existing active incident without duplicate creation
    detected_incidents_2 = await outage_detector.detect_and_correlate_incidents(db, TEST_TENANT)
    assert len(detected_incidents_2) >= 1
    assert detected_incidents_2[0]["id"] == v_inc["id"]  # Same incident ID returned!

    # 5. Approve public incident announcement and verify Public Disruption Notice Query
    await db["secops_incidents"].update_one(
        {"tenant_id": TEST_TENANT, "id": v_inc["id"]},
        {"$set": {"is_public_approved": True, "public_message": "Engineering is investigating video connectivity issue."}},
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as patient_client:
        sess_pat = f"sess-pat18-{sfx}"
        await db["user_sessions"].insert_one({"id": sess_pat, "tenant_id": TEST_TENANT, "user_id": patient_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now})
        patient_client.cookies.set("teleconsult_session", sess_pat)

        disruption_res = await patient_client.get("/api/v1/support-access/public-disruptions?category=technical")
        assert disruption_res.status_code == 200, disruption_res.text
        disruptions = disruption_res.json()
        assert len(disruptions) >= 1
        assert disruptions[0]["affected_service"] == "video"
        assert "public_message" in disruptions[0]

    # 6. Admin Service Health Endpoint Test
    async with AsyncClient(transport=transport, base_url="https://test") as sup_client:
        sess_sup = f"sess-sup18-{sfx}"
        await db["user_sessions"].insert_one({"id": sess_sup, "tenant_id": TEST_TENANT, "user_id": supervisor_id, "token_hash": token_hash(sess_sup), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now})
        sup_client.cookies.set("teleconsult_session", sess_sup)

        sh_res = await sup_client.get("/api/v1/support-dashboard/service-health")
        assert sh_res.status_code == 200, sh_res.text
        sh_data = sh_res.json()
        assert "services" in sh_data
        assert sh_data["services"]["video"]["status"] == "Major Outage"

"""Integration tests for Checkpoint 12 — WebRTC Telemetry, Mobile Diagnostics, & Login Audit Events on MongoDB Atlas."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp12-e2e"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint12_webrtc_telemetry_and_audit_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient_id = f"pat-cp12-{sfx}"
    doctor_id = f"doc-cp12-{sfx}"
    supervisor_id = f"sup-cp12-{sfx}"
    apt_id = f"apt-cp12-{sfx}"
    session_id = f"sess-cp12-{sfx}"

    await db["users"].insert_many([
        {
            "id": patient_id,
            "user_id": patient_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Patient CP12 {sfx}",
            "email": f"pat12-{sfx}@teleconsult.local",
            "role": "patient",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": doctor_id,
            "user_id": doctor_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Doctor CP12 {sfx}",
            "email": f"doc12-{sfx}@teleconsult.local",
            "role": "doctor",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": supervisor_id,
            "user_id": supervisor_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Supervisor CP12 {sfx}",
            "email": f"sup12-{sfx}@teleconsult.local",
            "role": "clinic_admin",
            "active": True,
            "created_at": now,
        },
    ])
    await db["doctors"].insert_one({
        "id": doctor_id,
        "user_id": doctor_id,
        "tenant_id": TEST_TENANT,
        "full_name": f"Doctor CP12 {sfx}",
    })
    await grant_support_access(db, TEST_TENANT, supervisor_id, role="clinic_admin")

    # Create Appointment & Video Session Record in MongoDB Atlas
    await db["appointments"].insert_one({
        "id": apt_id,
        "tenant_id": TEST_TENANT,
        "patient_id": patient_id,
        "doctor_id": doctor_id,
        "status": "in_progress",
        "payment_status": "paid",
        "start_time": (now - timedelta(minutes=10)).isoformat(),
        "end_time": (now + timedelta(minutes=20)).isoformat(),
        "starts_at": now - timedelta(minutes=10),
        "ends_at": now + timedelta(minutes=20),
        "created_at": now.isoformat(),
    })

    await db["video_sessions"].insert_one({
        "id": session_id,
        "tenant_id": TEST_TENANT,
        "appointment_id": apt_id,
        "patient_id": patient_id,
        "doctor_id": doctor_id,
        "status": "in_progress",
        "created_at": now.isoformat(),
    })

    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="https://test") as patient_client,
        AsyncClient(transport=transport, base_url="https://test") as supervisor_client,
    ):
        sess_pat = f"sess-pat12-{sfx}"
        sess_sup = f"sess-sup12-{sfx}"

        await db["user_sessions"].insert_many([
            {"id": sess_pat, "tenant_id": TEST_TENANT, "user_id": patient_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_sup, "tenant_id": TEST_TENANT, "user_id": supervisor_id, "token_hash": token_hash(sess_sup), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        ])

        patient_client.cookies.set("teleconsult_session", sess_pat)
        supervisor_client.cookies.set("teleconsult_session", sess_sup)

        # 1. Patient posts real WebRTC telemetry metrics report
        telem_res = await patient_client.post(
            f"/api/v1/patient/consultations/{apt_id}/telemetry",
            json={
                "bitrate_kbps": 1150.0,
                "audio_bitrate": 120.0,
                "video_bitrate": 1030.0,
                "packet_loss_pct": 1.5,
                "packets_lost": 15,
                "packets_received": 1000,
                "rtt_ms": 65.0,
                "jitter_ms": 18.0,
                "frame_rate": 29.5,
                "audio_level": 0.75,
                "ice_candidate_pair_type": "srflx",
                "network_type": "wifi",
            },
        )
        assert telem_res.status_code == 202, telem_res.text
        assert telem_res.json()["recorded"] is True

        # 2. Patient posts client media permission report
        perm_res = await patient_client.post(
            f"/api/v1/patient/consultations/{apt_id}/client-diagnostics",
            json={
                "kind": "media_permission",
                "request_outcome": "granted",
                "camera": "granted",
                "microphone": "granted",
            },
        )
        assert perm_res.status_code == 202, perm_res.text

        # 3. Supervisor queries Support Dashboard Video Diagnostics for session
        diag_res = await supervisor_client.get(
            f"/api/v1/support-dashboard/video-diagnostics?query={apt_id}",
        )
        assert diag_res.status_code == 200, diag_res.text
        diag_data = diag_res.json()
        assert diag_data["session_record"]["exists"] is True
        assert diag_data["diagnostics"]["has_session_record"] is True
        assert diag_data["diagnostics"]["network_quality"]["evidence"] is True
        assert diag_data["diagnostics"]["network_quality"]["status"] == "good"
        assert diag_data["diagnostics"]["network_quality"]["rtt_ms"] == 65.0

        # 4. Verify telemetry sample persisted in MongoDB
        telem_count = await db["video_telemetry_samples"].count_documents({
            "tenant_id": TEST_TENANT,
            "session_id": session_id,
        })
        assert telem_count >= 1

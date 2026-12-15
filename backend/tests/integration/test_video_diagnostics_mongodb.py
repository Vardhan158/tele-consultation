"""Checkpoint 6: evidence-based WebRTC diagnostics against the teleconsult_test database.

Only synthetic records are used. Signaling evidence is produced by calling the
real Socket.IO handlers (with the transport layer stubbed), and browser
evidence through the real participant reporting endpoint.
"""

import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.main import app
from teleconsult.modules.consultation import signaling
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.services.video_diagnostics import DIAGNOSTIC_STALE_AFTER_SECONDS
from tests.conftest import grant_support_access

EVIDENCE_PATH = os.getenv("CHECKPOINT6_EVIDENCE_PATH")
DIAG = "/api/v1/support-dashboard/video-diagnostics"


def _subset(body: dict) -> dict:
    diagnostics = body.get("diagnostics") or {}
    pick = lambda item: {k: item.get(k) for k in ("status", "label", "source", "recorded_at", "stale", "reason")}  # noqa: E731
    return {
        "consultation_id": body.get("consultation_id"),
        "appointment_id": body.get("appointment_id"),
        "appointment_status": body.get("appointment_status"),
        "payment_status": body.get("payment_status"),
        "session_record": body.get("session_record"),
        "signaling": {k: pick(v) for k, v in (diagnostics.get("signaling") or {}).items()},
        "connection": {k: pick(v) for k, v in (diagnostics.get("connection") or {}).items()},
        "camera_permission": {k: pick(v) for k, v in (diagnostics.get("camera_permission") or {}).items()},
        "microphone_permission": {k: pick(v) for k, v in (diagnostics.get("microphone_permission") or {}).items()},
        "network_quality": pick(diagnostics.get("network_quality") or {}),
        "error": body.get("error"),
        "disconnect": body.get("disconnect"),
        "session_events": body.get("session_events"),
    }


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_video_diagnostics_are_evidence_based_and_scoped(mongodb_test_database, monkeypatch):
    db = mongodb_test_database
    settings = get_settings()
    assert settings.mongodb_database == "teleconsult_test" and db.name == "teleconsult_test"
    evidence: dict = {"database": db.name, "responses": {}, "mongodb": {}}
    tenant = str(settings.default_tenant_id)
    other_tenant = f"tenant-c6-{secrets.token_hex(4)}"
    clinic, other_clinic = f"clinic-c6-{secrets.token_hex(3)}", f"clinic-c6-x-{secrets.token_hex(3)}"
    sfx = secrets.token_hex(4)
    now = datetime.now(UTC)

    # ---- Synthetic identities -------------------------------------------------------
    tokens: dict[str, str] = {}

    async def add_user(key: str, role: str, user_tenant: str = tenant, clinic_id: str | None = None) -> str:
        user_id = f"c6-{key}-{sfx}"
        tokens[key] = f"session-{secrets.token_hex(16)}"
        doc = {"id": user_id, "tenant_id": user_tenant, "email": f"{user_id}@teleconsult.local", "role": role,
               "full_name": f"Synthetic {key}", "active": True, "verified_at": now, "must_change_password": False}
        if clinic_id:
            doc["clinic_id"] = clinic_id
        await db["users"].insert_one(doc)
        await db["user_sessions"].insert_one({"id": f"sess-{user_id}", "tenant_id": user_tenant, "user_id": user_id,
                                              "token_hash": token_hash(tokens[key]), "expires_at": now + timedelta(hours=1)})
        return user_id

    support_id = await add_user("support", "support")
    await add_user("clinic_support", "support", clinic_id=clinic)
    await add_user("other_clinic_support", "support", clinic_id=other_clinic)
    await add_user("other_tenant_support", "support", user_tenant=other_tenant)
    # Checkpoint 7: video diagnostics belong to the Technical department.
    for key, user_tenant in (("support", tenant), ("clinic_support", tenant),
                             ("other_clinic_support", tenant), ("other_tenant_support", other_tenant)):
        await grant_support_access(db, user_tenant, f"c6-{key}-{sfx}", role="support", department_keys=("technical",))
    patient_id = await add_user("patient", "patient")
    other_patient_id = await add_user("other_patient", "patient")
    doctor_user_id = await add_user("doctor", "doctor")
    doctor_id = f"doc-c6-{sfx}"
    await db["doctors"].insert_one({"id": doctor_id, "user_id": doctor_user_id, "tenant_id": tenant,
                                    "full_name": "Synthetic Doctor C6", "active": True})
    await db["patients"].insert_one({"id": f"pat-{patient_id}", "user_id": patient_id, "tenant_id": tenant})

    slot_offset = iter(range(5, 500, 45))

    def appointment(apt_id: str, **extra) -> dict:
        return {"id": apt_id, "tenant_id": tenant, "clinic_id": clinic, "patient_id": patient_id,
                "doctor_id": doctor_id, "patient_name": "Synthetic Patient", "doctor_name": "Synthetic Doctor",
                "starts_at": (now + timedelta(minutes=next(slot_offset))).isoformat(), "status": "confirmed",
                "payment_status": "captured", "created_at": now, **extra}

    apt_missing = f"apt-c6-missing-{sfx}"   # confirmed + paid, no video session at all
    apt_live = f"apt-c6-live-{sfx}"         # real recorded evidence
    apt_stale = f"apt-c6-stale-{sfx}"       # evidence older than the stale threshold
    apt_denied = f"apt-c6-denied-{sfx}"     # camera/microphone denied
    await db["appointments"].insert_many([
        appointment(apt_missing),
        appointment(apt_live, status="in_progress"),
        appointment(apt_stale, status="in_progress"),
        appointment(apt_denied, status="checked_in"),
    ])
    sessions = {apt: f"vses-c6-{name}-{sfx}" for name, apt in
                (("live", apt_live), ("stale", apt_stale), ("denied", apt_denied))}
    await db["video_sessions"].insert_many([
        {"id": sid, "tenant_id": tenant, "appointment_id": apt, "patient_id": patient_id,
         "provider": "webrtc", "status": "in_progress", "connected_at": now.isoformat(), "created_at": now.isoformat()}
        for apt, sid in sessions.items()
    ])
    # Session that belongs to another tenant (must never be visible).
    foreign_session = f"vses-c6-foreign-{sfx}"
    await db["video_sessions"].insert_one({"id": foreign_session, "tenant_id": other_tenant,
                                           "appointment_id": f"apt-foreign-{sfx}", "status": "in_progress"})

    # ---- Real signaling handlers (transport stubbed) ---------------------------------
    socket_ctx: dict[str, dict] = {}

    async def get_session(sid):
        return socket_ctx[sid]

    monkeypatch.setattr(signaling.sio, "get_session", get_session)
    for name in ("enter_room", "leave_room", "emit"):
        monkeypatch.setattr(signaling.sio, name, AsyncMock())
    # Isolate module-global room state; monkeypatch restores the originals afterwards.
    monkeypatch.setattr(signaling, "_rooms", {})
    monkeypatch.setattr(signaling, "_ready", set())
    monkeypatch.setattr(signaling, "_negotiation_started", set())
    for role, user_id in (("patient", patient_id), ("doctor", doctor_user_id)):
        sid = f"sid-{role}-{sfx}"
        socket_ctx[sid] = {"session_id": sessions[apt_live], "appointment_id": apt_live, "role": role,
                           "user_id": user_id, "tenant_id": tenant}
        await signaling.join_room(sid, {"appointmentId": apt_live})

    transport = ASGITransport(app=app)

    def client(key: str | None) -> AsyncClient:
        return AsyncClient(transport=transport, base_url="https://test",
                           cookies={"teleconsult_session": tokens[key]} if key else None)

    async with (
        client("support") as support, client("clinic_support") as clinic_support,
        client("other_clinic_support") as other_clinic_client, client("other_tenant_support") as other_tenant_client,
        client("patient") as patient, client("other_patient") as other_patient, client("doctor") as doctor,
        client(None) as anonymous,
    ):
        report = lambda c, apt, body: c.post(f"/patient/consultations/{apt}/client-diagnostics", json=body)  # noqa: E731

        # ---- 1. Missing diagnostics: confirmed + paid appointment, no session ------
        r = await support.get(DIAG, params={"query": apt_missing})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["appointment_status"]["value"] == "confirmed"
        assert body["payment_status"]["value"] == "captured"
        assert body["session_record"]["exists"] is False
        assert body["diagnostics"]["connection"]["overall"]["label"] == "No Diagnostic Data Available"
        assert body["diagnostics"]["camera_permission"]["patient"]["status"] == "no_data"
        assert body["diagnostics"]["network_quality"]["label"] == "Not Measured"
        assert body["connection_status"] != "Connected"
        evidence["responses"]["1_missing_diagnostics"] = {"status": r.status_code, "body": _subset(body)}

        # ---- 1b. Session record "in_progress" without events: still Unknown --------
        r = await support.get(DIAG, params={"query": sessions[apt_stale]})
        body = r.json()
        assert body["session_status"] == "in_progress"
        assert body["diagnostics"]["connection"]["overall"]["status"] == "unknown"
        assert body["diagnostics"]["camera_permission"]["patient"]["label"] == "Unknown"
        assert body["diagnostics"]["signaling"]["patient"]["status"] == "unknown"
        evidence["responses"]["1b_session_in_progress_without_evidence"] = {"status": r.status_code, "body": _subset(body)}

        # ---- 2. Actual recorded diagnostics ----------------------------------------
        granted = {"kind": "media_permission", "request_outcome": "granted", "camera": "granted", "microphone": "granted"}
        assert (await report(patient, apt_live, granted)).status_code == 202
        assert (await report(doctor, apt_live, granted)).status_code == 202
        for c in (patient, doctor):
            r = await report(c, apt_live, {"kind": "peer_connection_state", "state": "connected"})
            assert r.status_code == 202, r.text
        evidence["responses"]["2_client_report"] = {"status": r.status_code, "body": r.json()}
        r = await support.get(DIAG, params={"query": apt_live})
        body = r.json()
        d = body["diagnostics"]
        assert d["connection"]["overall"]["label"] == "Connected (all participants)"
        assert d["connection"]["overall"]["stale"] is False
        assert d["signaling"]["patient"]["label"] == "Joined Signaling Room"
        assert d["signaling"]["doctor"]["source"] == "signaling_server"
        assert d["camera_permission"]["patient"]["status"] == "granted"
        assert d["camera_permission"]["patient"]["source"] == "client_reported"
        assert d["microphone_permission"]["doctor"]["recorded_at"]
        assert d["network_quality"]["status"] == "not_measured"
        evidence["responses"]["2_actual_recorded_diagnostics"] = {"status": r.status_code, "body": _subset(body)}

        # ---- 3. Disconnected session (real signaling disconnect + browser report) ---
        await signaling.disconnect(f"sid-patient-{sfx}")
        assert (await report(patient, apt_live, {"kind": "peer_connection_state", "state": "disconnected"})).status_code == 202
        r = await support.get(DIAG, params={"query": apt_live})
        body = r.json()
        assert body["diagnostics"]["signaling"]["patient"]["status"] == "disconnected"
        assert body["diagnostics"]["connection"]["patient"]["status"] == "disconnected"
        assert body["diagnostics"]["connection"]["overall"]["status"] == "disconnected"
        assert body["disconnect"]["actor_role"] == "patient"
        assert body["session_status"] == "in_progress"  # workflow record unchanged, reported separately
        evidence["responses"]["3_disconnected_session"] = {"status": r.status_code, "body": _subset(body)}

        # ---- 4. Stale data: synthetic events recorded 10 minutes ago ----------------
        old = (now - timedelta(seconds=DIAGNOSTIC_STALE_AFTER_SECONDS + 480)).isoformat()
        await db["video_session_events"].insert_many([
            {"id": f"event-c6-stale-{role}-{sfx}", "tenant_id": tenant, "session_id": sessions[apt_stale],
             "appointment_id": apt_stale, "actor_id": uid, "actor_role": role, "source": "client_reported",
             "event_type": "client_peer_connection_state", "metadata_json": {"state": "connected", "role": role},
             "created_at": old}
            for role, uid in (("patient", patient_id), ("doctor", doctor_user_id))
        ])
        r = await support.get(DIAG, params={"query": apt_stale})
        body = r.json()
        overall = body["diagnostics"]["connection"]["overall"]
        assert overall["status"] == "connected" and overall["stale"] is True
        assert body["diagnostics"]["connection"]["patient"]["age_seconds"] >= DIAGNOSTIC_STALE_AFTER_SECONDS + 480
        evidence["responses"]["4_stale_data"] = {"status": r.status_code, "body": _subset(body)}

        # ---- 5. Camera/microphone permission denial --------------------------------
        r = await report(patient, apt_denied, {"kind": "media_permission", "request_outcome": "denied",
                                               "camera": "denied", "microphone": "prompt"})
        assert r.status_code == 202
        r = await support.get(DIAG, params={"query": apt_denied})
        body = r.json()
        assert body["diagnostics"]["camera_permission"]["patient"]["label"] == "Denied"
        assert body["diagnostics"]["microphone_permission"]["patient"]["label"] == "Not Yet Answered"
        assert body["diagnostics"]["camera_permission"]["doctor"]["status"] == "unknown"
        assert body["error"]["category"] == "Camera/microphone permission denied"
        evidence["responses"]["5_permission_denied"] = {"status": r.status_code, "body": _subset(body)}

        # ---- 6. Access control ----------------------------------------------------
        denied = {
            "anonymous": (await anonymous.get(DIAG, params={"query": apt_live})).status_code,
            "patient_role": (await patient.get(DIAG, params={"query": apt_live})).status_code,
            "doctor_role": (await doctor.get(DIAG, params={"query": apt_live})).status_code,
            "other_tenant_by_appointment": (await other_tenant_client.get(DIAG, params={"query": apt_live})).status_code,
            "other_tenant_by_session": (await other_tenant_client.get(DIAG, params={"query": sessions[apt_live]})).status_code,
            "foreign_session_from_home_tenant": (await support.get(DIAG, params={"query": foreign_session})).status_code,
            "other_clinic": (await other_clinic_client.get(DIAG, params={"query": apt_live})).status_code,
            "partial_id_regex_no_match": (await support.get(DIAG, params={"query": apt_live[:-3]})).status_code,
            "other_tenant_force_end": (await other_tenant_client.post(
                f"/api/v1/support-dashboard/video-sessions/{sessions[apt_live]}/end")).status_code,
            "unassigned_patient_report": (await report(other_patient, apt_live, granted)).status_code,
            "anonymous_report": (await report(anonymous, apt_live, granted)).status_code,
            "fabricated_metric_rejected": (await report(patient, apt_live, {
                "kind": "peer_connection_state", "state": "connected", "jitter_ms": 3})).status_code,
            "invalid_state_rejected": (await report(patient, apt_live, {
                "kind": "peer_connection_state", "state": "excellent"})).status_code,
        }
        assert denied == {
            "anonymous": 401, "patient_role": 403, "doctor_role": 403,
            "other_tenant_by_appointment": 404, "other_tenant_by_session": 404,
            "foreign_session_from_home_tenant": 404, "other_clinic": 404,
            "partial_id_regex_no_match": 404, "other_tenant_force_end": 404,
            "unassigned_patient_report": 404, "anonymous_report": 401,
            "fabricated_metric_rejected": 422, "invalid_state_rejected": 422,
        }
        assert (await clinic_support.get(DIAG, params={"query": apt_live})).status_code == 200
        evidence["responses"]["6_access_control"] = denied
        other_tenant_body = (await other_tenant_client.get(DIAG, params={"query": apt_live})).json()
        evidence["responses"]["6_other_tenant_body"] = other_tenant_body
        assert "diagnostics" not in other_tenant_body

        # ---- 7. Session list and support force-end ---------------------------------
        r = await support.get("/api/v1/support-dashboard/video-sessions")
        listed = {s["id"]: s for s in r.json()}
        assert foreign_session not in listed
        assert listed[sessions[apt_live]]["status_source"] == "video_sessions"
        assert listed[sessions[apt_stale]]["last_event_stale"] is True
        evidence["responses"]["7_session_list_live_row"] = listed[sessions[apt_live]]
        r = await support.post(f"/api/v1/support-dashboard/video-sessions/{sessions[apt_stale]}/end")
        assert r.status_code == 200
        again = await support.post(f"/api/v1/support-dashboard/video-sessions/{sessions[apt_stale]}/end")
        assert again.status_code == 409
        ended_appt = await db["appointments"].find_one({"tenant_id": tenant, "id": apt_stale})
        assert ended_appt["status"] == "in_progress"  # appointment untouched by video ending
        evidence["responses"]["7_force_end"] = {"first": r.status_code, "second": again.status_code}

    # ---- MongoDB evidence ---------------------------------------------------------------
    events = [e async for e in db["video_session_events"].find(
        {"tenant_id": tenant, "session_id": {"$in": list(sessions.values())}}, {"_id": 0}).sort("created_at", 1)]
    evidence["mongodb"]["video_session_events"] = [
        {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in e.items() if k != "event_at"} for e in events
    ]
    types = {(e["event_type"], e.get("actor_role"), e.get("source")) for e in events}
    assert ("room_joined", "patient", "signaling_server") in types
    assert ("signaling_disconnected", "patient", "signaling_server") in types
    assert ("client_media_permission", "doctor", "client_reported") in types
    assert ("support_ended_session", "support", "support_action") in types
    audit = [a async for a in db["audit_logs"].find(
        {"action": {"$regex": "^support\\.video"}, "actor_id": {"$regex": f"-{sfx}$"}}, {"_id": 0})]
    counts: dict[str, int] = {}
    for a in audit:
        counts[a["action"]] = counts.get(a["action"], 0) + 1
    assert counts.get("support.video_diagnostics.viewed", 0) >= 7
    assert counts.get("support.video_diagnostics.access_denied", 0) >= 4
    evidence["mongodb"]["support_video_audit_counts"] = counts
    assert support_id

    if EVIDENCE_PATH:
        with open(EVIDENCE_PATH, "w", encoding="utf-8") as handle:
            json.dump(evidence, handle, indent=2, default=str)

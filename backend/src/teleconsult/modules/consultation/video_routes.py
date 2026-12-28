from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal, require
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.modules.consultation.video_schemas import VideoJoinResponse, VideoStatusResponse
from teleconsult.modules.patient_portal.appointment_access import (
    SETTLED_STATUSES,
    join_eligible,
    latest_payment,
    patient_identity_ids,
)
from teleconsult.services.video_diagnostics import (
    CLIENT_MEDIA_PERMISSION,
    CLIENT_PEER_CONNECTION_STATE,
)

router = APIRouter(prefix="/patient/consultations", tags=["video-consultation"])


@router.get("/config")
async def consultation_config(principal: Principal = Depends(require("consultation:join"))) -> dict:
    settings = get_settings()
    servers = [{"urls": url.strip()} for url in settings.webrtc_stun_urls.split(",") if url.strip()]
    if settings.webrtc_turn_url:
        servers.append({"urls": settings.webrtc_turn_url, "username": settings.webrtc_turn_username, "credential": settings.webrtc_turn_credential})
    return {"ice_servers": servers}


async def _find_video_session(db, tenant_id: str, session_id: UUID | str, patient_id: str | None = None) -> dict | None:
    s_str = str(session_id)
    query: dict[str, Any] = {"tenant_id": str(tenant_id)}
    if patient_id:
        query["patient_id"] = str(patient_id)

    video = await db["video_sessions"].find_one({**query, "$or": [{"id": s_str}, {"appointment_id": s_str}]})
    if video:
        return video

    cursor = db["video_sessions"].find(query)
    async for doc in cursor:
        vid = doc.get("id")
        if vid:
            computed_uuid = UUID(int=hash(str(vid)) & 0xffffffffffffffffffffffffffffffff) if len(str(vid)) != 36 else UUID(str(vid))
            if str(computed_uuid) == s_str:
                return doc
    return None


@router.get("/{session_id}/status", response_model=VideoStatusResponse)
async def consultation_status(
    session_id: UUID | str,
    principal: Principal = Depends(require("consultation:join")),
) -> VideoStatusResponse:
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    video = await _find_video_session(db, principal.tenant_id, session_id, patient_id=principal.user_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video session not found")
    v_id = UUID(int=hash(str(video["id"])) & 0xffffffffffffffffffffffffffffffff) if len(str(video["id"])) != 36 else UUID(str(video["id"]))
    return VideoStatusResponse(session_id=v_id, status=video.get("status", "waiting"))


@router.post("/{appointment_id}/mobile-room")
async def authorize_mobile_room(
    appointment_id: str,
    principal: Principal = Depends(require("consultation:join")),
) -> dict:
    if "patient" not in principal.roles:
        raise HTTPException(status_code=403, detail="Patient access is required.")
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    patient_ids = await patient_identity_ids(db, principal)
    appointment = await db["appointments"].find_one({
        "id": appointment_id,
        "tenant_id": str(principal.tenant_id),
        "patient_id": {"$in": patient_ids},
    })
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found.")
    now = datetime.now(UTC)
    payment = await latest_payment(db, principal.tenant_id, appointment_id)
    payment_status = str((payment or {}).get("status") or appointment.get("payment_status") or "").lower()
    if not join_eligible(appointment, payment_status, now, get_settings().video_join_window_minutes):
        raise HTTPException(status_code=409, detail="The appointment is outside its joining window or is no longer eligible.")
    token = secrets.token_urlsafe(32)
    expires_at = now + timedelta(minutes=15)
    result = await db["video_sessions"].update_one(
        {
            "tenant_id": str(principal.tenant_id),
            "appointment_id": appointment_id,
            "patient_id": str(principal.user_id),
            "status": "in_progress",
        },
        {"$set": {
            "mobile_room_token_hash": hashlib.sha256(token.encode()).hexdigest(),
            "mobile_room_token_expires_at": expires_at.isoformat(),
            "mobile_room_appointment_patient_id": appointment["patient_id"],
        }},
    )
    if result.matched_count != 1:
        raise HTTPException(status_code=409, detail="The consultation room is not open for this patient.")
    return {"mobile_room_token": token, **await consultation_config(principal)}


@router.post("/{appointment_id}/join", response_model=VideoJoinResponse)
async def join_waiting_room(
    appointment_id: str,
    session: Any | None = None,
    principal: Principal = Depends(require("consultation:join")),
) -> VideoJoinResponse:
    now = datetime.now(UTC)
    settings = get_settings()

    if not settings.mongodb_enabled and not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    patient_ids = await patient_identity_ids(db, principal)
    apt_doc = await db["appointments"].find_one({
        "tenant_id": str(principal.tenant_id),
        "id": str(appointment_id),
        "patient_id": {"$in": patient_ids},
    })
    if not apt_doc:
        raise HTTPException(status_code=404, detail="Appointment not found")

    payment_doc = await latest_payment(db, principal.tenant_id, appointment_id)
    pay_status = str((payment_doc or {}).get("status") or apt_doc.get("payment_status") or "").lower()
    if pay_status not in SETTLED_STATUSES:
        raise HTTPException(status_code=402, detail="Payment is required before joining the consultation room.")
    if not join_eligible(apt_doc, pay_status, now, settings.video_join_window_minutes):
        raise HTTPException(status_code=409, detail="Consultation is not eligible or its joining window is closed.")

    now_iso = now.isoformat()
    expires_at = now + timedelta(minutes=15)
    expires_iso = expires_at.isoformat()
    raw_token = secrets.token_urlsafe(24)
    new_token_hash = hashlib.sha256(raw_token.encode()).hexdigest()

    video_doc = await db["video_sessions"].find_one({
        "tenant_id": principal.tenant_id,
        "appointment_id": str(appointment_id),
    })
    if not video_doc:
        session_id = f"vses-{secrets.token_hex(6)}"
        video_doc = {
            "id": session_id,
            "tenant_id": principal.tenant_id,
            "appointment_id": str(appointment_id),
            "patient_id": principal.user_id,
            "room_id": f"teleconsult-{appointment_id}",
            "provider": "webrtc",
            "status": "waiting",
            "patient_token_hash": new_token_hash,
            "patient_token_expires_at": expires_iso,
            "token_expires_at": expires_iso,
            "created_at": now_iso,
        }
        try:
            await db["video_sessions"].insert_one(dict(video_doc))
        except Exception:
            existing = await db["video_sessions"].find_one({
                "tenant_id": principal.tenant_id,
                "appointment_id": str(appointment_id),
            })
            if not existing:
                raise
            video_doc = existing

    if str(video_doc.get("status") or "").lower() in {"completed", "ended", "cancelled"}:
        raise HTTPException(status_code=409, detail="Consultation session has already ended.")

    patient_update: dict[str, Any] = {
        "patient_token_hash": new_token_hash,
        "patient_token_expires_at": expires_iso,
        "token_expires_at": expires_iso,
    }
    prev_hash = video_doc.get("patient_token_hash")
    if prev_hash and prev_hash != new_token_hash:
        raw_prev_exp = video_doc.get("patient_token_expires_at") or video_doc.get("token_expires_at")
        if raw_prev_exp:
            try:
                parsed_prev = datetime.fromisoformat(str(raw_prev_exp).replace("Z", "+00:00"))
                if parsed_prev.tzinfo is None:
                    parsed_prev = parsed_prev.replace(tzinfo=UTC)
                if parsed_prev > now:
                    patient_update["patient_prev_token_hash"] = prev_hash
                    patient_update["patient_prev_token_expires_at"] = min(parsed_prev, now + timedelta(seconds=60)).isoformat()
            except ValueError:
                pass
        else:
            patient_update["patient_prev_token_hash"] = prev_hash
            patient_update["patient_prev_token_expires_at"] = (now + timedelta(seconds=60)).isoformat()

    await db["video_sessions"].update_one(
        {"id": video_doc["id"], "tenant_id": str(principal.tenant_id)},
        {"$set": patient_update},
    )
    await db["video_sessions"].update_one(
        {"id": video_doc["id"], "tenant_id": str(principal.tenant_id), "status": "disconnected"},
        {"$set": {"status": "waiting"}},
    )
    await db["appointments"].update_one(
        {"id": str(appointment_id), "tenant_id": str(principal.tenant_id), "status": "confirmed"},
        {"$set": {"status": "checked_in", "checked_in_at": now_iso}}
    )
    from teleconsult.services.missed_consultation import record_attendance_event
    await record_attendance_event(
        db,
        tenant_id=str(principal.tenant_id),
        appointment_id=str(appointment_id),
        role="patient",
        actor_id=str(principal.user_id),
        event_type="checked_in",
        session_id=str(video_doc["id"]),
        source="video_routes",
        now=now,
    )

    v_id = UUID(int=hash(str(video_doc["id"])) & 0xffffffffffffffffffffffffffffffff) if len(str(video_doc["id"])) != 36 else UUID(str(video_doc["id"]))
    return VideoJoinResponse(
        session_id=v_id,
        room_id=video_doc.get("room_id", f"teleconsult-{appointment_id}"),
        room_url=None,
        token=raw_token,
        token_expires_at=expires_at,
        status=video_doc.get("status", "waiting"),
    )


@router.post("/{session_id}/connected", response_model=VideoStatusResponse)
async def mark_connected(
    session_id: UUID | str,
    principal: Principal = Depends(require("consultation:join")),
) -> VideoStatusResponse:
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    video = await _find_video_session(db, principal.tenant_id, session_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video session not found")
    if video.get("status") not in {"waiting", "disconnected"}:
        raise HTTPException(status_code=409, detail="Video session is not ready to connect")
    now_iso = datetime.now(UTC).isoformat()
    await db["video_sessions"].update_one(
        {"_id": video["_id"]},
        {"$set": {"status": "connecting", "connected_at": now_iso}}
    )
    v_id = UUID(int=hash(str(video["id"])) & 0xffffffffffffffffffffffffffffffff) if len(str(video["id"])) != 36 else UUID(str(video["id"]))
    return VideoStatusResponse(session_id=v_id, status="connecting")


@router.post("/{session_id}/admit", response_model=VideoStatusResponse)
async def admit_patient(
    session_id: UUID | str,
    principal: Principal = Depends(require("consultation:admit")),
) -> VideoStatusResponse:
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    if "doctor" in principal.roles:
        doctor = await db["doctors"].find_one({
            "tenant_id": str(principal.tenant_id),
            "$or": [
                {"id": str(principal.user_id)},
                {"user_id": str(principal.user_id)},
                {"user_account_id": str(principal.user_id)},
            ],
        })
        if (
            doctor is None
            or str(doctor.get("approval_status") or "").strip().lower() != "approved"
            or not bool(doctor.get("active", False))
            or doctor.get("approved_for_consultation") is not True
            or bool(doctor.get("suspended", False))
        ):
            raise HTTPException(status_code=403, detail="Approved and active doctor access is required")
    video = await _find_video_session(db, principal.tenant_id, session_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video session not found")
    if video.get("status") not in {"connecting", "waiting"}:
        raise HTTPException(status_code=409, detail="Patient is not waiting for admission")
    await db["video_sessions"].update_one(
        {"_id": video["_id"]},
        {"$set": {"status": "in_progress"}}
    )
    if video.get("appointment_id"):
        now_admit = datetime.now(UTC)
        await db["appointments"].update_one(
            {"id": str(video["appointment_id"]), "tenant_id": str(principal.tenant_id)},
            {"$set": {"status": "in_progress", "started_at": now_admit.isoformat(), "session_started_at": now_admit.isoformat()}}
        )
        from teleconsult.services.missed_consultation import record_attendance_event
        await record_attendance_event(
            db,
            tenant_id=str(principal.tenant_id),
            appointment_id=str(video["appointment_id"]),
            role="doctor",
            actor_id=str(principal.user_id),
            event_type="session_started",
            session_id=str(video["id"]),
            source="video_routes",
            now=now_admit,
        )
    v_id = UUID(int=hash(str(video["id"])) & 0xffffffffffffffffffffffffffffffff) if len(str(video["id"])) != 36 else UUID(str(video["id"]))
    return VideoStatusResponse(session_id=v_id, status="in_progress")


@router.post("/{session_id}/complete", response_model=VideoStatusResponse)
async def complete_consultation(
    session_id: UUID | str,
    principal: Principal = Depends(require("consultation:complete")),
) -> VideoStatusResponse:
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    if "doctor" in principal.roles:
        doctor = await db["doctors"].find_one({
            "tenant_id": str(principal.tenant_id),
            "$or": [
                {"id": str(principal.user_id)},
                {"user_id": str(principal.user_id)},
                {"user_account_id": str(principal.user_id)},
            ],
        })
        if (
            doctor is None
            or str(doctor.get("approval_status") or "").strip().lower() != "approved"
            or not bool(doctor.get("active", False))
            or doctor.get("approved_for_consultation") is not True
            or bool(doctor.get("suspended", False))
        ):
            raise HTTPException(status_code=403, detail="Approved and active doctor access is required")
    video = await _find_video_session(db, principal.tenant_id, session_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video session not found")
    if video.get("status") != "in_progress":
        raise HTTPException(status_code=409, detail="Consultation is not in progress")
    now_iso = datetime.now(UTC).isoformat()
    await db["video_sessions"].update_one(
        {"_id": video["_id"]},
        {"$set": {"status": "completed", "ended_at": now_iso}}
    )
    if video.get("appointment_id"):
        from teleconsult.services.missed_consultation import record_attendance_event
        await record_attendance_event(
            db,
            tenant_id=str(principal.tenant_id),
            appointment_id=str(video["appointment_id"]),
            role="doctor",
            actor_id=str(principal.user_id),
            event_type="session_ended",
            session_id=str(video["id"]),
            source="video_routes",
        )
    # Ending the video call does NOT clinically complete the appointment;
    # completion requires authorized clinical encounter finalization.
    v_id = UUID(int=hash(str(video["id"])) & 0xffffffffffffffffffffffffffffffff) if len(str(video["id"])) != 36 else UUID(str(video["id"]))
    return VideoStatusResponse(session_id=v_id, status="completed")


@router.post("/{session_id}/disconnected", response_model=VideoStatusResponse)
async def mark_disconnected(
    session_id: UUID | str,
    principal: Principal = Depends(require("consultation:join")),
) -> VideoStatusResponse:
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    video = await _find_video_session(db, principal.tenant_id, session_id)
    if not video:
        raise HTTPException(status_code=404, detail="Video session not found")
    now_iso = datetime.now(UTC).isoformat()
    await db["video_sessions"].update_one(
        {"_id": video["_id"]},
        {"$set": {"status": "disconnected", "disconnected_at": now_iso}}
    )
    v_id = UUID(int=hash(str(video["id"])) & 0xffffffffffffffffffffffffffffffff) if len(str(video["id"])) != 36 else UUID(str(video["id"]))
    return VideoStatusResponse(session_id=v_id, status="disconnected")


# ---------------------------------------------------------------------------
# Participant-reported diagnostics (Checkpoint 6)
#
# Browsers report only what they actually observed: the outcome of the
# camera/microphone request and RTCPeerConnection.connectionState changes.
# No quality metrics are accepted here (advanced telemetry is Checkpoint 12).
# ---------------------------------------------------------------------------
CLIENT_DIAGNOSTIC_LIMIT_PER_MINUTE = 30

PermissionValue = Literal["granted", "denied", "prompt", "unavailable", "not_requested", "unknown"]


class ClientMediaPermissionReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["media_permission"]
    request_outcome: Literal["granted", "denied", "device_unavailable", "error"]
    camera: PermissionValue = "unknown"
    microphone: PermissionValue = "unknown"
    audio_only: bool = False


class ClientPeerConnectionReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["peer_connection_state"]
    state: Literal["new", "connecting", "connected", "disconnected", "failed", "closed"]


async def _consultation_participant_role(db, principal: Principal, appointment: dict) -> str | None:
    if "patient" in principal.roles:
        patient_ids = await patient_identity_ids(db, principal)
        if str(appointment.get("patient_id")) in patient_ids:
            return "patient"
    if "doctor" in principal.roles:
        doctor = await db["doctors"].find_one({
            "tenant_id": str(principal.tenant_id),
            "$or": [
                {"id": str(principal.user_id)},
                {"user_id": str(principal.user_id)},
                {"user_account_id": str(principal.user_id)},
            ],
        })
        if doctor and str(appointment.get("doctor_id")) == str(doctor.get("id")):
            return "doctor"
    return None


@router.post("/{appointment_id}/client-diagnostics", status_code=status.HTTP_202_ACCEPTED)
async def report_client_diagnostic(
    appointment_id: str,
    report: ClientMediaPermissionReport | ClientPeerConnectionReport,
    principal: Principal = Depends(require("consultation:join")),
) -> dict:
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    appointment = await db["appointments"].find_one({
        "tenant_id": str(principal.tenant_id),
        "id": str(appointment_id),
    })
    role = await _consultation_participant_role(db, principal, appointment) if appointment else None
    if not appointment or role is None:
        raise HTTPException(status_code=404, detail="Consultation not found")
    video = await db["video_sessions"].find_one({
        "tenant_id": str(principal.tenant_id),
        "appointment_id": str(appointment_id),
    })
    if not video:
        raise HTTPException(status_code=409, detail="No video session has been opened for this consultation")

    now = datetime.now(UTC)
    recent = await db["video_session_events"].count_documents({
        "tenant_id": str(principal.tenant_id),
        "session_id": video["id"],
        "actor_id": str(principal.user_id),
        "source": "client_reported",
        "created_at": {"$gt": (now - timedelta(minutes=1)).isoformat()},
    })
    if recent >= CLIENT_DIAGNOSTIC_LIMIT_PER_MINUTE:
        raise HTTPException(status_code=429, detail="Too many diagnostic reports")

    if isinstance(report, ClientMediaPermissionReport):
        event_type = CLIENT_MEDIA_PERMISSION
        metadata = report.model_dump(exclude={"kind"})
    else:
        event_type = CLIENT_PEER_CONNECTION_STATE
        metadata = {"state": report.state}
    event_id = f"event-{secrets.token_hex(8)}"
    await db["video_session_events"].insert_one({
        "id": event_id,
        "tenant_id": str(principal.tenant_id),
        "session_id": video["id"],
        "appointment_id": str(appointment_id),
        "actor_id": str(principal.user_id),
        "actor_role": role,
        "event_type": event_type,
        "source": "client_reported",
        "metadata_json": {**metadata, "role": role},
        "created_at": now.isoformat(),
        "event_at": now,
    })
    return {"recorded": True, "event_id": event_id, "event_type": event_type, "recorded_at": now.isoformat()}


class WebRTCTelemetryReport(BaseModel):
    model_config = ConfigDict(extra="ignore")
    bitrate_kbps: float = Field(default=0.0, ge=0.0)
    audio_bitrate: float = Field(default=0.0, ge=0.0)
    video_bitrate: float = Field(default=0.0, ge=0.0)
    packet_loss_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    packets_lost: int = Field(default=0, ge=0)
    packets_received: int = Field(default=0, ge=0)
    rtt_ms: float = Field(default=0.0, ge=0.0)
    jitter_ms: float = Field(default=0.0, ge=0.0)
    frame_rate: float = Field(default=0.0, ge=0.0)
    frame_width: int = Field(default=0, ge=0)
    frame_height: int = Field(default=0, ge=0)
    audio_level: float = Field(default=0.0, ge=0.0, le=1.0)
    ice_candidate_pair_type: str = Field(default="host", max_length=50)
    network_type: str = Field(default="wifi", max_length=50)
    device_info: dict[str, Any] = Field(default_factory=dict)


@router.post("/{appointment_id}/telemetry", status_code=status.HTTP_202_ACCEPTED)
async def report_webrtc_telemetry(
    appointment_id: str,
    report: WebRTCTelemetryReport,
    principal: Principal = Depends(require("consultation:join")),
) -> dict[str, Any]:
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    appointment = await db["appointments"].find_one({
        "tenant_id": str(principal.tenant_id),
        "id": str(appointment_id),
    })
    role = await _consultation_participant_role(db, principal, appointment) if appointment else None
    if not appointment or role is None:
        raise HTTPException(status_code=404, detail="Consultation not found")
    video = await db["video_sessions"].find_one({
        "tenant_id": str(principal.tenant_id),
        "appointment_id": str(appointment_id),
    })
    if not video:
        raise HTTPException(status_code=409, detail="No video session has been opened for this consultation")

    now = datetime.now(UTC)
    sample_id = f"telem-{secrets.token_hex(8)}"
    sample_doc = {
        "id": sample_id,
        "tenant_id": str(principal.tenant_id),
        "session_id": video["id"],
        "appointment_id": str(appointment_id),
        "actor_id": str(principal.user_id),
        "actor_role": role,
        "event_type": "webrtc_telemetry_sample",
        "source": "client_reported",
        "timestamp": now.isoformat(),
        "created_at": now.isoformat(),
        **report.model_dump(),
    }
    await db["video_telemetry_samples"].insert_one(dict(sample_doc))

    await db["video_session_events"].insert_one({
        "id": sample_id,
        "tenant_id": str(principal.tenant_id),
        "session_id": video["id"],
        "appointment_id": str(appointment_id),
        "actor_id": str(principal.user_id),
        "actor_role": role,
        "event_type": "webrtc_telemetry_sample",
        "source": "client_reported",
        "metadata_json": report.model_dump(),
        "created_at": now.isoformat(),
        "event_at": now,
    })

    return {"recorded": True, "sample_id": sample_id, "timestamp": now.isoformat()}

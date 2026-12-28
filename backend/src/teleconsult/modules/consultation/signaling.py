"""Appointment-scoped Socket.IO signaling; media never traverses this server."""
import hashlib
import logging
import secrets
from datetime import UTC, datetime
from typing import Any

import socketio

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database

sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins=get_settings().allowed_frontend_origins,
    logger=False,
    engineio_logger=False,
    ping_interval=2,
    ping_timeout=3,
)
_rooms: dict[str, set[str]] = {}
_ready: set[str] = set()
_negotiation_started: set[str] = set()
logger = logging.getLogger("teleconsult.signaling")


def _trace(event: str, sid: str, ctx: dict[str, Any] | None = None, **extra: Any) -> None:
    details = {"event": event, "sid": sid, **(ctx or {}), **extra}
    logger.info("socket-signaling %s", details)


async def _maybe_peer_ready(room: str) -> None:
    if room in _negotiation_started:
        return
    participants = []
    for peer_sid in tuple(_rooms.get(room, set())):
        try:
            peer_ctx = await sio.get_session(peer_sid)
        except KeyError:
            continue
        participants.append((peer_sid, peer_ctx))
    roles = {ctx.get("role") for sid, ctx in participants if sid in _ready}
    if roles == {"patient", "doctor"}:
        doctor_sid = next(
            sid for sid, ctx in participants if sid in _ready and ctx.get("role") == "doctor"
        )
        _negotiation_started.add(room)
        delivered = await sio.emit("peer_ready", to=doctor_sid)
        logger.info(
            "socket-signaling peer_ready %s",
            {"room": room, "doctor_sid": doctor_sid, "delivered": delivered is not False},
        )


async def _principal(environ: dict[str, Any]) -> str:
    headers = dict(environ.get("asgi.scope", {}).get("headers", []))
    cookie = headers.get(b"cookie", b"").decode()
    raw = next(
        (
            part.split("=", 1)[1]
            for part in cookie.split("; ")
            if part.startswith("teleconsult_session=")
        ),
        "",
    )
    if raw:
        return raw
    auth_val = headers.get(b"authorization", b"").decode()
    if auth_val.startswith("Bearer "):
        return auth_val[7:].strip()
    return ""


def _user_restricted(user_doc: dict[str, Any], now_dt: datetime) -> bool:
    restricted_until = user_doc.get("restricted_until")
    if not restricted_until:
        return False
    if isinstance(restricted_until, str):
        try:
            restricted_until = datetime.fromisoformat(restricted_until.replace("Z", "+00:00"))
        except ValueError:
            return False
    if getattr(restricted_until, "tzinfo", None) is None:
        restricted_until = restricted_until.replace(tzinfo=UTC)
    return restricted_until > now_dt


async def disconnect_user_sessions(user_id: str) -> None:
    """Disconnect active Socket.IO sessions belonging to a revoked/deactivated user."""
    for room_sids in list(_rooms.values()):
        for sid in list(room_sids):
            try:
                ctx = await sio.get_session(sid)
            except KeyError:
                continue
            if str(ctx.get("user_id")) == str(user_id):
                try:
                    await sio.disconnect(sid)
                except Exception:
                    pass


class SessionObj:
    def __init__(self, s_id: str, a_id: str, t_id: str) -> None:
        self.id = s_id
        self.appointment_id = a_id
        self.tenant_id = t_id


class AptObj:
    def __init__(self, a_id: str, status: str) -> None:
        self.id = a_id
        self.status = status


async def _load_context(environ: dict[str, Any], data: dict[str, Any]) -> tuple[Any, Any, str, str]:
    mobile_token = (data or {}).get("mobileRoomToken")
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    if mobile_token is not None:
        if not isinstance(mobile_token, str) or len(mobile_token) != 43:
            raise ValueError("Mobile consultation credential is invalid")
        appointment_id = (data or {}).get("appointmentId")
        if not isinstance(appointment_id, str) or not appointment_id:
            raise ValueError("Appointment is required")
        if not mongo_database.enabled:
            raise ValueError("Database unavailable")
        db = mongo_database.database()
        video = await db["video_sessions"].find_one({
            "appointment_id": appointment_id,
            "mobile_room_token_hash": hashlib.sha256(mobile_token.encode()).hexdigest(),
            "mobile_room_token_expires_at": {"$gt": now_iso},
            "status": "in_progress",
        })
        if not video:
            raise ValueError("Mobile consultation credential is invalid or expired")
        tenant_id = video["tenant_id"]
        patient_id = video["patient_id"]
        user_doc = await db["users"].find_one({"tenant_id": tenant_id, "id": patient_id})
        if not user_doc:
            raise ValueError("Authenticated user was not found")
        if user_doc.get("active") is False or _user_restricted(user_doc, now_dt) or user_doc.get("must_change_password"):
            raise ValueError("Authenticated user account is deactivated or restricted")
        appointment = await db["appointments"].find_one({
            "id": appointment_id,
            "tenant_id": tenant_id,
            "patient_id": video["mobile_room_appointment_patient_id"],
            "status": {"$in": ["confirmed", "checked_in", "in_progress"]},
        })
        if not appointment:
            raise ValueError("Patient is not assigned to this appointment")
        return (
            SessionObj(video["id"], appointment_id, tenant_id),
            AptObj(appointment_id, appointment.get("status", "confirmed")),
            "patient",
            patient_id,
        )

    token = (data or {}).get("consultationToken") or (data or {}).get("sessionId")
    if not token:
        raise ValueError("Consultation token is required")

    if not mongo_database.enabled:
        raise ValueError("Database unavailable")
    db = mongo_database.database()
    token_digest = hashlib.sha256(str(token).encode()).hexdigest()

    video_session = await db["video_sessions"].find_one({
        "$or": [
            {"token_hash": token_digest},
            {"patient_token_hash": token_digest},
            {"patient_prev_token_hash": token_digest},
            {"doctor_token_hash": token_digest},
            {"doctor_prev_token_hash": token_digest},
            {"token": str(token)},
            {"id": str(token)},
        ]
    })

    if not video_session:
        raise ValueError("Consultation token is invalid")

    if str(video_session.get("status") or "").lower() in {"completed", "ended", "cancelled"}:
        raise ValueError("Consultation session has already ended")

    req_apt_id = (data or {}).get("appointmentId") or (data or {}).get("appointment_id")
    appointment_id = str(video_session.get("appointment_id"))
    if req_apt_id and str(req_apt_id).lower() != appointment_id.lower():
        raise ValueError("Appointment does not match consultation token")
    session_id = video_session.get("id") or str(video_session.get("_id"))
    tenant_id = video_session.get("tenant_id", get_settings().default_tenant_id)

    apt_doc = await db["appointments"].find_one({
        "tenant_id": tenant_id,
        "$or": [{"id": str(appointment_id)}, {"id": str(appointment_id).lower()}],
    })
    if not apt_doc:
        raise ValueError("Appointment not found")
    if str(apt_doc.get("status") or "").lower() in {"completed", "cancelled", "expired"}:
        raise ValueError("Consultation session has already ended")

    def _parse_token_expiry(raw_exp: Any) -> datetime | None:
        if raw_exp is None or raw_exp == "":
            return None
        if isinstance(raw_exp, str):
            try:
                parsed = datetime.fromisoformat(raw_exp.replace("Z", "+00:00"))
            except ValueError as err:
                raise ValueError("Consultation token has expired") from err
        elif isinstance(raw_exp, datetime):
            parsed = raw_exp
        else:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed

    if video_session.get("doctor_token_hash") == token_digest:
        matched_role = "doctor"
        token_exp = _parse_token_expiry(video_session.get("doctor_token_expires_at") or video_session.get("token_expires_at"))
    elif video_session.get("doctor_prev_token_hash") == token_digest:
        matched_role = "doctor"
        token_exp = _parse_token_expiry(video_session.get("doctor_prev_token_expires_at"))
        if token_exp is None:
            raise ValueError("Consultation token has expired")
    elif video_session.get("patient_token_hash") == token_digest:
        matched_role = "patient"
        token_exp = _parse_token_expiry(video_session.get("patient_token_expires_at") or video_session.get("token_expires_at"))
    elif video_session.get("patient_prev_token_hash") == token_digest:
        matched_role = "patient"
        token_exp = _parse_token_expiry(video_session.get("patient_prev_token_expires_at"))
        if token_exp is None:
            raise ValueError("Consultation token has expired")
    else:
        matched_role = "patient"
        token_exp = _parse_token_expiry(video_session.get("token_expires_at"))

    if token_exp is not None and token_exp <= now_dt:
        raise ValueError("Consultation token has expired")

    raw_session = await _principal(environ)
    if not raw_session:
        raise ValueError("Authentication session is missing")

    session_token_digest = hashlib.sha256(raw_session.encode()).hexdigest()
    auth_session = await db["user_sessions"].find_one({
        "tenant_id": tenant_id,
        "token_hash": session_token_digest,
        "revoked_at": {"$exists": False},
        "$or": [
            {"expires_at": {"$gt": now_dt}},
            {"expires_at": {"$gt": now_iso}},
            {"expires_at": {"$exists": False}},
        ],
    })
    if not auth_session:
        raise ValueError("Authentication session is invalid or expired")
    user_id = str(auth_session.get("user_id", ""))
    user_doc = await db["users"].find_one({"tenant_id": tenant_id, "id": user_id})
    if not user_doc:
        raise ValueError("Authenticated user was not found")
    if user_doc.get("active") is False or _user_restricted(user_doc, now_dt) or user_doc.get("must_change_password"):
        raise ValueError("Authenticated user account is deactivated or restricted")
    role = user_doc.get("role", matched_role)

    if role != matched_role:
        raise ValueError("Consultation token role does not match authenticated user")
    if role == "patient" and str(apt_doc.get("patient_id")) != str(user_id):
        raise ValueError("Patient is not assigned to this appointment")
    if role == "doctor":
        doctor_doc = await db["doctors"].find_one({"tenant_id": tenant_id, "$or": [{"id": str(user_id)}, {"user_id": str(user_id)}, {"user_account_id": str(user_id)}]})
        if not doctor_doc or str(apt_doc.get("doctor_id")) != str(doctor_doc.get("id")):
            raise ValueError("Doctor is not assigned to this appointment")

    if role not in {"patient", "doctor"}:
        raise ValueError("Consultation role is not authorized")

    return SessionObj(session_id, appointment_id, tenant_id), AptObj(appointment_id, apt_doc.get("status", "confirmed")), role, user_id


@sio.event
async def connect(sid: str, environ: dict[str, Any], auth: dict[str, Any] | None) -> bool:
    try:
        session, appointment, role, user_id = await _load_context(environ, auth or {})
        await sio.save_session(
            sid,
            {
                "session_id": str(session.id),
                "appointment_id": str(appointment.id),
                "role": role,
                "user_id": str(user_id),
                "tenant_id": str(session.tenant_id),
            },
        )
        _trace("connect", sid, {"appointment_id": str(appointment.id), "role": role})
        return True
    except ValueError as err:
        reason = str(err)
        code = {
            "Authentication session is missing": "missing_session",
            "Authentication session is invalid or expired": "invalid_session",
            "Authenticated user was not found": "user_not_found",
            "Authenticated user account is deactivated or restricted": "account_deactivated",
            "Consultation token is invalid": "invalid_consultation_token",
            "Consultation token has expired": "expired_consultation_token",
            "Consultation session has already ended": "consultation_ended",
            "Appointment not found": "appointment_not_found",
            "Patient is not assigned to this appointment": "patient_appointment_mismatch",
            "Doctor is not assigned to this appointment": "doctor_appointment_mismatch",
            "Consultation token role does not match authenticated user": "role_mismatch",
        }.get(reason, "authorization_failed")
        logger.warning("socket-signaling rejected connection sid=%s code=%s", sid, code)
        raise ConnectionRefusedError("Consultation connection rejected", {"code": code}) from err


@sio.on("subscribe_support_ticket")
async def handle_subscribe_support_ticket(sid: str, data: dict[str, Any]) -> None:
    ticket_id = (data or {}).get("ticket_id")
    if not ticket_id:
        await sio.emit("signaling_error", {"code": 422, "message": "ticket_id required"}, to=sid)
        return

    try:
        session_ctx = await sio.get_session(sid)
        user_id = session_ctx.get("user_id")
        tenant_id = session_ctx.get("tenant_id")
    except KeyError:
        await sio.emit("signaling_error", {"code": 401, "message": "Unauthenticated socket session"}, to=sid)
        return

    db = mongo_database.database()
    ticket = await db["support_tickets"].find_one({"tenant_id": tenant_id, "id": ticket_id})
    if not ticket:
        await sio.emit("signaling_error", {"code": 404, "message": "Support ticket not found"}, to=sid)
        return

    user_doc = await db["users"].find_one({"tenant_id": tenant_id, "id": user_id})
    user_role = (user_doc or {}).get("role", "patient").lower()
    is_owner = str(ticket.get("requester_id")) == str(user_id) or str(ticket.get("patient_id")) == str(user_id)
    is_assigned = str(ticket.get("assigned_to")) == str(user_id)
    is_staff = user_role in {"support", "clinic_admin", "admin"}

    if not (is_owner or is_assigned or is_staff):
        await sio.emit("signaling_error", {"code": 403, "message": "Unauthorized subscription to ticket room"}, to=sid)
        return

    room = f"tenant:{tenant_id}:ticket:{ticket_id}"
    sio.enter_room(sid, room)
    await sio.emit("subscription_ack", {"room": room, "status": "subscribed"}, to=sid)


@sio.on("join_room")
async def join_room(sid: str, data: dict[str, Any], ack: Any = None) -> None:
    ctx = await sio.get_session(sid)
    req_apt = str(data.get("appointmentId") or "").strip()
    ctx_apt = str(ctx.get("appointment_id") or "").strip()

    if req_apt and ctx_apt and req_apt.lower() != ctx_apt.lower():
        _trace("join_room_rejected", sid, ctx, requested_appointment_id=req_apt)
        await sio.emit("signaling_error", {"code": "appointment_mismatch"}, to=sid)
        if ack:
            ack({"ok": False, "code": "appointment_mismatch"})
        return

    room = f"consultation:{ctx['appointment_id']}"
    await sio.enter_room(sid, room)
    _rooms.setdefault(room, set()).add(sid)
    _trace("join_room", sid, ctx, room=room, members=len(_rooms[room]))

    if mongo_database.enabled:
        db = mongo_database.database()
        await db["video_session_events"].insert_one({
            "id": f"event-{secrets.token_hex(6)}",
            "tenant_id": ctx["tenant_id"],
            "session_id": ctx["session_id"],
            "appointment_id": ctx["appointment_id"],
            "actor_id": ctx["user_id"],
            "actor_role": ctx["role"],
            "event_type": "room_joined",
            "source": "signaling_server",
            "metadata_json": {"role": ctx["role"]},
            "created_at": datetime.now(UTC).isoformat(),
        })
        from teleconsult.services.missed_consultation import record_attendance_event
        await record_attendance_event(
            db,
            tenant_id=ctx["tenant_id"],
            appointment_id=ctx["appointment_id"],
            role=ctx["role"],
            actor_id=ctx["user_id"],
            event_type="room_joined",
            source="signaling_server",
        )

    await sio.emit("status", {"status": "waiting"}, room=room)
    await sio.emit("room_joined", {"appointment_id": ctx["appointment_id"], "room": room, "role": ctx["role"], "members": len(_rooms[room])}, to=sid)
    await sio.emit("peer_presence", {"role": ctx["role"], "members": len(_rooms[room])}, room=room, skip_sid=sid)
    if ack:
        ack({"ok": True, "appointment_id": ctx["appointment_id"], "room": room, "role": ctx["role"], "members": len(_rooms[room])})
    await _maybe_peer_ready(room)


@sio.on("signaling_ready")
async def signaling_ready(sid: str) -> None:
    ctx = await sio.get_session(sid)
    _ready.add(sid)
    room = f"consultation:{ctx['appointment_id']}"
    _trace("signaling_ready", sid, ctx, room=room, members=len(_rooms.get(room, set())))
    await _maybe_peer_ready(room)


async def _relay(sid: str, event: str, data: dict[str, Any]) -> None:
    ctx = await sio.get_session(sid)
    await sio.emit(
        event, data, room=f"consultation:{ctx['appointment_id']}", skip_sid=sid
    )


@sio.on("offer")
async def relay_offer(sid: str, data: dict[str, Any]) -> None:
    ctx = await sio.get_session(sid)
    _trace("offer", sid, ctx, room=f"consultation:{ctx['appointment_id']}")
    await _relay(sid, "offer", data)


@sio.on("answer")
async def relay_answer(sid: str, data: dict[str, Any]) -> None:
    ctx = await sio.get_session(sid)
    _trace("answer", sid, ctx, room=f"consultation:{ctx['appointment_id']}")
    await _relay(sid, "answer", data)


@sio.on("ice_candidate")
async def relay_ice_candidate(sid: str, data: dict[str, Any]) -> None:
    ctx = await sio.get_session(sid)
    _trace("ice_candidate", sid, ctx, room=f"consultation:{ctx['appointment_id']}")
    await _relay(sid, "ice_candidate", data)


@sio.on("request_ice_restart")
async def relay_ice_restart(sid: str, data: dict[str, Any] | None = None) -> None:
    ctx = await sio.get_session(sid)
    _trace("request_ice_restart", sid, ctx, room=f"consultation:{ctx['appointment_id']}")
    await _relay(sid, "request_ice_restart", data or {})


@sio.on("chat_message")
async def handle_chat_message(sid: str, data: dict[str, Any]) -> None:
    try:
        ctx = await sio.get_session(sid)
    except KeyError:
        return
    room = f"consultation:{ctx.get('appointment_id', '')}"
    message = {
        "id": f"msg-{secrets.token_hex(6)}",
        "sender_role": ctx.get("role", "patient"),
        "sender_id": str(ctx.get("user_id", "")),
        "sender_name": "Doctor" if ctx.get("role") == "doctor" else "Patient",
        "text": str(data.get("text", "")).strip()[:4000],
        "file_attachment": data.get("file_attachment"),
        "timestamp": datetime.now(UTC).isoformat(),
    }
    _trace("chat_message", sid, ctx, room=room)
    await sio.emit("chat_message", message, room=room)


@sio.on("admit_patient")
async def admit_patient(sid: str) -> None:
    ctx = await sio.get_session(sid)
    if ctx["role"] != "doctor":
        return

    if mongo_database.enabled:
        db = mongo_database.database()
        await db["video_sessions"].update_one(
            {"id": ctx["session_id"]},
            {"$set": {"status": "in_progress", "connected_at": datetime.now(UTC).isoformat()}},
        )
        await db["video_session_events"].insert_one({
            "id": f"event-{secrets.token_hex(6)}",
            "tenant_id": ctx["tenant_id"],
            "session_id": ctx["session_id"],
            "appointment_id": ctx["appointment_id"],
            "actor_id": ctx["user_id"],
            "actor_role": ctx["role"],
            "event_type": "patient_admitted",
            "source": "signaling_server",
            "created_at": datetime.now(UTC).isoformat(),
        })

    await sio.emit("status", {"status": "in_progress"}, room=f"consultation:{ctx['appointment_id']}")


@sio.on("leave_room")
async def leave_room(sid: str) -> None:
    ctx = await sio.get_session(sid)
    room = f"consultation:{ctx['appointment_id']}"
    await sio.leave_room(sid, room)
    _rooms.get(room, set()).discard(sid)
    _ready.discard(sid)
    _negotiation_started.discard(room)
    _trace("leave_room", sid, ctx, room=room, members=len(_rooms.get(room, set())))

    if mongo_database.enabled:
        db = mongo_database.database()
        await db["video_session_events"].insert_one({
            "id": f"event-{secrets.token_hex(6)}",
            "tenant_id": ctx["tenant_id"],
            "session_id": ctx["session_id"],
            "appointment_id": ctx["appointment_id"],
            "actor_id": ctx["user_id"],
            "actor_role": ctx["role"],
            "event_type": "room_left",
            "source": "signaling_server",
            "metadata_json": {"role": ctx["role"]},
            "created_at": datetime.now(UTC).isoformat(),
        })
        from teleconsult.services.missed_consultation import record_attendance_event
        await record_attendance_event(
            db,
            tenant_id=ctx["tenant_id"],
            appointment_id=ctx["appointment_id"],
            role=ctx["role"],
            actor_id=ctx["user_id"],
            event_type="room_left",
            source="signaling_server",
        )

    await sio.emit("peer_left", room=room, skip_sid=sid)


async def _record_signaling_disconnect(sid: str) -> None:
    """Persist that a participant's signaling socket dropped (evidence for support diagnostics)."""
    if not mongo_database.enabled:
        return
    try:
        ctx = await sio.get_session(sid)
    except KeyError:
        return
    if not ctx.get("session_id") or ctx.get("role") not in {"patient", "doctor"}:
        return
    try:
        db = mongo_database.database()
        await db["video_session_events"].insert_one({
            "id": f"event-{secrets.token_hex(6)}",
            "tenant_id": ctx["tenant_id"],
            "session_id": ctx["session_id"],
            "appointment_id": ctx["appointment_id"],
            "actor_id": ctx["user_id"],
            "actor_role": ctx["role"],
            "event_type": "signaling_disconnected",
            "source": "signaling_server",
            "metadata_json": {"role": ctx["role"]},
            "created_at": datetime.now(UTC).isoformat(),
        })
        from teleconsult.services.missed_consultation import record_attendance_event
        await record_attendance_event(
            db,
            tenant_id=ctx["tenant_id"],
            appointment_id=ctx["appointment_id"],
            role=ctx["role"],
            actor_id=ctx["user_id"],
            event_type="signaling_disconnected",
            source="signaling_server",
        )
    except Exception:
        logger.warning("socket-signaling failed to record disconnect sid=%s", sid)


@sio.event
async def disconnect(sid: str) -> None:
    _ready.discard(sid)
    if any(sid in members for members in _rooms.values()):
        await _record_signaling_disconnect(sid)
    for room, members in list(_rooms.items()):
        if sid in members:
            members.discard(sid)
            _negotiation_started.discard(room)
            logger.info("socket-signaling disconnect %s", {"sid": sid, "room": room, "members": len(members)})
            try:
                await sio.emit("peer_disconnected", {"sid": sid}, room=room, skip_sid=sid)
            except Exception:
                pass
        if not members:
            _rooms.pop(room, None)
            _negotiation_started.discard(room)


@sio.on("end_consultation")
async def end_consultation(sid: str) -> None:
    ctx = await sio.get_session(sid)
    if ctx["role"] != "doctor":
        return

    if mongo_database.enabled:
        db = mongo_database.database()
        now_iso = datetime.now(UTC).isoformat()
        await db["video_sessions"].update_one(
            {"id": ctx["session_id"]},
            {"$set": {"status": "completed", "ended_at": now_iso}},
        )
        # Ending the signaling session ends the video call only; clinical
        # completion requires authorized encounter finalization.
        await db["video_session_events"].insert_one({
            "id": f"event-{secrets.token_hex(6)}",
            "tenant_id": ctx["tenant_id"],
            "session_id": ctx["session_id"],
            "appointment_id": ctx["appointment_id"],
            "actor_id": ctx["user_id"],
            "actor_role": "doctor",
            "event_type": "consultation_ended",
            "source": "signaling_server",
            "metadata_json": {"role": "doctor"},
            "created_at": now_iso,
        })

    await sio.emit("status", {"status": "completed"}, room=f"consultation:{ctx['appointment_id']}")


socket_app = socketio.ASGIApp(sio)

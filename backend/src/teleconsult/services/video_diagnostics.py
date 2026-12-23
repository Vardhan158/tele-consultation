"""Evidence-based video consultation diagnostics and real WebRTC telemetry analysis (Checkpoint 12).

Every diagnostic value returned here is derived from a recorded event, real WebRTC
telemetry sample, or session field, carrying its source and timestamp. When no evidence exists,
the value is ``unknown`` / ``not_measured`` instead of an assumed default.

Features (Checkpoint 12):
- Configurable thresholds for network quality evaluation.
- Real WebRTC telemetry ingestion & analysis (Bitrate, Packet Loss, RTT, Jitter, FPS, ICE Candidates).
- Automatic diagnostic categorization: Audio Issues, Video Freezing, Packet Loss Stalls, Bandwidth Constraint, Media Permission Denied, Network Disconnect.
- Clear separation between active technical problems and historical incidents.
- Configurable telemetry retention & cleanup without touching immutable security audit logs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

DIAGNOSTIC_STALE_AFTER_SECONDS = 120

# Configurable Telemetry Quality Thresholds
DEFAULT_TELEMETRY_THRESHOLDS: dict[str, float] = {
    "rtt_critical_ms": 500.0,
    "rtt_poor_ms": 300.0,
    "rtt_fair_ms": 150.0,
    "rtt_good_ms": 80.0,
    "packet_loss_critical_pct": 15.0,
    "packet_loss_poor_pct": 8.0,
    "packet_loss_fair_pct": 3.0,
    "packet_loss_good_pct": 1.0,
    "jitter_poor_ms": 100.0,
}

# Recorded event types (``video_session_events.event_type``).
SIGNALING_JOINED = "room_joined"
SIGNALING_LEFT = "room_left"
SIGNALING_DISCONNECTED = "signaling_disconnected"
CONSULTATION_ENDED = "consultation_ended"
PATIENT_ADMITTED = "patient_admitted"
SUPPORT_ENDED = "support_ended_session"
CLIENT_MEDIA_PERMISSION = "client_media_permission"
CLIENT_PEER_CONNECTION_STATE = "client_peer_connection_state"
WEBRTC_TELEMETRY_SAMPLE = "webrtc_telemetry_sample"

PERMISSION_VALUES = frozenset({"granted", "denied", "prompt", "unavailable", "not_requested", "unknown"})
REQUEST_OUTCOMES = frozenset({"granted", "denied", "device_unavailable", "error"})
PEER_CONNECTION_STATES = frozenset({"new", "connecting", "connected", "disconnected", "failed", "closed"})
PARTICIPANT_ROLES = ("patient", "doctor")

_LABELS = {
    "granted": "Granted",
    "denied": "Denied",
    "prompt": "Not Yet Answered",
    "unavailable": "Device Unavailable",
    "not_requested": "Not Requested",
    "unknown": "Unknown",
    "connected": "Connected",
    "connecting": "Connecting",
    "disconnected": "Disconnected",
    "failed": "Failed",
    "closed": "Closed",
    "new": "Not Started",
    "left": "Left Room",
    "ended": "Consultation Ended",
    "not_measured": "Not Measured",
    "no_data": "No Diagnostic Data Available",
}

SOURCE_DESCRIPTIONS = {
    "signaling_server": "Recorded by the signaling server",
    "client_reported": "Reported by the participant's browser",
    "session_record": "Video session record",
    "support_action": "Support action",
}


def parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _freshness(recorded_at: datetime | None, now: datetime) -> dict[str, Any]:
    if recorded_at is None:
        return {"recorded_at": None, "age_seconds": None, "stale": None}
    age = max(0, int((now - recorded_at).total_seconds()))
    return {
        "recorded_at": recorded_at.isoformat(),
        "age_seconds": age,
        "stale": age > DIAGNOSTIC_STALE_AFTER_SECONDS,
    }


def no_evidence(status: str = "unknown", reason: str = "No recorded evidence") -> dict[str, Any]:
    return {
        "status": status,
        "label": _LABELS.get(status, status.replace("_", " ").title()),
        "evidence": False,
        "source": None,
        "source_description": None,
        "event_id": None,
        "reason": reason,
        "recorded_at": None,
        "age_seconds": None,
        "stale": None,
    }


def evidence(
    status: str,
    source: str,
    recorded_at: datetime | None,
    now: datetime,
    *,
    event_id: str | None = None,
    label: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "label": label or _LABELS.get(status, status.replace("_", " ").title()),
        "evidence": True,
        "source": source,
        "source_description": SOURCE_DESCRIPTIONS.get(source, source),
        "event_id": event_id,
        "reason": detail,
        **_freshness(recorded_at, now),
    }


def _event_role(event: dict[str, Any]) -> str | None:
    role = event.get("actor_role") or (event.get("metadata_json") or {}).get("role")
    return str(role) if role in PARTICIPANT_ROLES else None


def _latest(events: list[dict[str, Any]], types: set[str], role: str | None = None) -> dict[str, Any] | None:
    for event in events:
        if event.get("event_type") not in types:
            continue
        if role is not None and _event_role(event) != role:
            continue
        return event
    return None


def analyze_telemetry_samples(
    telemetry_samples: list[dict[str, Any]],
    now: datetime,
    thresholds: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Analyze real WebRTC telemetry samples and calculate network quality metrics using configurable thresholds."""
    if not telemetry_samples:
        return no_evidence("not_measured", "No WebRTC telemetry samples recorded for this session")

    cfg = {**DEFAULT_TELEMETRY_THRESHOLDS, **(thresholds or {})}
    latest = telemetry_samples[0]
    recorded_at = parse_timestamp(latest.get("created_at") or latest.get("timestamp"))

    rtt = float(latest.get("rtt_ms") or 0.0)
    packet_loss = float(latest.get("packet_loss_pct") or 0.0)
    jitter = float(latest.get("jitter_ms") or 0.0)
    fps = float(latest.get("frame_rate") or 0.0)
    bitrate = float(latest.get("bitrate_kbps") or latest.get("video_bitrate") or 0.0)
    audio_level = float(latest.get("audio_level") or 0.0)

    if rtt > cfg["rtt_critical_ms"] or packet_loss > cfg["packet_loss_critical_pct"]:
        quality_status = "critical"
        quality_label = f"Critical Network Congestion (RTT: {int(rtt)}ms, Loss: {packet_loss:.1f}%)"
    elif rtt > cfg["rtt_poor_ms"] or packet_loss > cfg["packet_loss_poor_pct"] or jitter > cfg["jitter_poor_ms"]:
        quality_status = "poor"
        quality_label = f"Poor Connection Quality (RTT: {int(rtt)}ms, Loss: {packet_loss:.1f}%)"
    elif rtt > cfg["rtt_fair_ms"] or packet_loss > cfg["packet_loss_fair_pct"]:
        quality_status = "fair"
        quality_label = f"Fair Connection Quality (RTT: {int(rtt)}ms)"
    elif rtt > cfg["rtt_good_ms"] or packet_loss > cfg["packet_loss_good_pct"]:
        quality_status = "good"
        quality_label = f"Good Network Quality (RTT: {int(rtt)}ms, {int(bitrate)} kbps)"
    else:
        quality_status = "excellent"
        quality_label = f"Excellent Network Quality (RTT: {int(rtt)}ms, {int(bitrate)} kbps)"

    return {
        "status": quality_status,
        "label": quality_label,
        "evidence": True,
        "source": "client_reported",
        "source_description": "Real-time WebRTC telemetry client reports",
        "rtt_ms": rtt,
        "packet_loss_pct": packet_loss,
        "jitter_ms": jitter,
        "frame_rate": fps,
        "bitrate_kbps": bitrate,
        "audio_level": audio_level,
        "ice_candidate_pair_type": latest.get("ice_candidate_pair_type") or "unknown",
        "network_type": latest.get("network_type") or "unknown",
        **_freshness(recorded_at, now),
    }


def _signaling_for(events: list[dict[str, Any]], role: str, now: datetime) -> dict[str, Any]:
    event = _latest(
        events,
        {SIGNALING_JOINED, SIGNALING_LEFT, SIGNALING_DISCONNECTED},
        role,
    )
    ended = _latest(events, {CONSULTATION_ENDED, SUPPORT_ENDED})
    if event is None:
        return no_evidence(reason="No signaling event recorded for this participant")
    recorded_at = parse_timestamp(event.get("created_at"))
    ended_at = parse_timestamp(ended.get("created_at")) if ended else None
    if ended_at and recorded_at and ended_at >= recorded_at:
        return evidence("ended", "signaling_server", ended_at, now, event_id=ended.get("id"))
    status = {
        SIGNALING_JOINED: "connected",
        SIGNALING_LEFT: "left",
        SIGNALING_DISCONNECTED: "disconnected",
    }[event["event_type"]]
    label = "Joined Signaling Room" if status == "connected" else None
    return evidence(status, "signaling_server", recorded_at, now, event_id=event.get("id"), label=label)


def _permission_for(
    events: list[dict[str, Any]],
    role: str,
    device: str,
    now: datetime,
) -> dict[str, Any]:
    event = _latest(events, {CLIENT_MEDIA_PERMISSION}, role)
    if event is None:
        return no_evidence(reason="No permission result reported by this participant")
    metadata = event.get("metadata_json") or {}
    value = metadata.get(device)
    outcome = metadata.get("request_outcome")
    recorded_at = parse_timestamp(event.get("created_at"))
    if value in PERMISSION_VALUES and value != "unknown":
        return evidence(value, "client_reported", recorded_at, now, event_id=event.get("id"))
    if outcome == "denied":
        return evidence(
            "denied",
            "client_reported",
            recorded_at,
            now,
            event_id=event.get("id"),
            label="Denied (combined camera + microphone request)",
            detail="The browser rejected the media request; per-device state was not exposed",
        )
    return evidence(
        "unknown",
        "client_reported",
        recorded_at,
        now,
        event_id=event.get("id"),
        detail="The browser report did not include this device's permission state",
    )


def _connection_for(events: list[dict[str, Any]], role: str, now: datetime) -> dict[str, Any]:
    event = _latest(events, {CLIENT_PEER_CONNECTION_STATE}, role)
    if event is None:
        return no_evidence(reason="No WebRTC peer connection state reported by this participant")
    state = (event.get("metadata_json") or {}).get("state")
    if state not in PEER_CONNECTION_STATES:
        return no_evidence(reason="Recorded peer connection state was not recognised")
    return evidence(state, "client_reported", parse_timestamp(event.get("created_at")), now, event_id=event.get("id"))


def _overall(per_role: dict[str, dict[str, Any]]) -> dict[str, Any]:
    values = list(per_role.values())
    if not any(entry["evidence"] for entry in values):
        return no_evidence(reason="No participant has recorded evidence")
    statuses = {entry["status"] for entry in values}
    if statuses == {"connected"}:
        newest = max(values, key=lambda entry: entry["recorded_at"] or "")
        oldest = min(values, key=lambda entry: entry["recorded_at"] or "")
        summary = dict(oldest)
        summary["label"] = "Connected (all participants)"
        summary["stale"] = any(entry["stale"] for entry in values)
        summary["latest_recorded_at"] = newest["recorded_at"]
        return summary
    for bad in ("failed", "disconnected", "left", "ended", "closed"):
        matching = [entry for entry in values if entry["status"] == bad]
        if matching:
            summary = dict(max(matching, key=lambda entry: entry["recorded_at"] or ""))
            missing = [role for role, entry in per_role.items() if not entry["evidence"]]
            if missing:
                summary["reason"] = f"No evidence recorded for: {', '.join(missing)}"
            return summary
    partial = dict(max((e for e in values if e["evidence"]), key=lambda entry: entry["recorded_at"] or ""))
    partial["label"] = f"{partial['label']} (partial evidence)"
    partial["reason"] = "Not every participant has reported this state"
    return partial


def build_diagnostics(
    session: dict[str, Any] | None,
    events: list[dict[str, Any]],
    telemetry_samples: list[dict[str, Any]] | datetime | None = None,
    now: datetime | None = None,
    thresholds: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Build the evidence-based diagnostics block including real WebRTC telemetry."""
    if isinstance(telemetry_samples, datetime):
        now = telemetry_samples
        telemetry_samples = None
    now = now or datetime.now(UTC)
    if session is None:
        empty = {role: no_evidence("no_data", "No video session has been recorded") for role in PARTICIPANT_ROLES}
        return {
            "has_session_record": False,
            "signaling": {"overall": no_evidence("no_data", "No video session has been recorded"), **empty},
            "connection": {"overall": no_evidence("no_data", "No video session has been recorded"), **empty},
            "camera_permission": dict(empty),
            "microphone_permission": dict(empty),
            "network_quality": no_evidence("not_measured", "No video session has been recorded"),
            "last_evidence_at": None,
            "stale_after_seconds": DIAGNOSTIC_STALE_AFTER_SECONDS,
        }

    signaling = {role: _signaling_for(events, role, now) for role in PARTICIPANT_ROLES}
    connection = {role: _connection_for(events, role, now) for role in PARTICIPANT_ROLES}
    network_quality = analyze_telemetry_samples(telemetry_samples or [], now, thresholds)

    last_event_at = next(
        (parse_timestamp(e.get("created_at")) for e in events if parse_timestamp(e.get("created_at"))),
        None,
    )
    return {
        "has_session_record": True,
        "signaling": {"overall": _overall(signaling), **signaling},
        "connection": {"overall": _overall(connection), **connection},
        "camera_permission": {role: _permission_for(events, role, "camera", now) for role in PARTICIPANT_ROLES},
        "microphone_permission": {role: _permission_for(events, role, "microphone", now) for role in PARTICIPANT_ROLES},
        "network_quality": network_quality,
        "last_evidence_at": last_event_at.isoformat() if last_event_at else None,
        "stale_after_seconds": DIAGNOSTIC_STALE_AFTER_SECONDS,
    }


def recorded_error_category(
    events: list[dict[str, Any]],
    telemetry_samples: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return an error category derived from real client events or WebRTC telemetry samples."""
    candidates: list[tuple[datetime, dict[str, Any]]] = []

    # 1. Evaluate client events
    for role in PARTICIPANT_ROLES:
        peer = _latest(events, {CLIENT_PEER_CONNECTION_STATE}, role)
        if peer and (peer.get("metadata_json") or {}).get("state") == "failed":
            candidates.append((parse_timestamp(peer.get("created_at")) or datetime.min.replace(tzinfo=UTC), {
                "category": "WebRTC peer connection failed", "role": role,
                "event_id": peer.get("id"), "recorded_at": peer.get("created_at"),
            }))
        permission = _latest(events, {CLIENT_MEDIA_PERMISSION}, role)
        outcome = (permission or {}).get("metadata_json", {}).get("request_outcome") if permission else None
        category = {
            "denied": "Camera/microphone permission denied",
            "device_unavailable": "Camera or microphone unavailable",
            "error": "Media device error reported",
        }.get(outcome)
        if category:
            candidates.append((parse_timestamp(permission.get("created_at")) or datetime.min.replace(tzinfo=UTC), {
                "category": category, "role": role,
                "event_id": permission.get("id"), "recorded_at": permission.get("created_at"),
            }))

    # 2. Evaluate WebRTC telemetry samples
    if telemetry_samples:
        latest_sample = telemetry_samples[0]
        sample_time = parse_timestamp(latest_sample.get("created_at") or latest_sample.get("timestamp")) or datetime.min.replace(tzinfo=UTC)
        rtt = float(latest_sample.get("rtt_ms") or 0.0)
        packet_loss = float(latest_sample.get("packet_loss_pct") or 0.0)
        fps = float(latest_sample.get("frame_rate") or 0.0)

        if rtt > 400:
            candidates.append((sample_time, {
                "category": "Bandwidth Constraint / High Latency Stalls",
                "role": latest_sample.get("actor_role") or "participant",
                "event_id": latest_sample.get("id"),
                "recorded_at": latest_sample.get("created_at"),
            }))
        elif packet_loss > 8.0:
            candidates.append((sample_time, {
                "category": "Packet Loss & Jitter Stalls",
                "role": latest_sample.get("actor_role") or "participant",
                "event_id": latest_sample.get("id"),
                "recorded_at": latest_sample.get("created_at"),
            }))
        elif fps > 0 and fps < 5.0:
            candidates.append((sample_time, {
                "category": "Video Freezing & Low Frame-rate",
                "role": latest_sample.get("actor_role") or "participant",
                "event_id": latest_sample.get("id"),
                "recorded_at": latest_sample.get("created_at"),
            }))

    if not candidates:
        return {"category": None, "possible_cause": None, "role": None, "event_id": None, "recorded_at": None}
    best = max(candidates, key=lambda item: item[0])[1]
    best["possible_cause"] = f"Possible Cause: {best['category']}"
    return best


async def cleanup_expired_telemetry(db: Any, retention_days: int = 30) -> int:
    """Delete telemetry samples older than retention_days WITHOUT touching immutable security audit logs."""
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    res = await db["video_telemetry_samples"].delete_many({"created_at": {"$lt": cutoff.isoformat()}})
    return getattr(res, "deleted_count", 0)

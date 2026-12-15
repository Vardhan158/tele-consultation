from datetime import UTC, datetime, timedelta

from teleconsult.services import video_diagnostics as vd

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def _event(event_type: str, role: str, seconds_ago: int, source: str = "signaling_server", **metadata) -> dict:
    return {
        "id": f"{event_type}-{role}-{seconds_ago}",
        "event_type": event_type,
        "actor_role": role,
        "source": source,
        "metadata_json": {"role": role, **metadata},
        "created_at": (NOW - timedelta(seconds=seconds_ago)).isoformat(),
    }


def _newest_first(*events: dict) -> list[dict]:
    return sorted(events, key=lambda e: e["created_at"], reverse=True)


def test_no_session_record_reports_no_diagnostic_data() -> None:
    result = vd.build_diagnostics(None, [], NOW)
    assert result["has_session_record"] is False
    for key in ("signaling", "connection"):
        assert result[key]["overall"]["label"] == "No Diagnostic Data Available"
        assert result[key]["overall"]["evidence"] is False
    for key in ("camera_permission", "microphone_permission"):
        assert {v["status"] for v in result[key].values()} == {"no_data"}
    assert result["network_quality"]["label"] == "Not Measured"


def test_active_session_without_events_is_never_assumed_connected_or_granted() -> None:
    # Session status "in_progress" (and confirmed/paid appointments) are not evidence.
    session = {"id": "s1", "status": "in_progress", "connected_at": NOW.isoformat()}
    result = vd.build_diagnostics(session, [], NOW)
    assert result["connection"]["overall"]["status"] == "unknown"
    assert result["signaling"]["overall"]["status"] == "unknown"
    for role in ("patient", "doctor"):
        assert result["camera_permission"][role]["status"] == "unknown"
        assert result["microphone_permission"][role]["label"] == "Unknown"
        assert result["connection"][role]["evidence"] is False
    assert result["network_quality"]["status"] == "not_measured"
    assert vd.recorded_error_category([])["category"] is None


def test_recorded_evidence_is_reported_with_source_and_timestamp() -> None:
    events = _newest_first(
        _event(vd.SIGNALING_JOINED, "patient", 30),
        _event(vd.SIGNALING_JOINED, "doctor", 25),
        _event(vd.CLIENT_MEDIA_PERMISSION, "patient", 28, "client_reported",
               request_outcome="granted", camera="granted", microphone="granted"),
        _event(vd.CLIENT_PEER_CONNECTION_STATE, "patient", 10, "client_reported", state="connected"),
        _event(vd.CLIENT_PEER_CONNECTION_STATE, "doctor", 9, "client_reported", state="connected"),
    )
    result = vd.build_diagnostics({"id": "s1", "status": "in_progress"}, events, NOW)
    cam = result["camera_permission"]["patient"]
    assert (cam["status"], cam["source"], cam["stale"]) == ("granted", "client_reported", False)
    assert cam["recorded_at"] == (NOW - timedelta(seconds=28)).isoformat()
    assert result["camera_permission"]["doctor"]["status"] == "unknown"  # doctor never reported
    assert result["connection"]["overall"]["label"] == "Connected (all participants)"
    assert result["signaling"]["patient"]["label"] == "Joined Signaling Room"
    assert result["signaling"]["patient"]["source"] == "signaling_server"
    assert result["network_quality"]["status"] == "not_measured"


def test_partial_connection_evidence_is_not_reported_as_fully_connected() -> None:
    events = [_event(vd.CLIENT_PEER_CONNECTION_STATE, "patient", 5, "client_reported", state="connected")]
    overall = vd.build_diagnostics({"id": "s1"}, events, NOW)["connection"]["overall"]
    assert overall["label"] == "Connected (partial evidence)"
    assert "Not every participant" in overall["reason"]


def test_stale_evidence_is_flagged() -> None:
    age = vd.DIAGNOSTIC_STALE_AFTER_SECONDS + 600
    events = _newest_first(
        _event(vd.CLIENT_PEER_CONNECTION_STATE, "patient", age, "client_reported", state="connected"),
        _event(vd.CLIENT_PEER_CONNECTION_STATE, "doctor", age, "client_reported", state="connected"),
    )
    result = vd.build_diagnostics({"id": "s1"}, events, NOW)
    assert result["connection"]["patient"]["stale"] is True
    assert result["connection"]["patient"]["age_seconds"] == age
    assert result["connection"]["overall"]["stale"] is True


def test_disconnected_session_uses_latest_recorded_events() -> None:
    events = _newest_first(
        _event(vd.SIGNALING_JOINED, "patient", 300),
        _event(vd.CLIENT_PEER_CONNECTION_STATE, "patient", 200, "client_reported", state="connected"),
        _event(vd.CLIENT_PEER_CONNECTION_STATE, "patient", 60, "client_reported", state="disconnected"),
        _event(vd.SIGNALING_DISCONNECTED, "patient", 55),
        _event(vd.CLIENT_PEER_CONNECTION_STATE, "doctor", 200, "client_reported", state="connected"),
    )
    result = vd.build_diagnostics({"id": "s1", "status": "in_progress"}, events, NOW)
    assert result["signaling"]["patient"]["status"] == "disconnected"
    assert result["connection"]["patient"]["status"] == "disconnected"
    assert result["connection"]["overall"]["status"] == "disconnected"


def test_consultation_end_supersedes_earlier_signaling_join() -> None:
    events = _newest_first(
        _event(vd.SIGNALING_JOINED, "patient", 300),
        _event(vd.CONSULTATION_ENDED, "doctor", 100),
    )
    assert vd.build_diagnostics({"id": "s1"}, events, NOW)["signaling"]["patient"]["status"] == "ended"


def test_permission_denial_is_reported_and_categorised() -> None:
    combined = [_event(vd.CLIENT_MEDIA_PERMISSION, "patient", 20, "client_reported",
                       request_outcome="denied", camera="unknown", microphone="unknown")]
    result = vd.build_diagnostics({"id": "s1"}, combined, NOW)
    assert result["camera_permission"]["patient"]["status"] == "denied"
    assert "combined" in result["camera_permission"]["patient"]["label"]
    error = vd.recorded_error_category(combined)
    assert (error["category"], error["role"]) == ("Camera/microphone permission denied", "patient")

    explicit = [_event(vd.CLIENT_MEDIA_PERMISSION, "patient", 20, "client_reported",
                       request_outcome="denied", camera="denied", microphone="granted")]
    result = vd.build_diagnostics({"id": "s1"}, explicit, NOW)
    assert result["camera_permission"]["patient"]["label"] == "Denied"
    assert result["microphone_permission"]["patient"]["label"] == "Granted"


def test_later_success_supersedes_earlier_failure_in_error_category() -> None:
    events = _newest_first(
        _event(vd.CLIENT_PEER_CONNECTION_STATE, "patient", 100, "client_reported", state="failed"),
        _event(vd.CLIENT_PEER_CONNECTION_STATE, "patient", 20, "client_reported", state="connected"),
    )
    assert vd.recorded_error_category(events)["category"] is None
    failed_now = _newest_first(*events, _event(vd.CLIENT_PEER_CONNECTION_STATE, "doctor", 5, "client_reported", state="failed"))
    assert vd.recorded_error_category(failed_now)["role"] == "doctor"

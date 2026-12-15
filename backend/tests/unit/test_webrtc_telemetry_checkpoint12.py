"""Unit tests for Checkpoint 12 — WebRTC Telemetry, Automatic Diagnostic Categorization, & Login Audit Events."""

from datetime import UTC, datetime

from teleconsult.services import video_diagnostics


def test_webrtc_telemetry_network_quality_analysis():
    now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)

    # 1. Excellent network telemetry sample
    excellent_sample = [{
        "timestamp": now.isoformat(),
        "rtt_ms": 45.0,
        "packet_loss_pct": 0.5,
        "jitter_ms": 12.0,
        "frame_rate": 30.0,
        "bitrate_kbps": 1200.0,
        "audio_level": 0.8,
        "ice_candidate_pair_type": "srflx",
        "network_type": "wifi",
    }]
    diag_exc = video_diagnostics.analyze_telemetry_samples(excellent_sample, now)
    assert diag_exc["status"] == "excellent"
    assert "Excellent Network Quality" in diag_exc["label"]
    assert diag_exc["rtt_ms"] == 45.0

    # 2. Good network telemetry sample
    good_sample = [{
        "timestamp": now.isoformat(),
        "rtt_ms": 100.0,
        "packet_loss_pct": 1.5,
        "jitter_ms": 18.0,
        "frame_rate": 28.0,
        "bitrate_kbps": 950.0,
        "audio_level": 0.7,
        "ice_candidate_pair_type": "srflx",
        "network_type": "wifi",
    }]
    diag_good = video_diagnostics.analyze_telemetry_samples(good_sample, now)
    assert diag_good["status"] == "good"
    assert "Good Network Quality" in diag_good["label"]

    # 3. Critical network congestion sample
    bad_sample = [{
        "timestamp": now.isoformat(),
        "rtt_ms": 650.0,
        "packet_loss_pct": 18.5,
        "jitter_ms": 140.0,
        "frame_rate": 4.0,
        "bitrate_kbps": 80.0,
        "audio_level": 0.1,
        "ice_candidate_pair_type": "relay",
        "network_type": "cellular",
    }]
    diag_bad = video_diagnostics.analyze_telemetry_samples(bad_sample, now)
    assert diag_bad["status"] == "critical"
    assert "Critical Network Congestion" in diag_bad["label"]
    assert diag_bad["packet_loss_pct"] == 18.5


def test_automatic_diagnostic_error_categorization():
    events = [
        {
            "id": "evt-1",
            "event_type": "client_media_permission",
            "actor_role": "patient",
            "created_at": "2026-12-14T11:50:00Z",
            "metadata_json": {"request_outcome": "denied", "role": "patient"},
        }
    ]
    telemetry_samples = [
        {
            "id": "telem-1",
            "actor_role": "patient",
            "created_at": "2026-12-14T11:55:00Z",
            "rtt_ms": 550.0,
            "packet_loss_pct": 12.0,
            "frame_rate": 3.0,
        }
    ]

    err = video_diagnostics.recorded_error_category(events, telemetry_samples)
    assert err["category"] == "Bandwidth Constraint / High Latency Stalls"
    assert "Possible Cause:" in err["possible_cause"]
    assert err["role"] == "patient"


def test_build_diagnostics_with_real_webrtc_telemetry():
    now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    session = {"id": "sess-100", "status": "in_progress"}
    events = [
        {
            "id": "evt-1",
            "event_type": "room_joined",
            "actor_role": "patient",
            "created_at": "2026-12-14T11:50:00Z",
        },
        {
            "id": "evt-2",
            "event_type": "room_joined",
            "actor_role": "doctor",
            "created_at": "2026-12-14T11:51:00Z",
        },
    ]
    telemetry = [
        {
            "timestamp": now.isoformat(),
            "rtt_ms": 45.0,
            "packet_loss_pct": 0.5,
            "jitter_ms": 12.0,
            "frame_rate": 30.0,
            "bitrate_kbps": 1200.0,
            "ice_candidate_pair_type": "srflx",
            "network_type": "wifi",
        }
    ]

    diag = video_diagnostics.build_diagnostics(session, events, telemetry, now)
    assert diag["has_session_record"] is True
    assert diag["signaling"]["overall"]["status"] == "connected"
    assert diag["network_quality"]["status"] == "excellent"
    assert diag["network_quality"]["rtt_ms"] == 45.0

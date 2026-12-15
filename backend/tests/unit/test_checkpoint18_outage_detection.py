"""Unit tests for Checkpoint 18 — Proactive Outage Detection & Service Health Engine."""

from teleconsult.services import outage_detector


def test_public_message_sanitization():
    raw_error = "Payment gateway error: connection reset\nTraceback (most recent call last):\nFile 'payment.py', line 42"
    clean = outage_detector.sanitize_public_message(raw_error)
    assert "Traceback" not in clean
    assert "connection reset" in clean


def test_default_thresholds_structure():
    thresholds = outage_detector.DEFAULT_DETECTION_THRESHOLDS
    assert "observation_window_minutes" in thresholds
    assert "webrtc_failure_rate_pct" in thresholds
    assert "auth_failure_threshold" in thresholds

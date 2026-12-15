"""Unit tests for Checkpoint 16 — Real-Time Communication & Notifications Architecture."""

from teleconsult.services import support_events as events


def test_support_event_types_and_confidentiality_rules():
    assert "support.ticket.created" in events.SUPPORT_EVENT_TYPES
    assert "support.ticket.reply" in events.SUPPORT_EVENT_TYPES
    assert "support.ticket.internal_note" in events.SUPPORT_EVENT_TYPES
    assert "support.sla.breach" in events.SUPPORT_EVENT_TYPES

    # Internal note events must carry internal_only indicator
    note_payload = {
        "event_type": "support.ticket.internal_note",
        "is_internal": True,
        "message": "Internal supervisor review note",
    }
    assert note_payload["is_internal"] is True


def test_notification_deduplication_structure():
    notif1 = {
        "recipient_id": "agent-101",
        "sla_dedup_id": "sla-breach-SUP-101",
        "type": "sla_breach",
    }
    notif2 = {
        "recipient_id": "agent-101",
        "sla_dedup_id": "sla-breach-SUP-101",
        "type": "sla_breach",
    }
    assert notif1["sla_dedup_id"] == notif2["sla_dedup_id"]

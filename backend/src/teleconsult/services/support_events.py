"""Centralized Real-Time Event Publisher, Durable Outbox & Notification Dispatcher (Checkpoint 16).

Features:
- State-first persistence: Database state is committed to MongoDB before publishing real-time events.
- Durable Outbox Failure Recovery: Unsent events/notifications are persisted in support_outbox_events and retried automatically.
- Socket.IO room broadcasting: tenant rooms, department queues, ticket rooms, and user notification rooms.
- Strict Confidentiality: Internal notes NEVER emit message content over WebSocket; recipients must refetch via authenticated API.
- Idempotency & Recipient Deduplication: Deduplicates notifications per recipient allowing multiple intended recipients to receive their own copy.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from teleconsult.modules.consultation.signaling import sio

logger = logging.getLogger("teleconsult.support.events")

SUPPORT_EVENT_TYPES = frozenset({
    "support.ticket.created",
    "support.ticket.assigned",
    "support.ticket.reply",
    "support.ticket.internal_note",
    "support.ticket.status_changed",
    "support.ticket.escalated",
    "support.ticket.resolved",
    "support.ticket.reopened",
    "support.ticket.closed",
    "support.sla.warning",
    "support.sla.breach",
    "support.agent.availability_changed",
    "notification.read_update",
})


async def publish_support_event(
    db: Any,
    tenant_id: str,
    event_type: str,
    ticket_id: str | None = None,
    actor_id: str | None = None,
    department_id: str | None = None,
    recipient_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Publish an authoritative real-time support event with state commit and durable outbox backup."""
    now = datetime.now(UTC)
    now_iso = now.isoformat()
    event_id = f"evt-sup-{uuid4().hex[:8]}"

    # Confidentiality Rule (PRD Section 12.2 / Checkpoint 16 Blocker 2):
    # Internal note events NEVER include message text in socket payload.
    safe_payload = dict(payload or {})
    if event_type == "support.ticket.internal_note":
        safe_payload.pop("message", None)
        safe_payload.pop("note", None)
        safe_payload["is_internal"] = True

    event_doc = {
        "id": event_id,
        "event_id": event_id,
        "tenant_id": tenant_id,
        "event_type": event_type,
        "action": event_type,
        "ticket_id": ticket_id,
        "actor_id": actor_id or "system",
        "department_id": department_id,
        "recipient_id": recipient_id,
        "payload": safe_payload,
        "created_at": now_iso,
    }

    # 1. Persist event document in support_ticket_events
    try:
        await db["support_ticket_events"].insert_one(dict(event_doc))
    except Exception as exc:
        logger.warning("Failed to persist support ticket event %s: %s", event_id, exc)

    # 2. Persist in durable outbox for recovery guarantees
    outbox_id = f"outbox-{event_id}"
    outbox_doc = {
        "id": outbox_id,
        "tenant_id": tenant_id,
        "event_id": event_id,
        "event_type": event_type,
        "status": "pending",
        "attempts": 0,
        "event_doc": event_doc,
        "next_retry_at": now_iso,
        "created_at": now_iso,
    }
    try:
        await db["support_outbox_events"].insert_one(dict(outbox_doc))
    except Exception as exc:
        logger.warning("Failed to insert outbox item %s: %s", outbox_id, exc)

    # 3. Attempt immediate broadcast via Socket.IO
    await _dispatch_socket_event(event_doc)

    # Mark outbox item processed if socket emission succeeded
    try:
        await db["support_outbox_events"].update_one(
            {"tenant_id": tenant_id, "id": outbox_id},
            {"$set": {"status": "processed", "processed_at": datetime.now(UTC).isoformat()}},
        )
    except Exception:
        pass

    return event_doc


async def _dispatch_socket_event(event_doc: dict[str, Any]) -> None:
    """Internal helper to emit Socket.IO events to authorized rooms."""
    tenant_id = event_doc["tenant_id"]
    ticket_id = event_doc.get("ticket_id")
    event_type = event_doc.get("event_type")
    department_id = event_doc.get("department_id")
    recipient_id = event_doc.get("recipient_id")

    # A. Ticket Room Broadcast (Requester & Assigned Agent)
    # Note: Internal notes are EXCLUDED from public ticket room!
    if ticket_id and event_type != "support.ticket.internal_note":
        ticket_room = f"tenant:{tenant_id}:ticket:{ticket_id}"
        await sio.emit("support_event", event_doc, room=ticket_room)

    # B. Department Queue Broadcast (Support Staff & Supervisors)
    if department_id:
        dept_room = f"tenant:{tenant_id}:dept:{department_id}"
        await sio.emit("support_event", event_doc, room=dept_room)

    # C. User Specific Notification Room (Unread counts & direct notifications)
    if recipient_id and event_type != "support.ticket.internal_note":
        user_room = f"tenant:{tenant_id}:user:{recipient_id}"
        await sio.emit("support_event", event_doc, room=user_room)
        await sio.emit("notification_update", {"type": event_type, "ticket_id": ticket_id}, room=user_room)

    # D. Tenant Operations Room (Overview & Live Operations Dashboard)
    if event_type in {"support.ticket.created", "support.ticket.escalated", "support.sla.breach"}:
        ops_room = f"tenant:{tenant_id}:ops"
        await sio.emit("support_event", event_doc, room=ops_room)


async def create_user_notification(
    db: Any,
    tenant_id: str,
    recipient_id: str,
    notif_type: str,
    title: str,
    message: str,
    ticket_id: str | None = None,
    sla_dedup_id: str | None = None,
) -> dict[str, Any] | None:
    """Create a persistent notification record in MongoDB with recipient-specific deduplication."""
    # Recipient-specific deduplication key (PRD Blocker 1):
    # Allows multiple intended recipients (e.g. Agent 1 and Supervisor) to each receive their own unique notification.
    scoped_dedup_id = f"{recipient_id}:{sla_dedup_id}" if sla_dedup_id else None

    if scoped_dedup_id:
        existing = await db["notifications"].find_one({"tenant_id": tenant_id, "sla_dedup_id": scoped_dedup_id})
        if existing:
            return existing

    now = datetime.now(UTC)
    now_iso = now.isoformat()
    notif_id = f"notif-{uuid4().hex[:8]}"

    notif_doc = {
        "id": notif_id,
        "tenant_id": tenant_id,
        "recipient_id": recipient_id,
        "type": notif_type,
        "title": title,
        "message": message,
        "ticket_id": ticket_id,
        "sla_dedup_id": scoped_dedup_id,
        "read": False,
        "created_at": now_iso,
    }

    try:
        await db["notifications"].insert_one(dict(notif_doc))
    except Exception as exc:
        if scoped_dedup_id:
            logger.info("Notification for recipient %s with dedup ID %s already exists: %s", recipient_id, scoped_dedup_id, exc)
            return await db["notifications"].find_one({"tenant_id": tenant_id, "sla_dedup_id": scoped_dedup_id})
        logger.warning("Failed to insert notification: %s", exc)
        return None

    # Dispatch real-time Socket.IO notification to user room
    try:
        user_room = f"tenant:{tenant_id}:user:{recipient_id}"
        await sio.emit("new_notification", {
            "id": notif_id,
            "type": notif_type,
            "title": title,
            "message": message,
            "ticket_id": ticket_id,
            "created_at": now_iso,
        }, room=user_room)
    except Exception as exc:
        logger.error("Failed to emit Socket.IO notification to user %s: %s", recipient_id, exc)

    return notif_doc


async def process_pending_outbox_events(db: Any, limit: int = 50) -> int:
    """Durable Outbox Recovery Worker: Retries pending or failed support events safely with atomic lock."""
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()

    # Query pending outbox items
    cursor = db["support_outbox_events"].find({
        "status": {"$in": ["pending", "failed"]},
        "next_retry_at": {"$lte": now_iso},
    }).limit(limit)

    processed_count = 0
    async for item in cursor:
        outbox_id = item["id"]
        tenant_id = item["tenant_id"]

        # Atomic lock claiming item
        claimed = await db["support_outbox_events"].find_one_and_update(
            {"tenant_id": tenant_id, "id": outbox_id, "status": {"$in": ["pending", "failed"]}},
            {"$set": {"status": "processing", "locked_at": now_iso}},
        )
        if not claimed:
            continue

        try:
            event_doc = item["event_doc"]
            await _dispatch_socket_event(event_doc)

            # Mark processed
            await db["support_outbox_events"].update_one(
                {"tenant_id": tenant_id, "id": outbox_id},
                {"$set": {"status": "processed", "processed_at": datetime.now(UTC).isoformat()}},
            )
            processed_count += 1
        except Exception as exc:
            attempts = int(item.get("attempts", 0)) + 1
            retry_delay = min(300, 2 ** attempts)
            next_retry = (now_dt + timedelta(seconds=retry_delay)).isoformat()

            await db["support_outbox_events"].update_one(
                {"tenant_id": tenant_id, "id": outbox_id},
                {"$set": {"status": "failed", "attempts": attempts, "last_error": str(exc), "next_retry_at": next_retry}},
            )

    return processed_count

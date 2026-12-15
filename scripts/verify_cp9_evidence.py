"""Verify Checkpoint 9 MongoDB immutable history and ticket lifecycle evidence."""

import asyncio
from datetime import UTC, datetime
import json
from uuid import uuid4

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import ticket_lifecycle as lifecycle


async def main():
    await mongo_database.connect()
    if not mongo_database.enabled:
        print("Database not enabled")
        return

    db = mongo_database.database()
    settings = get_settings()
    tenant_id = str(settings.default_tenant_id)
    now = datetime.now(UTC)
    ticket_id = f"SUP-EVIDENCE-{uuid4().hex[:6].upper()}"

    # 1. Create Initial Ticket Document in MongoDB
    creation_event = {
        "id": f"evt-create-{ticket_id}",
        "action": "support_ticket_created",
        "previous_status": None,
        "new_status": "open",
        "actor_id": "patient-user-77",
        "actor_name": "Requester Patient",
        "actor_role": "patient",
        "details": "Support ticket created via Patient Portal",
        "created_at": now.isoformat(),
    }

    initial_doc = {
        "id": ticket_id,
        "tenant_id": tenant_id,
        "requester_id": "patient-user-77",
        "requester_name": "Requester Patient",
        "subject": "App crash on video join",
        "description": "App closes when tapping join consultation button.",
        "category": "video_connection",
        "priority": "high",
        "status": "open",
        "version": 1,
        "history": [creation_event],
        "created_at": now,
        "updated_at": now,
    }

    await db["support_tickets"].insert_one(initial_doc)
    await db["support_ticket_events"].insert_one({
        "id": creation_event["id"],
        "tenant_id": tenant_id,
        "ticket_id": ticket_id,
        "action": creation_event["action"],
        "previous_status": None,
        "new_status": "open",
        "actor_id": "patient-user-77",
        "actor_name": "Requester Patient",
        "actor_role": "patient",
        "reason": None,
        "details": creation_event["details"],
        "created_at": creation_event["created_at"],
    })

    print("--- 1. BEFORE ANY TRANSITION (Ticket Newly Created) ---")
    before_doc = await db["support_tickets"].find_one({"tenant_id": tenant_id, "id": ticket_id}, {"_id": 0})
    print(json.dumps(before_doc, indent=2, default=str))

    # 2. Transition OPEN -> IN_PROGRESS
    await lifecycle.transition_ticket_status(
        db,
        tenant_id=tenant_id,
        ticket_id=ticket_id,
        target_status="in_progress",
        actor_id="agent-user-01",
        actor_name="Support Desk Agent",
        actor_role="support",
        actor_category="agent",
    )

    # 3. Transition IN_PROGRESS -> WAITING_FOR_USER
    await lifecycle.transition_ticket_status(
        db,
        tenant_id=tenant_id,
        ticket_id=ticket_id,
        target_status="waiting_for_user",
        actor_id="agent-user-01",
        actor_name="Support Desk Agent",
        actor_role="support",
        actor_category="agent",
        reason="Requested app version and device logs from patient.",
    )

    # 4. Transition WAITING_FOR_USER -> IN_PROGRESS
    await lifecycle.transition_ticket_status(
        db,
        tenant_id=tenant_id,
        ticket_id=ticket_id,
        target_status="in_progress",
        actor_id="agent-user-01",
        actor_name="Support Desk Agent",
        actor_role="support",
        actor_category="agent",
    )

    # 5. Transition IN_PROGRESS -> RESOLVED
    await lifecycle.transition_ticket_status(
        db,
        tenant_id=tenant_id,
        ticket_id=ticket_id,
        target_status="resolved",
        actor_id="agent-user-01",
        actor_name="Support Desk Agent",
        actor_role="support",
        actor_category="agent",
        resolution_summary="Updated mobile web permissions and cleared browser WebRTC cache.",
    )

    # 6. Transition RESOLVED -> CLOSED (Requester Acceptance)
    await lifecycle.transition_ticket_status(
        db,
        tenant_id=tenant_id,
        ticket_id=ticket_id,
        target_status="closed",
        actor_id="patient-user-77",
        actor_name="Requester Patient",
        actor_role="patient",
        actor_category="requester",
        reason="Resolution accepted by ticket requester",
    )

    # 7. Transition CLOSED -> REOPENED (Requester Reopens)
    await lifecycle.transition_ticket_status(
        db,
        tenant_id=tenant_id,
        ticket_id=ticket_id,
        target_status="reopened",
        actor_id="patient-user-77",
        actor_name="Requester Patient",
        actor_role="patient",
        actor_category="requester",
        reason="Issue recurred during second consultation attempt.",
    )

    print("\n--- 2. AFTER FULL LIFECYCLE TRANSITIONS (RESOLVED -> CLOSED -> REOPENED) ---")
    after_doc = await db["support_tickets"].find_one({"tenant_id": tenant_id, "id": ticket_id}, {"_id": 0})
    print(json.dumps(after_doc, indent=2, default=str))

    # Verify event 0 in history is STILL support_ticket_created
    first_event = after_doc["history"][0]
    print("\n--- 3. PROOF OF UNCHANGED ORIGINAL CREATION EVENT (history[0]) ---")
    print(json.dumps(first_event, indent=2, default=str))
    assert first_event["id"] == creation_event["id"]
    assert first_event["action"] == "support_ticket_created"
    assert first_event["previous_status"] is None
    assert first_event["new_status"] == "open"

    # Cleanup synthetic record
    await db["support_tickets"].delete_one({"tenant_id": tenant_id, "id": ticket_id})
    await db["support_ticket_events"].delete_many({"tenant_id": tenant_id, "ticket_id": ticket_id})
    await db["audit_logs"].delete_many({"tenant_id": tenant_id, "target_id": ticket_id})


if __name__ == "__main__":
    asyncio.run(main())

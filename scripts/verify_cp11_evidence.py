"""Evidence Verification Script for Checkpoint 11 — Ticket Search, Advanced Filters, Pagination, & Idempotency."""

import asyncio
from datetime import UTC, datetime
import json
from uuid import uuid4

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import ticket_search


async def main():
    await mongo_database.connect()
    if not mongo_database.enabled:
        print("Database not enabled")
        return

    db = mongo_database.database()
    settings = get_settings()
    tenant_id = str(settings.default_tenant_id)
    now = datetime.now(UTC)

    print("==========================================================================")
    print("1. IDEMPOTENT TICKET CREATION & DUPLICATE PREVENTION EVIDENCE")
    print("==========================================================================")

    req_id = f"user-cp11-{uuid4().hex[:4]}"
    raw_key = f"idem-key-evidence-{uuid4().hex[:4]}"
    scoped_key = ticket_search.scope_idempotency_key(tenant_id, req_id, raw_key)

    payload_orig = {
        "category": "technical",
        "subject": "Audio stutter during consultation",
        "description": "Microphone audio cuts out every 10 seconds.",
        "priority": "high",
        "appointment_id": f"apt-ev-{uuid4().hex[:4]}",
    }
    payload_hash_orig = ticket_search.compute_payload_hash(payload_orig)

    ticket_doc = {
        "id": f"SUP-EV-{uuid4().hex[:4].upper()}",
        "ticket_id": f"SUP-EV-{uuid4().hex[:4].upper()}",
        "tenant_id": tenant_id,
        "requester_id": req_id,
        "requester_name": "Idempotency Test User",
        "subject": payload_orig["subject"],
        "description": payload_orig["description"],
        "category": payload_orig["category"],
        "priority": payload_orig["priority"],
        "status": "open",
        "idempotency_key": scoped_key,
        "payload_hash": payload_hash_orig,
        "created_at": now,
    }
    await db["support_tickets"].insert_one(ticket_doc)

    print(f"Original Ticket Created with Idempotency Key: {scoped_key}")
    print(f"Ticket ID: {ticket_doc['id']}, Payload Hash: {payload_hash_orig}")

    # Replay check
    replayed = await ticket_search.check_idempotent_ticket(db, tenant_id, scoped_key, payload_hash_orig)
    print(f"Replayed Ticket Lookup Result (Same Key + Same Payload): Match = {replayed['id'] == ticket_doc['id']}")

    print("\n==========================================================================")
    print("2. RELATED UNRESOLVED TICKET DETECTION (PREVENTING DUPLICATES)")
    print("==========================================================================")

    related = await ticket_search.find_related_unresolved_tickets(
        db,
        tenant_id=tenant_id,
        requester_id=req_id,
        category="technical",
        appointment_id=payload_orig["appointment_id"],
    )
    print("Related Tickets Found for Requester:")
    print(json.dumps(related, indent=2, default=str))

    print("\n==========================================================================")
    print("3. ENTERPRISE SEARCH & PAGINATED ADVANCED FILTERING RESULTS")
    print("==========================================================================")

    search_query = ticket_search.build_ticket_search_query(
        tenant_id=tenant_id,
        q="Audio stutter",
        status="open",
        priority="high",
        category="technical",
    )

    res = await ticket_search.execute_ticket_search(
        db=db,
        tenant_id=tenant_id,
        base_query=search_query,
        page=1,
        page_size=10,
        sort_by="created_at",
        sort_order="desc",
    )

    print(f"Paginated Search Results: Total={res['pagination']['total']}, Page={res['pagination']['page']}/{res['pagination']['total_pages']}")
    print("Top Matching Ticket Item:")
    if res["items"]:
        print(json.dumps(res["items"][0], indent=2, default=str))

    # Cleanup synthetic record
    await db["support_tickets"].delete_one({"tenant_id": tenant_id, "id": ticket_doc["id"]})


if __name__ == "__main__":
    asyncio.run(main())

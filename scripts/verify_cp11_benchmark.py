"""Targeted Search Benchmark Validation with Known Synthetic Ticket (Checkpoint 11)."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
import random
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
    print("1. SEEDING 10,000 SYNTHETIC TICKETS + KNOWN BENCHMARK TARGET TICKET")
    print("==========================================================================")

    categories = ["billing", "technical", "appointment", "account_access", "clinical", "general"]
    statuses = ["open", "in_progress", "waiting_for_user", "waiting_for_internal_team", "resolved", "closed"]
    priorities = ["urgent", "high", "medium", "low"]
    departments = ["dept-tech-01", "dept-fin-01", "dept-gen-01"]

    batch_size = 2500
    total_to_seed = 10000

    for batch in range(total_to_seed // batch_size):
        docs = []
        for i in range(batch_size):
            t_num = batch * batch_size + i
            tid = f"SUP-BENCH-{t_num:05d}"
            prio = random.choice(priorities)
            prio_wt = 1 if prio == "urgent" else 2 if prio == "high" else 3 if prio == "medium" else 4
            created_dt = now - timedelta(days=random.randint(0, 60), minutes=random.randint(0, 1440))

            docs.append({
                "id": tid,
                "ticket_id": tid,
                "tenant_id": tenant_id,
                "requester_id": f"pat-user-{t_num % 200}",
                "requester_name": f"Benchmark Patient {t_num % 200}",
                "requester_email": f"patient{t_num % 200}@example.com",
                "requester_role": "PATIENT",
                "category": random.choice(categories),
                "status": random.choice(statuses),
                "priority": prio,
                "priority_weight": prio_wt,
                "department_id": random.choice(departments),
                "subject": f"Generic Support Issue #{t_num}",
                "description": f"Synthetic ticket description for scalability test #{t_num}.",
                "appointment_id": f"apt-bench-{t_num % 500}",
                "created_at": created_dt.isoformat(),
                "updated_at": created_dt.isoformat(),
            })

        await db["support_tickets"].insert_many(docs)

    # Insert Known Benchmark Target Ticket
    target_id = "SUP-TARGET-9999"
    target_doc = {
        "id": target_id,
        "ticket_id": target_id,
        "tenant_id": tenant_id,
        "requester_id": "target-patient-9999",
        "requester_name": "Target Patient 9999",
        "requester_email": "target9999@teleconsult.local",
        "requester_role": "PATIENT",
        "category": "technical",
        "status": "open",
        "priority": "urgent",
        "priority_weight": 1,
        "department_id": "dept-tech-01",
        "subject": "Urgent Audio Stutter and Video Lag on Session 9999",
        "description": "Microphone audio cuts out every 10 seconds during session.",
        "appointment_id": "apt-target-9999",
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }
    await db["support_tickets"].insert_one(target_doc)
    print("Successfully seeded 10,000 synthetic tickets + target ticket SUP-TARGET-9999.")

    print("\n==========================================================================")
    print("2. EXECUTING TARGETED MULTI-WORD SEARCH & EXPLAIN STATISTICS")
    print("==========================================================================")

    q_search = "Audio Stutter Video Lag 9999"
    search_query = ticket_search.build_ticket_search_query(tenant_id, q=q_search)

    # Execute actual search API function
    search_res = await ticket_search.execute_ticket_search(
        db=db,
        tenant_id=tenant_id,
        base_query=search_query,
        page=1,
        page_size=10,
        sort_by="priority",
        sort_order="desc",
    )

    print(f"Search Query q='{q_search}' Result Count: {search_res['pagination']['total']}")
    assert search_res["pagination"]["total"] >= 1
    returned_target = search_res["items"][0]
    print(f"Returned Target Ticket ID: {returned_target['id']}")
    print(f"Returned Target Subject: {returned_target['subject']}")
    assert returned_target["id"] == target_id

    # Run MongoDB explain() on the search query
    cursor = db["support_tickets"].find(search_query).sort([("priority_weight", 1), ("id", 1)]).limit(10)
    explain_data = await cursor.explain()
    exec_stats = explain_data.get("executionStats") or {}

    print("\nMONGODB EXPLAIN EXECUTION STATS:")
    print(f"  executionTimeMillis: {exec_stats.get('executionTimeMillis')} ms")
    print(f"  nReturned: {exec_stats.get('nReturned')}")
    print(f"  totalKeysExamined: {exec_stats.get('totalKeysExamined')}")
    print(f"  totalDocsExamined: {exec_stats.get('totalDocsExamined')}")

    print("\n==========================================================================")
    print("3. CLEANING UP BENCHMARK DATASET")
    print("==========================================================================")

    del_res = await db["support_tickets"].delete_many({"tenant_id": tenant_id, "id": {"$regex": "^SUP-(BENCH-|TARGET-)"}})
    print(f"Deleted {del_res.deleted_count} synthetic benchmark documents.")
    print("Search benchmark validation completed successfully!")


if __name__ == "__main__":
    asyncio.run(main())

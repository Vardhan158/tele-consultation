"""MongoDB explain() execution statistics and 10,000 ticket search benchmarking (Checkpoint 11)."""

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
    print("1. SEEDING 10,000 SYNTHETIC TICKETS INTO TELECONSULT_TEST")
    print("==========================================================================")

    categories = ["billing", "technical", "appointment", "account_access", "clinical", "general"]
    statuses = ["open", "in_progress", "waiting_for_user", "waiting_for_internal_team", "resolved", "closed"]
    priorities = ["urgent", "high", "medium", "low"]
    departments = ["dept-tech-01", "dept-fin-01", "dept-gen-01"]

    batch_size = 2500
    total_to_seed = 10000
    ticket_ids = []

    for batch in range(total_to_seed // batch_size):
        docs = []
        for i in range(batch_size):
            t_num = batch * batch_size + i
            tid = f"SUP-PERF-{t_num:05d}"
            prio = random.choice(priorities)
            prio_wt = 1 if prio == "urgent" else 2 if prio == "high" else 3 if prio == "medium" else 4
            created_dt = now - timedelta(days=random.randint(0, 60), minutes=random.randint(0, 1440))
            ticket_ids.append(tid)

            docs.append({
                "id": tid,
                "ticket_id": tid,
                "tenant_id": tenant_id,
                "requester_id": f"pat-user-{t_num % 200}",
                "requester_name": f"Perf Test Patient {t_num % 200}",
                "requester_email": f"patient{t_num % 200}@example.com",
                "requester_role": "PATIENT",
                "category": random.choice(categories),
                "status": random.choice(statuses),
                "priority": prio,
                "priority_weight": prio_wt,
                "department_id": random.choice(departments),
                "subject": f"Performance Benchmark Issue #{t_num} with audio lag",
                "description": f"Synthetic ticket description for scalability test #{t_num}.",
                "appointment_id": f"apt-perf-{t_num % 500}",
                "created_at": created_dt.isoformat(),
                "updated_at": created_dt.isoformat(),
            })

        await db["support_tickets"].insert_many(docs)
        print(f"Seeded batch {batch + 1}/4 ({batch_size} docs)")

    print(f"Successfully seeded {total_to_seed} synthetic tickets.")

    print("\n==========================================================================")
    print("2. MONGODB EXPLAIN EXECUTION STATISTICS (BENCHMARKING 10,000 RECORDS)")
    print("==========================================================================")

    # Query 1: Filter by Status + Priority + Created Range + Sort by Priority Weight
    query1 = ticket_search.build_ticket_search_query(
        tenant_id=tenant_id,
        status="open",
        priority="urgent",
        category="technical",
    )
    cursor1 = db["support_tickets"].find(query1).sort([("priority_weight", 1), ("id", 1)]).skip(0).limit(25)
    explain1 = await cursor1.explain()

    exec_stats1 = explain1.get("executionStats") or {}
    print("QUERY 1 EXPLAIN STATS (Status=open, Priority=urgent, Category=technical):")
    print(f"  executionTimeMillis: {exec_stats1.get('executionTimeMillis')} ms")
    print(f"  nReturned: {exec_stats1.get('nReturned')}")
    print(f"  totalKeysExamined: {exec_stats1.get('totalKeysExamined')}")
    print(f"  totalDocsExamined: {exec_stats1.get('totalDocsExamined')}")

    # Query 2: Enterprise Search string with safe regex escaping
    query2 = ticket_search.build_ticket_search_query(
        tenant_id=tenant_id,
        q="Benchmark audio lag 00500",
    )
    cursor2 = db["support_tickets"].find(query2).sort([("created_at", -1), ("id", -1)]).skip(0).limit(25)
    explain2 = await cursor2.explain()
    exec_stats2 = explain2.get("executionStats") or {}

    print("\nQUERY 2 EXPLAIN STATS (Enterprise Search q='Benchmark audio lag 00500'):")
    print(f"  executionTimeMillis: {exec_stats2.get('executionTimeMillis')} ms")
    print(f"  nReturned: {exec_stats2.get('nReturned')}")
    print(f"  totalKeysExamined: {exec_stats2.get('totalKeysExamined')}")

    # Query 3: Paginated Search with Department & SLA filter
    query3 = ticket_search.build_ticket_search_query(
        tenant_id=tenant_id,
        department_id="dept-tech-01",
        status="open",
    )
    res3 = await ticket_search.execute_ticket_search(
        db=db,
        tenant_id=tenant_id,
        base_query=query3,
        page=2,
        page_size=20,
        sort_by="priority",
        sort_order="asc",
    )
    print("\nQUERY 3 PAGINATED RESULT (Page 2, Department=dept-tech-01, Priority Sort):")
    print(f"  Total Matching: {res3['pagination']['total']}")
    print(f"  Total Pages: {res3['pagination']['total_pages']}")
    print(f"  Page Items Count: {len(res3['items'])}")
    if res3["items"]:
        print(f"  First Item Priority: {res3['items'][0]['priority']} (Weight: {res3['items'][0].get('priority_weight')})")

    print("\n==========================================================================")
    print("3. CLEANING UP 10,000 SYNTHETIC BENCHMARK RECORDS")
    print("==========================================================================")

    delete_res = await db["support_tickets"].delete_many({"tenant_id": tenant_id, "id": {"$regex": "^SUP-PERF-"}})
    print(f"Deleted {delete_res.deleted_count} synthetic benchmark documents.")
    print("MongoDB explain benchmarking completed successfully!")


if __name__ == "__main__":
    asyncio.run(main())

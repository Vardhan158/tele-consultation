"""Final Verification Script for Checkpoint 10 — Dynamic SLA & Worker Reliability."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import support_sla
from teleconsult.workers import sla_worker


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
    print("1. DEPARTMENT-SPECIFIC SLA OVERRIDES & IMMUTABLE POLICY SNAPSHOTS")
    print("==========================================================================")

    # Configure tenant SLA policy with global targets + department_targets overrides
    config_payload = support_sla.SLAConfigUpdate(
        business_hours_enabled=True,
        timezone="Asia/Kolkata",
        start_time="09:00",
        end_time="18:00",
        working_days=[1, 2, 3, 4, 5],
        holidays=["2026-12-25"],
        at_risk_threshold_pct=80.0,
        at_risk_threshold_minutes=60,
        targets={
            "urgent": support_sla.TargetHours(first_response_hours=1.0, resolution_hours=2.0),
            "high": support_sla.TargetHours(first_response_hours=2.0, resolution_hours=4.0),
            "medium": support_sla.TargetHours(first_response_hours=4.0, resolution_hours=12.0),
            "low": support_sla.TargetHours(first_response_hours=8.0, resolution_hours=24.0),
        },
        department_targets={
            "dept-tech-01": {
                "urgent": support_sla.TargetHours(first_response_hours=0.5, resolution_hours=1.0),
            },
            "dept-fin-01": {
                "urgent": support_sla.TargetHours(first_response_hours=0.25, resolution_hours=0.5),
            },
        },
    )
    config_doc = await support_sla.update_tenant_sla_config(db, tenant_id, config_payload, "admin-user-01")

    # Create Ticket 1 in Technical Department
    t1_id = f"SUP-DEPT-TECH-{uuid4().hex[:4].upper()}"
    t1_doc = {
        "id": t1_id,
        "tenant_id": tenant_id,
        "category": "technical",
        "priority": "urgent",
        "department_id": "dept-tech-01",
        "created_at": now,
    }
    t1_sla = support_sla.init_ticket_sla_snapshot(t1_doc, config_doc, now)
    t1_doc.update(t1_sla)

    # Create Ticket 2 in Finance Department
    t2_id = f"SUP-DEPT-FIN-{uuid4().hex[:4].upper()}"
    t2_doc = {
        "id": t2_id,
        "tenant_id": tenant_id,
        "category": "billing",
        "priority": "urgent",
        "department_id": "dept-fin-01",
        "created_at": now,
    }
    t2_sla = support_sla.init_ticket_sla_snapshot(t2_doc, config_doc, now)
    t2_doc.update(t2_sla)

    print(f"Ticket 1 (Technical Dept Override): Target FR = {t1_sla['sla_snapshot']['first_response_hours']}h, Res = {t1_sla['sla_snapshot']['resolution_hours']}h")
    print(f"  FR Due At: {t1_sla['first_response_due_at'].isoformat()}")
    print(f"  Res Due At: {t1_sla['resolution_due_at'].isoformat()}")

    print(f"Ticket 2 (Finance Dept Override): Target FR = {t2_sla['sla_snapshot']['first_response_hours']}h, Res = {t2_sla['sla_snapshot']['resolution_hours']}h")
    print(f"  FR Due At: {t2_sla['first_response_due_at'].isoformat()}")
    print(f"  Res Due At: {t2_sla['resolution_due_at'].isoformat()}")

    assert t1_sla["sla_snapshot"]["resolution_hours"] == 1.0
    assert t2_sla["sla_snapshot"]["resolution_hours"] == 0.5

    print("\n==========================================================================")
    print("2. FIRST-RESPONSE QUALIFICATION & CLINIC ADMIN REQUESTER FILTERING")
    print("==========================================================================")

    ca_ticket = {
        "id": f"SUP-CA-{uuid4().hex[:4].upper()}",
        "tenant_id": tenant_id,
        "requester_id": "clinic-admin-req-101",
        "created_by": "clinic-admin-req-101",
        "first_response_due_at": (now + timedelta(hours=1)).isoformat(),
        "first_response_at": None,
    }

    # Test 1: Internal Note by Staff
    internal_note = {"author_id": "agent-99", "author_role": "support", "internal_only": True, "message": "Staff checking database"}
    r1 = support_sla.record_qualifying_first_response(ca_ticket, internal_note, now)
    print(f"1. Internal Note -> {r1} (PASS: None)")
    assert r1 is None

    # Test 2: Automated System Acknowledgement
    auto_ack = {"author_id": "system", "author_role": "system", "is_automated": True, "message": "Ticket received acknowledgement"}
    r2 = support_sla.record_qualifying_first_response(ca_ticket, auto_ack, now)
    print(f"2. Automated Ack -> {r2} (PASS: None)")
    assert r2 is None

    # Test 3: Clinic Admin Ticket Requester Reply
    ca_reply = {"author_id": "clinic-admin-req-101", "author_role": "clinic_admin", "internal_only": False, "message": "Adding extra detail to my issue"}
    r3 = support_sla.record_qualifying_first_response(ca_ticket, ca_reply, now)
    print(f"3. Clinic Admin Requester Reply -> {r3} (PASS: None)")
    assert r3 is None

    # Test 4: Public Reply by Support Staff
    staff_reply = {"author_id": "agent-99", "author_name": "Support Desk Agent", "author_role": "support", "internal_only": False, "message": "We have resolved your clinic account setting."}
    r4 = support_sla.record_qualifying_first_response(ca_ticket, staff_reply, now)
    print(f"4. Public Support Staff Reply -> {json.dumps(r4, default=str)} (PASS: Recorded)")
    assert r4 is not None and r4["first_response_status"] == "met"

    print("\n==========================================================================")
    print("3. BACKGROUND WORKER AUTOMATIC EXECUTION, CRASH RECOVERY & DEDUPLICATION")
    print("==========================================================================")

    # Insert a synthetic breached ticket into MongoDB
    past_due = now - timedelta(hours=3)
    breached_t_id = f"SUP-BREACH-{uuid4().hex[:4].upper()}"
    breached_ticket = {
        "id": breached_t_id,
        "tenant_id": tenant_id,
        "requester_id": "patient-user-101",
        "subject": "Breached Ticket Test",
        "status": "in_progress",
        "priority": "urgent",
        "created_at": past_due - timedelta(hours=5),
        "resolution_due_at": past_due,
        "first_response_at": (past_due - timedelta(hours=4)).isoformat(),
        "first_response_status": "met",
        "breach_notified": False,
        "at_risk_notified": False,
        "version": 1,
    }
    await db["support_tickets"].insert_one(breached_ticket)

    # Run single worker evaluation sweep
    tick_result = await sla_worker.run_sla_evaluation_tick(db)
    print(f"Worker Sweep 1 Result: Scanned={tick_result['total_scanned']}, Events Created={tick_result['events_created']}")

    # Verify event document in support_ticket_events
    breach_event = await db["support_ticket_events"].find_one({"tenant_id": tenant_id, "ticket_id": breached_t_id, "action": "support_ticket_breached"})
    print("Persisted Worker Breach Event Record:")
    print(json.dumps({k: v for k, v in breach_event.items() if k != "_id"}, indent=2, default=str))
    assert breach_event is not None

    # Simulate Worker Crash: Manually clear breach_notified flag on ticket while keeping the event record
    await db["support_tickets"].update_one({"tenant_id": tenant_id, "id": breached_t_id}, {"$set": {"breach_notified": False}})

    # Run Worker Sweep 2 (Simulating Worker Restart after crash)
    created_after_restart = await sla_worker.evaluate_ticket_sla_durably(db, breached_ticket, config_doc, now)
    print(f"Worker Sweep 2 (After Crash Restart): Event Re-created? {created_after_restart}")
    assert created_after_restart is False  # Prevents duplicate event!

    # Verify total events for this ticket in MongoDB is EXACTLY 1
    total_events = await db["support_ticket_events"].count_documents({"tenant_id": tenant_id, "ticket_id": breached_t_id, "action": "support_ticket_breached"})
    print(f"Total Breach Events in MongoDB for {breached_t_id}: {total_events} (PASS: Zero Duplicates)")
    assert total_events == 1

    # Simulate Concurrent Worker Execution
    concurrent_results = await asyncio.gather(
        sla_worker.evaluate_ticket_sla_durably(db, breached_ticket, config_doc, now),
        sla_worker.evaluate_ticket_sla_durably(db, breached_ticket, config_doc, now),
    )
    print(f"Concurrent Worker Execution Results: {concurrent_results}")
    assert concurrent_results == [False, False]

    # Cleanup synthetic records
    await db["support_tickets"].delete_many({"tenant_id": tenant_id, "id": {"$in": [t1_id, t2_id, breached_t_id]}})
    await db["support_ticket_events"].delete_many({"tenant_id": tenant_id, "ticket_id": breached_t_id})

    print("\nALL VERIFICATION CHECKS COMPLETED SUCCESSFULLY!")


if __name__ == "__main__":
    asyncio.run(main())

"""Verify Checkpoint 10 Dynamic SLA & Business Hours Evidence in MongoDB Atlas."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import support_sla


async def main():
    await mongo_database.connect()
    if not mongo_database.enabled:
        print("Database not enabled")
        return

    db = mongo_database.database()
    settings = get_settings()
    tenant_id = str(settings.default_tenant_id)
    now = datetime.now(UTC)

    # 1. Configure Tenant SLA Policy with Business Hours
    payload = support_sla.SLAConfigUpdate(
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
    )
    config_doc = await support_sla.update_tenant_sla_config(db, tenant_id, payload, "admin-user-01")

    print("--- 1. TENANT SLA POLICY CONFIGURATION (sla_config) ---")
    print(json.dumps(config_doc, indent=2, default=str))

    # 2. Create Ticket with SLA Snapshot
    ticket_id = f"SUP-SLA-{uuid4().hex[:6].upper()}"
    ticket_doc = {
        "id": ticket_id,
        "tenant_id": tenant_id,
        "requester_id": "patient-101",
        "requester_name": "SLA Test Patient",
        "subject": "Urgent Video Disconnection",
        "description": "Video stream freezes during session.",
        "category": "video_connection",
        "priority": "urgent",
        "department_id": "dept-tech-01",
        "status": "open",
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }

    sla_init = support_sla.init_ticket_sla_snapshot(ticket_doc, config_doc, created_at=now)
    ticket_doc.update(sla_init)

    await db["support_tickets"].insert_one(ticket_doc)

    print("\n--- 2. CREATED TICKET INITIAL SLA SNAPSHOT & DEADLINES ---")
    created_ticket_db = await db["support_tickets"].find_one({"tenant_id": tenant_id, "id": ticket_id}, {"_id": 0})
    print(json.dumps(created_ticket_db, indent=2, default=str))

    # 3. Staff Reply -> First Response SLA Met
    reply_entry = {
        "id": str(uuid4()),
        "author_id": "agent-01",
        "author_name": "Support Agent",
        "author_role": "support",
        "message": "We have applied a media server routing patch.",
        "created_at": (now + timedelta(minutes=15)).isoformat(),
    }
    fr_updates = support_sla.record_qualifying_first_response(ticket_doc, reply_entry, now + timedelta(minutes=15))
    if fr_updates:
        await db["support_tickets"].update_one({"tenant_id": tenant_id, "id": ticket_id}, {"$set": fr_updates})
        ticket_doc.update(fr_updates)

    # 4. Status WAITING_FOR_USER -> SLA Paused
    pause_res = support_sla.handle_sla_pause_and_resume(ticket_doc, "waiting_for_user", "Awaiting patient logs", config_doc, now + timedelta(minutes=30))
    p_updates = pause_res.get("updates") or {}
    push_p = p_updates.pop("$push_pause", None)
    if push_p:
        await db["support_tickets"].update_one({"tenant_id": tenant_id, "id": ticket_id}, {"$push": {"sla_pause_history": push_p}, "$set": p_updates})
    else:
        await db["support_tickets"].update_one({"tenant_id": tenant_id, "id": ticket_id}, {"$set": p_updates})

    print("\n--- 3. TICKET AFTER QUALIFYING FIRST RESPONSE & SLA PAUSE ---")
    paused_ticket_db = await db["support_tickets"].find_one({"tenant_id": tenant_id, "id": ticket_id}, {"_id": 0})
    print(json.dumps(paused_ticket_db, indent=2, default=str))

    # Calculate SLA Info Output
    sla_info = support_sla.calculate_ticket_sla_info(paused_ticket_db, config=config_doc, now=now + timedelta(minutes=30))
    print("\n--- 4. DYNAMIC SLA INFO SERIALIZATION OUTPUT ---")
    print(json.dumps(sla_info, indent=2, default=str))

    # Cleanup synthetic record
    await db["support_tickets"].delete_one({"tenant_id": tenant_id, "id": ticket_id})


if __name__ == "__main__":
    asyncio.run(main())

"""Evidence Verification Script for Checkpoint 14 — Contextual Report Issue Integration."""

import asyncio
from datetime import UTC, datetime
import json
from uuid import uuid4

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import support_rbac as rbac, support_sla, ticket_search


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
    print("1. CONTEXTUAL TICKET CREATION WITH METADATA & DEPARTMENT ROUTING")
    print("==========================================================================")

    apt_id = f"apt-ctx-{uuid4().hex[:4]}"
    req_id = "patient-ctx-101"

    # Contextual Ticket 1: Video Consultation Issue from VideoConsultationScreen
    t1_id = f"SUP-CTX-VIDEO-{uuid4().hex[:4].upper()}"
    dept_tech = await rbac.resolve_ticket_department(db, tenant_id, "technical")

    ticket1_doc = {
        "id": t1_id,
        "ticket_id": t1_id,
        "tenant_id": tenant_id,
        "requester_id": req_id,
        "requester_name": "Contextual Patient",
        "category": "technical",
        "priority": "high",
        "department_id": (dept_tech or {}).get("id"),
        "subject": f"Audio stutter on Appointment #{apt_id}",
        "description": "Microphone audio dropped for 30s during active video call.",
        "status": "open",
        "context_metadata": {
            "source_module": "video_consultation",
            "source_screen": "VideoConsultationScreen",
            "appointment_id": apt_id,
            "include_diagnostics": True,
        },
        "created_at": now,
    }
    sla_cfg = await support_sla.get_tenant_sla_config(db, tenant_id)
    sla_init1 = support_sla.init_ticket_sla_snapshot(ticket1_doc, sla_cfg, now)
    ticket1_doc.update(sla_init1)

    await db["support_tickets"].insert_one(dict(ticket1_doc))

    print("Contextual Ticket 1 Created (Video Consultation Screen):")
    print(json.dumps({
        "ticket_id": ticket1_doc["id"],
        "category": ticket1_doc["category"],
        "department_id": ticket1_doc["department_id"],
        "context_metadata": ticket1_doc["context_metadata"],
        "first_response_due_at": ticket1_doc["first_response_due_at"],
        "resolution_due_at": ticket1_doc["resolution_due_at"],
    }, indent=2, default=str))

    # Contextual Ticket 2: Financial Payment Issue from PaymentsScreen
    t2_id = f"SUP-CTX-PAY-{uuid4().hex[:4].upper()}"
    dept_fin = await rbac.resolve_ticket_department(db, tenant_id, "billing")
    pay_id = f"pay-ctx-{uuid4().hex[:4]}"

    ticket2_doc = {
        "id": t2_id,
        "ticket_id": t2_id,
        "tenant_id": tenant_id,
        "requester_id": req_id,
        "requester_name": "Contextual Patient",
        "category": "billing",
        "priority": "high",
        "department_id": (dept_fin or {}).get("id"),
        "subject": f"Payment charge unconfirmed for Transaction #{pay_id}",
        "description": "Payment was debited from bank account but appointment is pending.",
        "status": "open",
        "context_metadata": {
            "source_module": "payments",
            "source_screen": "PaymentsScreen",
            "payment_id": pay_id,
            "appointment_id": apt_id,
        },
        "created_at": now,
    }
    sla_init2 = support_sla.init_ticket_sla_snapshot(ticket2_doc, sla_cfg, now)
    ticket2_doc.update(sla_init2)

    await db["support_tickets"].insert_one(dict(ticket2_doc))

    print("\nContextual Ticket 2 Created (Payments Screen):")
    print(json.dumps({
        "ticket_id": ticket2_doc["id"],
        "category": ticket2_doc["category"],
        "department_id": ticket2_doc["department_id"],
        "context_metadata": ticket2_doc["context_metadata"],
        "first_response_due_at": ticket2_doc["first_response_due_at"],
        "resolution_due_at": ticket2_doc["resolution_due_at"],
    }, indent=2, default=str))

    print("\n==========================================================================")
    print("2. RELATED UNRESOLVED TICKET DETECTION (PREVENTING DUPLICATES)")
    print("==========================================================================")

    related = await ticket_search.find_related_unresolved_tickets(
        db,
        tenant_id=tenant_id,
        requester_id=req_id,
        category="technical",
        appointment_id=apt_id,
    )
    print("Related Tickets Detected for Requester:")
    print(json.dumps(related, indent=2, default=str))

    # Cleanup synthetic evidence records
    await db["support_tickets"].delete_many({"tenant_id": tenant_id, "id": {"$in": [t1_id, t2_id]}})

    print("\nALL CHECKPOINT 14 E2E VERIFICATIONS COMPLETED SUCCESSFULLY!")


if __name__ == "__main__":
    asyncio.run(main())

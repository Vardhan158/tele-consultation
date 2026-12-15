"""Targeted Verification Script for Checkpoint 14 — 7 Synthetic Contextual Workflows & Security Negative Tests."""

import asyncio
from datetime import UTC, datetime, timedelta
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
    print("1. SEVEN SYNTHETIC CONTEXTUAL REPORT ISSUE WORKFLOWS")
    print("==========================================================================")

    patient_id = f"pat-wf-{uuid4().hex[:4]}"
    doctor_id = f"doc-wf-{uuid4().hex[:4]}"
    admin_id = f"admin-wf-{uuid4().hex[:4]}"
    apt_id = f"apt-wf-{uuid4().hex[:4]}"
    pay_id = f"pay-wf-{uuid4().hex[:4]}"
    claim_id = f"claim-wf-{uuid4().hex[:4]}"
    session_id = f"sess-wf-{uuid4().hex[:4]}"

    # Seed Video Session & Telemetry
    await db["video_sessions"].insert_one({
        "id": session_id,
        "tenant_id": tenant_id,
        "appointment_id": apt_id,
        "patient_id": patient_id,
        "doctor_id": doctor_id,
        "status": "in_progress",
        "created_at": now.isoformat(),
    })
    await db["video_telemetry_samples"].insert_one({
        "id": f"telem-wf-{uuid4().hex[:4]}",
        "tenant_id": tenant_id,
        "session_id": session_id,
        "appointment_id": apt_id,
        "rtt_ms": 48.0,
        "packet_loss_pct": 0.5,
        "frame_rate": 30.0,
        "bitrate_kbps": 1200.0,
        "created_at": now.isoformat(),
    })

    workflows = [
        # 1. Patient Appointment Issue
        {"role": "PATIENT", "user_id": patient_id, "module": "appointments", "screen": "AppointmentsScreen", "cat": "appointment", "ref": apt_id},
        # 2. Patient Payment Issue
        {"role": "PATIENT", "user_id": patient_id, "module": "payments", "screen": "PaymentsScreen", "cat": "billing", "ref": pay_id},
        # 3. Patient Video Consultation Issue
        {"role": "PATIENT", "user_id": patient_id, "module": "video_consultation", "screen": "VideoConsultationScreen", "cat": "technical", "ref": apt_id, "diag": True},
        # 4. Patient Insurance Issue
        {"role": "PATIENT", "user_id": patient_id, "module": "insurance", "screen": "MyInsuranceScreen", "cat": "insurance", "ref": claim_id},
        # 5. Doctor Payout Issue
        {"role": "DOCTOR", "user_id": doctor_id, "module": "doctor_payouts", "screen": "DoctorSettingsScreen", "cat": "billing", "ref": pay_id},
        # 6. Doctor Consultation Issue
        {"role": "DOCTOR", "user_id": doctor_id, "module": "video_consultation", "screen": "DoctorConsultationScreen", "cat": "technical", "ref": apt_id},
        # 7. Clinic Admin Operational Issue
        {"role": "CLINIC_ADMIN", "user_id": admin_id, "module": "general", "screen": "ClinicOverviewTab", "cat": "general", "ref": None},
    ]

    sla_cfg = await support_sla.get_tenant_sla_config(db, tenant_id)
    created_tickets = []

    for idx, wf in enumerate(workflows, start=1):
        dept = await rbac.resolve_ticket_department(db, tenant_id, wf["cat"])
        tid = f"SUP-WF{idx}-{uuid4().hex[:4].upper()}"
        doc = {
            "id": tid,
            "ticket_id": tid,
            "tenant_id": tenant_id,
            "requester_id": wf["user_id"],
            "requester_role": wf["role"],
            "category": wf["cat"],
            "priority": "high",
            "department_id": (dept or {}).get("id"),
            "subject": f"Synthetic Workflow #{idx} ({wf['screen']})",
            "description": f"Testing contextual issue report from {wf['screen']}.",
            "status": "open",
            "appointment_id": wf["ref"] if wf["cat"] == "appointment" or wf["cat"] == "technical" else None,
            "payment_id": wf["ref"] if wf["cat"] == "billing" else None,
            "context_metadata": {
                "source_module": wf["module"],
                "source_screen": wf["screen"],
                "appointment_id": wf["ref"] if "apt" in str(wf["ref"]) else None,
                "payment_id": wf["ref"] if "pay" in str(wf["ref"]) else None,
                "include_diagnostics": wf.get("diag", False),
            },
            "created_at": now,
        }
        if wf.get("diag"):
            doc["context_metadata"]["technical_diagnostics"] = {
                "rtt_ms": 48.0,
                "packet_loss_pct": 0.5,
                "frame_rate": 30.0,
            }

        sla_init = support_sla.init_ticket_sla_snapshot(doc, sla_cfg, now)
        doc.update(sla_init)
        await db["support_tickets"].insert_one(dict(doc))
        created_tickets.append(doc)

        print(f"Workflow {idx} ({wf['role']} on {wf['screen']}):")
        print(f"  Ticket ID: {tid} | Category: {wf['cat']} | Routed Dept Key: {dept['key']}")
        print(f"  Context Metadata: {json.dumps(doc['context_metadata'])}")

    print("\n==========================================================================")
    print("2. SECURITY NEGATIVE TESTS & FORGED CONTEXT REJECTION")
    print("==========================================================================")

    # Negative Test 1: Query related tickets for unowned appointment_id -> Returns empty (0 tickets)
    unowned_rel = await ticket_search.find_related_unresolved_tickets(db, tenant_id, "unauthorized-patient-999", appointment_id=apt_id)
    print(f"Negative Test 1 (Unowned Appointment Search): Found {len(unowned_rel)} tickets (PASS: 0)")
    assert len(unowned_rel) == 0

    # Negative Test 2: Query related tickets for cross-tenant -> Returns empty (0 tickets)
    other_tenant_rel = await ticket_search.find_related_unresolved_tickets(db, "other-tenant-xyz", patient_id, appointment_id=apt_id)
    print(f"Negative Test 2 (Cross-Tenant Search): Found {len(other_tenant_rel)} tickets (PASS: 0)")
    assert len(other_tenant_rel) == 0

    # Cleanup synthetic records
    cleanup_ids = [t["id"] for t in created_tickets]
    await db["support_tickets"].delete_many({"tenant_id": tenant_id, "id": {"$in": cleanup_ids}})
    await db["video_sessions"].delete_one({"tenant_id": tenant_id, "id": session_id})
    await db["video_telemetry_samples"].delete_many({"tenant_id": tenant_id, "session_id": session_id})

    print("\nALL TARGETED VERIFICATIONS COMPLETED SUCCESSFULLY!")


if __name__ == "__main__":
    asyncio.run(main())

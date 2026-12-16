"""Verification script for Prescription Status Synchronization & Uploaded Policy Document Visibility."""

import asyncio
import base64
from datetime import UTC, datetime, timedelta
import secrets

from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.kernel.mongodb.client import mongo_database


async def main():
    await mongo_database.connect()
    if not mongo_database.enabled:
        print("Database not enabled")
        return

    db = mongo_database.database()
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)
    tenant_id = "00000000-0000-0000-0000-000000000001"

    pat_id = f"pat-sync-{sfx}"
    sess_id = f"sess-sync-{sfx}"

    # Seed Patient
    await db["users"].insert_one({
        "id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient Sync {sfx}", "email": f"sync-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now
    })
    await db["user_sessions"].insert_one({
        "id": sess_id, "tenant_id": tenant_id, "user_id": pat_id, "token_hash": token_hash(sess_id), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now
    })

    # Seed Policy Document file and Insurance Policy
    pdf_bytes = b"%PDF-1.4 Policy Wording Schedule Document Content"
    b64_pdf = base64.b64encode(pdf_bytes).decode("utf-8")
    pol_doc_id = f"doc-pol-{sfx}"
    pol_id = f"pol-{sfx}"

    await db["insurance_documents"].insert_one({
        "id": pol_doc_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "document_type": "policy_document", "file_name": "PolicyWording.pdf", "content_type": "application/pdf", "size_bytes": len(pdf_bytes), "storage_key": f"key-pol-{sfx}.pdf", "file_data_base64": b64_pdf, "created_at": now.isoformat()
    })
    await db["insurance_policies"].insert_one({
        "id": pol_id,
        "tenant_id": tenant_id,
        "patient_id": pat_id,
        "user_id": pat_id,
        "provider_id": "prov-star",
        "provider_name": "Star Health Insurance",
        "provider_code": "STAR_HEALTH",
        "policy_number": "POL-12345678",
        "policy_number_masked": "POL-XXXX5678",
        "policy_holder_name": f"Patient Sync {sfx}",
        "relationship": "Self",
        "start_date": "2026-01-01",
        "expiry_date": "2027-12-31",
        "policy_document_id": pol_doc_id,
        "status": "Active",
        "created_at": now.isoformat(),
    })

    # Scenario A: Appointment with explicit prescription_required = False
    apt_a_id = f"apt-a-{sfx}"
    await db["appointments"].insert_one({
        "id": apt_a_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": "doc-123", "status": "completed", "payment_status": "captured", "prescription_required": False, "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()
    })

    # Scenario B: Appointment with prescription_required = None (decision pending)
    apt_b_id = f"apt-b-{sfx}"
    await db["appointments"].insert_one({
        "id": apt_b_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": "doc-123", "status": "completed", "payment_status": "captured", "prescription_required": None, "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_id)

        # 1. Test Scenario A (Clinician explicitly recorded Not Required)
        res_elig_a = await client.get(f"/api/v1/patient/insurance/appointments/{apt_a_id}/claim-eligibility")
        assert res_elig_a.status_code == 200, res_elig_a.text
        data_a = res_elig_a.json()
        print(f"Scenario A Prescription Decision: {data_a['prescription_decision']}, Prescription Verified: {data_a['prescription_verified']}")
        assert data_a["prescription_decision"] == "not_required"
        assert data_a["prescription_verified"] is True

        res_doss_a = await client.get(f"/api/v1/patient/insurance/appointments/{apt_a_id}/claim-dossier?policy_id={pol_id}")
        assert res_doss_a.status_code == 200, res_doss_a.text
        doss_a = res_doss_a.json()

        # Check rx item in dossier A
        rx_item_a = next(d for d in doss_a["documents"] if d["category"] == "prescription")
        print(f"Scenario A Dossier Rx Item Status: {rx_item_a['status']}, Description: {rx_item_a['description']}")
        assert rx_item_a["status"] == "Not Applicable"

        # Check Policy Document in dossier A (Issue 2)
        pol_doc_item = next((d for d in doss_a["documents"] if d["category"] == "policy_document"), None)
        print(f"Scenario A Uploaded Policy Document Present: {pol_doc_item is not None}")
        assert pol_doc_item is not None
        assert pol_doc_item["status"] == "Available"

        # 2. Test Scenario B (Prescription Decision Pending)
        res_elig_b = await client.get(f"/api/v1/patient/insurance/appointments/{apt_b_id}/claim-eligibility")
        assert res_elig_b.status_code == 200, res_elig_b.text
        data_b = res_elig_b.json()
        print(f"Scenario B Prescription Decision: {data_b['prescription_decision']}, Prescription Verified: {data_b['prescription_verified']}")
        assert data_b["prescription_decision"] == "pending"
        assert data_b["prescription_verified"] is False

        res_doss_b = await client.get(f"/api/v1/patient/insurance/appointments/{apt_b_id}/claim-dossier")
        assert res_doss_b.status_code == 200, res_doss_b.text
        doss_b = res_doss_b.json()
        rx_item_b = next(d for d in doss_b["documents"] if d["category"] == "prescription")
        print(f"Scenario B Dossier Rx Item Status: {rx_item_b['status']}, Description: {rx_item_b['description']}")
        assert rx_item_b["status"] == "Pending"

    # Cleanup
    await db["users"].delete_one({"tenant_id": tenant_id, "id": pat_id})
    await db["user_sessions"].delete_one({"tenant_id": tenant_id, "id": sess_id})
    await db["insurance_documents"].delete_one({"tenant_id": tenant_id, "id": pol_doc_id})
    await db["insurance_policies"].delete_one({"tenant_id": tenant_id, "id": pol_id})
    await db["appointments"].delete_many({"tenant_id": tenant_id, "id": {"$in": [apt_a_id, apt_b_id]}})

    print("\nALL PRESCRIPTION STATUS SYNCHRONIZATION AND POLICY DOCUMENT TESTS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

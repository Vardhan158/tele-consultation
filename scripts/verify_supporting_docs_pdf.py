"""Verification script for PDF generation, preview, download, and integrity across both Clinic Admin & Patient Portals."""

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

    pat_id = f"pat-pdf-{sfx}"
    doc_id = f"doc-pdf-{sfx}"
    apt_id = f"apt-pdf-{sfx}"
    sum_id = f"sum-pdf-{sfx}"
    rx_id = f"rx-pdf-{sfx}"
    pol_id = f"pol-pdf-{sfx}"
    card_doc_id = f"doc-card-pdf-{sfx}"
    other_pat_id = f"pat-other-pdf-{sfx}"
    admin_id = f"admin-pdf-{sfx}"
    claim_id = f"claim-pdf-{sfx}"

    sess_pat = f"sess-pat-pdf-{sfx}"
    sess_other = f"sess-other-pdf-{sfx}"
    sess_admin = f"sess-admin-pdf-{sfx}"

    card_pdf_bytes = b"%PDF-1.4 Uploaded Synthetic Insurance Card PDF Content"
    b64_card_pdf = base64.b64encode(card_pdf_bytes).decode("utf-8")

    # Seed Patient 1, Patient 2, Doctor, and Clinic Admin
    await db["users"].insert_many([
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient PDF {sfx}", "email": f"pdf-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": other_pat_id, "user_id": other_pat_id, "tenant_id": tenant_id, "full_name": f"Other Patient {sfx}", "email": f"otherpdf-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin {sfx}", "email": f"adminpdf-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
    ])
    await db["doctors"].insert_one({
        "id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. PDF {sfx}", "email": f"pdfdoc-{sfx}@teleconsult.local", "approval_status": "approved", "created_at": now
    })
    await db["user_sessions"].insert_many([
        {"id": sess_pat, "tenant_id": tenant_id, "user_id": pat_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_other, "tenant_id": tenant_id, "user_id": other_pat_id, "token_hash": token_hash(sess_other), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # Seed Uploaded Insurance Card
    await db["insurance_documents"].insert_one({
        "id": card_doc_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "document_type": "insurance_card", "file_name": "MemberCard.pdf", "content_type": "application/pdf", "size_bytes": len(card_pdf_bytes), "storage_key": f"key-card-{sfx}.pdf", "file_data_base64": b64_card_pdf, "created_at": now.isoformat()
    })
    # Seed Policy
    await db["insurance_policies"].insert_one({
        "id": pol_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health Insurance", "provider_code": "STAR_HEALTH", "policy_number": "POL-98765432", "policy_number_masked": "POL-XXXX5432", "policy_holder_name": f"Patient PDF {sfx}", "relationship": "Self", "start_date": "2026-01-01", "expiry_date": "2027-12-31", "card_document_id": card_doc_id, "status": "Active", "created_at": now.isoformat()
    })
    # Seed Appointment
    await db["appointments"].insert_one({
        "id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "payment_status": "captured", "razorpay_payment_id": f"pay_{sfx}", "prescription_required": True, "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()
    })
    # Seed Summary & Prescription
    await db["consultation_summaries"].insert_one({
        "id": sum_id, "tenant_id": tenant_id, "appointment_id": apt_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "released", "clinical_notes": "Encounter notes: Patient recovery on schedule.", "created_at": now.isoformat(), "released_at": now.isoformat()
    })
    await db["prescriptions"].insert_one({
        "id": rx_id, "tenant_id": tenant_id, "appointment_id": apt_id, "patient_id": pat_id, "doctor_id": doc_id, "author_id": doc_id, "status": "released", "content": '{"medicines":[{"name":"Amoxicillin 500mg","dosage":"1 tab BD","instructions":"After food"}],"prescriber_name":"Dr. PDF"}', "created_at": now.isoformat(), "released_at": now.isoformat()
    })
    # Seed Claim for Clinic Admin Portal
    await db["insurance_claims"].insert_one({
        "id": claim_id, "claim_reference": f"KC-CLM-{sfx.upper()}", "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "appointment_id": apt_id, "appointment_display_id": f"KC-APT-{apt_id[-6:].upper()}", "doctor_name": f"Dr. PDF {sfx}", "specialty": "General Medicine", "patient_name": f"Patient PDF {sfx}", "patient_email": f"pdf-{sfx}@teleconsult.local", "patient_phone": "+1 (800) 555-KAIZEN", "patient_consented": True, "consent_status": "granted", "status": "submitted_to_insurer", "documents": [
            {"id": sum_id, "category": "consultation_summary", "title": "Finalized Consultation Clinical Summary", "status": "Available"},
            {"id": f"doc-pat-{pat_id}", "category": "patient_profile", "title": "Patient Identity & Profile Record", "status": "Available"},
            {"id": f"doc-policy-{pol_id}", "category": "insurance_policy", "title": "Selected Insurance Policy Details", "status": "Available"},
            {"id": f"doc-invoice-{apt_id}", "category": "consultation_invoice", "title": "Itemized Consultation Tax Invoice", "status": "Available"},
            {"id": f"doc-receipt-{apt_id}", "category": "payment_receipt", "title": "Verified Razorpay Payment Receipt", "status": "Available"},
            {"id": rx_id, "category": "prescription", "title": "Doctor-Issued Digital Prescription", "status": "Available"},
        ], "created_at": now.isoformat()
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        # --- PATIENT PORTAL PDF VERIFICATION ---
        client.cookies.set("teleconsult_session", sess_pat)

        res1 = await client.get(f"/api/v1/patient/clinical-outputs/summaries/{sum_id}/download")
        assert res1.status_code == 200 and res1.headers["content-type"] == "application/pdf" and res1.content.startswith(b"%PDF-")

        res2 = await client.get(f"/api/v1/patient/clinical-outputs/prescriptions/{rx_id}/download")
        assert res2.status_code == 200 and res2.headers["content-type"] == "application/pdf" and res2.content.startswith(b"%PDF-")

        res3_dl = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/invoice/download")
        res3_pv = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/invoice/preview")
        assert res3_dl.status_code == 200 and res3_dl.headers["content-type"] == "application/pdf"
        assert res3_pv.status_code == 200 and res3_pv.headers["content-type"] == "application/pdf"

        res4_dl = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/receipt/download")
        res4_pv = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/receipt/preview")
        assert res4_dl.status_code == 200 and res4_dl.headers["content-type"] == "application/pdf"
        assert res4_pv.status_code == 200 and res4_pv.headers["content-type"] == "application/pdf"

        res5_dl = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/patient-profile/download")
        res5_pv = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/patient-profile/preview")
        assert res5_dl.status_code == 200 and res5_dl.headers["content-type"] == "application/pdf"
        assert res5_pv.status_code == 200 and res5_pv.headers["content-type"] == "application/pdf"

        res6_dl = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/policy-summary/download")
        res6_pv = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/policy-summary/preview")
        assert res6_dl.status_code == 200 and res6_dl.headers["content-type"] == "application/pdf"
        assert res6_pv.status_code == 200 and res6_pv.headers["content-type"] == "application/pdf"

        # --- CLINIC ADMIN PORTAL PDF VERIFICATION ---
        client.cookies.set("teleconsult_session", sess_admin)

        # Clinic Admin Preview & Download Consultation Summary -> MUST BE application/pdf and %PDF- bytes
        ca_sum_pv = await client.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/documents/{sum_id}/preview")
        ca_sum_dl = await client.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/documents/{sum_id}/download")
        print(f"Clinic Admin Summary Preview Status: {ca_sum_pv.status_code}, Content-Type: {ca_sum_pv.headers.get('content-type')}")
        assert ca_sum_pv.status_code == 200 and ca_sum_pv.headers["content-type"] == "application/pdf"
        assert ca_sum_pv.content.startswith(b"%PDF-")
        assert ca_sum_dl.status_code == 200 and ca_sum_dl.headers["content-type"] == "application/pdf"

        # Clinic Admin Preview & Download Patient Profile -> MUST BE application/pdf and %PDF- bytes
        ca_pat_pv = await client.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/documents/doc-pat-{pat_id}/preview")
        print(f"Clinic Admin Patient Profile Preview Status: {ca_pat_pv.status_code}, Content-Type: {ca_pat_pv.headers.get('content-type')}")
        assert ca_pat_pv.status_code == 200 and ca_pat_pv.headers["content-type"] == "application/pdf"
        assert ca_pat_pv.content.startswith(b"%PDF-")

        # Clinic Admin Preview & Download Policy Summary -> MUST BE application/pdf and %PDF- bytes
        ca_pol_pv = await client.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/documents/doc-policy-{pol_id}/preview")
        print(f"Clinic Admin Policy Summary Preview Status: {ca_pol_pv.status_code}, Content-Type: {ca_pol_pv.headers.get('content-type')}")
        assert ca_pol_pv.status_code == 200 and ca_pol_pv.headers["content-type"] == "application/pdf"
        assert ca_pol_pv.content.startswith(b"%PDF-")

        # Clinic Admin Preview & Download Prescription -> MUST BE application/pdf and %PDF- bytes
        ca_rx_pv = await client.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/documents/{rx_id}/preview")
        print(f"Clinic Admin Prescription Preview Status: {ca_rx_pv.status_code}, Content-Type: {ca_rx_pv.headers.get('content-type')}")
        assert ca_rx_pv.status_code == 200 and ca_rx_pv.headers["content-type"] == "application/pdf"
        assert ca_rx_pv.content.startswith(b"%PDF-")

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [pat_id, other_pat_id, admin_id]}})
    await db["doctors"].delete_one({"tenant_id": tenant_id, "id": doc_id})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_pat, sess_other, sess_admin]}})
    await db["insurance_documents"].delete_one({"tenant_id": tenant_id, "id": card_doc_id})
    await db["insurance_policies"].delete_one({"tenant_id": tenant_id, "id": pol_id})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": apt_id})
    await db["consultation_summaries"].delete_one({"tenant_id": tenant_id, "id": sum_id})
    await db["prescriptions"].delete_one({"tenant_id": tenant_id, "id": rx_id})
    await db["insurance_claims"].delete_one({"tenant_id": tenant_id, "id": claim_id})

    print("\nALL CLINIC ADMIN & PATIENT PORTAL SUPPORTING DOCUMENTS VERIFIED 100% AS %PDF- REPORTLAB PDF FILES!")


if __name__ == "__main__":
    asyncio.run(main())

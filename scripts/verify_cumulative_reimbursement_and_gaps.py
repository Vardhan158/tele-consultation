"""Verification script for Cumulative Reimbursements, Duplicate Prevention, and Financial Module Auditing."""

import asyncio
import base64
from datetime import UTC, datetime, timedelta
import secrets

from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.modules.insurance.routes import _ensure_storage_dir
from teleconsult.services.payout_ledger import compute_verified_payout_ledger


async def main():
    await mongo_database.connect()
    if not mongo_database.enabled:
        print("Database not enabled")
        return

    db = mongo_database.database()
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)
    tenant_id = "00000000-0000-0000-0000-000000000001"

    admin_id = f"admin-cum-{sfx}"
    pat_id = f"pat-cum-{sfx}"
    doc_id = f"doc-cum-{sfx}"
    apt_id = f"apt-cum-{sfx}"
    claim_id = f"claim-cum-{sfx}"
    evidence_id = f"ev-cum-{sfx}"

    sess_admin = f"sess-admin-cum-{sfx}"

    # 1. Seed Users and Sessions
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin Cum {sfx}", "email": f"admincum-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient Cum {sfx}", "email": f"patcum-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["user_sessions"].insert_one({
        "id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now
    })

    # Seed Appointment
    await db["appointments"].insert_one({
        "id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()
    })

    # Seed Approved Claim (Approved Amount ₹500)
    await db["insurance_claims"].insert_one({
        "id": claim_id, "claim_reference": f"KC-CLM-CUM-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "patient_consented": True, "consent_status": "granted", "status": "approved", "status_label": "Approved", "approved_amount": "500.00", "approved_amount_paise": 50000, "fee_paise": 50000, "documents": [], "created_at": now.isoformat()
    })

    # Seed Supporting Evidence Document in storage with retrievable file content
    dummy_pdf_bytes = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF"
    dummy_b64 = base64.b64encode(dummy_pdf_bytes).decode("ascii")
    storage_dir = _ensure_storage_dir()
    storage_key = f"bank_receipt_{sfx}.pdf"
    (storage_dir / storage_key).write_bytes(dummy_pdf_bytes)

    await db["insurance_documents"].insert_one({
        "id": evidence_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "document_type": "reimbursement_evidence", "file_name": "bank_receipt.pdf", "content_type": "application/pdf", "storage_key": storage_key, "file_data_base64": dummy_b64, "size_bytes": len(dummy_pdf_bytes), "created_at": now.isoformat()
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_admin)

        # 1. First Reimbursement ₹300 -> MUST SUCCEED 200
        payload_1 = {
            "reimbursement_amount": "300.00",
            "payment_reference": f"BANK-REF-1-{sfx}",
            "reimbursement_date": now.strftime("%Y-%m-%d"),
            "supporting_evidence_id": evidence_id,
            "notes": "First partial reimbursement payout"
        }
        res_r1 = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/reimbursements", json=payload_1)
        print(f"1. First Reimbursement (₹300) Status: {res_r1.status_code}")
        assert res_r1.status_code == 200, res_r1.text
        assert res_r1.json()["reimbursement_status"] == "partially_reimbursed"

        # 2. Second Reimbursement ₹250 (300 + 250 = 550 > 500 approved limit) -> MUST REJECT 400
        payload_2 = {
            "reimbursement_amount": "250.00",
            "payment_reference": f"BANK-REF-2-{sfx}",
            "reimbursement_date": now.strftime("%Y-%m-%d"),
            "supporting_evidence_id": evidence_id,
            "notes": "Second reimbursement exceeding limit"
        }
        res_r2 = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/reimbursements", json=payload_2)
        print(f"2. Second Reimbursement (₹250 > ₹200 balance) Status: {res_r2.status_code}")
        assert res_r2.status_code == 400, res_r2.text
        assert "exceeds" in res_r2.text.lower() or "balance" in res_r2.text.lower()

        # 3. Duplicate Payment Reference Rejection -> MUST REJECT 409
        res_dup = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/reimbursements", json=payload_1)
        print(f"3. Duplicate Payment Reference Rejection Status: {res_dup.status_code}")
        assert res_dup.status_code == 409, res_dup.text

        # 4. Concurrent Reimbursements (Simultaneous ₹150 + ₹150 = ₹300 <= ₹200 balance)
        print("\nExecuting concurrent reimbursement requests...")
        req_a = client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/reimbursements", json={
            "reimbursement_amount": "150.00", "payment_reference": f"BANK-CONC-A-{sfx}", "reimbursement_date": now.strftime("%Y-%m-%d"), "supporting_evidence_id": evidence_id
        })
        req_b = client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/reimbursements", json={
            "reimbursement_amount": "150.00", "payment_reference": f"BANK-CONC-B-{sfx}", "reimbursement_date": now.strftime("%Y-%m-%d"), "supporting_evidence_id": evidence_id
        })

        res_a, res_b = await asyncio.gather(req_a, req_b)
        print(f"Concurrent Request A Status: {res_a.status_code}")
        print(f"Concurrent Request B Status: {res_b.status_code}")

        # Assert: Exactly 1 succeeds (200), and 1 fails (400) because 300 + 150 + 150 = 600 > 500!
        success_count = [res_a.status_code, res_b.status_code].count(200)
        rejected_count = [res_a.status_code, res_b.status_code].count(400)
        print(f"Concurrent Successes: {success_count}, Concurrent Rejections: {rejected_count}")
        assert success_count == 1 and rejected_count == 1

        # Database Assertions: Verify total recorded reimbursements in DB == ₹450 (300 + 150), which is <= ₹500!
        reimbs_db = await db["insurance_reimbursements"].find({"tenant_id": tenant_id, "claim_id": claim_id}).to_list(10)
        total_paise = sum(int(r["amount_paise"]) for r in reimbs_db)
        print(f"Database Assertion - Total Reimbursements Recorded in DB: ₹{total_paise / 100:.2f}")
        assert total_paise <= 50000, f"Total reimbursements ({total_paise} paise) MUST NOT exceed approved 50000 paise!"
        assert total_paise == 45000, f"Expected exactly ₹450.00 total reimbursed in DB, got ₹{total_paise / 100:.2f}"

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_id]}})
    await db["user_sessions"].delete_one({"tenant_id": tenant_id, "id": sess_admin})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": apt_id})
    await db["insurance_documents"].delete_one({"tenant_id": tenant_id, "id": evidence_id})
    await db["insurance_claims"].delete_one({"tenant_id": tenant_id, "id": claim_id})
    await db["insurance_reimbursements"].delete_many({"tenant_id": tenant_id, "claim_id": claim_id})
    if (storage_dir / storage_key).exists():
        (storage_dir / storage_key).unlink()

    print("\nALL CUMULATIVE REIMBURSEMENT, CONCURRENT LIMIT, AND DUPLICATE REJECTION TESTS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

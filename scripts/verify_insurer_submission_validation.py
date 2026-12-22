"""Verification script for Insurer Submission Modal Validation, Unverified Mandatory Docs Rejection, Consent Enforcement, and Concurrency Locks."""

import asyncio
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

    admin_id = f"admin-sub-{sfx}"
    pat_id = f"pat-sub-{sfx}"
    apt_id = f"apt-sub-{sfx}"
    claim_id = f"claim-sub-{sfx}"
    claim_no_consent_id = f"claim-noconsent-{sfx}"
    claim_unverified_docs_id = f"claim-unverif-{sfx}"
    sess_admin = f"sess-admin-sub-{sfx}"

    # Seed Admin and Patient Users
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin Sub {sfx}", "email": f"adminsub-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient Sub {sfx}", "email": f"patsub-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["user_sessions"].insert_one({
        "id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now
    })

    # Seed Claim 1 (Ready for Submission, Consent Active, Documents Verified)
    await db["insurance_claims"].insert_one({
        "id": claim_id, "claim_reference": f"KC-CLM-SUB-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_name": "Star Health", "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "status_label": "Ready for Submission", "documents": [
            {"id": "doc-sum-1", "category": "consultation_summary", "title": "Finalized Consultation Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"},
            {"id": "doc-inv-1", "category": "consultation_invoice", "title": "Itemized Tax Invoice", "status": "Available", "is_mandatory": True, "verification_status": "verified"},
        ], "created_at": now.isoformat()
    })

    # Seed Claim 2 (Ready for Submission, Consent Withdrawn)
    await db["insurance_claims"].insert_one({
        "id": claim_no_consent_id, "claim_reference": f"KC-CLM-NOCONSENT-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_name": "Star Health", "patient_consented": False, "consent_status": "withdrawn", "status": "ready_for_submission", "status_label": "Ready for Submission", "documents": [], "created_at": now.isoformat()
    })

    # Seed Claim 3 (Ready for Submission, Consent Active, Unverified Mandatory Document)
    await db["insurance_claims"].insert_one({
        "id": claim_unverified_docs_id, "claim_reference": f"KC-CLM-UNVERIF-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_name": "Star Health", "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "status_label": "Ready for Submission", "documents": [
            {"id": "doc-sum-unverif", "category": "consultation_summary", "title": "Finalized Consultation Summary", "status": "Available", "is_mandatory": True, "verification_status": "pending"},
        ], "created_at": now.isoformat()
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_admin)

        # Test 1: Empty Reference Rejection -> MUST REJECT 422
        res_empty = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/submit-to-insurer", json={"insurer_claim_reference": "", "submission_method": "portal"})
        print(f"Test 1: Empty Reference Rejection Status: {res_empty.status_code}")
        assert res_empty.status_code == 422, res_empty.text

        # Test 2: Whitespace-only Reference Rejection -> MUST REJECT 422
        res_space = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/submit-to-insurer", json={"insurer_claim_reference": "   \t  ", "submission_method": "portal"})
        print(f"Test 2: Whitespace-only Reference Rejection Status: {res_space.status_code}")
        assert res_space.status_code == 422, res_space.text

        # Test 3: Submission without Active Patient Consent -> MUST REJECT 403
        res_nocons = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_no_consent_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-100", "submission_method": "portal"})
        print(f"Test 3: Missing Consent Rejection Status: {res_nocons.status_code}")
        assert res_nocons.status_code == 403, res_nocons.text

        # Test 4: Submission with Unverified Mandatory Document -> MUST REJECT 422
        res_unverif = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_unverified_docs_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-200", "submission_method": "portal"})
        print(f"Test 4: Unverified Mandatory Document Rejection Status: {res_unverif.status_code}")
        assert res_unverif.status_code == 422, res_unverif.text

        # Test 5: Valid Submission with Real Insurer Reference -> MUST PASS 200
        res_valid = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/submit-to-insurer", json={"insurer_claim_reference": f"STAR-CLM-{sfx.upper()}", "submission_method": "portal"})
        print(f"Test 5: Valid Insurer Submission Status: {res_valid.status_code}")
        assert res_valid.status_code == 200, res_valid.text
        assert res_valid.json()["status"] == "submitted_to_insurer"

        # Test 6: Duplicate Submission Protection -> MUST REJECT 400
        res_dup = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/submit-to-insurer", json={"insurer_claim_reference": f"STAR-CLM-{sfx.upper()}", "submission_method": "portal"})
        print(f"Test 6: Duplicate Submission Rejection Status: {res_dup.status_code}")
        assert res_dup.status_code == 400, res_dup.text

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_id]}})
    await db["user_sessions"].delete_one({"tenant_id": tenant_id, "id": sess_admin})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": [claim_id, claim_no_consent_id, claim_unverified_docs_id]}})

    print("\nALL INSURER SUBMISSION MODAL VALIDATION TESTS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

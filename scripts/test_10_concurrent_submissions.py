"""10 Simultaneous Concurrency Test & Provider/Expiration Consent Enforcement Suite for Insurer Submissions."""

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

    admin_id = f"admin-conc-{sfx}"
    pat_id = f"pat-conc-{sfx}"
    apt_id = f"apt-conc-{sfx}"
    claim_id = f"claim-conc-{sfx}"
    claim_diff_provider_id = f"claim-diffprov-{sfx}"
    claim_expired_consent_id = f"claim-expcons-{sfx}"

    sess_admin = f"sess-admin-conc-{sfx}"

    # 1. Seed Admin and Patient Users
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin Conc {sfx}", "email": f"adminconc-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient Conc {sfx}", "email": f"patconc-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["user_sessions"].insert_one({
        "id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now
    })

    # Seed Consent Documents
    cons_valid_id = f"cons-valid-{sfx}"
    cons_expired_id = f"cons-expired-{sfx}"
    cons_diff_provider_id = f"cons-diffprov-{sfx}"

    await db["consents"].insert_many([
        {"id": cons_valid_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": apt_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
        {"id": cons_expired_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": apt_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now - timedelta(days=1)).isoformat(), "created_at": (now - timedelta(days=30)).isoformat()},
        {"id": cons_diff_provider_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": apt_id, "provider_id": "prov-hdfc", "provider_name": "HDFC ERGO", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
    ])

    # Seed Claims
    # Claim 1: Valid claim for 10 simultaneous submission requests test
    await db["insurance_claims"].insert_one({
        "id": claim_id, "claim_reference": f"KC-CLM-CONC-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_valid_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "status_label": "Ready for Submission", "documents": [
            {"id": "doc-sum-1", "category": "consultation_summary", "title": "Finalized Consultation Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"},
            {"id": "doc-inv-1", "category": "consultation_invoice", "title": "Itemized Tax Invoice", "status": "Available", "is_mandatory": True, "verification_status": "verified"},
        ], "created_at": now.isoformat()
    })

    # Claim 2: Different provider on claim (Star Health) than consent (HDFC ERGO)
    await db["insurance_claims"].insert_one({
        "id": claim_diff_provider_id, "claim_reference": f"KC-CLM-DIFFPROV-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_diff_provider_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "status_label": "Ready for Submission", "documents": [], "created_at": now.isoformat()
    })

    # Claim 3: Expired consent
    await db["insurance_claims"].insert_one({
        "id": claim_expired_consent_id, "claim_reference": f"KC-CLM-EXPCONS-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_expired_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "status_label": "Ready for Submission", "documents": [], "created_at": now.isoformat()
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_admin)

        # Condition 1: Different Insurer Provider Consent Rejection -> MUST REJECT 403
        res_diff = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_diff_provider_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-100", "submission_method": "portal"})
        print(f"Condition 1 (Provider Mismatch Consent Rejection): Status {res_diff.status_code}")
        assert res_diff.status_code == 403, res_diff.text
        assert "different insurer" in res_diff.text or "forbidden" in res_diff.text.lower()

        # Condition 2: Expired Consent Rejection -> MUST REJECT 403
        res_exp = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_expired_consent_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-200", "submission_method": "portal"})
        print(f"Condition 2 (Expired Consent Rejection): Status {res_exp.status_code}")
        assert res_exp.status_code == 403, res_exp.text
        assert "expired" in res_exp.text.lower()

        # Condition 3: 10 SIMULTANEOUS CONCURRENT SUBMISSION REQUESTS
        print("\nExecuting 10 simultaneous concurrent submission requests...")
        payload = {"insurer_claim_reference": f"STAR-CONC-{sfx.upper()}", "submission_method": "portal"}

        # Fire 10 concurrent requests at the exact same moment using asyncio.gather
        responses = await asyncio.gather(*[
            client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/submit-to-insurer", json=payload)
            for _ in range(10)
        ])

        status_codes = [r.status_code for r in responses]
        print(f"10 Concurrent Responses Status Codes: {status_codes}")

        success_count = status_codes.count(200)
        rejected_count = sum(1 for code in status_codes if code in {400, 409, 422})

        print(f"Success Count (200 OK): {success_count}")
        print(f"Rejected Count (400/409): {rejected_count}")

        # Assert: EXACTLY ONE SUCCESSFUL TRANSITION AND NINE REJECTIONS
        assert success_count == 1, f"Expected exactly 1 successful submission, got {success_count}"
        assert rejected_count == 9, f"Expected exactly 9 rejected requests, got {rejected_count}"

        # DB Assertions: Verify claim status is 'submitted_to_insurer' and timeline has 1 transmission entry
        updated_claim = await db["insurance_claims"].find_one({"tenant_id": tenant_id, "id": claim_id})
        assert updated_claim["status"] == "submitted_to_insurer"

        transmission_entries = [t for t in (updated_claim.get("timeline") or []) if t.get("stage") == "insurer_transmission"]
        print(f"Database Assertion - Timeline Transmission Entries Count: {len(transmission_entries)}")
        assert len(transmission_entries) == 1, f"Expected exactly 1 timeline transmission entry, got {len(transmission_entries)}"

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_id]}})
    await db["user_sessions"].delete_one({"tenant_id": tenant_id, "id": sess_admin})
    await db["consents"].delete_many({"tenant_id": tenant_id, "id": {"$in": [cons_valid_id, cons_expired_id, cons_diff_provider_id]}})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": [claim_id, claim_diff_provider_id, claim_expired_consent_id]}})

    print("\nALL 10 CONCURRENT SUBMISSIONS & REMAINING CONSENT ENFORCEMENT CONDITIONS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

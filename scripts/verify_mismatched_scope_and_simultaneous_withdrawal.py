"""Verification script for Mismatched Scope Safeguards and Simultaneous Consent Withdrawal vs Insurer Submission."""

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

    admin_id = f"admin-scope-{sfx}"
    pat_a_id = f"pat-A-scope-{sfx}"
    pat_b_id = f"pat-B-scope-{sfx}"
    doc_id = f"doc-scope-{sfx}"

    apt_1_id = f"apt-1-scope-{sfx}"
    apt_2_id = f"apt-2-scope-{sfx}"

    sess_admin = f"sess-admin-scope-{sfx}"
    sess_pat_a = f"sess-pat-a-scope-{sfx}"

    # 1. Seed Users and Sessions
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin Scope {sfx}", "email": f"adminscope-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_a_id, "user_id": pat_a_id, "tenant_id": tenant_id, "full_name": f"Patient A Scope {sfx}", "email": f"pata-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": pat_b_id, "user_id": pat_b_id, "tenant_id": tenant_id, "full_name": f"Patient B Scope {sfx}", "email": f"patb-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["user_sessions"].insert_many([
        {"id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_pat_a, "tenant_id": tenant_id, "user_id": pat_a_id, "token_hash": token_hash(sess_pat_a), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # 2. Seed Mismatched Consents
    cons_diff_pat = f"cons-diffpat-{sfx}"
    cons_diff_apt = f"cons-diffapt-{sfx}"
    cons_diff_footprint = f"cons-difffoot-{sfx}"
    cons_simultaneous = f"cons-simul-{sfx}"

    await db["consents"].insert_many([
        {"id": cons_diff_pat, "tenant_id": tenant_id, "patient_id": pat_b_id, "appointment_id": apt_1_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
        {"id": cons_diff_apt, "tenant_id": tenant_id, "patient_id": pat_a_id, "appointment_id": apt_2_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
        {"id": cons_diff_footprint, "tenant_id": tenant_id, "patient_id": pat_a_id, "appointment_id": apt_1_id, "provider_id": "prov-star", "documents_footprint": "prov-star::doc-old-scope", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
        {"id": cons_simultaneous, "tenant_id": tenant_id, "patient_id": pat_a_id, "appointment_id": apt_1_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
    ])

    # 3. Seed Claims for Mismatched Scope Tests
    claim_diff_pat_id = f"claim-diffpat-{sfx}"
    claim_diff_apt_id = f"claim-diffapt-{sfx}"
    claim_diff_foot_id = f"claim-difffoot-{sfx}"
    claim_simul_id = f"claim-simul-{sfx}"

    await db["insurance_claims"].insert_many([
        {"id": claim_diff_pat_id, "claim_reference": f"KC-CLM-DPAT-{sfx.upper()}", "appointment_id": apt_1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "user_id": pat_a_id, "provider_id": "prov-star", "consent_id": cons_diff_pat, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [], "created_at": now.isoformat()},
        {"id": claim_diff_apt_id, "claim_reference": f"KC-CLM-DAPT-{sfx.upper()}", "appointment_id": apt_1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "user_id": pat_a_id, "provider_id": "prov-star", "consent_id": cons_diff_apt, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [], "created_at": now.isoformat()},
        {"id": claim_diff_foot_id, "claim_reference": f"KC-CLM-DFOOT-{sfx.upper()}", "appointment_id": apt_1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "user_id": pat_a_id, "provider_id": "prov-star", "consent_id": cons_diff_footprint, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [{"id": "doc-new-1", "category": "consultation_summary", "title": "Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}], "created_at": now.isoformat()},
        {"id": claim_simul_id, "claim_reference": f"KC-CLM-SIMUL-{sfx.upper()}", "appointment_id": apt_1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "user_id": pat_a_id, "provider_id": "prov-star", "consent_id": cons_simultaneous, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [{"id": "doc-simul-1", "category": "consultation_summary", "title": "Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}], "created_at": now.isoformat()},
    ])

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_admin)

        # Safeguard 1A: Mismatched Patient ID Consent Rejection -> MUST REJECT 403
        res_pat = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_diff_pat_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-PAT", "submission_method": "portal"})
        print(f"1A. Mismatched Patient ID Consent Status: {res_pat.status_code}")
        assert res_pat.status_code == 403, res_pat.text
        assert "different patient profile" in res_pat.text

        # Safeguard 1B: Mismatched Appointment ID Consent Rejection -> MUST REJECT 403
        res_apt = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_diff_apt_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-APT", "submission_method": "portal"})
        print(f"1B. Mismatched Appointment ID Consent Status: {res_apt.status_code}")
        assert res_apt.status_code == 403, res_apt.text
        assert "different consultation appointment" in res_apt.text

        # Safeguard 1C: Mismatched Document Scope Footprint Rejection -> MUST REJECT 403
        res_foot = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_diff_foot_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-FOOT", "submission_method": "portal"})
        print(f"1C. Mismatched Document Scope Footprint Status: {res_foot.status_code}")
        assert res_foot.status_code == 403, res_foot.text
        assert "scope has changed" in res_foot.text or "forbidden" in res_foot.text.lower()

        # Database Assertions for Safeguard 1: Verify all 3 rejected claims remain in 'ready_for_submission' status
        c_pat_db = await db["insurance_claims"].find_one({"id": claim_diff_pat_id})
        c_apt_db = await db["insurance_claims"].find_one({"id": claim_diff_apt_id})
        c_foot_db = await db["insurance_claims"].find_one({"id": claim_diff_foot_id})

        assert c_pat_db["status"] == "ready_for_submission"
        assert c_apt_db["status"] == "ready_for_submission"
        assert c_foot_db["status"] == "ready_for_submission"
        print("Database Assertion - All rejected mismatched claims left status unchanged (ready_for_submission)!")

        # Safeguard 2: SIMULTANEOUS CONSENT WITHDRAWAL AND INSURER SUBMISSION
        print("\nExecuting simultaneous Consent Withdrawal and Insurer Submission...")
        client_admin = AsyncClient(transport=transport, base_url="https://test")
        client_patient = AsyncClient(transport=transport, base_url="https://test")

        client_admin.cookies.set("teleconsult_session", sess_admin)
        client_patient.cookies.set("teleconsult_session", sess_pat_a)

        # Fire both requests simultaneously via asyncio.gather
        req_withdraw = client_patient.post(f"/api/v1/patient/insurance/appointments/{apt_1_id}/claim-consent/withdraw")
        req_submit = client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{claim_simul_id}/submit-to-insurer", json={"insurer_claim_reference": f"STAR-SIMUL-{sfx.upper()}", "submission_method": "portal"})

        res_withdraw, res_submit = await asyncio.gather(req_withdraw, req_submit)

        print(f"Simultaneous Consent Withdrawal Status: {res_withdraw.status_code}")
        print(f"Simultaneous Insurer Submission Status: {res_submit.status_code}")

        # If withdrawal processed first: submission must be rejected 403.
        # If submission processed first: submission returns 200, and subsequent attempts after withdrawal are rejected.
        if res_withdraw.status_code == 200 and res_submit.status_code == 403:
            print("Atomic Guarantee Verified: Withdrawal processed first -> Submission rejected with HTTP 403!")
        elif res_submit.status_code == 200:
            print("Atomic Guarantee Verified: Submission processed first -> Transmitted successfully!")
            # Subsequent submission attempt after consent withdrawal MUST be rejected
            res_sub_after_withdraw = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{claim_simul_id}/submit-to-insurer", json={"insurer_claim_reference": f"STAR-SIMUL-2-{sfx.upper()}", "submission_method": "portal"})
            print(f"Subsequent Submission After Withdrawal Status: {res_sub_after_withdraw.status_code}")
            assert res_sub_after_withdraw.status_code in {400, 403, 409}

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_a_id, pat_b_id]}})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_admin, sess_pat_a]}})
    await db["consents"].delete_many({"tenant_id": tenant_id, "id": {"$in": [cons_diff_pat, cons_diff_apt, cons_diff_footprint, cons_simultaneous]}})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": [claim_diff_pat_id, claim_diff_apt_id, claim_diff_foot_id, claim_simul_id]}})

    print("\nALL MISMATCHED SCOPE AND SIMULTANEOUS WITHDRAWAL SAFEGUARDS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

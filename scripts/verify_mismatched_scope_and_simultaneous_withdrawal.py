"""Verification script for Mismatched Scope Safeguards and Dual Execution Orders for Consent Withdrawal & Insurer Submission."""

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
    apt_order1_id = f"apt-ord1-{sfx}"
    apt_order2_id = f"apt-ord2-{sfx}"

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

    # Seed Appointments into db["appointments"] with distinct start times
    await db["appointments"].insert_many([
        {"id": apt_1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=5)).isoformat(), "ends_at": (now - timedelta(hours=4)).isoformat(), "created_at": now.isoformat()},
        {"id": apt_2_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=4)).isoformat(), "ends_at": (now - timedelta(hours=3)).isoformat(), "created_at": now.isoformat()},
        {"id": apt_order1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=3)).isoformat(), "ends_at": (now - timedelta(hours=2)).isoformat(), "created_at": now.isoformat()},
        {"id": apt_order2_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()},
    ])

    # 2. Seed Mismatched & Order-Specific Consents
    cons_diff_pat = f"cons-diffpat-{sfx}"
    cons_diff_apt = f"cons-diffapt-{sfx}"
    cons_diff_footprint = f"cons-difffoot-{sfx}"
    cons_order1 = f"cons-ord1-{sfx}"
    cons_order2 = f"cons-ord2-{sfx}"

    await db["consents"].insert_many([
        {"id": cons_diff_pat, "tenant_id": tenant_id, "patient_id": pat_b_id, "appointment_id": apt_1_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
        {"id": cons_diff_apt, "tenant_id": tenant_id, "patient_id": pat_a_id, "appointment_id": apt_2_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
        {"id": cons_diff_footprint, "tenant_id": tenant_id, "patient_id": pat_a_id, "appointment_id": apt_1_id, "provider_id": "prov-star", "documents_footprint": "prov-star::doc-old-scope", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
        {"id": cons_order1, "tenant_id": tenant_id, "patient_id": pat_a_id, "appointment_id": apt_order1_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
        {"id": cons_order2, "tenant_id": tenant_id, "patient_id": pat_a_id, "appointment_id": apt_order2_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
    ])

    # 3. Seed Claims for Mismatched Scope and Order-Specific Tests
    claim_diff_pat_id = f"claim-diffpat-{sfx}"
    claim_diff_apt_id = f"claim-diffapt-{sfx}"
    claim_diff_foot_id = f"claim-difffoot-{sfx}"
    claim_order1_id = f"claim-ord1-{sfx}"
    claim_order2_id = f"claim-ord2-{sfx}"

    await db["insurance_claims"].insert_many([
        {"id": claim_diff_pat_id, "claim_reference": f"KC-CLM-DPAT-{sfx.upper()}", "appointment_id": apt_1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "user_id": pat_a_id, "provider_id": "prov-star", "consent_id": cons_diff_pat, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [], "created_at": now.isoformat()},
        {"id": claim_diff_apt_id, "claim_reference": f"KC-CLM-DAPT-{sfx.upper()}", "appointment_id": apt_1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "user_id": pat_a_id, "provider_id": "prov-star", "consent_id": cons_diff_apt, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [], "created_at": now.isoformat()},
        {"id": claim_diff_foot_id, "claim_reference": f"KC-CLM-DFOOT-{sfx.upper()}", "appointment_id": apt_1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "user_id": pat_a_id, "provider_id": "prov-star", "consent_id": cons_diff_footprint, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [{"id": "doc-new-1", "category": "consultation_summary", "title": "Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}], "created_at": now.isoformat()},
        {"id": claim_order1_id, "claim_reference": f"KC-CLM-ORD1-{sfx.upper()}", "appointment_id": apt_order1_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "user_id": pat_a_id, "provider_id": "prov-star", "consent_id": cons_order1, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [{"id": "doc-ord1-1", "category": "consultation_summary", "title": "Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}], "created_at": now.isoformat()},
        {"id": claim_order2_id, "claim_reference": f"KC-CLM-ORD2-{sfx.upper()}", "appointment_id": apt_order2_id, "tenant_id": tenant_id, "patient_id": pat_a_id, "user_id": pat_a_id, "provider_id": "prov-star", "consent_id": cons_order2, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [{"id": "doc-ord2-1", "category": "consultation_summary", "title": "Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}], "created_at": now.isoformat()},
    ])

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        # Client sessions
        client_admin = AsyncClient(transport=transport, base_url="https://test")
        client_patient = AsyncClient(transport=transport, base_url="https://test")

        client_admin.cookies.set("teleconsult_session", sess_admin)
        client_patient.cookies.set("teleconsult_session", sess_pat_a)

        # --- SAFEGUARD 1: INDEPENDENT MISMATCHED SCOPE TESTS ---
        res_pat = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{claim_diff_pat_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-PAT", "submission_method": "portal"})
        print(f"1A. Mismatched Patient ID Consent Status: {res_pat.status_code}")
        assert res_pat.status_code == 403, res_pat.text
        assert "different patient profile" in res_pat.text

        res_apt = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{claim_diff_apt_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-APT", "submission_method": "portal"})
        print(f"1B. Mismatched Appointment ID Consent Status: {res_apt.status_code}")
        assert res_apt.status_code == 403, res_apt.text
        assert "different consultation appointment" in res_apt.text

        res_foot = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{claim_diff_foot_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-FOOT", "submission_method": "portal"})
        print(f"1C. Mismatched Document Scope Footprint Status: {res_foot.status_code}")
        assert res_foot.status_code == 403, res_foot.text
        assert "scope has changed" in res_foot.text or "forbidden" in res_foot.text.lower()

        # Database Assertions for Safeguard 1: Verify all 3 rejected claims remain in 'ready_for_submission' status with 0 timeline transmission entries
        c_pat_db = await db["insurance_claims"].find_one({"id": claim_diff_pat_id})
        c_apt_db = await db["insurance_claims"].find_one({"id": claim_diff_apt_id})
        c_foot_db = await db["insurance_claims"].find_one({"id": claim_diff_foot_id})

        assert c_pat_db["status"] == "ready_for_submission"
        assert c_apt_db["status"] == "ready_for_submission"
        assert c_foot_db["status"] == "ready_for_submission"

        assert len([t for t in (c_pat_db.get("timeline") or []) if t.get("stage") == "insurer_transmission"]) == 0
        assert len([t for t in (c_apt_db.get("timeline") or []) if t.get("stage") == "insurer_transmission"]) == 0
        assert len([t for t in (c_foot_db.get("timeline") or []) if t.get("stage") == "insurer_transmission"]) == 0
        print("Database Assertions - Mismatched scope rejections left claim status 'ready_for_submission' and 0 timeline transmission entries!")

        # --- EXECUTION ORDER 1: WITHDRAWAL COMPLETED BEFORE SUBMISSION ---
        print("\n--- Execution Order 1: Withdrawal completed BEFORE Submission ---")
        # Step 1: Patient withdraws consent first -> MUST PASS 200
        res_w1 = await client_patient.post(f"/api/v1/patient/insurance/appointments/{apt_order1_id}/claim-consent/withdraw")
        print(f"Order 1 Step 1 (Consent Withdrawal): Status {res_w1.status_code}")
        assert res_w1.status_code == 200, res_w1.text

        # Step 2: Clinic Admin attempts submission -> MUST REJECT 403
        res_s1 = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{claim_order1_id}/submit-to-insurer", json={"insurer_claim_reference": f"STAR-ORD1-{sfx.upper()}", "submission_method": "portal"})
        print(f"Order 1 Step 2 (Insurer Submission After Withdrawal): Status {res_s1.status_code}")
        assert res_s1.status_code == 403, res_s1.text

        # Database Assertions for Order 1
        claim_ord1_db = await db["insurance_claims"].find_one({"id": claim_order1_id})
        assert claim_ord1_db["status"] == "ready_for_submission"
        assert claim_ord1_db["consent_status"] == "withdrawn"
        assert claim_ord1_db["patient_consented"] is False
        assert len([t for t in (claim_ord1_db.get("timeline") or []) if t.get("stage") == "insurer_transmission"]) == 0
        print("Order 1 DB Assertion: Claim status remains 'ready_for_submission', consent_status 'withdrawn', 0 transmission entries!")

        # --- EXECUTION ORDER 2: SUBMISSION COMPLETED BEFORE WITHDRAWAL ---
        print("\n--- Execution Order 2: Submission completed BEFORE Withdrawal ---")
        # Step 1: Clinic Admin submits claim first -> MUST PASS 200
        res_s2 = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{claim_order2_id}/submit-to-insurer", json={"insurer_claim_reference": f"STAR-ORD2-{sfx.upper()}", "submission_method": "portal"})
        print(f"Order 2 Step 1 (Insurer Submission): Status {res_s2.status_code}")
        assert res_s2.status_code == 200, res_s2.text

        # Step 2: Patient subsequently withdraws consent -> MUST PASS 200
        res_w2 = await client_patient.post(f"/api/v1/patient/insurance/appointments/{apt_order2_id}/claim-consent/withdraw")
        print(f"Order 2 Step 2 (Consent Withdrawal After Submission): Status {res_w2.status_code}")
        assert res_w2.status_code == 200, res_w2.text

        # Step 3: Verify document preview/download or subsequent re-submission attempt is rejected 403
        res_s2_again = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{claim_order2_id}/submit-to-insurer", json={"insurer_claim_reference": f"STAR-ORD2-RE-{sfx.upper()}", "submission_method": "portal"})
        print(f"Order 2 Step 3 (Re-submission After Withdrawal): Status {res_s2_again.status_code}")
        assert res_s2_again.status_code in {400, 403, 409}

        # Database Assertions for Order 2
        claim_ord2_db = await db["insurance_claims"].find_one({"id": claim_order2_id})
        assert claim_ord2_db["status"] == "submitted_to_insurer"
        assert claim_ord2_db["consent_status"] == "withdrawn"
        assert claim_ord2_db["patient_consented"] is False

        hist_transmission = [t for t in (claim_ord2_db.get("timeline") or []) if t.get("stage") == "insurer_transmission"]
        assert len(hist_transmission) == 1
        print("Order 2 DB Assertion: Claim status 'submitted_to_insurer', consent 'withdrawn', historical timeline transmission entry preserved!")

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_a_id, pat_b_id]}})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_admin, sess_pat_a]}})
    await db["appointments"].delete_many({"tenant_id": tenant_id, "id": {"$in": [apt_1_id, apt_2_id, apt_order1_id, apt_order2_id]}})
    await db["consents"].delete_many({"tenant_id": tenant_id, "id": {"$in": [cons_diff_pat, cons_diff_apt, cons_diff_footprint, cons_order1, cons_order2]}})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": [claim_diff_pat_id, claim_diff_apt_id, claim_diff_foot_id, claim_order1_id, claim_order2_id]}})

    print("\nALL CONSENT WITHDRAWAL AND SUBMISSION SAFEGUARDS VERIFIED 100% ACROSS BOTH EXECUTION ORDERS!")


if __name__ == "__main__":
    asyncio.run(main())

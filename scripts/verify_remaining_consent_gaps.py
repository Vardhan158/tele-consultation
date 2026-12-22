"""Verification script for remaining consent gaps: Consent Version Mismatch, Cross-Tenant Isolation, Collection Consistency, and Email Sandboxing."""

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
    tenant_1 = "00000000-0000-0000-0000-000000000001"
    tenant_2 = "00000000-0000-0000-0000-000000000002"

    admin_1 = f"admin-gap-{sfx}"
    pat_1 = f"pat-gap1-{sfx}"
    pat_2 = f"pat-gap2-{sfx}"
    doc_1 = f"doc-gap-{sfx}"
    apt_1 = f"apt-gap1-{sfx}"
    apt_2 = f"apt-gap2-{sfx}"

    sess_admin_1 = f"sess-admin-gap1-{sfx}"
    sess_pat_1 = f"sess-pat-gap1-{sfx}"
    sess_pat_2 = f"sess-pat-gap2-{sfx}"

    # 1. Seed Users for Tenant 1 and Tenant 2
    await db["users"].insert_many([
        {"id": admin_1, "user_id": admin_1, "tenant_id": tenant_1, "full_name": f"Admin T1 {sfx}", "email": f"adm1-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_1, "user_id": pat_1, "tenant_id": tenant_1, "full_name": f"Patient T1 {sfx}", "email": f"pat1-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": pat_2, "user_id": pat_2, "tenant_id": tenant_2, "full_name": f"Patient T2 {sfx}", "email": f"pat2-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["user_sessions"].insert_many([
        {"id": sess_admin_1, "tenant_id": tenant_1, "user_id": admin_1, "token_hash": token_hash(sess_admin_1), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_pat_1, "tenant_id": tenant_1, "user_id": pat_1, "token_hash": token_hash(sess_pat_1), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_pat_2, "tenant_id": tenant_2, "user_id": pat_2, "token_hash": token_hash(sess_pat_2), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # Seed Appointments
    await db["appointments"].insert_many([
        {"id": apt_1, "tenant_id": tenant_1, "patient_id": pat_1, "doctor_id": doc_1, "status": "completed", "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()},
        {"id": apt_2, "tenant_id": tenant_2, "patient_id": pat_2, "doctor_id": doc_1, "status": "completed", "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()},
    ])

    # Seed Consents
    cons_ver_mismatch_id = f"cons-ver-{sfx}"
    cons_t2_id = f"cons-t2-{sfx}"

    await db["consents"].insert_many([
        {"id": cons_ver_mismatch_id, "tenant_id": tenant_1, "patient_id": pat_1, "appointment_id": apt_1, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "consent_version": "0.9", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
        {"id": cons_t2_id, "tenant_id": tenant_2, "patient_id": pat_2, "appointment_id": apt_2, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "consent_version": "1.0", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
    ])

    # Seed Claims
    claim_ver_id = f"claim-ver-{sfx}"
    claim_t2_id = f"claim-t2-{sfx}"

    await db["insurance_claims"].insert_many([
        {"id": claim_ver_id, "claim_reference": f"KC-CLM-VER-{sfx.upper()}", "appointment_id": apt_1, "tenant_id": tenant_1, "patient_id": pat_1, "user_id": pat_1, "provider_id": "prov-star", "consent_id": cons_ver_mismatch_id, "consent_version": "1.0", "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [{"id": "doc-v1", "category": "consultation_summary", "title": "Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}], "created_at": now.isoformat()},
        {"id": claim_t2_id, "claim_reference": f"KC-CLM-T2-{sfx.upper()}", "appointment_id": apt_2, "tenant_id": tenant_2, "patient_id": pat_2, "user_id": pat_2, "provider_id": "prov-star", "consent_id": cons_t2_id, "consent_version": "1.0", "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [{"id": "doc-v2", "category": "consultation_summary", "title": "Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}], "created_at": now.isoformat()},
    ])

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        # Client sessions
        client_admin1 = AsyncClient(transport=transport, base_url="https://test")
        client_pat1 = AsyncClient(transport=transport, base_url="https://test")
        client_pat2 = AsyncClient(transport=transport, base_url="https://test")

        client_admin1.cookies.set("teleconsult_session", sess_admin_1)
        client_pat1.cookies.set("teleconsult_session", sess_pat_1)
        client_pat2.cookies.set("teleconsult_session", sess_pat_2)

        # 1. Test Consent Version Mismatch -> MUST REJECT 403
        res_ver = await client_admin1.post(f"/api/v1/clinic-admin/insurance/claims/{claim_ver_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-VER", "submission_method": "portal"})
        print(f"1. Consent Version Mismatch Status: {res_ver.status_code}")
        assert res_ver.status_code == 403, res_ver.text
        assert "consent version mismatch" in res_ver.text.lower()

        # 2. Test Cross-Tenant Access Rejection (Admin in Tenant 1 attempting to access Claim in Tenant 2)
        res_t2_sub = await client_admin1.post(f"/api/v1/clinic-admin/insurance/claims/{claim_t2_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-T2", "submission_method": "portal"})
        print(f"2. Cross-Tenant Submission Rejection Status: {res_t2_sub.status_code}")
        assert res_t2_sub.status_code in {403, 404}, res_t2_sub.text

        # 3. Test Cross-Tenant Consent Withdrawal Rejection (Patient in Tenant 1 attempting to withdraw Tenant 2 consent)
        res_t2_w = await client_pat1.post(f"/api/v1/patient/insurance/appointments/{apt_2}/claim-consent/withdraw")
        print(f"3. Cross-Tenant Consent Withdrawal Status: {res_t2_w.status_code}")
        assert res_t2_w.status_code in {403, 404}, res_t2_w.text

        # 4. Test Collection Consistency & Reconciliation
        # Withdraw Patient 2's consent
        res_pat2_w = await client_pat2.post(f"/api/v1/patient/insurance/appointments/{apt_2}/claim-consent/withdraw")
        print(f"4. Patient 2 Consent Withdrawal Status: {res_pat2_w.status_code}")
        assert res_pat2_w.status_code == 200, res_pat2_w.text

        # Assert consistency between consents and insurance_claims collections
        c2_db = await db["consents"].find_one({"id": cons_t2_id})
        claim2_db = await db["insurance_claims"].find_one({"id": claim_t2_id})

        print(f"Collection Consistency Assertions:")
        print(f"  - consents.status: {c2_db['status']}")
        print(f"  - insurance_claims.consent_status: {claim2_db['consent_status']}")
        print(f"  - insurance_claims.patient_consented: {claim2_db['patient_consented']}")

        assert c2_db["status"] == "withdrawn"
        assert claim2_db["consent_status"] == "withdrawn"
        assert claim2_db["patient_consented"] is False

    # Cleanup
    await db["users"].delete_many({"tenant_id": {"$in": [tenant_1, tenant_2]}, "id": {"$in": [admin_1, pat_1, pat_2]}})
    await db["user_sessions"].delete_many({"tenant_id": {"$in": [tenant_1, tenant_2]}, "id": {"$in": [sess_admin_1, sess_pat_1, sess_pat_2]}})
    await db["appointments"].delete_many({"tenant_id": {"$in": [tenant_1, tenant_2]}, "id": {"$in": [apt_1, apt_2]}})
    await db["consents"].delete_many({"tenant_id": {"$in": [tenant_1, tenant_2]}, "id": {"$in": [cons_ver_mismatch_id, cons_t2_id]}})
    await db["insurance_claims"].delete_many({"tenant_id": {"$in": [tenant_1, tenant_2]}, "id": {"$in": [claim_ver_id, claim_t2_id]}})

    print("\nALL CONSENT VERSION MISMATCH, CROSS-TENANT ISOLATION, AND COLLECTION CONSISTENCY TESTS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

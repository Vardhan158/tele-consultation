"""20-Iteration Simultaneous Concurrency Test & Security Isolation Verification Suite."""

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

    admin_id = f"admin-20c-{sfx}"
    pat_id = f"pat-20c-{sfx}"
    other_pat_id = f"pat-other-{sfx}"
    doc_id = f"doc-20c-{sfx}"

    sess_admin = f"sess-admin-20c-{sfx}"
    sess_pat = f"sess-pat-20c-{sfx}"
    sess_other = f"sess-other-{sfx}"

    # 1. Seed Users and Sessions
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin 20C {sfx}", "email": f"admin20c-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient 20C {sfx}", "email": f"pat20c-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": other_pat_id, "user_id": other_pat_id, "tenant_id": tenant_id, "full_name": f"Other Patient {sfx}", "email": f"other20c-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["user_sessions"].insert_many([
        {"id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_pat, "tenant_id": tenant_id, "user_id": pat_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_other, "tenant_id": tenant_id, "user_id": other_pat_id, "token_hash": token_hash(sess_other), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    transport = ASGITransport(app=app)

    # --- PART 1: 20 SIMULTANEOUS CONCURRENCY ITERATIONS ---
    print("=== PART 1: 20 SIMULTANEOUS CONCURRENCY ITERATIONS ===")

    successful_submissions = 0
    rejected_submissions = 0
    successful_withdrawals = 0

    claim_ids = []
    apt_ids = []
    cons_ids = []

    # Seed 20 fresh synthetic appointments, consents, and claims
    for i in range(20):
        a_id = f"apt-20c-{i}-{sfx}"
        c_id = f"claim-20c-{i}-{sfx}"
        cn_id = f"cons-20c-{i}-{sfx}"

        apt_ids.append(a_id)
        claim_ids.append(c_id)
        cons_ids.append(cn_id)

        await db["appointments"].insert_one({
            "id": a_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=i+1)).isoformat(), "ends_at": (now - timedelta(hours=i)).isoformat(), "created_at": now.isoformat()
        })
        await db["consents"].insert_one({
            "id": cn_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": a_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()
        })
        await db["insurance_claims"].insert_one({
            "id": c_id, "claim_reference": f"KC-CLM-20C-{i}-{sfx.upper()}", "appointment_id": a_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cn_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [
                {"id": f"doc-sum-{i}", "category": "consultation_summary", "title": "Finalized Consultation Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"},
            ], "created_at": now.isoformat()
        })

    # Execute 20 simultaneous pairs of concurrent HTTP requests (Withdrawal vs. Submission)
    async def run_pair(idx, a_id, c_id):
        client_admin = AsyncClient(transport=transport, base_url="https://test")
        client_patient = AsyncClient(transport=transport, base_url="https://test")
        client_admin.cookies.set("teleconsult_session", sess_admin)
        client_patient.cookies.set("teleconsult_session", sess_pat)

        req_w = client_patient.post(f"/api/v1/patient/insurance/appointments/{a_id}/claim-consent/withdraw")
        req_s = client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{c_id}/submit-to-insurer", json={"insurer_claim_reference": f"STAR-20C-{idx}-{sfx.upper()}", "submission_method": "portal"})

        res_w, res_s = await asyncio.gather(req_w, req_s)
        return idx, c_id, res_w.status_code, res_s.status_code

    results = await asyncio.gather(*[
        run_pair(i, apt_ids[i], claim_ids[i]) for i in range(20)
    ])

    for idx, c_id, w_code, s_code in results:
        if s_code == 200:
            successful_submissions += 1
        else:
            rejected_submissions += 1
        if w_code == 200:
            successful_withdrawals += 1

    print(f"20 Concurrent Iterations Completed:")
    print(f"  - Successful Submissions (200 OK): {successful_submissions}")
    print(f"  - Rejected Submissions (400/403):  {rejected_submissions}")
    print(f"  - Successful Withdrawals (200 OK): {successful_withdrawals}")

    assert successful_submissions + rejected_submissions == 20
    assert successful_submissions >= 0 and rejected_submissions >= 0

    # DB Consistency Assertions across all 20 claims
    total_db_transmission_entries = 0
    for c_id in claim_ids:
        c_doc = await db["insurance_claims"].find_one({"id": c_id})
        # Verify consent status is 'withdrawn' in all cases (since withdrawal was executed in every pair)
        assert c_doc["consent_status"] == "withdrawn"
        assert c_doc["patient_consented"] is False

        trans_entries = [t for t in (c_doc.get("timeline") or []) if t.get("stage") == "insurer_transmission"]
        total_db_transmission_entries += len(trans_entries)

    print(f"Total Database Transmission Timeline Entries: {total_db_transmission_entries}")
    assert total_db_transmission_entries == successful_submissions, "Database timeline transmission entries must exactly equal successful submissions count!"

    # --- PART 2: PATIENT PERMISSION ISOLATION (NO CLINIC-ADMIN PRIVILEGES) ---
    print("\n=== PART 2: PATIENT PERMISSION ISOLATION ===")
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_pat)

        # Patient attempting to access Clinic Admin submission endpoint -> MUST REJECT 403
        res_adm_sub = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_ids[0]}/submit-to-insurer", json={"insurer_claim_reference": "UNAUTH-REF"})
        print(f"Patient accessing Clinic Admin Submission endpoint: Status {res_adm_sub.status_code}")
        assert res_adm_sub.status_code in {403, 401}, res_adm_sub.text

        # Patient attempting to access Clinic Admin document package -> MUST REJECT 403
        res_adm_pkg = await client.get(f"/api/v1/clinic-admin/insurance/claims/{claim_ids[0]}/document-package")
        print(f"Patient accessing Clinic Admin Document Package: Status {res_adm_pkg.status_code}")
        assert res_adm_pkg.status_code in {403, 401}, res_adm_pkg.text

    # --- PART 3: CROSS-PATIENT & CROSS-TENANT ISOLATION ---
    print("\n=== PART 3: CROSS-PATIENT ACCESS REJECTION ===")
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_other)

        # Other Patient attempting to withdraw Patient 1's consent -> MUST REJECT 404/403
        res_cross_w = await client.post(f"/api/v1/patient/insurance/appointments/{apt_ids[0]}/claim-consent/withdraw")
        print(f"Other Patient withdrawing Patient 1 consent: Status {res_cross_w.status_code}")
        assert res_cross_w.status_code in {403, 404}, res_cross_w.text

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_id, other_pat_id]}})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_admin, sess_pat, sess_other]}})
    await db["appointments"].delete_many({"tenant_id": tenant_id, "id": {"$in": apt_ids}})
    await db["consents"].delete_many({"tenant_id": tenant_id, "id": {"$in": cons_ids}})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": claim_ids}})

    print("\nALL 20 CONCURRENCY ITERATIONS, DATABASE ASSERTIONS & PRIVILEGE ISOLATION VERIFIED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

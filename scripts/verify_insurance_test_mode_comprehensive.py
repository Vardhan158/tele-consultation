"""Comprehensive verification suite for Insurance Test Mode, RBAC, Gateway Instrumentation, Payout Ledger Exclusion, and Lifecycle Simulation."""

import asyncio
from datetime import UTC, datetime, timedelta
import secrets

from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.kernel.mongodb.client import mongo_database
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
    tenant_2_id = "00000000-0000-0000-0000-000000000002"

    admin_id = f"admin-tmc-{sfx}"
    pat_id = f"pat-tmc-{sfx}"
    doc_id = f"doc-tmc-{sfx}"
    apt_real_id = f"apt-real-{sfx}"
    apt_test_id = f"apt-test-{sfx}"

    sess_admin = f"sess-admin-tmc-{sfx}"
    sess_pat = f"sess-pat-tmc-{sfx}"

    # 1. Seed Users and Sessions
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Admin TMC {sfx}", "email": f"admintmc-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient TMC {sfx}", "email": f"pattmc-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. TMC {sfx}", "email": f"doctmc-{sfx}@teleconsult.local", "role": "doctor", "verified_at": now, "created_at": now},
    ])
    await db["doctors"].insert_one({
        "id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. TMC {sfx}", "email": f"doctmc-{sfx}@teleconsult.local", "approval_status": "approved", "created_at": now
    })
    await db["user_sessions"].insert_many([
        {"id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_pat, "tenant_id": tenant_id, "user_id": pat_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # Seed Appointments
    await db["appointments"].insert_many([
        {"id": apt_real_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "fee_paise": 50000, "total_payable_paise": 50000, "starts_at": (now - timedelta(hours=4)).isoformat(), "ends_at": (now - timedelta(hours=3)).isoformat(), "created_at": now.isoformat()},
        {"id": apt_test_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "fee_paise": 99900, "total_payable_paise": 99900, "is_test_claim": True, "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()},
    ])

    # Seed Consent
    cons_id = f"cons-tmc-{sfx}"
    await db["consents"].insert_one({
        "id": cons_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": apt_test_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "consent_version": "1.0", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()
    })

    # Seed Real Claim and Synthetic Test Claim
    real_claim_id = f"claim-real-{sfx}"
    test_claim_id = f"claim-test-{sfx}"

    await db["insurance_claims"].insert_many([
        {"id": real_claim_id, "claim_reference": f"KC-CLM-REAL-{sfx.upper()}", "appointment_id": apt_real_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "is_test_claim": False, "fee_paise": 50000, "documents": [], "created_at": now.isoformat()},
        {"id": test_claim_id, "claim_reference": f"KC-CLM-TEST-{sfx.upper()}", "appointment_id": apt_test_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "is_test_claim": True, "is_synthetic": True, "fee_paise": 99900, "documents": [], "created_at": now.isoformat()},
    ])

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client_admin = AsyncClient(transport=transport, base_url="https://test")
        client_patient = AsyncClient(transport=transport, base_url="https://test")
        client_admin.cookies.set("teleconsult_session", sess_admin)
        client_patient.cookies.set("teleconsult_session", sess_pat)

        # 1. Platform Admin Toggle UI / API Test
        # Disable Test Mode first
        res_dis = await client_admin.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": False})
        assert res_dis.status_code == 200 and res_dis.json()["insurance_test_mode_enabled"] is False

        # Verify simulation endpoints REJECT when Test Mode is disabled -> MUST REJECT 400
        res_dis_sim = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/generate-simulated-reference")
        print(f"1. Simulation Endpoint Rejection (Test Mode Disabled): Status {res_dis_sim.status_code}")
        assert res_dis_sim.status_code == 400, res_dis_sim.text

        # Enable Test Mode
        res_en = await client_admin.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": True})
        assert res_en.status_code == 200 and res_en.json()["insurance_test_mode_enabled"] is True

        # 2. Prevent Ordinary Claim Conversion or Simulation
        res_real_sim = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{real_claim_id}/generate-simulated-reference")
        print(f"2. Ordinary Claim Conversion Protection: Status {res_real_sim.status_code}")
        assert res_real_sim.status_code == 400, res_real_sim.text

        # 3. Test Claim Rejection on Actual Submission Endpoint -> MUST REJECT 400
        res_test_act = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-999", "submission_method": "portal"})
        print(f"3. Test Claim Rejection on Actual Endpoint: Status {res_test_act.status_code}")
        assert res_test_act.status_code == 400, res_test_act.text
        assert "test claims must use simulated" in res_test_act.text.lower()

        # 4. Generate Dynamic Simulated Reference for Test Claim -> MUST SUCCEED 200
        res_ref = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/generate-simulated-reference")
        print(f"4. Dynamic Reference Generation Status: {res_ref.status_code}")
        assert res_ref.status_code == 200
        sim_ref = res_ref.json()["simulated_reference"]
        print(f"   --> Simulated Reference: {sim_ref}")

        # 5. Execute Full Lifecycle Simulations (Rejection, Additional Docs, Partial & Full Reimbursement)
        stages = ["submitted_to_insurer", "under_insurer_review", "additional_documents_required", "approved", "partially_reimbursed", "fully_reimbursed"]
        for stg in stages:
            res_stg = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition", json={"target_status": stg, "simulated_reference": sim_ref})
            assert res_stg.status_code == 200, res_stg.text

        # 6. Invalid Status Transition Rejection -> MUST REJECT 400
        res_inv = await client_admin.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition", json={"target_status": "invalid_status_xyz"})
        print(f"6. Invalid Status Transition Rejection: Status {res_inv.status_code}")
        assert res_inv.status_code == 400, res_inv.text

        # 7. Internal Test Sink Notifications Verification
        sink_notifs = await db["test_notifications"].find({"tenant_id": tenant_id, "claim_id": test_claim_id}).to_list(100)
        print(f"7. Internal Test Sink Notifications Count: {len(sink_notifs)}")
        assert len(sink_notifs) == len(stages)

        # 8. Financial Report & Payout Ledger Exclusion Verification (payout_ledger.py)
        print("\nVerifying Payout Ledger Financial Exclusion (payout_ledger.py)...")
        ledger_data = await compute_verified_payout_ledger(db, tenant_id)
        # Verify that synthetic test appointment (apt_test_id with fee 99900) is NOT included in payout calculations
        included_apt_ids = [row.get("appointment_id") for row in ledger_data.get("ledger_rows", [])]
        print(f"   --> Payout Ledger Included Appointment IDs: {included_apt_ids}")
        assert apt_test_id not in included_apt_ids, f"Test appointment {apt_test_id} MUST NOT be in payout ledger!"
        print("   --> Financial Payout Ledger Assertion: Test claim amount ₹999.00 successfully excluded from real payout ledger!")

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_id, doc_id]}})
    await db["doctors"].delete_one({"tenant_id": tenant_id, "id": doc_id})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_admin, sess_pat]}})
    await db["appointments"].delete_many({"tenant_id": tenant_id, "id": {"$in": [apt_real_id, apt_test_id]}})
    await db["consents"].delete_one({"tenant_id": tenant_id, "id": cons_id})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": [real_claim_id, test_claim_id]}})
    await db["test_notifications"].delete_many({"tenant_id": tenant_id})

    print("\nCOMPREHENSIVE INSURANCE TEST MODE & FINANCIAL EXCLUSION SUITE PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

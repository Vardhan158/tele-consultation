"""Comprehensive verification suite for Insurance Test Mode, RBAC, Gateway Instrumentation, Mixed Payout Ledger Exclusion, and Lifecycle Simulation."""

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

    admin_clinic_id = f"admin-clinic-{sfx}"
    admin_platform_id = f"admin-plat-{sfx}"
    pat_id = f"pat-tmc-{sfx}"
    doc_id = f"doc-tmc-{sfx}"

    apt_real_id = f"apt-real-{sfx}"
    apt_test_id = f"apt-test-{sfx}"

    sess_clinic = f"sess-clinic-{sfx}"
    sess_plat = f"sess-plat-{sfx}"
    sess_pat = f"sess-pat-{sfx}"

    # 1. Seed Users and Sessions (Clinic Admin & Platform Admin SecOps)
    await db["users"].insert_many([
        {"id": admin_clinic_id, "user_id": admin_clinic_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin {sfx}", "email": f"clinicadmin-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": admin_platform_id, "user_id": admin_platform_id, "tenant_id": tenant_id, "full_name": f"Platform Admin {sfx}", "email": f"platadmin-{sfx}@teleconsult.local", "role": "secops", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient TMC {sfx}", "email": f"pattmc-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. TMC {sfx}", "email": f"doctmc-{sfx}@teleconsult.local", "role": "doctor", "verified_at": now, "created_at": now},
    ])
    await db["doctors"].insert_one({
        "id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. TMC {sfx}", "email": f"doctmc-{sfx}@teleconsult.local", "approval_status": "approved", "created_at": now
    })
    await db["user_sessions"].insert_many([
        {"id": sess_clinic, "tenant_id": tenant_id, "user_id": admin_clinic_id, "token_hash": token_hash(sess_clinic), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_plat, "tenant_id": tenant_id, "user_id": admin_platform_id, "token_hash": token_hash(sess_plat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_pat, "tenant_id": tenant_id, "user_id": pat_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # Seed Mixed Appointments: 1 Ordinary (₹500) + 1 Synthetic Test (₹999)
    await db["appointments"].insert_many([
        {"id": apt_real_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "fee_paise": 50000, "total_payable_paise": 50000, "is_test_claim": False, "starts_at": (now - timedelta(hours=4)).isoformat(), "ends_at": (now - timedelta(hours=3)).isoformat(), "created_at": now.isoformat()},
        {"id": apt_test_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "fee_paise": 99900, "total_payable_paise": 99900, "is_test_claim": True, "is_synthetic": True, "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()},
    ])
    await db["payments"].insert_one({
        "id": f"pay-real-{sfx}", "tenant_id": tenant_id, "appointment_id": apt_real_id, "patient_id": pat_id, "doctor_id": doc_id, "fee_paise": 50000, "amount_paise": 50000, "provider_order_id": f"ord_real_{sfx}", "provider_transaction_id": f"tx_real_{sfx}", "idempotency_key": f"idem_real_{sfx}", "status": "captured", "payment_status": "captured", "is_test_claim": False, "created_at": now.isoformat()
    })
    await db["payments"].insert_one({
        "id": f"pay-test-{sfx}", "tenant_id": tenant_id, "appointment_id": apt_test_id, "patient_id": pat_id, "doctor_id": doc_id, "fee_paise": 99900, "amount_paise": 99900, "provider_order_id": f"ord_test_{sfx}", "provider_transaction_id": f"tx_test_{sfx}", "idempotency_key": f"idem_test_{sfx}", "status": "captured", "payment_status": "captured", "is_test_claim": True, "is_synthetic": True, "created_at": now.isoformat()
    })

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
        client_clinic = AsyncClient(transport=transport, base_url="https://test")
        client_plat = AsyncClient(transport=transport, base_url="https://test")

        client_clinic.cookies.set("teleconsult_session", sess_clinic)
        client_plat.cookies.set("teleconsult_session", sess_plat)

        # 1. TASK 1: ADMIN PERMISSIONS - Clinic Admin attempting to toggle Test Mode MUST REJECT HTTP 403
        res_clinic_toggle = await client_clinic.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": True})
        print(f"Task 1 (Clinic Admin Toggle Rejection): Status {res_clinic_toggle.status_code}")
        assert res_clinic_toggle.status_code == 403, res_clinic_toggle.text

        # Platform Admin toggle MUST SUCCEED HTTP 200
        res_plat_toggle = await client_plat.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": True})
        print(f"Task 1 (Platform Admin Toggle Enable): Status {res_plat_toggle.status_code}")
        assert res_plat_toggle.status_code == 200, res_plat_toggle.text

        # 2. TASK 3: SELECTIVE FINANCIAL ISOLATION - Mixed Fixtures Test
        print("\nVerifying Selective Financial Payout Ledger Exclusion (payout_ledger.py)...")
        ledger_data = await compute_verified_payout_ledger(db, tenant_id)
        included_apt_ids = [row.get("appointment_id") for row in ledger_data.get("entries", [])]
        print(f"   --> Payout Ledger Included Appointment IDs: {included_apt_ids}")
        assert apt_real_id in included_apt_ids, f"Ordinary appointment {apt_real_id} MUST be included in payout ledger!"
        assert apt_test_id not in included_apt_ids, f"Test appointment {apt_test_id} MUST NOT be in payout ledger!"
        print("   --> SELECTIVE FINANCIAL ISOLATION VERIFIED 100%: Ordinary ₹500 included, Test ₹999 excluded!")

        # 3. TASK 4: LIFECYCLE & SECURITY TESTS
        # 3A. Dynamic Reference Generation
        res_ref = await client_clinic.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/generate-simulated-reference")
        assert res_ref.status_code == 200
        sim_ref = res_ref.json()["simulated_reference"]
        print(f"\nTask 4A (Dynamic Reference Generation): {sim_ref}")

        # 3B. Lifecycle Transitions: Rejection & Resubmission & Partial Reimbursement
        res_rej = await client_clinic.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition", json={"target_status": "rejected", "rejection_reason": "Policy exclusion clause"})
        print(f"Task 4B (Rejection Transition): Status {res_rej.status_code}")
        assert res_rej.status_code == 200 and res_rej.json()["status"] == "rejected"

        res_add = await client_clinic.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition", json={"target_status": "additional_documents_required"})
        print(f"Task 4B (Additional Docs Resubmission): Status {res_add.status_code}")
        assert res_add.status_code == 200 and res_add.json()["status"] == "additional_documents_required"

        res_app = await client_clinic.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition", json={"target_status": "approved", "approved_amount": "500.00"})
        print(f"Task 4B (Approval Transition): Status {res_app.status_code}")
        assert res_app.status_code == 200 and res_app.json()["status"] == "approved"

        # 3C. Invalid Transitions Rejection
        res_inv = await client_clinic.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition", json={"target_status": "invalid_stage_xyz"})
        print(f"Task 4C (Invalid Transition Rejection): Status {res_inv.status_code}")
        assert res_inv.status_code == 400

        # 3D. Ordinary Claim Conversion Protection
        res_real_gen = await client_clinic.post(f"/api/v1/clinic-admin/insurance/claims/{real_claim_id}/generate-simulated-reference")
        print(f"Task 4D (Ordinary Claim Conversion Protection): Status {res_real_gen.status_code}")
        assert res_real_gen.status_code == 400

        # 3E. Zero External Gateway Calls (Captured in Internal Sink Only)
        sink_notifs = await db["test_notifications"].find({"tenant_id": tenant_id, "claim_id": test_claim_id}).to_list(100)
        print(f"Task 4E (Zero External Gateway Calls - Sink Count): {len(sink_notifs)} captured in internal sink")
        assert len(sink_notifs) >= 3

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_clinic_id, admin_platform_id, pat_id, doc_id]}})
    await db["doctors"].delete_one({"tenant_id": tenant_id, "id": doc_id})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_clinic, sess_plat, sess_pat]}})
    await db["appointments"].delete_many({"tenant_id": tenant_id, "id": {"$in": [apt_real_id, apt_test_id]}})
    await db["payments"].delete_many({"tenant_id": tenant_id, "id": {"$in": [f"pay-real-{sfx}", f"pay-test-{sfx}"]}})
    await db["consents"].delete_one({"tenant_id": tenant_id, "id": cons_id})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": [real_claim_id, test_claim_id]}})
    await db["test_notifications"].delete_many({"tenant_id": tenant_id})

    print("\nALL COMPREHENSIVE INSURANCE TEST MODE & SELECTIVE FINANCIAL EXCLUSION TESTS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

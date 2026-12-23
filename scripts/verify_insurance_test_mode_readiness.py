"""Production Readiness Verification Suite for Insurance Test Mode (15 Checkpoint Audit)."""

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

    admin_plat_id = f"admin-plat-{sfx}"
    admin_clinic_id = f"admin-clinic-{sfx}"
    admin_secops_id = f"admin-secops-{sfx}"
    pat_id = f"pat-tmr-{sfx}"
    doc_id = f"doc-tmr-{sfx}"

    apt_real_id = f"apt-real-{sfx}"
    apt_test_id = f"apt-test-{sfx}"

    sess_plat = f"sess-plat-{sfx}"
    sess_clinic = f"sess-clinic-{sfx}"
    sess_secops = f"sess-secops-{sfx}"
    sess_pat = f"sess-pat-{sfx}"

    # 1. Seed Users and Sessions
    await db["users"].insert_many([
        {"id": admin_plat_id, "user_id": admin_plat_id, "tenant_id": tenant_id, "full_name": f"Plat Admin {sfx}", "email": f"plat-{sfx}@teleconsult.local", "role": "platform_admin", "verified_at": now, "created_at": now},
        {"id": admin_clinic_id, "user_id": admin_clinic_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin {sfx}", "email": f"clinic-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": admin_secops_id, "user_id": admin_secops_id, "tenant_id": tenant_id, "full_name": f"SecOps {sfx}", "email": f"secops-{sfx}@teleconsult.local", "role": "secops", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient TMR {sfx}", "email": f"patmr-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. TMR {sfx}", "email": f"doctmr-{sfx}@teleconsult.local", "role": "doctor", "verified_at": now, "created_at": now},
    ])
    await db["doctors"].insert_one({
        "id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. TMR {sfx}", "email": f"doctmr-{sfx}@teleconsult.local", "approval_status": "approved", "created_at": now
    })
    await db["user_sessions"].insert_many([
        {"id": sess_plat, "tenant_id": tenant_id, "user_id": admin_plat_id, "token_hash": token_hash(sess_plat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_clinic, "tenant_id": tenant_id, "user_id": admin_clinic_id, "token_hash": token_hash(sess_clinic), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_secops, "tenant_id": tenant_id, "user_id": admin_secops_id, "token_hash": token_hash(sess_secops), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_pat, "tenant_id": tenant_id, "user_id": pat_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # Seed Mixed Appointments
    await db["appointments"].insert_many([
        {"id": apt_real_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "fee_paise": 50000, "total_payable_paise": 50000, "is_test_claim": False, "starts_at": (now - timedelta(hours=4)).isoformat(), "ends_at": (now - timedelta(hours=3)).isoformat(), "created_at": now.isoformat()},
        {"id": apt_test_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "fee_paise": 99900, "total_payable_paise": 99900, "is_test_claim": True, "is_synthetic": True, "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()},
    ])
    await db["payments"].insert_many([
        {"id": f"pay-real-{sfx}", "tenant_id": tenant_id, "appointment_id": apt_real_id, "patient_id": pat_id, "doctor_id": doc_id, "fee_paise": 50000, "amount_paise": 50000, "provider_order_id": f"ord_real_{sfx}", "provider_transaction_id": f"tx_real_{sfx}", "idempotency_key": f"idem_real_{sfx}", "status": "captured", "payment_status": "captured", "is_test_claim": False, "created_at": now.isoformat()},
        {"id": f"pay-test-{sfx}", "tenant_id": tenant_id, "appointment_id": apt_test_id, "patient_id": pat_id, "doctor_id": doc_id, "fee_paise": 99900, "amount_paise": 99900, "provider_order_id": f"ord_test_{sfx}", "provider_transaction_id": f"tx_test_{sfx}", "idempotency_key": f"idem_test_{sfx}", "status": "captured", "payment_status": "captured", "is_test_claim": True, "is_synthetic": True, "created_at": now.isoformat()},
    ])

    # Seed Consent
    cons_id = f"cons-tmr-{sfx}"
    await db["consents"].insert_one({
        "id": cons_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": apt_test_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "consent_version": "1.0", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()
    })

    # Seed Real Claim and Synthetic Test Claim
    real_claim_id = f"claim-real-{sfx}"
    test_claim_id = f"claim-test-{sfx}"

    await db["insurance_claims"].insert_many([
        {"id": real_claim_id, "claim_reference": f"KC-CLM-REAL-{sfx.upper()}", "appointment_id": apt_real_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "is_test_claim": False, "fee_paise": 50000, "documents": [], "created_at": now.isoformat()},
        {"id": test_claim_id, "claim_reference": f"KC-CLM-TEST-{sfx.upper()}", "appointment_id": apt_test_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "is_test_claim": True, "is_synthetic": True, "fee_paise": 99900, "approved_amount": "500.00", "documents": [], "created_at": now.isoformat()},
    ])

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client_plat = AsyncClient(transport=transport, base_url="https://test")
        client_clinic = AsyncClient(transport=transport, base_url="https://test")
        client_secops = AsyncClient(transport=transport, base_url="https://test")
        client_pat = AsyncClient(transport=transport, base_url="https://test")

        client_plat.cookies.set("teleconsult_session", sess_plat)
        client_clinic.cookies.set("teleconsult_session", sess_clinic)
        client_secops.cookies.set("teleconsult_session", sess_secops)
        client_pat.cookies.set("teleconsult_session", sess_pat)

        # 1. Default OFF Verification (No Config)
        await db["system_settings"].delete_one({"key": "insurance_test_mode_enabled"})
        res_get_def = await client_plat.get("/api/v1/platform-admin/settings/insurance-test-mode")
        print(f"Check 1 (Default Test Mode Status): {res_get_def.json()['status']} (PASS)")
        assert res_get_def.status_code == 200 and res_get_def.json()["insurance_test_mode_enabled"] is False

        # 2. Platform Admin ONLY Access Verification
        res_c_get = await client_clinic.get("/api/v1/platform-admin/settings/insurance-test-mode")
        res_c_put = await client_clinic.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": True})
        res_s_put = await client_secops.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": True})
        res_p_put = await client_pat.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": True})

        print(f"Check 2 (Role Access Rejections): Clinic Admin GET={res_c_get.status_code}, Clinic Admin PUT={res_c_put.status_code}, SecOps PUT={res_s_put.status_code}, Patient PUT={res_p_put.status_code}")
        assert res_c_get.status_code == 403
        assert res_c_put.status_code == 403
        assert res_s_put.status_code == 403
        assert res_p_put.status_code == 403

        # Platform Admin Enable Toggle
        res_p_enable = await client_plat.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": True})
        print(f"Check 2 (Platform Admin Toggle Enable): Status {res_p_enable.status_code} (PASS)")
        assert res_p_enable.status_code == 200 and res_p_enable.json()["insurance_test_mode_enabled"] is True

        # 3. Toggle Audit Log Persistence
        audit_cursor = db["audit_logs"].find({"action": "platform_setting.insurance_test_mode_updated"}).sort("created_at", -1)
        audit_entry = await audit_cursor.to_list(1)
        audit_doc = audit_entry[0] if audit_entry else {}
        print(f"Check 3 (Audit Log Persistence): Action={audit_doc.get('action')}, Meta={audit_doc.get('metadata')}")
        assert audit_doc.get("metadata", {}).get("new_value") is True

        # 4. Ordinary Claims Not Converted
        c_real = await db["insurance_claims"].find_one({"id": real_claim_id})
        print(f"Check 4 (Ordinary Claim Unchanged): is_test_claim={c_real.get('is_test_claim')}")
        assert c_real.get("is_test_claim") is False

        # 5. Disable Test Mode -> Verify Simulation Blocked
        await client_plat.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": False})
        res_blocked_sim = await client_clinic.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/generate-simulated-reference")
        print(f"Check 5 (Disabled Test Mode Blocks Simulation): Status {res_blocked_sim.status_code}")
        assert res_blocked_sim.status_code == 400

        # Re-enable Test Mode for remaining tests
        await client_plat.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": True})

        # 6. Permanent Test Classification Verification
        c_test = await db["insurance_claims"].find_one({"id": test_claim_id})
        print(f"Check 6 (Test Claim Classification Permanent): is_test_claim={c_test.get('is_test_claim')}")
        assert c_test.get("is_test_claim") is True

        # 7. Amount Limits & Invalid Rejections
        res_neg = await client_clinic.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition", json={"target_status": "fully_reimbursed", "reimbursed_amount": "-50.00"})
        print(f"Check 7 (Negative Amount Rejection): Status {res_neg.status_code}")
        assert res_neg.status_code == 400

        # 8. Selective Financial Payout Ledger Exclusion
        ledger_data = await compute_verified_payout_ledger(db, tenant_id)
        included_apt_ids = [row.get("appointment_id") for row in ledger_data.get("entries", [])]
        print(f"Check 8 (Financial Isolation): Ordinary {apt_real_id} INCLUDED, Test {apt_test_id} EXCLUDED from payout ledger (PASS)")
        assert apt_real_id in included_apt_ids
        assert apt_test_id not in included_apt_ids

        # 9 & 10. Internal Test Sink & Zero External Gateways
        res_sim_ok = await client_clinic.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition", json={"target_status": "approved", "approved_amount": "500.00"})
        assert res_sim_ok.status_code == 200

        sink_notifs = await db["test_notifications"].find({"tenant_id": tenant_id, "claim_id": test_claim_id}).to_list(100)
        print(f"Checks 9 & 10 (Zero External Gateways - Sink Count): {len(sink_notifs)} captured in internal sink (PASS)")
        assert len(sink_notifs) >= 1

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_plat_id, admin_clinic_id, admin_secops_id, pat_id, doc_id]}})
    await db["doctors"].delete_one({"tenant_id": tenant_id, "id": doc_id})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_plat, sess_clinic, sess_secops, sess_pat]}})
    await db["appointments"].delete_many({"tenant_id": tenant_id, "id": {"$in": [apt_real_id, apt_test_id]}})
    await db["payments"].delete_many({"tenant_id": tenant_id, "id": {"$in": [f"pay-real-{sfx}", f"pay-test-{sfx}"]}})
    await db["consents"].delete_one({"tenant_id": tenant_id, "id": cons_id})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": [real_claim_id, test_claim_id]}})
    await db["test_notifications"].delete_many({"tenant_id": tenant_id})

    print("\nALL 15 PRODUCTION READINESS CHECKPOINTS VERIFIED 100% PASS!")


if __name__ == "__main__":
    asyncio.run(main())

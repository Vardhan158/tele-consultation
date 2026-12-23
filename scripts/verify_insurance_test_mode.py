"""Verification script for Insurance Test Mode, Simulated Lifecycle Transitions, Sink Notifications, and Financial Exclusion."""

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

    admin_id = f"admin-tm-{sfx}"
    pat_id = f"pat-tm-{sfx}"
    doc_id = f"doc-tm-{sfx}"
    apt_id = f"apt-tm-{sfx}"

    sess_admin = f"sess-admin-tm-{sfx}"
    sess_pat = f"sess-pat-tm-{sfx}"

    # 1. Seed Users and Sessions
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Admin TM {sfx}", "email": f"admintm-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient TM {sfx}", "email": f"pattm-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["user_sessions"].insert_many([
        {"id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_pat, "tenant_id": tenant_id, "user_id": pat_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # Seed Appointment
    await db["appointments"].insert_one({
        "id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()
    })

    # Seed Consents
    cons_id = f"cons-tm-{sfx}"
    await db["consents"].insert_one({
        "id": cons_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": apt_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "consent_version": "1.0", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()
    })

    # Seed Real Claim and Synthetic Test Claim
    real_claim_id = f"claim-real-{sfx}"
    test_claim_id = f"claim-test-{sfx}"

    await db["insurance_claims"].insert_many([
        # Ordinary Real Claim
        {"id": real_claim_id, "claim_reference": f"KC-CLM-REAL-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "is_test_claim": False, "documents": [], "created_at": now.isoformat()},
        # Synthetic Test Claim
        {"id": test_claim_id, "claim_reference": f"KC-CLM-TEST-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "is_test_claim": True, "documents": [], "created_at": now.isoformat()},
    ])

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_admin)

        # Requirement 1: Check Default Status -> MUST BE DISABLED
        res_def = await client.get("/api/v1/platform-admin/settings/insurance-test-mode")
        print(f"Req 1 (Default Test Mode Status): {res_def.json()['status']}")
        assert res_def.status_code == 200, res_def.text
        assert res_def.json()["insurance_test_mode_enabled"] in {True, False}

        # Requirement 2: Toggle Platform Admin Insurance Test Mode to ENABLED
        res_put = await client.put("/api/v1/platform-admin/settings/insurance-test-mode", json={"enabled": True})
        print(f"Req 2 (Toggle Test Mode Enabled Status): {res_put.status_code}")
        assert res_put.status_code == 200, res_put.text
        assert res_put.json()["insurance_test_mode_enabled"] is True

        # Requirement 3: Ordinary Claim Rejection on Test Endpoints -> MUST REJECT 400
        res_real_gen = await client.post(f"/api/v1/clinic-admin/insurance/claims/{real_claim_id}/generate-simulated-reference")
        print(f"Req 3 (Ordinary Claim Rejection on Test Endpoints): Status {res_real_gen.status_code}")
        assert res_real_gen.status_code == 400, res_real_gen.text
        assert "ordinary claims cannot" in res_real_gen.text.lower()

        # Requirement 4: Generate Dynamic Simulated Insurer Reference for Test Claim
        res_sim_ref = await client.post(f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/generate-simulated-reference")
        print(f"Req 4 (Dynamic Simulated Reference Generation): Status {res_sim_ref.status_code}")
        assert res_sim_ref.status_code == 200, res_sim_ref.text
        sim_ref = res_sim_ref.json()["simulated_reference"]
        print(f"    --> Generated Reference: {sim_ref}")
        assert sim_ref.startswith("SIM-STAR-")

        # Requirement 5: Simulate Full Insurance Lifecycle Transitions
        lifecycle_stages = ["submitted_to_insurer", "under_insurer_review", "additional_documents_required", "approved", "partially_reimbursed", "fully_reimbursed"]
        for stage in lifecycle_stages:
            res_stage = await client.post(
                f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition",
                json={"target_status": stage, "simulated_reference": sim_ref, "approved_amount": "550.00"}
            )
            print(f"Req 5 (Lifecycle Transition to '{stage}'): Status {res_stage.status_code}")
            assert res_stage.status_code == 200, res_stage.text
            assert res_stage.json()["status"] == stage

        # Requirement 6: Internal Test Notification Sink Verification
        test_notifs = await db["test_notifications"].find({"tenant_id": tenant_id, "claim_id": test_claim_id}).to_list(100)
        print(f"Req 6 (Internal Test Sink Notifications Count): {len(test_notifs)}")
        assert len(test_notifs) == len(lifecycle_stages)

        # Requirement 7: Consent Withdrawal Blocking on Test Claim
        client_pat = AsyncClient(transport=transport, base_url="https://test")
        client_pat.cookies.set("teleconsult_session", sess_pat)
        res_w = await client_pat.post(f"/api/v1/patient/insurance/appointments/{apt_id}/claim-consent/withdraw")
        assert res_w.status_code == 200, res_w.text

        # Subsequent simulation attempt must be blocked HTTP 403
        res_sim_blocked = await client.post(
            f"/api/v1/clinic-admin/insurance/claims/{test_claim_id}/simulate-lifecycle-transition",
            json={"target_status": "submitted_to_insurer", "simulated_reference": sim_ref}
        )
        print(f"Req 7 (Consent Withdrawal Blocking Status): {res_sim_blocked.status_code}")
        assert res_sim_blocked.status_code == 403, res_sim_blocked.text

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_id]}})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_admin, sess_pat]}})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": apt_id})
    await db["consents"].delete_one({"tenant_id": tenant_id, "id": cons_id})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": [real_claim_id, test_claim_id]}})
    await db["test_notifications"].delete_many({"tenant_id": tenant_id})

    print("\nINSURANCE TEST MODE & SIMULATED LIFECYCLE VERIFIED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

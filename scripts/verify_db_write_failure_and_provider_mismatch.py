"""Verification script for DB Write Failure Injection, Fail-Closed Reconciliation, and Mismatched Provider Rejection."""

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

    admin_id = f"admin-f2-{sfx}"
    pat_id = f"pat-f2-{sfx}"
    doc_id = f"doc-f2-{sfx}"
    apt_id = f"apt-f2-{sfx}"

    sess_admin = f"sess-admin-f2-{sfx}"

    # 1. Seed Users and Sessions
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin F2 {sfx}", "email": f"adminf2-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient F2 {sfx}", "email": f"patf2-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["user_sessions"].insert_one({
        "id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now
    })

    # Seed Appointment
    await db["appointments"].insert_one({
        "id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()
    })

    # Seed Consents
    cons_withdrawn_id = f"cons-w-{sfx}"
    cons_diff_prov_id = f"cons-p-{sfx}"

    await db["consents"].insert_many([
        # Authoritative consent is WITHDRAWN
        {"id": cons_withdrawn_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": apt_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "status": "withdrawn", "withdrawn_at": now.isoformat(), "created_at": now.isoformat()},
        # Consent is GRANTED but for HDFC ERGO (different provider)
        {"id": cons_diff_prov_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": apt_id, "provider_id": "prov-hdfc", "provider_name": "HDFC ERGO", "consent_type": "insurance_claim_data_sharing", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()},
    ])

    # Seed Claims
    claim_desync_id = f"claim-desync-{sfx}"
    claim_diffprov_id = f"claim-diffprov-{sfx}"

    await db["insurance_claims"].insert_many([
        # Simulating DB write failure on insurance_claims during withdrawal:
        # consents is 'withdrawn', but insurance_claims was left desynchronized with consent_status='granted' and patient_consented=True
        {"id": claim_desync_id, "claim_reference": f"KC-CLM-DESYNC-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_withdrawn_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [{"id": "doc-d1", "category": "consultation_summary", "title": "Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}], "created_at": now.isoformat()},
        # Claim with provider 'prov-star' vs consent with provider 'prov-hdfc'
        {"id": claim_diffprov_id, "claim_reference": f"KC-CLM-DIFFP-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "provider_name": "Star Health", "consent_id": cons_diff_prov_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [{"id": "doc-d2", "category": "consultation_summary", "title": "Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}], "created_at": now.isoformat()},
    ])

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_admin)

        # --- SAFEGUARD 1: FAIL-CLOSED RECONCILIATION TEST ---
        # Submission attempt on desynchronized claim -> MUST FAIL-CLOSED WITH HTTP 403
        res_desync = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_desync_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-DESYNC", "submission_method": "portal"})
        print(f"1A. Desynchronized Consent Submission Status: {res_desync.status_code}")
        assert res_desync.status_code == 403, res_desync.text
        assert "withdrawn" in res_desync.text.lower() or "not active" in res_desync.text.lower()

        # Database Self-Healing Assertion: Verify insurance_claims collection was healed in DB
        healed_claim = await db["insurance_claims"].find_one({"id": claim_desync_id})
        print(f"1B. Healed Claim DB consent_status: {healed_claim['consent_status']}, patient_consented: {healed_claim['patient_consented']}")
        assert healed_claim["consent_status"] == "withdrawn"
        assert healed_claim["patient_consented"] is False
        assert healed_claim["status"] == "ready_for_submission"
        assert len([t for t in (healed_claim.get("timeline") or []) if t.get("stage") == "insurer_transmission"]) == 0
        print("    --> Fail-closed reconciliation verified: Claim status unchanged (ready_for_submission), 0 transmission records, healed to 'withdrawn'!")

        # --- SAFEGUARD 2: MISMATCHED PROVIDER REJECTION TEST ---
        res_diffp = await client.post(f"/api/v1/clinic-admin/insurance/claims/{claim_diffprov_id}/submit-to-insurer", json={"insurer_claim_reference": "STAR-ACK-DIFFP", "submission_method": "portal"})
        print(f"\n2A. Mismatched Provider Submission Status: {res_diffp.status_code}")
        assert res_diffp.status_code == 403, res_diffp.text
        assert "different insurer" in res_diffp.text

        # Database Assertions for Safeguard 2
        claim_p_db = await db["insurance_claims"].find_one({"id": claim_diffprov_id})
        assert claim_p_db["status"] == "ready_for_submission"
        assert len([t for t in (claim_p_db.get("timeline") or []) if t.get("stage") == "insurer_transmission"]) == 0
        print("2B. Mismatched Provider DB Assertion: Claim status unchanged (ready_for_submission), 0 transmission records!")

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_id]}})
    await db["user_sessions"].delete_one({"tenant_id": tenant_id, "id": sess_admin})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": apt_id})
    await db["consents"].delete_many({"tenant_id": tenant_id, "id": {"$in": [cons_withdrawn_id, cons_diff_prov_id]}})
    await db["insurance_claims"].delete_many({"tenant_id": tenant_id, "id": {"$in": [claim_desync_id, claim_diffprov_id]}})

    print("\nALL FAIL-CLOSED RECONCILIATION AND MISMATCHED PROVIDER REJECTION TESTS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

"""Verification script for Injected Write Failure Recovery & Fail-Closed Document Access (Preview & Download)."""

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

    admin_id = f"admin-fc-{sfx}"
    pat_id = f"pat-fc-{sfx}"
    doc_id = f"doc-fc-{sfx}"
    apt_id = f"apt-fc-{sfx}"
    sum_id = f"sum-fc-{sfx}"
    claim_id = f"claim-fc-{sfx}"
    cons_id = f"cons-fc-{sfx}"

    sess_admin = f"sess-admin-fc-{sfx}"
    sess_pat = f"sess-pat-fc-{sfx}"

    # 1. Seed Users and Sessions
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Admin FC {sfx}", "email": f"adminfc-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient FC {sfx}", "email": f"patfc-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["user_sessions"].insert_many([
        {"id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_pat, "tenant_id": tenant_id, "user_id": pat_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # 2. Seed Appointment and Consultation Summary
    await db["appointments"].insert_one({
        "id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()
    })
    await db["consultation_summaries"].insert_one({
        "id": sum_id, "tenant_id": tenant_id, "appointment_id": apt_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "released", "clinical_notes": "Patient presented with fever. Clinical notes finalized.", "created_at": now.isoformat(), "released_at": now.isoformat()
    })

    # 3. Seed Consent (Granted)
    await db["consents"].insert_one({
        "id": cons_id, "tenant_id": tenant_id, "patient_id": pat_id, "appointment_id": apt_id, "provider_id": "prov-star", "consent_type": "insurance_claim_data_sharing", "consent_version": "1.0", "status": "granted", "expires_at": (now + timedelta(days=30)).isoformat(), "created_at": now.isoformat()
    })

    # 4. Seed Claim (Ready for Submission)
    await db["insurance_claims"].insert_one({
        "id": claim_id, "claim_reference": f"KC-CLM-FC-{sfx.upper()}", "appointment_id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "user_id": pat_id, "provider_id": "prov-star", "consent_id": cons_id, "patient_consented": True, "consent_status": "granted", "status": "ready_for_submission", "documents": [
            {"id": sum_id, "category": "consultation_summary", "title": "Finalized Consultation Summary", "status": "Available", "is_mandatory": True, "verification_status": "verified"}
        ], "created_at": now.isoformat()
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        # Step 1: Patient withdraws consent
        client_pat = AsyncClient(transport=transport, base_url="https://test")
        client_pat.cookies.set("teleconsult_session", sess_pat)
        res_w = await client_pat.post(f"/api/v1/patient/insurance/appointments/{apt_id}/claim-consent/withdraw")
        print(f"Step 1 (Patient Consent Withdrawal): Status {res_w.status_code}")
        assert res_w.status_code == 200, res_w.text

        # Step 2: SIMULATE DB WRITE FAILURE / DESYNCHRONIZATION ON INSURANCE_CLAIMS
        # Revert db["insurance_claims"] to consent_status="granted" and patient_consented=True to simulate write failure recovery
        await db["insurance_claims"].update_one(
            {"id": claim_id},
            {"$set": {"consent_status": "granted", "patient_consented": True}}
        )
        desync_claim = await db["insurance_claims"].find_one({"id": claim_id})
        assert desync_claim["consent_status"] == "granted"
        print("Step 2: Simulated Injected Write Failure on insurance_claims (consent_status reverted to 'granted')")

        # Step 3: Clinic Admin attempts document PREVIEW on desynchronized claim -> MUST FAIL-CLOSED WITH HTTP 403
        client_admin = AsyncClient(transport=transport, base_url="https://test")
        client_admin.cookies.set("teleconsult_session", sess_admin)

        res_prev = await client_admin.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/documents/{sum_id}/preview")
        print(f"Step 3 (Clinic Admin Document Preview After Withdrawal): Status {res_prev.status_code}")
        assert res_prev.status_code == 403, res_prev.text
        assert "withdrawn" in res_prev.text.lower() or "denied" in res_prev.text.lower()

        # Step 4: Clinic Admin attempts document DOWNLOAD on desynchronized claim -> MUST FAIL-CLOSED WITH HTTP 403
        res_dl = await client_admin.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/documents/{sum_id}/download")
        print(f"Step 4 (Clinic Admin Document Download After Withdrawal): Status {res_dl.status_code}")
        assert res_dl.status_code == 403, res_dl.text
        assert "withdrawn" in res_dl.text.lower() or "denied" in res_dl.text.lower()

        # Step 5: Database Self-Healing Assertion -> Verify db["insurance_claims"] was automatically healed to 'withdrawn'
        healed_claim = await db["insurance_claims"].find_one({"id": claim_id})
        print(f"Step 5 (Self-Healing Assertion): DB consent_status={healed_claim['consent_status']}, patient_consented={healed_claim['patient_consented']}")
        assert healed_claim["consent_status"] == "withdrawn"
        assert healed_claim["patient_consented"] is False

        # Step 6: Audit Log Assertion -> Verify ZERO previewed/downloaded audit logs were recorded for failed attempts
        audit_logs = await db["audit_logs"].find({
            "tenant_id": tenant_id,
            "resource_id": sum_id,
            "action": {"$in": ["insurance_claim_document.previewed", "insurance_claim_document.downloaded"]}
        }).to_list(10)
        print(f"Step 6 (Audit Log Assertion): Failed attempts document audit logs count = {len(audit_logs)}")
        assert len(audit_logs) == 0, f"Expected 0 document audit logs on failed access, got {len(audit_logs)}"

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_id]}})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_admin, sess_pat]}})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": apt_id})
    await db["consultation_summaries"].delete_one({"tenant_id": tenant_id, "id": sum_id})
    await db["consents"].delete_one({"tenant_id": tenant_id, "id": cons_id})
    await db["insurance_claims"].delete_one({"tenant_id": tenant_id, "id": claim_id})

    print("\nFAIL-CLOSED DOCUMENT PREVIEW & DOWNLOAD RECOVERY VERIFIED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

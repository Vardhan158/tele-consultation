"""Verification script for Clinical Summary .pdf filename normalization, self-healing, and Content-Disposition headers."""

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

    admin_id = f"admin-fn-{sfx}"
    pat_id = f"pat-fn-{sfx}"
    doc_id = f"doc-fn-{sfx}"
    apt_id = f"apt-fn-{sfx}"
    sum_id = f"sum-fn-{sfx}"
    claim_id = f"claim-fn-{sfx}"

    sess_admin = f"sess-admin-fn-{sfx}"
    display_id = f"KC-APT-{apt_id[-6:].upper()}"

    # Seed Admin, Patient, Doctor
    await db["users"].insert_many([
        {"id": admin_id, "user_id": admin_id, "tenant_id": tenant_id, "full_name": f"Clinic Admin FN {sfx}", "email": f"adminfn-{sfx}@teleconsult.local", "role": "clinic_admin", "verified_at": now, "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient FN {sfx}", "email": f"patfn-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])
    await db["doctors"].insert_one({
        "id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. FN {sfx}", "email": f"fndoc-{sfx}@teleconsult.local", "approval_status": "approved", "created_at": now
    })
    await db["user_sessions"].insert_one({
        "id": sess_admin, "tenant_id": tenant_id, "user_id": admin_id, "token_hash": token_hash(sess_admin), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now
    })

    # Seed Appointment and Summary
    await db["appointments"].insert_one({
        "id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "completed", "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()
    })
    await db["consultation_summaries"].insert_one({
        "id": sum_id, "tenant_id": tenant_id, "appointment_id": apt_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "released", "clinical_notes": "Patient presented with fever. Clinical notes finalized.", "created_at": now.isoformat(), "released_at": now.isoformat()
    })

    # Seed Claim with LEGALE STALE .txt FILENAME in database (Simulating legacy stored claim)
    await db["insurance_claims"].insert_one({
        "id": claim_id,
        "claim_reference": f"KC-CLM-FN-{sfx.upper()}",
        "appointment_id": apt_id,
        "appointment_display_id": display_id,
        "tenant_id": tenant_id,
        "patient_id": pat_id,
        "user_id": pat_id,
        "provider_name": "Star Health",
        "patient_consented": True,
        "consent_status": "granted",
        "status": "ready_for_submission",
        "documents": [
            {
                "id": sum_id,
                "category": "consultation_summary",
                "title": "Finalized Consultation Clinical Summary",
                "status": "Available",
                "file_name": f"Consultation-Summary-{display_id}.txt",  # Stale legacy .txt filename in DB
                "content_type": "text/plain",
                "is_mandatory": True,
                "verification_status": "verified",
            }
        ],
        "created_at": now.isoformat(),
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_admin)

        # 1. Fetch Claim Document Package -> Verify filename self-healing to .pdf
        res_pkg = await client.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/document-package")
        print(f"1. Fetch Document Package Status: {res_pkg.status_code}")
        assert res_pkg.status_code == 200, res_pkg.text
        pkg_data = res_pkg.json()

        sum_doc_item = next(d for d in pkg_data["documents"] if d["category"] == "consultation_summary")
        print(f"Package Document Item Filename: {sum_doc_item['file_name']}")
        print(f"Package Document Item Content-Type: {sum_doc_item['content_type']}")

        assert sum_doc_item["file_name"] == f"ClinicalSummary-{display_id}.pdf"
        assert sum_doc_item["content_type"] == "application/pdf"

        # 2. Database Self-Healing Assertion -> Verify db["insurance_claims"] document entry was healed in DB
        healed_claim_db = await db["insurance_claims"].find_one({"id": claim_id})
        healed_doc_entry = next(d for d in healed_claim_db["documents"] if d["category"] == "consultation_summary")
        print(f"Healed DB Document Entry Filename: {healed_doc_entry['file_name']}")
        assert healed_doc_entry["file_name"] == f"ClinicalSummary-{display_id}.pdf"
        assert healed_doc_entry["content_type"] == "application/pdf"

        # 3. Preview Consultation Summary PDF -> Verify Content-Disposition header and %PDF- bytes
        res_pv = await client.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/documents/{sum_id}/preview")
        print(f"3. Clinic Admin Preview Status: {res_pv.status_code}, Content-Type: {res_pv.headers.get('content-type')}")
        print(f"   Content-Disposition Header: {res_pv.headers.get('content-disposition')}")

        assert res_pv.status_code == 200, res_pv.text
        assert res_pv.headers["content-type"] == "application/pdf"
        assert f'filename="ClinicalSummary-{display_id}.pdf"' in res_pv.headers.get("content-disposition", "")
        assert res_pv.content.startswith(b"%PDF-")

        # 4. Download Consultation Summary PDF -> Verify Content-Disposition attachment header
        res_dl = await client.get(f"/api/v1/clinic-admin/insurance/claims/{claim_id}/documents/{sum_id}/download")
        print(f"4. Clinic Admin Download Status: {res_dl.status_code}")
        print(f"   Content-Disposition Header: {res_dl.headers.get('content-disposition')}")

        assert res_dl.status_code == 200, res_dl.text
        assert res_dl.headers["content-type"] == "application/pdf"
        assert f'filename="ClinicalSummary-{display_id}.pdf"' in res_dl.headers.get("content-disposition", "")
        assert res_dl.content.startswith(b"%PDF-")

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [admin_id, pat_id]}})
    await db["doctors"].delete_one({"tenant_id": tenant_id, "id": doc_id})
    await db["user_sessions"].delete_one({"tenant_id": tenant_id, "id": sess_admin})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": apt_id})
    await db["consultation_summaries"].delete_one({"tenant_id": tenant_id, "id": sum_id})
    await db["insurance_claims"].delete_one({"tenant_id": tenant_id, "id": claim_id})

    print("\nCLINICAL SUMMARY FILENAME NORMALIZATION, SELF-HEALING, AND PDF PREVIEW/DOWNLOAD VERIFIED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

"""Verification script for PA-11 through PA-14: Document file persistence, re-hydration, preview/download, and access control."""

import asyncio
import base64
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
    patient_id = f"pat-pa14-{sfx}"
    other_patient_id = f"pat-other-{sfx}"
    apt_id = f"apt-pa14-{sfx}"
    doc_id = f"doc-card-{sfx}"

    # Sample PDF Bytes ("%PDF-1.4 ...")
    synthetic_pdf_bytes = b"%PDF-1.4 synthetic pdf content for testing PA-11 to PA-14 persistence and download"
    b64_pdf = base64.b64encode(synthetic_pdf_bytes).decode("utf-8")

    # Seed Patient 1 and Patient 2
    await db["users"].insert_many([
        {"id": patient_id, "user_id": patient_id, "tenant_id": tenant_id, "full_name": f"Patient PA14 {sfx}", "email": f"pa14-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": other_patient_id, "user_id": other_patient_id, "tenant_id": tenant_id, "full_name": f"Other Patient {sfx}", "email": f"other-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])

    # Seed Sessions
    sess_pat1 = f"sess-pat1-{sfx}"
    sess_other = f"sess-other-{sfx}"
    await db["user_sessions"].insert_many([
        {"id": sess_pat1, "tenant_id": tenant_id, "user_id": patient_id, "token_hash": token_hash(sess_pat1), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_other, "tenant_id": tenant_id, "user_id": other_patient_id, "token_hash": token_hash(sess_other), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # Seed Insurance Document in MongoDB with file_data_base64 (survives ephemeral disk wiping)
    await db["insurance_documents"].insert_one({
        "id": doc_id,
        "tenant_id": tenant_id,
        "patient_id": patient_id,
        "user_id": patient_id,
        "document_type": "insurance_card",
        "file_name": "MemberCard.pdf",
        "content_type": "application/pdf",
        "size_bytes": len(synthetic_pdf_bytes),
        "storage_key": f"key-{sfx}.pdf",
        "file_data_base64": b64_pdf,
        "created_at": now.isoformat(),
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        # 1. Download Test (Authenticated Patient 1)
        client.cookies.set("teleconsult_session", sess_pat1)
        dl_url = f"/api/v1/patient/insurance/documents/{doc_id}/download"
        res_dl = await client.get(dl_url)
        print(f"1. Download GET {dl_url} -> Status {res_dl.status_code}")
        assert res_dl.status_code == 200, res_dl.text
        assert res_dl.headers["content-type"] == "application/pdf"
        assert res_dl.content == synthetic_pdf_bytes

        # 2. Inline Preview Test (Authenticated Patient 1)
        pv_url = f"/api/v1/patient/insurance/documents/{doc_id}/preview"
        res_pv = await client.get(pv_url)
        print(f"2. Preview GET {pv_url} -> Status {res_pv.status_code}")
        assert res_pv.status_code == 200, res_pv.text
        assert "inline" in res_pv.headers.get("content-disposition", "")

        # 3. Unauthorized Cross-Patient Access Rejection Test (Patient 2)
        client.cookies.set("teleconsult_session", sess_other)
        res_cross = await client.get(dl_url)
        print(f"3. Cross-Patient Access GET {dl_url} -> Status {res_cross.status_code}")
        assert res_cross.status_code in {401, 403, 404}, res_cross.text

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [patient_id, other_patient_id]}})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_pat1, sess_other]}})
    await db["insurance_documents"].delete_one({"tenant_id": tenant_id, "id": doc_id})

    print("\nALL PERSISTENCE, RE-HYDRATION, PREVIEW, DOWNLOAD & SECURITY TESTS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

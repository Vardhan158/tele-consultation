"""PA-14 Security Verification Script: Cross-patient, cross-tenant, and direct URL access control tests."""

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
    tenant_1 = "00000000-0000-0000-0000-000000000001"
    tenant_2 = "00000000-0000-0000-0000-000000000002"

    pat_a_id = f"pat-A-{sfx}"
    pat_b_id = f"pat-B-{sfx}"
    pat_c_tenant2_id = f"pat-C-{sfx}"

    doc_a_id = f"doc-A-{sfx}"

    synthetic_pdf_bytes = b"%PDF-1.4 Patient A Private Card Content - Confidential"
    b64_pdf = base64.b64encode(synthetic_pdf_bytes).decode("utf-8")

    # 1. Seed Users (Patient A & Patient B in Tenant 1, Patient C in Tenant 2)
    await db["users"].insert_many([
        {"id": pat_a_id, "user_id": pat_a_id, "tenant_id": tenant_1, "full_name": "Patient A", "email": f"pata-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": pat_b_id, "user_id": pat_b_id, "tenant_id": tenant_1, "full_name": "Patient B", "email": f"patb-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": pat_c_tenant2_id, "user_id": pat_c_tenant2_id, "tenant_id": tenant_2, "full_name": "Patient C Tenant 2", "email": f"patc-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
    ])

    # 2. Seed Sessions
    sess_a = f"sess-a-{sfx}"
    sess_b = f"sess-b-{sfx}"
    sess_c = f"sess-c-{sfx}"
    await db["user_sessions"].insert_many([
        {"id": sess_a, "tenant_id": tenant_1, "user_id": pat_a_id, "token_hash": token_hash(sess_a), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_b, "tenant_id": tenant_1, "user_id": pat_b_id, "token_hash": token_hash(sess_b), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_c, "tenant_id": tenant_2, "user_id": pat_c_tenant2_id, "token_hash": token_hash(sess_c), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # 3. Seed Patient A Document
    await db["insurance_documents"].insert_one({
        "id": doc_a_id,
        "tenant_id": tenant_1,
        "patient_id": pat_a_id,
        "user_id": pat_a_id,
        "document_type": "insurance_card",
        "file_name": "PatientA_InsuranceCard.pdf",
        "content_type": "application/pdf",
        "size_bytes": len(synthetic_pdf_bytes),
        "storage_key": f"key-a-{sfx}.pdf",
        "file_data_base64": b64_pdf,
        "created_at": now.isoformat(),
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        # Test 1: Authorized Patient A Preview & Download -> MUST PASS 200
        client.cookies.set("teleconsult_session", sess_a)
        res_dl_a = await client.get(f"/api/v1/patient/insurance/documents/{doc_a_id}/download")
        res_pv_a = await client.get(f"/api/v1/patient/insurance/documents/{doc_a_id}/preview")
        print(f"Test 1: Patient A Download Status: {res_dl_a.status_code}, Preview Status: {res_pv_a.status_code}")
        assert res_dl_a.status_code == 200, res_dl_a.text
        assert res_pv_a.status_code == 200, res_pv_a.text
        assert res_dl_a.content == synthetic_pdf_bytes

        # Test 2: Cross-Patient Access Attempt (Patient B in Same Tenant trying to access Patient A's document) -> MUST REJECT 404/403
        client.cookies.set("teleconsult_session", sess_b)
        res_dl_b = await client.get(f"/api/v1/patient/insurance/documents/{doc_a_id}/download")
        res_pv_b = await client.get(f"/api/v1/patient/insurance/documents/{doc_a_id}/preview")
        print(f"Test 2: Patient B (Cross-Patient) Download Status: {res_dl_b.status_code}, Preview Status: {res_pv_b.status_code}")
        assert res_dl_b.status_code in {403, 404}, f"Expected 404/403 for cross-patient, got {res_dl_b.status_code}"
        assert res_pv_b.status_code in {403, 404}, f"Expected 404/403 for cross-patient, got {res_pv_b.status_code}"

        # Test 3: Cross-Tenant Access Attempt (Patient C in Tenant 2 trying to access Patient A's document in Tenant 1) -> MUST REJECT 404/403
        client.cookies.set("teleconsult_session", sess_c)
        res_dl_c = await client.get(f"/api/v1/patient/insurance/documents/{doc_a_id}/download")
        res_pv_c = await client.get(f"/api/v1/patient/insurance/documents/{doc_a_id}/preview")
        print(f"Test 3: Patient C (Cross-Tenant) Download Status: {res_dl_c.status_code}, Preview Status: {res_pv_c.status_code}")
        assert res_dl_c.status_code in {403, 404}, f"Expected 404/403 for cross-tenant, got {res_dl_c.status_code}"
        assert res_pv_c.status_code in {403, 404}, f"Expected 404/403 for cross-tenant, got {res_pv_c.status_code}"

        # Test 4: Unauthenticated Access Attempt -> MUST REJECT 401
        client.cookies.clear()
        res_dl_unauth = await client.get(f"/api/v1/patient/insurance/documents/{doc_a_id}/download")
        print(f"Test 4: Unauthenticated Download Status: {res_dl_unauth.status_code}")
        assert res_dl_unauth.status_code == 401, f"Expected 401 for unauthenticated, got {res_dl_unauth.status_code}"

    # Cleanup
    await db["users"].delete_many({"tenant_id": {"$in": [tenant_1, tenant_2]}, "id": {"$in": [pat_a_id, pat_b_id, pat_c_tenant2_id]}})
    await db["user_sessions"].delete_many({"tenant_id": {"$in": [tenant_1, tenant_2]}, "id": {"$in": [sess_a, sess_b, sess_c]}})
    await db["insurance_documents"].delete_one({"tenant_id": tenant_1, "id": doc_a_id})

    print("\nPA-14 SECURITY ACCESS CONTROL TESTS COMPLETED SUCCESSFULLY 100%!")


if __name__ == "__main__":
    asyncio.run(main())

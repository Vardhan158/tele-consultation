"""Verification script for Insurance Consent Agreement Document Definition & Document Reconciliation."""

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

    pat_id = f"pat-cons-{sfx}"
    sess_id = f"sess-cons-{sfx}"
    apt_id = f"apt-cons-{sfx}"

    # Seed Patient and Session
    await db["users"].insert_one({
        "id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient Consent {sfx}", "email": f"cons-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now
    })
    await db["user_sessions"].insert_one({
        "id": sess_id, "tenant_id": tenant_id, "user_id": pat_id, "token_hash": token_hash(sess_id), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now
    })

    # Seed Completed Appointment with prescription_required = False (Not Applicable rx)
    await db["appointments"].insert_one({
        "id": apt_id, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": "doc-123", "status": "completed", "payment_status": "captured", "prescription_required": False, "starts_at": (now - timedelta(hours=2)).isoformat(), "ends_at": (now - timedelta(hours=1)).isoformat(), "created_at": now.isoformat()
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_id)

        # Test 1: Fetch Authoritative Consent Document Definition
        res_doc = await client.get("/api/v1/patient/insurance/claim-consent/document")
        print(f"Test 1: Consent Definition GET -> Status {res_doc.status_code}")
        assert res_doc.status_code == 200, res_doc.text
        doc_data = res_doc.json()
        assert doc_data["title"] is not None
        assert len(doc_data["sections"]) == 5
        print(f"Consent Document Title: {doc_data['title']}")
        print(f"Sections Count: {len(doc_data['sections'])}")
        for sec in doc_data["sections"]:
            assert sec["heading"] is not None and len(sec["heading"]) > 0
            assert sec["body"] is not None and len(sec["body"]) > 0
            print(f"  - Section: {sec['heading']}")

        # Test 2: Fetch Claim Consent Status & Authorized Scope Documents Reconciliation
        res_cons = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/claim-consent")
        print(f"Test 2: Claim Consent Status GET -> Status {res_cons.status_code}")
        assert res_cons.status_code == 200, res_cons.text
        cons_data = res_cons.json()
        auth_docs_count = len(cons_data["authorized_documents"])
        print(f"Authorized Documents Count in Consent Scope: {auth_docs_count}")

        # Test 3: Fetch Claim Dossier & Reconcile Document Counts
        res_doss = await client.get(f"/api/v1/patient/insurance/appointments/{apt_id}/claim-dossier")
        assert res_doss.status_code == 200, res_doss.text
        doss_data = res_doss.json()
        print(f"Dossier Total Documents (All Items): {len(doss_data['documents'])}")
        print(f"Dossier Collected Documents (Excluding Not Applicable): {doss_data['total_documents_collected']}")

        # Verify reconciliation: Collected documents (excluding Not Applicable) matches authorized documents count
        assert doss_data['total_documents_collected'] == auth_docs_count

    # Cleanup
    await db["users"].delete_one({"tenant_id": tenant_id, "id": pat_id})
    await db["user_sessions"].delete_one({"tenant_id": tenant_id, "id": sess_id})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": apt_id})

    print("\nALL CONSENT AGREEMENT DEFINITION AND DOCUMENT RECONCILIATION TESTS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

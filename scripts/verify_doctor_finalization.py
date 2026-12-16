"""Verification script for Doctor Portal post-consultation finalization workflow."""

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

    doc_id = f"doc-fin-{sfx}"
    pat_id = f"pat-fin-{sfx}"
    apt_id = f"apt-fin-{sfx}"
    other_doc_id = f"doc-other-{sfx}"

    sess_doc = f"sess-doc-{sfx}"
    sess_other_doc = f"sess-other-doc-{sfx}"

    # 1. Seed Doctor, Patient, and Other Doctor
    await db["users"].insert_many([
        {"id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. Treating {sfx}", "email": f"doc-{sfx}@teleconsult.local", "role": "doctor", "created_at": now},
        {"id": other_doc_id, "user_id": other_doc_id, "tenant_id": tenant_id, "full_name": f"Dr. Other {sfx}", "email": f"otherdoc-{sfx}@teleconsult.local", "role": "doctor", "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient Fin {sfx}", "email": f"patfin-{sfx}@teleconsult.local", "role": "patient", "created_at": now},
    ])
    await db["doctors"].insert_one({
        "id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. Treating {sfx}", "email": f"doc-{sfx}@teleconsult.local", "approval_status": "approved", "created_at": now
    })
    await db["doctors"].insert_one({
        "id": other_doc_id, "user_id": other_doc_id, "tenant_id": tenant_id, "full_name": f"Dr. Other {sfx}", "email": f"otherdoc-{sfx}@teleconsult.local", "approval_status": "approved", "created_at": now
    })

    await db["user_sessions"].insert_many([
        {"id": sess_doc, "tenant_id": tenant_id, "user_id": doc_id, "token_hash": token_hash(sess_doc), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        {"id": sess_other_doc, "tenant_id": tenant_id, "user_id": other_doc_id, "token_hash": token_hash(sess_other_doc), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
    ])

    # 2. Seed Past Appointment in CHECKED_IN status (expired joining window)
    await db["appointments"].insert_one({
        "id": apt_id,
        "tenant_id": tenant_id,
        "patient_id": pat_id,
        "doctor_id": doc_id,
        "status": "checked_in",
        "payment_status": "captured",
        "starts_at": (now - timedelta(hours=5)).isoformat(),
        "ends_at": (now - timedelta(hours=4)).isoformat(),
        "created_at": now.isoformat(),
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        # Step 1: Doctor saves draft clinical note
        client.cookies.set("teleconsult_session", sess_doc)
        res_note = await client.post(f"/doctor/appointments/{apt_id}/notes", json={"content_reference": "Patient presented with mild fever. Advised rest."})
        print(f"Step 1: Save Draft Note Status: {res_note.status_code}")
        assert res_note.status_code == 201, res_note.text
        note_id = res_note.json()["id"]

        # Step 2: Other Doctor attempts to finalize -> MUST REJECT 403
        client.cookies.set("teleconsult_session", sess_other_doc)
        res_unauth = await client.post(f"/doctor/appointments/{apt_id}/notes/{note_id}/finalize", json={"prescription_required": False})
        print(f"Step 2: Unauthorized Finalization Status: {res_unauth.status_code}")
        assert res_unauth.status_code == 403, res_unauth.text

        # Step 3: Treating Doctor finalizes consultation & explicitly records prescription_required = False
        client.cookies.set("teleconsult_session", sess_doc)
        res_fin = await client.post(f"/doctor/appointments/{apt_id}/notes/{note_id}/finalize", json={"prescription_required": False})
        print(f"Step 3: Treating Doctor Finalize Status: {res_fin.status_code}")
        assert res_fin.status_code == 200, res_fin.text
        assert res_fin.json()["appointment_status"] == "completed"

        # Step 4: Verify DB records updated atomically
        apt_db = await db["appointments"].find_one({"tenant_id": tenant_id, "id": apt_id})
        assert apt_db["status"] == "completed"
        assert apt_db["prescription_required"] is False

        sum_db = await db["consultation_summaries"].find_one({"tenant_id": tenant_id, "appointment_id": apt_id})
        assert sum_db is not None
        assert sum_db["status"] == "finalized"
        assert sum_db["prescription_required"] is False

        # Step 5: Duplicate Finalization Rejection -> MUST REJECT 409
        res_dup = await client.post(f"/doctor/appointments/{apt_id}/notes/{note_id}/finalize", json={"prescription_required": False})
        print(f"Step 5: Duplicate Finalize Attempt Status: {res_dup.status_code}")
        assert res_dup.status_code == 409, res_dup.text

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [doc_id, other_doc_id, pat_id]}})
    await db["doctors"].delete_many({"tenant_id": tenant_id, "id": {"$in": [doc_id, other_doc_id]}})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_doc, sess_other_doc]}})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": apt_id})
    await db["clinical_notes"].delete_one({"tenant_id": tenant_id, "id": note_id})
    await db["consultation_summaries"].delete_one({"tenant_id": tenant_id, "appointment_id": apt_id})

    print("\nDOCTOR POST-CONSULTATION FINALIZATION VERIFICATION PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

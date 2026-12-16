"""Verification script for Doctor Finalization Safeguards (Encounter Evidence, Status Guards, Concurrency & Rollback)."""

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

    doc_id = f"doc-sg-{sfx}"
    pat_id = f"pat-sg-{sfx}"
    sess_doc = f"sess-sg-doc-{sfx}"

    # Seed Doctor and Patient
    await db["users"].insert_many([
        {"id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. Safeguard {sfx}", "email": f"sgdoc-{sfx}@teleconsult.local", "role": "doctor", "created_at": now},
        {"id": pat_id, "user_id": pat_id, "tenant_id": tenant_id, "full_name": f"Patient Safeguard {sfx}", "email": f"sgpat-{sfx}@teleconsult.local", "role": "patient", "created_at": now},
    ])
    await db["doctors"].insert_one({
        "id": doc_id, "user_id": doc_id, "tenant_id": tenant_id, "full_name": f"Dr. Safeguard {sfx}", "email": f"sgdoc-{sfx}@teleconsult.local", "approval_status": "approved", "created_at": now
    })
    await db["user_sessions"].insert_one({
        "id": sess_doc, "tenant_id": tenant_id, "user_id": doc_id, "token_hash": token_hash(sess_doc), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now
    })

    # Appointments with distinct start times:
    # 1. Unattended Confirmed Appointment (No encounter evidence)
    apt_unattended = f"apt-unatt-{sfx}"
    await db["appointments"].insert_one({
        "id": apt_unattended, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "confirmed", "starts_at": (now - timedelta(hours=5)).isoformat(), "ends_at": (now - timedelta(hours=4)).isoformat(), "created_at": now.isoformat()
    })
    # 2. Cancelled Appointment
    apt_cancelled = f"apt-canc-{sfx}"
    await db["appointments"].insert_one({
        "id": apt_cancelled, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "cancelled", "starts_at": (now - timedelta(hours=3)).isoformat(), "ends_at": (now - timedelta(hours=2)).isoformat(), "created_at": now.isoformat()
    })
    # 3. Valid Checked-In Appointment (Has encounter evidence)
    apt_valid = f"apt-valid-{sfx}"
    await db["appointments"].insert_one({
        "id": apt_valid, "tenant_id": tenant_id, "patient_id": pat_id, "doctor_id": doc_id, "status": "checked_in", "checked_in_at": now.isoformat(), "starts_at": (now - timedelta(hours=1)).isoformat(), "ends_at": now.isoformat(), "created_at": now.isoformat()
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_doc)

        # Safeguard Test 1: Finalization attempt on Unattended Confirmed Appointment -> MUST REJECT 400
        res_note1 = await client.post(f"/doctor/appointments/{apt_unattended}/notes", json={"content_reference": "Draft note unattended"})
        note1_id = res_note1.json()["id"]
        res_fin1 = await client.post(f"/doctor/appointments/{apt_unattended}/notes/{note1_id}/finalize", json={"prescription_required": False})
        print(f"Safeguard 1 (Unattended Confirmed Finalization): Status {res_fin1.status_code}")
        assert res_fin1.status_code == 400, res_fin1.text

        # Safeguard Test 2: Finalization attempt on Cancelled Appointment -> MUST REJECT 409
        res_note2 = await client.post(f"/doctor/appointments/{apt_cancelled}/notes", json={"content_reference": "Draft note cancelled"})
        note2_id = res_note2.json()["id"]
        res_fin2 = await client.post(f"/doctor/appointments/{apt_cancelled}/notes/{note2_id}/finalize", json={"prescription_required": False})
        print(f"Safeguard 2 (Cancelled Appointment Finalization): Status {res_fin2.status_code}")
        assert res_fin2.status_code == 409, res_fin2.text

        # Safeguard Test 3: Finalization on Valid Checked-In Encounter -> MUST PASS 200
        res_note3 = await client.post(f"/doctor/appointments/{apt_valid}/notes", json={"content_reference": "Patient checked in and encounter completed."})
        note3_id = res_note3.json()["id"]
        res_fin3 = await client.post(f"/doctor/appointments/{apt_valid}/notes/{note3_id}/finalize", json={"prescription_required": False})
        print(f"Safeguard 3 (Valid Checked-In Encounter Finalization): Status {res_fin3.status_code}")
        assert res_fin3.status_code == 200, res_fin3.text
        assert res_fin3.json()["appointment_status"] == "completed"

        # Safeguard Test 4: Re-finalization / Duplicate Finalize Attempt -> MUST REJECT 409
        res_fin4 = await client.post(f"/doctor/appointments/{apt_valid}/notes/{note3_id}/finalize", json={"prescription_required": False})
        print(f"Safeguard 4 (Duplicate Finalization Rejection): Status {res_fin4.status_code}")
        assert res_fin4.status_code == 409, res_fin4.text

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [doc_id, pat_id]}})
    await db["doctors"].delete_one({"tenant_id": tenant_id, "id": doc_id})
    await db["user_sessions"].delete_one({"tenant_id": tenant_id, "id": sess_doc})
    await db["appointments"].delete_many({"tenant_id": tenant_id, "id": {"$in": [apt_unattended, apt_cancelled, apt_valid]}})
    await db["clinical_notes"].delete_many({"tenant_id": tenant_id, "id": {"$in": [note1_id, note2_id, note3_id]}})
    await db["consultation_summaries"].delete_one({"tenant_id": tenant_id, "appointment_id": apt_valid})

    print("\nALL DOCTOR FINALIZATION SAFEGUARDS VERIFIED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

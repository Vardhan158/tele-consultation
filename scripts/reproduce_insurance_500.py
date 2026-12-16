"""Diagnostic & Verification script for all 3 insurance claim endpoints."""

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
    patient_id = f"pat-bug-{sfx}"
    apt_id = f"apt-bug-{sfx}"

    await db["users"].insert_one({
        "id": patient_id,
        "user_id": patient_id,
        "tenant_id": tenant_id,
        "full_name": f"Patient Bug {sfx}",
        "email": f"patbug-{sfx}@teleconsult.local",
        "role": "patient",
        "verified_at": now,
        "created_at": now,
    })
    sess_id = f"sess-bug-{sfx}"
    await db["user_sessions"].insert_one({
        "id": sess_id,
        "tenant_id": tenant_id,
        "user_id": patient_id,
        "token_hash": token_hash(sess_id),
        "created_at": now,
        "expires_at": now + timedelta(hours=2),
        "last_seen_at": now,
    })

    await db["appointments"].insert_one({
        "id": apt_id,
        "appointment_id": apt_id,
        "tenant_id": tenant_id,
        "patient_id": patient_id,
        "doctor_id": "doc-123",
        "status": "completed",
        "payment_status": "captured",
        "starts_at": (now - timedelta(hours=2)).isoformat(),
        "ends_at": (now - timedelta(hours=1)).isoformat(),
        "created_at": now.isoformat(),
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        client.cookies.set("teleconsult_session", sess_id)

        # 1. Test Claim Eligibility
        url_elig = f"/api/v1/patient/insurance/appointments/{apt_id}/claim-eligibility"
        res_elig = await client.get(url_elig)
        print(f"1. GET {url_elig} -> Status {res_elig.status_code}")
        assert res_elig.status_code == 200, res_elig.text

        # 2. Test Claim Dossier
        url_doss = f"/api/v1/patient/insurance/appointments/{apt_id}/claim-dossier"
        res_doss = await client.get(url_doss)
        print(f"2. GET {url_doss} -> Status {res_doss.status_code}")
        assert res_doss.status_code == 200, res_doss.text

        # 3. Test Claim Consent
        url_cons = f"/api/v1/patient/insurance/appointments/{apt_id}/claim-consent"
        res_cons = await client.get(url_cons)
        print(f"3. GET {url_cons} -> Status {res_cons.status_code}")
        assert res_cons.status_code == 200, res_cons.text

        # 4. Unauthorized Cross-Patient Access Test
        sess_other = f"sess-other-{sfx}"
        await db["user_sessions"].insert_one({
            "id": sess_other,
            "tenant_id": tenant_id,
            "user_id": f"pat-other-{sfx}",
            "token_hash": token_hash(sess_other),
            "created_at": now,
            "expires_at": now + timedelta(hours=2),
            "last_seen_at": now,
        })
        client.cookies.set("teleconsult_session", sess_other)
        res_unauth = await client.get(url_elig)
        print(f"4. Cross-Patient GET {url_elig} -> Status {res_unauth.status_code}")
        assert res_unauth.status_code in {401, 403, 404}, res_unauth.text

    # Cleanup
    await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [patient_id, f"pat-other-{sfx}"]}})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "id": {"$in": [sess_id, sess_other]}})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": apt_id})

    print("\nALL 3 INSURANCE ENDPOINTS VERIFIED 100% WITH HTTP 200 OK & ACCESS REJECTION!")


if __name__ == "__main__":
    asyncio.run(main())

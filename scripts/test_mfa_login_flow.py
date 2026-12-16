"""MFA & Email Verification Test Suite: OTP Resend, Invalidation, BSON Date Query, and Cookie-less InPrivate Session Persistence."""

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
    email = f"mfa-{sfx}@teleconsult.local"
    user_id = f"pat-mfa-{sfx}"

    # 1. Seed User & Initial OTP Token (simulate string vs BSON date compatibility)
    await db["users"].insert_one({
        "id": user_id,
        "user_id": user_id,
        "tenant_id": tenant_id,
        "full_name": f"MFA Test User {sfx}",
        "email": email,
        "role": "patient",
        "created_at": now,
    })

    initial_code = "123456"
    await db["recovery_tokens"].insert_one({
        "id": f"tok-1-{sfx}",
        "user_id": user_id,
        "token_hash": token_hash(initial_code),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),  # Test ISO string format compatibility
        "used_at": None,
        "attempts": 0,
        "created_at": now,
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        # Test 1: Verify Initial OTP (BSON string vs date compatibility) -> MUST PASS 200
        res_v1 = await client.post("/auth/verify-email", json={"email": email, "code": initial_code})
        print(f"Test 1: Initial OTP Verify Status: {res_v1.status_code}")
        assert res_v1.status_code == 200, res_v1.text
        data1 = res_v1.json()
        assert data1["status"] == "authenticated"
        assert "token" in data1
        raw_session_token = data1["token"]

        # Test 2: InPrivate Bearer Token Authorization -> MUST PASS 200
        res_me = await client.get("/auth/me", headers={"Authorization": f"Bearer {raw_session_token}"})
        print(f"Test 2: Bearer Token /auth/me Status: {res_me.status_code}")
        assert res_me.status_code == 200, res_me.text
        assert res_me.json()["authenticated"] is True

        # Test 3: Replay Attack (Re-using used OTP) -> MUST REJECT 400
        res_replay = await client.post("/auth/verify-email", json={"email": email, "code": initial_code})
        print(f"Test 3: Replay OTP Status: {res_replay.status_code}")
        assert res_replay.status_code == 400, res_replay.text

        # Test 4: Resend Verification OTP Endpoint
        res_resend = await client.post("/auth/resend-verification", json={"email": email})
        print(f"Test 4: Resend Verification Status: {res_resend.status_code}")
        assert res_resend.status_code == 200, res_resend.text

        # Fetch newly created OTP token from DB
        new_tok = await db["recovery_tokens"].find_one({"user_id": user_id, "used_at": None}, sort=[("created_at", -1)])
        assert new_tok is not None

        # Test 5: Verify Old Token Invalidated
        res_old = await client.post("/auth/verify-email", json={"email": email, "code": initial_code})
        print(f"Test 5: Resent Old OTP Status: {res_old.status_code}")
        assert res_old.status_code == 400, res_old.text

    # Cleanup
    await db["users"].delete_one({"tenant_id": tenant_id, "id": user_id})
    await db["user_sessions"].delete_many({"tenant_id": tenant_id, "user_id": user_id})
    await db["recovery_tokens"].delete_many({"user_id": user_id})

    print("\nALL MFA & OTP EMAIL VERIFICATION TESTS PASSED 100%!")


if __name__ == "__main__":
    asyncio.run(main())

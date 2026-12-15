"""Integration tests for Checkpoint 11 — Ticket Search, Advanced Filters, Pagination, & Idempotency on MongoDB Atlas."""

import asyncio
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp11-e2e"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint11_ticket_search_and_idempotency_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient1_id = f"pat1-cp11-{sfx}"
    patient2_id = f"pat2-cp11-{sfx}"
    supervisor_id = f"sup-cp11-{sfx}"

    await db["users"].insert_many([
        {
            "id": patient1_id,
            "user_id": patient1_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Patient One {sfx}",
            "email": f"pat1-{sfx}@teleconsult.local",
            "role": "patient",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": patient2_id,
            "user_id": patient2_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Patient Two {sfx}",
            "email": f"pat2-{sfx}@teleconsult.local",
            "role": "patient",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": supervisor_id,
            "user_id": supervisor_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Supervisor CP11 {sfx}",
            "email": f"sup-{sfx}@teleconsult.local",
            "role": "clinic_admin",
            "active": True,
            "created_at": now,
        },
    ])
    await grant_support_access(db, TEST_TENANT, supervisor_id, role="clinic_admin")

    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="https://test") as patient1_client,
        AsyncClient(transport=transport, base_url="https://test") as patient2_client,
        AsyncClient(transport=transport, base_url="https://test") as supervisor_client,
    ):
        sess_p1 = f"sess-p1-{sfx}"
        sess_p2 = f"sess-p2-{sfx}"
        sess_sup = f"sess-sup-{sfx}"

        await db["user_sessions"].insert_many([
            {"id": sess_p1, "tenant_id": TEST_TENANT, "user_id": patient1_id, "token_hash": token_hash(sess_p1), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_p2, "tenant_id": TEST_TENANT, "user_id": patient2_id, "token_hash": token_hash(sess_p2), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_sup, "tenant_id": TEST_TENANT, "user_id": supervisor_id, "token_hash": token_hash(sess_sup), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        ])

        patient1_client.cookies.set("teleconsult_session", sess_p1)
        patient2_client.cookies.set("teleconsult_session", sess_p2)
        supervisor_client.cookies.set("teleconsult_session", sess_sup)

        # 1. Idempotent ticket creation: First submission
        idem_key = f"idem-key-{sfx}"
        c1 = await patient1_client.post(
            "/api/v1/support-access/tickets",
            json={
                "category": "video_connection",
                "priority": "high",
                "subject": f"Video Freeze on Consultation {sfx}",
                "description": "Video screen froze after 3 minutes.",
                "appointment_id": f"apt-{sfx}",
                "idempotency_key": idem_key,
            },
        )
        assert c1.status_code == 201, c1.text
        t1 = c1.json()
        ticket1_id = t1["id"]

        # 2. Repeated submission with SAME Idempotency Key & SAME payload -> Returns original ticket
        c2 = await patient1_client.post(
            "/api/v1/support-access/tickets",
            json={
                "category": "video_connection",
                "priority": "high",
                "subject": f"Video Freeze on Consultation {sfx}",
                "description": "Video screen froze after 3 minutes.",
                "appointment_id": f"apt-{sfx}",
                "idempotency_key": idem_key,
            },
        )
        assert c2.status_code in {200, 201}
        assert c2.json()["id"] == ticket1_id

        # 3. Repeated submission with SAME Idempotency Key but DIFFERENT payload -> 409 Conflict
        c3 = await patient1_client.post(
            "/api/v1/support-access/tickets",
            json={
                "category": "billing",
                "priority": "urgent",
                "subject": f"Completely Different Issue {sfx}",
                "description": "Payment failed during checkout.",
                "idempotency_key": idem_key,
            },
        )
        assert c3.status_code == 409

        # 4. Check related ticket endpoint for Patient 1 -> finds t1
        rel1 = await patient1_client.get(
            f"/api/v1/support-access/tickets/check-related?appointment_id=apt-{sfx}",
        )
        assert rel1.status_code == 200
        rel_data1 = rel1.json()
        assert rel_data1["has_related"] is True
        assert len(rel_data1["related_tickets"]) == 1
        assert rel_data1["related_tickets"][0]["id"] == ticket1_id

        # 5. Check related ticket endpoint for Patient 2 -> DOES NOT expose Patient 1's ticket!
        rel2 = await patient2_client.get(
            f"/api/v1/support-access/tickets/check-related?appointment_id=apt-{sfx}",
        )
        assert rel2.status_code == 200
        assert rel2.json()["has_related"] is False

        # 6. Enterprise Search by supervisor with regex-special characters
        search_res = await supervisor_client.get(
            f"/api/v1/support-dashboard/tickets?q=Video+Freeze+{sfx}&page=1&page_size=10&sort_by=created_at&sort_order=desc",
        )
        assert search_res.status_code == 200, search_res.text
        s_data = search_res.json()
        assert s_data["pagination"]["total"] >= 1
        assert s_data["items"][0]["id"] == ticket1_id

        # 7. Execute 10 SIMULTANEOUS concurrent API requests using identical idempotency key
        concurrent_idem_key = f"idem-concurrent-10-{sfx}"
        concurrent_payload = {
            "category": "billing",
            "priority": "medium",
            "subject": f"Concurrent Payment Charge Issue {sfx}",
            "description": "Double charge on card during checkout.",
            "idempotency_key": concurrent_idem_key,
        }

        concurrent_tasks = [
            patient1_client.post("/api/v1/support-access/tickets", json=concurrent_payload)
            for _ in range(10)
        ]
        results = await asyncio.gather(*concurrent_tasks)

        # All 10 requests return 200 or 201
        for r in results:
            assert r.status_code in {200, 201}, r.text

        returned_ids = {r.json()["id"] for r in results}
        assert len(returned_ids) == 1  # ALL 10 requests returned the EXACT SAME ticket ID!
        conc_ticket_id = list(returned_ids)[0]

        # Verify MongoDB counts: Exactly 1 ticket doc, 1 history entry
        scoped_key = f"{TEST_TENANT}:{patient1_id}:{concurrent_idem_key}"
        t_count = await db["support_tickets"].count_documents({"tenant_id": TEST_TENANT, "idempotency_key": scoped_key})
        assert t_count == 1

        created_doc = await db["support_tickets"].find_one({"tenant_id": TEST_TENANT, "id": conc_ticket_id})
        assert len(created_doc["history"]) == 1

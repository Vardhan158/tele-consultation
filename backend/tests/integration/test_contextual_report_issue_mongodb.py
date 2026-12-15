"""Integration tests for Checkpoint 14 — TEST 1 (Unauthorized Ticket Creation) and TEST 2 (Contextual Reference Persistence) on MongoDB Atlas."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp14-e2e"
OTHER_TENANT = "tenant-other-xyz"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint14_unauthorized_and_contextual_persistence_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient1_id = f"pat1-cp14-{sfx}"
    patient2_id = f"pat2-cp14-{sfx}"
    doctor1_id = f"doc1-cp14-{sfx}"
    doctor2_id = f"doc2-cp14-{sfx}"
    supervisor_id = f"sup-cp14-{sfx}"

    apt1_id = f"apt1-cp14-{sfx}"
    pay1_id = f"pay1-cp14-{sfx}"
    claim1_id = f"claim1-cp14-{sfx}"
    payout1_id = f"payout1-cp14-{sfx}"

    # Seed Users
    await db["users"].insert_many([
        {"id": patient1_id, "user_id": patient1_id, "tenant_id": TEST_TENANT, "full_name": f"Patient One {sfx}", "email": f"pat1-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": patient2_id, "user_id": patient2_id, "tenant_id": TEST_TENANT, "full_name": f"Patient Two {sfx}", "email": f"pat2-{sfx}@teleconsult.local", "role": "patient", "verified_at": now, "created_at": now},
        {"id": doctor1_id, "user_id": doctor1_id, "tenant_id": TEST_TENANT, "full_name": f"Doctor One {sfx}", "email": f"doc1-{sfx}@teleconsult.local", "role": "doctor", "verified_at": now, "created_at": now},
        {"id": doctor2_id, "user_id": doctor2_id, "tenant_id": TEST_TENANT, "full_name": f"Doctor Two {sfx}", "email": f"doc2-{sfx}@teleconsult.local", "role": "doctor", "verified_at": now, "created_at": now},
        {"id": supervisor_id, "user_id": supervisor_id, "tenant_id": TEST_TENANT, "full_name": f"Supervisor {sfx}", "email": f"sup-{sfx}@teleconsult.local", "role": "clinic_admin", "active": True, "created_at": now},
    ])
    await db["doctors"].insert_one({"id": doctor1_id, "user_id": doctor1_id, "tenant_id": TEST_TENANT, "full_name": f"Doctor One {sfx}"})
    await grant_support_access(db, TEST_TENANT, supervisor_id, role="clinic_admin")

    # Seed Patient 1 Resources (Owned by Patient 1)
    await db["appointments"].insert_one({
        "id": apt1_id, "tenant_id": TEST_TENANT, "patient_id": patient1_id, "doctor_id": doctor1_id, "status": "completed",
        "starts_at": now - timedelta(hours=2), "ends_at": now - timedelta(hours=1), "created_at": now.isoformat(),
    })
    await db["payments"].insert_one({
        "id": pay1_id, "tenant_id": TEST_TENANT, "appointment_id": apt1_id, "patient_id": patient1_id, "amount_paise": 150000, "status": "captured", "created_at": now.isoformat(),
    })
    await db["insurance_claims"].insert_one({
        "id": claim1_id, "claim_number": f"CLAIM-{sfx}", "tenant_id": TEST_TENANT, "patient_id": patient1_id, "appointment_id": apt1_id, "status": "under_review", "created_at": now.isoformat(),
    })

    # Seed Doctor 1 Payout Record (Owned by Doctor 1)
    await db["doctor_payout_ledger"].insert_one({
        "id": payout1_id, "payout_reference": payout1_id, "tenant_id": TEST_TENANT, "doctor_id": doctor1_id, "appointment_id": apt1_id, "payment_id": pay1_id, "gross_amount_paise": 150000, "net_payable_paise": 114750, "status": "settlement_ready", "created_at": now.isoformat(),
    })

    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="https://test") as patient1_client,
        AsyncClient(transport=transport, base_url="https://test") as patient2_client,
        AsyncClient(transport=transport, base_url="https://test") as doctor2_client,
    ):
        sess_p1 = f"sess-p1-{sfx}"
        sess_p2 = f"sess-p2-{sfx}"
        sess_d2 = f"sess-d2-{sfx}"
        sess_revoked = f"sess-rev-{sfx}"

        await db["user_sessions"].insert_many([
            {"id": sess_p1, "tenant_id": TEST_TENANT, "user_id": patient1_id, "token_hash": token_hash(sess_p1), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_p2, "tenant_id": TEST_TENANT, "user_id": patient2_id, "token_hash": token_hash(sess_p2), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_d2, "tenant_id": TEST_TENANT, "user_id": doctor2_id, "token_hash": token_hash(sess_d2), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_revoked, "tenant_id": TEST_TENANT, "user_id": patient1_id, "token_hash": token_hash(sess_revoked), "created_at": now, "expires_at": now + timedelta(hours=2), "revoked_at": now},
        ])

        patient1_client.cookies.set("teleconsult_session", sess_p1)
        patient2_client.cookies.set("teleconsult_session", sess_p2)
        doctor2_client.cookies.set("teleconsult_session", sess_d2)

        # Count tickets before security test
        init_ticket_count = await db["support_tickets"].count_documents({"tenant_id": TEST_TENANT})

        # =========================================================================
        # TEST 1: UNAUTHORIZED TICKET CREATION (SECURITY NEGATIVE TESTS)
        # =========================================================================

        # 1. Patient 2 attempts ticket referencing Patient 1's appointment ID -> 403 Forbidden
        r1 = await patient2_client.post("/api/v1/support-access/tickets", json={
            "category": "appointment", "priority": "high", "subject": "Unauthorized Apt Access Attempt", "description": "Testing unowned appointment.",
            "appointment_id": apt1_id, "idempotency_key": f"unauth-1-{sfx}",
        })
        assert r1.status_code == 403, r1.text
        assert "Unauthorized" in r1.json()["detail"]

        # 2. Patient 2 attempts ticket referencing Patient 1's payment ID -> 403 Forbidden
        r2 = await patient2_client.post("/api/v1/support-access/tickets", json={
            "category": "billing", "priority": "high", "subject": "Unauthorized Pay Access Attempt", "description": "Testing unowned payment.",
            "payment_id": pay1_id, "idempotency_key": f"unauth-2-{sfx}",
        })
        assert r2.status_code == 403, r2.text

        # 3. Patient 2 attempts ticket referencing Patient 1's insurance claim ID in context -> 403 Forbidden
        r3 = await patient2_client.post("/api/v1/support-access/tickets", json={
            "category": "insurance", "priority": "high", "subject": "Unauthorized Claim Access Attempt", "description": "Testing unowned claim.",
            "idempotency_key": f"unauth-3-{sfx}", "context_metadata": {"insurance_claim_id": claim1_id},
        })
        assert r3.status_code == 403, r3.text

        # 4. Doctor 2 attempts ticket referencing Doctor 1's payout reference -> 403 Forbidden
        r4 = await doctor2_client.post("/api/v1/support-access/tickets", json={
            "category": "billing", "priority": "high", "subject": "Unauthorized Payout Access Attempt", "description": "Testing unowned payout.",
            "idempotency_key": f"unauth-4-{sfx}", "context_metadata": {"payout_reference": payout1_id},
        })
        assert r4.status_code == 403, r4.text

        # 5. Revoked session token attempt -> 401 Unauthorized
        async with AsyncClient(transport=transport, base_url="https://test") as revoked_client:
            revoked_client.cookies.set("teleconsult_session", sess_revoked)
            r5 = await revoked_client.post("/api/v1/support-access/tickets", json={
                "category": "general", "subject": "Revoked Session Attempt", "description": "Testing revoked token.",
            })
            assert r5.status_code == 401, r5.text

        # Confirm MongoDB Ticket Count Remains UNCHANGED (0 unauthorized tickets created)
        post_unauth_count = await db["support_tickets"].count_documents({"tenant_id": TEST_TENANT})
        assert post_unauth_count == init_ticket_count

        # =========================================================================
        # TEST 2: CONTEXTUAL REFERENCE PERSISTENCE
        # =========================================================================

        # A. Patient 1 creates Authorized Synthetic Insurance Ticket
        ins_idem = f"idem-ins-{sfx}"
        ins_res = await patient1_client.post("/api/v1/support-access/tickets", json={
            "category": "insurance", "priority": "high", "subject": f"Insurance Reimbursement Status #{claim1_id}",
            "description": "Enquiry regarding reimbursement claim document review.", "idempotency_key": ins_idem,
            "context_metadata": {
                "source_module": "insurance", "source_screen": "MyInsuranceScreen",
                "insurance_claim_id": claim1_id, "appointment_id": apt1_id,
            },
        })
        assert ins_res.status_code == 201, ins_res.text
        ins_t_id = ins_res.json()["id"]

        ins_ticket_doc = await db["support_tickets"].find_one({"tenant_id": TEST_TENANT, "id": ins_t_id})
        assert ins_ticket_doc is not None
        assert ins_ticket_doc["context_metadata"]["insurance_claim_id"] == claim1_id
        assert ins_ticket_doc["context_metadata"]["appointment_id"] == apt1_id
        assert ins_ticket_doc["context_metadata"]["source_module"] == "insurance"

        # Verify Related Ticket Retrieval using References
        rel_check = await patient1_client.get(f"/api/v1/support-access/tickets/check-related?appointment_id={apt1_id}")
        assert rel_check.status_code == 200, rel_check.text
        assert rel_check.json()["has_related"] is True

        # B. Doctor 1 creates Authorized Synthetic Doctor Payout Ticket
        async with AsyncClient(transport=transport, base_url="https://test") as doctor1_client:
            sess_d1 = f"sess-d1-{sfx}"
            await db["user_sessions"].insert_one({"id": sess_d1, "tenant_id": TEST_TENANT, "user_id": doctor1_id, "token_hash": token_hash(sess_d1), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now})
            doctor1_client.cookies.set("teleconsult_session", sess_d1)

            pay_idem = f"idem-pay-{sfx}"
            pay_res = await doctor1_client.post("/api/v1/support-access/tickets", json={
                "category": "billing", "priority": "high", "subject": f"Doctor Payout Discrepancy #{payout1_id}",
                "description": "Enquiry regarding TDS deduction calculation.", "idempotency_key": pay_idem,
                "context_metadata": {
                    "source_module": "doctor_payouts", "source_screen": "DoctorSettingsScreen",
                    "payout_reference": payout1_id, "payment_id": pay1_id,
                },
            })
            assert pay_res.status_code == 201, pay_res.text
            pay_t_id = pay_res.json()["id"]

            pay_ticket_doc = await db["support_tickets"].find_one({"tenant_id": TEST_TENANT, "id": pay_t_id})
            assert pay_ticket_doc is not None
            assert pay_ticket_doc["context_metadata"]["payout_reference"] == payout1_id
            assert pay_ticket_doc["context_metadata"]["payment_id"] == pay1_id

        # D. Confirm Financial & Clinical Records Remain 100% UNCHANGED in MongoDB
        apt_check = await db["appointments"].find_one({"tenant_id": TEST_TENANT, "id": apt1_id})
        pay_check = await db["payments"].find_one({"tenant_id": TEST_TENANT, "$or": [{"id": pay1_id}, {"appointment_id": apt1_id}]})
        payout_check = await db["doctor_payout_ledger"].find_one({"tenant_id": TEST_TENANT, "id": payout1_id})

        assert apt_check["status"] == "completed"
        assert pay_check is not None
        assert pay_check["status"] == "captured"
        assert pay_check["amount_paise"] == 150000
        assert payout_check["net_payable_paise"] == 114750

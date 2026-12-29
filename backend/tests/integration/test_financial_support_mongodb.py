"""Integration tests for Checkpoint 13 — Financial & Insurance Support Integration on MongoDB Atlas."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp13-e2e"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint13_financial_and_insurance_support_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient_id = f"pat-cp13-{sfx}"
    doctor_id = f"doc-cp13-{sfx}"
    supervisor_id = f"sup-cp13-{sfx}"

    payment_id = f"pay-cp13-{sfx}"
    apt_id = f"apt-cp13-{sfx}"
    claim_id = f"claim-cp13-{sfx}"

    await db["users"].insert_many([
        {
            "id": patient_id,
            "user_id": patient_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Patient CP13 {sfx}",
            "email": f"pat13-{sfx}@teleconsult.local",
            "role": "patient",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": doctor_id,
            "user_id": doctor_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Doctor CP13 {sfx}",
            "email": f"doc13-{sfx}@teleconsult.local",
            "role": "doctor",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": supervisor_id,
            "user_id": supervisor_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Supervisor CP13 {sfx}",
            "email": f"sup13-{sfx}@teleconsult.local",
            "role": "clinic_admin",
            "active": True,
            "created_at": now,
        },
    ])

    await db["doctors"].insert_one({
        "id": doctor_id,
        "user_id": doctor_id,
        "tenant_id": TEST_TENANT,
        "full_name": f"Doctor CP13 {sfx}",
        "pan_number": "ABCDE1234F",
        "pan_verified": True,
        "bank_account": {
            "account_number": "98765432101234",
            "ifsc_code": "KAIZ0001234",
        },
    })

    await grant_support_access(db, TEST_TENANT, supervisor_id, role="clinic_admin")

    # 1. Seed Appointment, Payment & Payout Ledger
    await db["appointments"].insert_one({
        "id": apt_id,
        "tenant_id": TEST_TENANT,
        "patient_id": patient_id,
        "doctor_id": doctor_id,
        "status": "completed",
        "payment_status": "captured",
        "starts_at": now - timedelta(hours=2),
        "ends_at": now - timedelta(hours=1),
        "created_at": now.isoformat(),
    })

    await db["payments"].insert_one({
        "id": payment_id,
        "tenant_id": TEST_TENANT,
        "appointment_id": apt_id,
        "patient_id": patient_id,
        "amount_paise": 150000,  # ₹1,500
        "currency": "INR",
        "status": "captured",
        "gateway": "razorpay",
        "transaction_reference": f"pay_ref_{sfx}",
        "invoice_id": f"inv_{sfx}",
        "created_at": now.isoformat(),
    })

    await db["doctor_payout_ledger"].insert_one({
        "id": f"payout-{sfx}",
        "tenant_id": TEST_TENANT,
        "payment_id": payment_id,
        "appointment_id": apt_id,
        "doctor_id": doctor_id,
        "currency": "INR",
        "financial_year": "2025-2026",
        "gross_amount_paise": 150000,
        "platform_fee_paise": 22500,  # 15% platform fee
        "taxable_amount_paise": 127500,
        "tds_section": "194J",
        "tds_rate": 0.10,
        "tds_withheld_paise": 12750,  # 10% TDS
        "net_payable_paise": 114750,  # ₹1,147.50
        "status": "settlement_ready",
        "created_at": now.isoformat(),
    })

    # 2. Seed Insurance Claim Record
    await db["insurance_claims"].insert_one({
        "id": claim_id,
        "claim_number": f"CLAIM-{sfx.upper()}",
        "tenant_id": TEST_TENANT,
        "patient_id": patient_id,
        "appointment_id": apt_id,
        "provider_name": "Star Health Insurance",
        "claim_amount": 1500.0,
        "status": "under_review",
        "submitted_documents": ["invoice", "prescription"],
        "missing_documents": ["consultation_summary"],
        "created_at": now.isoformat(),
    })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as supervisor_client:
        sess_sup = f"sess-sup13-{sfx}"
        hash_val = token_hash(sess_sup)
        await db["user_sessions"].insert_one({
            "id": sess_sup,
            "tenant_id": TEST_TENANT,
            "user_id": supervisor_id,
            "token_hash": hash_val,
            "created_at": now,
            "expires_at": now + timedelta(days=1),
            "last_seen_at": now,
        })
        supervisor_client.cookies.set("teleconsult_session", sess_sup, domain="test")
        supervisor_client.headers["Authorization"] = f"Bearer {sess_sup}"

        # A. Patient Payment Diagnostics Lookup
        pay_res = await supervisor_client.get(
            f"/api/v1/support-dashboard/payments/{payment_id}/diagnostics",
        )
        assert pay_res.status_code == 200, pay_res.text
        pay_data = pay_res.json()
        assert pay_data["amount_paise"] == 150000
        assert pay_data["status"] == "captured"
        assert pay_data["has_invoice"] is True

        # B. Doctor Financial Support Lookup (Read-Only)
        doc_res = await supervisor_client.get(
            f"/api/v1/support-dashboard/financial/doctors/{doctor_id}/payouts",
        )
        assert doc_res.status_code == 200, doc_res.text
        doc_data = doc_res.json()
        assert doc_data["pan_masked"] == "ABCD****F"
        assert doc_data["bank_account_masked"] == "XXXX-XXXX-1234"
        assert "ledger_summary" in doc_data

        # C. Insurance Claim Financial Support Lookup
        claim_res = await supervisor_client.get(
            f"/api/v1/support-dashboard/financial/insurance-claims/{claim_id}",
        )
        assert claim_res.status_code == 200, claim_res.text
        claim_data = claim_res.json()
        assert claim_data["verified_self_payment"] is True
        assert claim_data["status"] == "under_review"
        assert "consultation_summary" in claim_data["missing_documents"]

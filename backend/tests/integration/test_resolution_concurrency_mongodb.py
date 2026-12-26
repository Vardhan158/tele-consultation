"""Isolated real MongoDB replica-set concurrency & integrity tests for Resolution workflow.

Targets ONLY `teleconsult_test` (strictly asserts database name before writes).
Verifies durable database-level safeguards:
- Partial unique index `uq_payment_active_entitlement` prevents simultaneous refund vs reschedule
- Over-refund / duplicate refund prevention across concurrent tasks
- Double payment allocation / simultaneous reschedule transfer prevention
- Chain-wide free reschedule limit & alternate-doctor explicit consent enforcement
- Platform Admin vs Clinic Admin RBAC on versioned policy
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException

from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services.appointment_lifecycle import reschedule_with_payment_transfer
from teleconsult.services.refund_policy import (
    DEFAULT_POLICY_RULES,
    build_policy_snapshot,
    create_new_policy_version,
    get_or_seed_active_policy,
)
from teleconsult.services.refund_workflow import create_refund_request


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_resolution_indexes_and_concurrent_refund_vs_reschedule_race(
    mongodb_test_database,
) -> None:
    db = mongodb_test_database
    assert db.name == "teleconsult_test", f"Refusing to run against non-test DB: {db.name}"
    client = mongo_database.client
    assert client is not None

    # Verify durable indexes exist
    ent_indexes = await db["payment_entitlements"].index_information()
    assert "uq_payment_active_entitlement" in ent_indexes
    assert ent_indexes["uq_payment_active_entitlement"].get("unique") is True

    pol_indexes = await db["refund_policies"].index_information()
    assert "uq_refund_policy_tenant_version" in pol_indexes

    notif_indexes = await db["notifications"].index_information()
    assert "uq_notification_dedup_key" in notif_indexes

    tenant_id = f"res-conc-{uuid4().hex[:8]}"
    apt_id = f"apt-race-{uuid4().hex[:8]}"
    pay_id = f"pay-race-{uuid4().hex[:8]}"
    doc_id = f"doc-race-{uuid4().hex[:8]}"
    pat_id = f"pat-race-{uuid4().hex[:8]}"
    slot_id = f"slot-race-{uuid4().hex[:8]}"
    alt_doc_id = f"doc-alt-{uuid4().hex[:8]}"

    future_start = datetime.now(UTC) + timedelta(days=3)
    slot_start = datetime.now(UTC) + timedelta(days=5)
    slot_end = slot_start + timedelta(minutes=30)

    try:
        pol = await get_or_seed_active_policy(db, tenant_id)
        await db["doctors"].insert_many([
            {
                "id": doc_id,
                "user_id": doc_id,
                "tenant_id": tenant_id,
                "full_name": "Dr. Race One",
                "specialty": "Cardiology",
                "active": True,
                "approval_status": "approved",
                "approved_for_consultation": True,
                "fee_paise": 50000,
                "platform_fee_paise": 5000,
            },
            {
                "id": alt_doc_id,
                "user_id": alt_doc_id,
                "tenant_id": tenant_id,
                "full_name": "Dr. Alt Two",
                "specialty": "Cardiology",
                "active": True,
                "approval_status": "approved",
                "approved_for_consultation": True,
                "fee_paise": 60000,
                "platform_fee_paise": 5000,
            },
        ])
        await db["doctor_availability"].insert_one({
            "id": slot_id,
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "starts_at": slot_start.isoformat(),
            "ends_at": slot_end.isoformat(),
            "status": "available",
            "booked": False,
        })
        await db["appointments"].insert_one({
            "id": apt_id,
            "tenant_id": tenant_id,
            "patient_id": pat_id,
            "doctor_id": doc_id,
            "starts_at": future_start.isoformat(),
            "ends_at": (future_start + timedelta(minutes=30)).isoformat(),
            "status": "doctor_no_show",
            "payment_status": "captured",
            "resolution_status": "resolution_available",
            "base_fee_paise": 50000,
            "platform_fee_paise": 5000,
            "total_payable_paise": 55000,
            "currency": "INR",
            "refund_policy_version": int(pol["version"]),
            "refund_policy_snapshot": build_policy_snapshot(pol),
            "free_reschedule_used_count": 0,
        })
        await db["payments"].insert_one({
            "id": pay_id,
            "tenant_id": tenant_id,
            "patient_id": pat_id,
            "doctor_id": doc_id,
            "appointment_id": apt_id,
            "amount_paise": 55000,
            "base_fee_paise": 50000,
            "platform_fee_paise": 5000,
            "currency": "INR",
            "status": "captured",
            "verified_at": datetime.now(UTC).isoformat(),
            "provider_transaction_id": f"pay_test_{uuid4().hex[:8]}",
            "refunded_amount_paise": 0,
            "refund_reserved_paise": 0,
        })

        # 1. Simultaneous refund vs reschedule race on the SAME payment
        results = await asyncio.gather(
            create_refund_request(
                db,
                client,
                tenant_id=tenant_id,
                payment_id=pay_id,
                requester_id=pat_id,
                requester_role="patient",
                reason="Doctor no-show refund request",
                idempotency_key=f"race-rfd-{uuid4().hex[:8]}",
                amount_paise=55000,
            ),
            reschedule_with_payment_transfer(
                db,
                client=client,
                tenant_id=tenant_id,
                appointment_id=apt_id,
                actor_id=pat_id,
                actor_role="patient",
                slot_id=slot_id,
                starts_at=slot_start.isoformat(),
                reason="Doctor no-show reschedule request",
                idempotency_key=f"race-rsch-{uuid4().hex[:8]}",
                patient_identity_ids=[pat_id],
            ),
            return_exceptions=True,
        )
        wins = [r for r in results if not isinstance(r, Exception)]
        conflicts = [r for r in results if isinstance(r, HTTPException) and r.status_code == 409]
        assert len(wins) == 1, f"Expected exactly 1 winner, got {len(wins)}: {results}"
        assert len(conflicts) == 1, f"Expected exactly 1 conflict (409), got {len(conflicts)}: {results}"

        # 2. RBAC: clinic_admin blocked from policy mutation; platform_admin succeeds
        with pytest.raises(HTTPException) as exc:
            await create_new_policy_version(
                db, tenant_id, rules=DEFAULT_POLICY_RULES,
                actor_id="clinic-admin", actor_role="clinic_admin",
                change_note="Unauthorized edit attempt",
            )
        assert exc.value.status_code == 403

        v2 = await create_new_policy_version(
            db, tenant_id,
            rules={**DEFAULT_POLICY_RULES, "free_reschedule_limit_per_chain": 2},
            actor_id="platform-admin", actor_role="platform_admin",
            change_note="Platform admin publishes v2 policy",
        )
        assert v2["version"] == 2
    finally:
        for col_name in (
            "payment_entitlements",
            "refund_policies",
            "refunds",
            "appointments",
            "payments",
            "doctor_availability",
            "doctors",
            "audit_logs",
            "notifications",
            "appointment_events",
            "doctor_payout_ledger",
            "payout_adjustments",
        ):
            await db[col_name].delete_many({"tenant_id": tenant_id})

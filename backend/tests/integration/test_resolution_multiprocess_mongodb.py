"""Independent multi-process OS MongoDB replica-set concurrency tests (Checkpoint 07).

Spawns independent Python OS processes via `spawn` context, each opening its own
PyMongo async client against the isolated `teleconsult_test` Atlas replica set.
Proves database-level safeguards prevent races across separate workers:
1. Refund vs Reschedule race (mutual exclusion via `uq_payment_active_entitlement`)
2. Duplicate refund requests with different idempotency keys (no over-refunding)
3. Concurrent refund approvals (exact single provider submission)
4. Concurrent rescheduling transfers across two slots (no orphan appointments / double allocation)
5. Refund retry vs verified Razorpay webhook race (no duplicate gateway refund)
6. Worker interruption & recovery safety (no double-submit on interrupted `Processing` refund)
"""
from __future__ import annotations

import asyncio
import multiprocessing
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from teleconsult.services.refund_policy import (
    build_policy_snapshot,
    get_or_seed_active_policy,
)


def _worker_entrypoint(
    uri: str,
    db_name: str,
    tenant_id: str,
    task: dict[str, Any],
    ready_event: Any,
    go_event: Any,
    result_queue: Any,
) -> None:
    """Runs inside a completely independent OS process with its own MongoDB client."""
    assert db_name == "teleconsult_test", f"Refusing non-test database: {db_name}"
    os.environ["MONGODB_ENABLED"] = "true"
    os.environ["MONGODB_REPOSITORIES_ENABLED"] = "true"
    os.environ["MONGODB_URI"] = uri
    os.environ["MONGODB_DATABASE"] = db_name
    os.environ["TELECONSULT_DEFAULT_TENANT_ID"] = tenant_id

    async def _run() -> dict[str, Any]:
        from teleconsult.config.settings import get_settings as worker_settings
        from teleconsult.kernel.mongodb.client import mongo_database
        from teleconsult.services import refund_workflow as rw
        from teleconsult.services.appointment_lifecycle import (
            reschedule_with_payment_transfer,
        )

        worker_settings.cache_clear()
        await mongo_database.connect()
        db = mongo_database.database()
        assert db.name == "teleconsult_test", f"Refusing non-test DB: {db.name}"
        client = mongo_database.client
        assert client is not None

        def _fake_provider_submit(payment_ref: str, amount_paise: int, notes: dict[str, Any]):
            return {
                "id": f"rfnd_sim_{uuid4().hex[:10]}",
                "payment_id": payment_ref,
                "amount": amount_paise,
                "status": "processed",
                "notes": notes,
            }

        try:
            ready_event.set()
            while not go_event.is_set():
                await asyncio.sleep(0.002)

            action = task["action"]
            if action == "refund_request":
                try:
                    res = await rw.create_refund_request(
                        db,
                        client,
                        tenant_id=tenant_id,
                        payment_id=task["payment_id"],
                        requester_id=task["patient_id"],
                        requester_role="patient",
                        reason=task["reason"],
                        idempotency_key=task["idempotency_key"],
                        amount_paise=task["amount_paise"],
                    )
                    return {"pid": os.getpid(), "ok": True, "status": 201, "refund_id": res["id"]}
                except HTTPException as exc:
                    return {"pid": os.getpid(), "ok": False, "status": exc.status_code, "detail": str(exc.detail)}

            if action == "reschedule_transfer":
                try:
                    res = await reschedule_with_payment_transfer(
                        db,
                        client=client,
                        tenant_id=tenant_id,
                        appointment_id=task["appointment_id"],
                        actor_id=task["patient_id"],
                        actor_role="patient",
                        slot_id=task["slot_id"],
                        starts_at=task["starts_at"],
                        reason=task["reason"],
                        idempotency_key=task["idempotency_key"],
                        patient_identity_ids=[task["patient_id"]],
                    )
                    return {
                        "pid": os.getpid(),
                        "ok": True,
                        "status": 201,
                        "replacement_id": res.get("replacement_appointment_id"),
                    }
                except HTTPException as exc:
                    return {"pid": os.getpid(), "ok": False, "status": exc.status_code, "detail": str(exc.detail)}

            if action == "decide_refund":
                submit_calls = {"count": 0}

                async def _mock_submit(_db, _client, refund_doc, _approver_id):
                    submit_calls["count"] += 1
                    ref_id = f"rfnd_sim_{uuid4().hex[:10]}"
                    await _db["refunds"].update_one(
                        {"tenant_id": tenant_id, "id": refund_doc["id"]},
                        {"$set": {"status": "Processing", "provider_refund_id": ref_id}},
                    )
                    return {**refund_doc, "status": "Processing", "provider_refund_id": ref_id}

                try:
                    with patch.object(rw, "_submit_to_razorpay", side_effect=_mock_submit):
                        res = await rw.decide_refund_request(
                            db,
                            client,
                            tenant_id=tenant_id,
                            refund_id=task["refund_id"],
                            approver_id=task["approver_id"],
                            approver_role="finance",
                            decision="approve",
                            reason="Verified missed consultation approval",
                        )
                    return {
                        "pid": os.getpid(),
                        "ok": True,
                        "status": 200,
                        "refund_status": res.get("status"),
                        "submit_calls": submit_calls["count"],
                    }
                except HTTPException as exc:
                    return {
                        "pid": os.getpid(),
                        "ok": False,
                        "status": exc.status_code,
                        "detail": str(exc.detail),
                        "submit_calls": submit_calls["count"],
                    }

            if action == "retry_refund":
                submit_calls = {"count": 0}

                async def _mock_retry_submit(_db, _client, refund_doc, _approver_id):
                    submit_calls["count"] += 1
                    ref_id = f"rfnd_retry_{uuid4().hex[:10]}"
                    await _db["refunds"].update_one(
                        {"tenant_id": tenant_id, "id": refund_doc["id"], "status": "Processing"},
                        {"$set": {"provider_refund_id": ref_id}},
                    )
                    updated = await _db["refunds"].find_one({"tenant_id": tenant_id, "id": refund_doc["id"]})
                    return {**(updated or refund_doc), "_mock_submit_calls": submit_calls["count"]}

                try:
                    with patch.object(rw, "_submit_to_razorpay", side_effect=_mock_retry_submit):
                        res = await rw.retry_failed_refund(
                            db,
                            client,
                            tenant_id=tenant_id,
                            refund_id=task["refund_id"],
                            actor_id=task["actor_id"],
                            actor_role="finance",
                            reason="Safe retry race test",
                        )
                    return {
                        "pid": os.getpid(),
                        "ok": True,
                        "status": 200,
                        "refund_status": res.get("status"),
                        "submit_calls": submit_calls["count"],
                    }
                except HTTPException as exc:
                    return {
                        "pid": os.getpid(),
                        "ok": False,
                        "status": exc.status_code,
                        "detail": str(exc.detail),
                        "submit_calls": submit_calls["count"],
                    }

            if action == "webhook_processed":
                try:
                    res = await rw.reconcile_refund_webhook(
                        db,
                        client,
                        event_id=task["event_id"],
                        event=task["event"],
                    )
                    return {
                        "pid": os.getpid(),
                        "ok": True,
                        "status": 200,
                        "reconciled": res is not None,
                        "refund_status": (res or {}).get("status"),
                    }
                except HTTPException as exc:
                    return {"pid": os.getpid(), "ok": False, "status": exc.status_code, "detail": str(exc.detail)}

            return {"pid": os.getpid(), "ok": False, "status": 400, "detail": f"Unknown action: {action}"}
        finally:
            await mongo_database.close()
            worker_settings.cache_clear()

    try:
        outcome = asyncio.run(_run())
    except Exception as exc:  # pragma: no cover - surfaced via assertion in parent
        outcome = {"pid": os.getpid(), "ok": False, "status": 500, "detail": f"{type(exc).__name__}: {exc}"}
    result_queue.put(outcome)


def _run_two_processes(uri: str, db_name: str, tenant_id: str, task_a: dict[str, Any], task_b: dict[str, Any]) -> list[dict[str, Any]]:
    ctx = multiprocessing.get_context("spawn")
    ready_a, ready_b = ctx.Event(), ctx.Event()
    go = ctx.Event()
    queue = ctx.Queue()

    p_a = ctx.Process(target=_worker_entrypoint, args=(uri, db_name, tenant_id, task_a, ready_a, go, queue))
    p_b = ctx.Process(target=_worker_entrypoint, args=(uri, db_name, tenant_id, task_b, ready_b, go, queue))
    p_a.start()
    p_b.start()

    assert ready_a.wait(timeout=30), "Worker A failed to initialize"
    assert ready_b.wait(timeout=30), "Worker B failed to initialize"
    go.set()

    results = [queue.get(timeout=45), queue.get(timeout=45)]
    p_a.join(timeout=15)
    p_b.join(timeout=15)
    assert p_a.exitcode == 0, f"Worker A crashed: exitcode={p_a.exitcode}"
    assert p_b.exitcode == 0, f"Worker B crashed: exitcode={p_b.exitcode}"
    assert len({r["pid"] for r in results}) == 2, f"Workers did not run in distinct OS processes: {results}"
    return results


async def _seed_fixture(db: Any, tenant_id: str, *, suffix: str) -> dict[str, Any]:
    pol = await get_or_seed_active_policy(db, tenant_id)
    doc_id = f"doc-mp-{suffix}"
    pat_id = f"pat-mp-{suffix}"
    apt_id = f"apt-mp-{suffix}"
    pay_id = f"pay-mp-{suffix}"
    slot1_id = f"slot-mp-1-{suffix}"
    slot2_id = f"slot-mp-2-{suffix}"
    provider_pay_id = f"pay_test_{suffix}"

    past_start = datetime.now(UTC) - timedelta(hours=3)
    slot1_start = datetime.now(UTC) + timedelta(days=4)
    slot2_start = datetime.now(UTC) + timedelta(days=5)

    await db["doctors"].insert_one({
        "id": doc_id,
        "user_id": doc_id,
        "tenant_id": tenant_id,
        "full_name": "Dr. Multi Process",
        "specialty": "Cardiology",
        "active": True,
        "approval_status": "approved",
        "approved_for_consultation": True,
        "fee_paise": 50000,
        "platform_fee_paise": 5000,
    })
    await db["doctor_availability"].insert_many([
        {
            "id": slot1_id,
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "starts_at": slot1_start.isoformat(),
            "ends_at": (slot1_start + timedelta(minutes=30)).isoformat(),
            "status": "available",
            "booked": False,
        },
        {
            "id": slot2_id,
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "starts_at": slot2_start.isoformat(),
            "ends_at": (slot2_start + timedelta(minutes=30)).isoformat(),
            "status": "available",
            "booked": False,
        },
    ])
    await db["appointments"].insert_one({
        "id": apt_id,
        "tenant_id": tenant_id,
        "patient_id": pat_id,
        "doctor_id": doc_id,
        "starts_at": past_start.isoformat(),
        "ends_at": (past_start + timedelta(minutes=30)).isoformat(),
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
        "idempotency_key": f"pay-idem-{suffix}",
        "provider_order_id": f"order_test_{suffix}",
        "provider_transaction_id": provider_pay_id,
        "refunded_amount_paise": 0,
        "refund_reserved_paise": 0,
    })
    return {
        "doc_id": doc_id,
        "pat_id": pat_id,
        "apt_id": apt_id,
        "pay_id": pay_id,
        "provider_pay_id": provider_pay_id,
        "slot1_id": slot1_id,
        "slot1_start": slot1_start.isoformat(),
        "slot2_id": slot2_id,
        "slot2_start": slot2_start.isoformat(),
    }


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_multiprocess_resolution_concurrency_and_recovery(
    mongodb_test_database,
) -> None:
    db = mongodb_test_database
    assert db.name == "teleconsult_test", f"Refusing non-test DB: {db.name}"
    uri = os.environ["MONGODB_TEST_URI"]
    tenant_id = f"mp-res-{uuid4().hex[:8]}"

    try:
        # 1. Refund vs Reschedule across two independent OS processes
        f1 = await _seed_fixture(db, tenant_id, suffix="r1")
        r1 = await asyncio.to_thread(
            _run_two_processes,
            uri,
            "teleconsult_test",
            tenant_id,
            {
                "action": "refund_request",
                "payment_id": f1["pay_id"],
                "patient_id": f1["pat_id"],
                "reason": "Doctor no-show refund",
                "idempotency_key": f"mp-rfd-{uuid4().hex[:8]}",
                "amount_paise": 55000,
            },
            {
                "action": "reschedule_transfer",
                "appointment_id": f1["apt_id"],
                "patient_id": f1["pat_id"],
                "slot_id": f1["slot1_id"],
                "starts_at": f1["slot1_start"],
                "reason": "Doctor no-show reschedule",
                "idempotency_key": f"mp-rsch-{uuid4().hex[:8]}",
            },
        )
        assert sum(1 for r in r1 if r["ok"]) == 1, f"Expected 1 winner: {r1}"
        assert sum(1 for r in r1 if r["status"] == 409) == 1, f"Expected 1 HTTP 409: {r1}"
        repl_count_1 = await db["appointments"].count_documents({
            "tenant_id": tenant_id,
            "payment_transferred_from_appointment_id": f1["apt_id"],
        })
        ref_count_1 = await db["refunds"].count_documents({"tenant_id": tenant_id, "payment_id": f1["pay_id"]})
        assert repl_count_1 + ref_count_1 == 1, f"Expected mutual exclusion: repl={repl_count_1}, ref={ref_count_1}"

        # 2. Duplicate full refund requests (distinct idempotency keys) across two OS processes
        f2 = await _seed_fixture(db, tenant_id, suffix="r2")
        r2 = await asyncio.to_thread(
            _run_two_processes,
            uri,
            "teleconsult_test",
            tenant_id,
            {
                "action": "refund_request",
                "payment_id": f2["pay_id"],
                "patient_id": f2["pat_id"],
                "reason": "Duplicate attempt A",
                "idempotency_key": f"mp-dup-a-{uuid4().hex[:8]}",
                "amount_paise": 55000,
            },
            {
                "action": "refund_request",
                "payment_id": f2["pay_id"],
                "patient_id": f2["pat_id"],
                "reason": "Duplicate attempt B",
                "idempotency_key": f"mp-dup-b-{uuid4().hex[:8]}",
                "amount_paise": 55000,
            },
        )
        assert sum(1 for r in r2 if r["ok"]) == 1, f"Over-refund guard failed: {r2}"
        assert sum(1 for r in r2 if r["status"] == 409) == 1, f"Expected 1 conflict: {r2}"
        pay2 = await db["payments"].find_one({"tenant_id": tenant_id, "id": f2["pay_id"]})
        assert int(pay2["refund_reserved_paise"]) == 55000
        assert await db["refunds"].count_documents({"tenant_id": tenant_id, "payment_id": f2["pay_id"]}) == 1

        # 3. Concurrent refund approvals across two OS processes (never double-submit)
        winning_refund_id = next(r["refund_id"] for r in r2 if r["ok"])
        r3 = await asyncio.to_thread(
            _run_two_processes,
            uri,
            "teleconsult_test",
            tenant_id,
            {"action": "decide_refund", "refund_id": winning_refund_id, "approver_id": "fin-a"},
            {"action": "decide_refund", "refund_id": winning_refund_id, "approver_id": "fin-b"},
        )
        assert all(r["ok"] for r in r3), f"Expected idempotent/single approval handling: {r3}"
        total_submits = sum(int(r.get("submit_calls") or 0) for r in r3)
        assert total_submits == 1, f"Expected exactly 1 provider submission, got {total_submits}: {r3}"

        # 4. Concurrent rescheduling transfers across two distinct slots from two OS processes
        f4 = await _seed_fixture(db, tenant_id, suffix="r4")
        r4 = await asyncio.to_thread(
            _run_two_processes,
            uri,
            "teleconsult_test",
            tenant_id,
            {
                "action": "reschedule_transfer",
                "appointment_id": f4["apt_id"],
                "patient_id": f4["pat_id"],
                "slot_id": f4["slot1_id"],
                "starts_at": f4["slot1_start"],
                "reason": "Reschedule race A",
                "idempotency_key": f"mp-rsch-a-{uuid4().hex[:8]}",
            },
            {
                "action": "reschedule_transfer",
                "appointment_id": f4["apt_id"],
                "patient_id": f4["pat_id"],
                "slot_id": f4["slot2_id"],
                "starts_at": f4["slot2_start"],
                "reason": "Reschedule race B",
                "idempotency_key": f"mp-rsch-b-{uuid4().hex[:8]}",
            },
        )
        assert sum(1 for r in r4 if r["ok"]) == 1, f"Double reschedule allowed: {r4}"
        assert sum(1 for r in r4 if r["status"] == 409) == 1, f"Expected 1 HTTP 409: {r4}"
        repl_count_4 = await db["appointments"].count_documents({
            "tenant_id": tenant_id,
            "payment_transferred_from_appointment_id": f4["apt_id"],
        })
        assert repl_count_4 == 1, f"Expected exactly 1 replacement appointment, got {repl_count_4}"
        booked_slots = await db["doctor_availability"].count_documents({
            "tenant_id": tenant_id,
            "id": {"$in": [f4["slot1_id"], f4["slot2_id"]]},
            "booked": True,
        })
        assert booked_slots == 1, f"Expected exactly 1 booked slot (no orphan hold), got {booked_slots}"

        # 5. Refund retry vs verified Razorpay webhook race across two OS processes
        f5 = await _seed_fixture(db, tenant_id, suffix="r5")
        retry_rfd_id = f"rfd-retry-{uuid4().hex[:8]}"
        await db["refunds"].insert_one({
            "id": retry_rfd_id,
            "tenant_id": tenant_id,
            "payment_id": f5["pay_id"],
            "appointment_id": f5["apt_id"],
            "patient_id": f5["pat_id"],
            "requester_id": f5["pat_id"],
            "requester_role": "patient",
            "amount_paise": 55000,
            "currency": "INR",
            "status": "Failed",
            "reason": "Simulated provider timeout",
            "idempotency_key": f"mp-ret-key-{uuid4().hex[:8]}",
            "provider_refund_id": None,
            "approval_history": [],
            "created_at": datetime.now(UTC).isoformat(),
            "updated_at": datetime.now(UTC).isoformat(),
        })
        event_id = f"evt_mp_{uuid4().hex[:10]}"
        r5 = await asyncio.to_thread(
            _run_two_processes,
            uri,
            "teleconsult_test",
            tenant_id,
            {"action": "retry_refund", "refund_id": retry_rfd_id, "actor_id": "fin-retry"},
            {
                "action": "webhook_processed",
                "event_id": event_id,
                "event": {
                    "event": "refund.processed",
                    "payload": {
                        "refund": {
                            "entity": {
                                "id": f"rfnd_wh_{uuid4().hex[:8]}",
                                "payment_id": f5["provider_pay_id"],
                                "amount": 55000,
                                "status": "processed",
                                "notes": {"refund_request_id": retry_rfd_id},
                            }
                        }
                    },
                },
            },
        )
        assert any(r["ok"] for r in r5), f"Both retry and webhook failed: {r5}"
        final_rfd = await db["refunds"].find_one({"tenant_id": tenant_id, "id": retry_rfd_id})
        final_pay = await db["payments"].find_one({"tenant_id": tenant_id, "id": f5["pay_id"]})
        assert final_rfd["status"] == "Processed", f"Expected Processed after webhook settlement: {final_rfd}"
        assert int(final_pay["refunded_amount_paise"]) == 55000
        assert int(final_pay["refund_reserved_paise"]) == 0
        # Ensure active entitlement lock was cleanly released on settlement
        active_lock = await db["payment_entitlements"].find_one({
            "tenant_id": tenant_id,
            "payment_id": f5["pay_id"],
            "active": True,
        })
        assert active_lock is None, f"Stale active lock remained after settlement: {active_lock}"

        # 6. Worker interruption check: retry MUST refuse a Processing refund (prevents double-submit)
        f6 = await _seed_fixture(db, tenant_id, suffix="r6")
        stale_rfd_id = f"rfd-stale-{uuid4().hex[:8]}"
        await db["refunds"].insert_one({
            "id": stale_rfd_id,
            "tenant_id": tenant_id,
            "payment_id": f6["pay_id"],
            "appointment_id": f6["apt_id"],
            "patient_id": f6["pat_id"],
            "requester_id": f6["pat_id"],
            "requester_role": "patient",
            "amount_paise": 55000,
            "currency": "INR",
            "status": "Processing",
            "reason": "Worker interrupted before provider ack",
            "idempotency_key": f"mp-stale-{uuid4().hex[:8]}",
            "provider_refund_id": None,
            "approval_history": [],
            "created_at": datetime.now(UTC).isoformat(),
            "updated_at": datetime.now(UTC).isoformat(),
        })
        from teleconsult.kernel.mongodb.client import mongo_database as parent_mongo
        from teleconsult.services.refund_workflow import retry_failed_refund

        with pytest.raises(HTTPException) as exc:
            await retry_failed_refund(
                db,
                parent_mongo.client,
                tenant_id=tenant_id,
                refund_id=stale_rfd_id,
                actor_id="fin-check",
                actor_role="finance",
            )
        assert exc.value.status_code == 409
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
            "payment_webhooks",
        ):
            await db[col_name].delete_many({"tenant_id": tenant_id})

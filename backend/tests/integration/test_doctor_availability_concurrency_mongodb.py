"""Real MongoDB multi-process concurrency verification for Doctor Availability.

Strictly targets the isolated `teleconsult_test` database via `MONGODB_TEST_URI`.
Spawns independent OS subprocesses (separate Python interpreters, Motor clients,
and in-process asyncio.Lock maps) to prove database-level concurrency safeguards.
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.schema import ensure_schema
from teleconsult.kernel.timezone import get_safe_timezone, to_utc_datetime
from teleconsult.modules.consultation import doctor_routes


def _worker_entrypoint(
    uri: str,
    db_name: str,
    tenant_id: str,
    task: dict[str, Any],
    ready_event: Any,
    go_event: Any,
    result_queue: Any,
) -> None:
    """Runs inside an independent OS process with its own Motor client & event loop."""
    assert db_name == "teleconsult_test", f"Refusing non-test database: {db_name}"
    os.environ["MONGODB_ENABLED"] = "true"
    os.environ["MONGODB_REPOSITORIES_ENABLED"] = "true"
    os.environ["MONGODB_URI"] = uri
    os.environ["MONGODB_DATABASE"] = db_name
    os.environ["TELECONSULT_DEFAULT_TENANT_ID"] = tenant_id

    async def _run() -> dict[str, Any]:
        from teleconsult.config.settings import get_settings as worker_settings
        from teleconsult.kernel.authz.policy import Principal
        from teleconsult.kernel.mongodb.client import mongo_database
        from teleconsult.modules.consultation import doctor_routes as dr
        from teleconsult.modules.patient_portal import routes as pr
        from teleconsult.modules.patient_portal.schemas import AppointmentCreate

        worker_settings.cache_clear()
        await mongo_database.connect()
        try:
            ready_event.set()
            # Synchronize both independent OS processes to hit MongoDB simultaneously
            while not go_event.is_set():
                await asyncio.sleep(0.002)

            action = task["action"]
            if action == "create_single":
                principal = Principal(
                    user_id=task["doctor_id"],
                    tenant_id=tenant_id,
                    roles=frozenset({"doctor"}),
                    permissions=frozenset({"doctor:availability:read", "doctor:availability:write"}),
                )
                try:
                    res = await dr.create_availability(
                        dr.DoctorSlot(
                            starts_at=datetime.fromisoformat(task["starts_at"]),
                            ends_at=datetime.fromisoformat(task["ends_at"]),
                        ),
                        principal=principal,
                    )
                    return {"pid": os.getpid(), "status": 201, "id": res["id"]}
                except HTTPException as exc:
                    return {"pid": os.getpid(), "status": exc.status_code, "detail": exc.detail}

            if action == "create_recurring":
                principal = Principal(
                    user_id=task["doctor_id"],
                    tenant_id=tenant_id,
                    roles=frozenset({"doctor"}),
                    permissions=frozenset({"doctor:availability:read", "doctor:availability:write"}),
                )
                try:
                    res = await dr.create_recurring_availability(
                        dr.RecurringAvailabilityPayload(**task["payload"]),
                        principal=principal,
                    )
                    return {
                        "pid": os.getpid(),
                        "status": 201,
                        "slots_created": res["slots_created"],
                        "conflicting_count": res["conflicting_count"],
                    }
                except HTTPException as exc:
                    return {"pid": os.getpid(), "status": exc.status_code, "detail": exc.detail}

            if action == "delete_slot":
                principal = Principal(
                    user_id=task["doctor_id"],
                    tenant_id=tenant_id,
                    roles=frozenset({"doctor"}),
                    permissions=frozenset({"doctor:availability:read", "doctor:availability:write"}),
                )
                try:
                    res = await dr.delete_availability(task["slot_id"], principal=principal)
                    return {"pid": os.getpid(), "status": 200, "result": res}
                except HTTPException as exc:
                    return {"pid": os.getpid(), "status": exc.status_code, "detail": exc.detail}

            if action == "book_slot":
                principal = Principal(
                    user_id=task["patient_id"],
                    tenant_id=tenant_id,
                    roles=frozenset({"patient"}),
                    permissions=frozenset({"appointment:create", "appointment:read", "directory:read"}),
                )
                try:
                    res = await pr.book_appointment(
                        AppointmentCreate(
                            doctor_id=task["doctor_id"],
                            starts_at=datetime.fromisoformat(task["starts_at"]),
                            duration_minutes=task["duration_minutes"],
                            appointment_type="Follow-up Consultation",
                            visit_format="Video consultation",
                            reason="Concurrency test",
                        ),
                        idempotency_key=f"race-idemp-{uuid4()}",
                        principal=principal,
                    )
                    return {"pid": os.getpid(), "status": 201, "appointment_id": res["id"]}
                except HTTPException as exc:
                    return {"pid": os.getpid(), "status": exc.status_code, "detail": exc.detail}

            raise ValueError(f"Unknown action: {action}")
        finally:
            await mongo_database.close()

    try:
        outcome = asyncio.run(_run())
        result_queue.put({"ok": True, "outcome": outcome})
    except Exception as exc:
        result_queue.put({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def _run_two_processes(
    uri: str,
    db_name: str,
    tenant_id: str,
    task_a: dict[str, Any],
    task_b: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    ctx = multiprocessing.get_context("spawn")
    ready_a = ctx.Event()
    ready_b = ctx.Event()
    go = ctx.Event()
    q_a = ctx.Queue()
    q_b = ctx.Queue()

    p_a = ctx.Process(
        target=_worker_entrypoint,
        args=(uri, db_name, tenant_id, task_a, ready_a, go, q_a),
    )
    p_b = ctx.Process(
        target=_worker_entrypoint,
        args=(uri, db_name, tenant_id, task_b, ready_b, go, q_b),
    )
    p_a.start()
    p_b.start()

    assert ready_a.wait(timeout=20), "Worker A failed to initialize in time"
    assert ready_b.wait(timeout=20), "Worker B failed to initialize in time"
    go.set()

    p_a.join(timeout=30)
    p_b.join(timeout=30)
    assert p_a.exitcode == 0, f"Worker A exited with {p_a.exitcode}"
    assert p_b.exitcode == 0, f"Worker B exited with {p_b.exitcode}"

    res_a = q_a.get(timeout=5)
    res_b = q_b.get(timeout=5)
    assert res_a["ok"], f"Worker A crashed: {res_a}"
    assert res_b["ok"], f"Worker B crashed: {res_b}"
    assert res_a["outcome"]["pid"] != res_b["outcome"]["pid"], "Must run in two distinct OS processes"
    return res_a["outcome"], res_b["outcome"]


def _assert_no_overlaps(slots: list[dict[str, Any]]) -> None:
    parsed = sorted(
        [(to_utc_datetime(s["starts_at"]), to_utc_datetime(s["ends_at"]), s["id"]) for s in slots],
        key=lambda item: item[0],
    )
    for idx in range(1, len(parsed)):
        prev_s, prev_e, prev_id = parsed[idx - 1]
        cur_s, cur_e, cur_id = parsed[idx]
        assert prev_e <= cur_s, (
            f"Overlapping slots detected: {prev_id} [{prev_s.isoformat()}, {prev_e.isoformat()}] "
            f"overlaps {cur_id} [{cur_s.isoformat()}, {cur_e.isoformat()}]"
        )


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_real_mongodb_indexes_and_multiprocess_availability_concurrency(mongodb_test_database):
    db = mongodb_test_database
    settings = get_settings()
    assert settings.mongodb_database == "teleconsult_test"

    uri = os.environ["MONGODB_TEST_URI"]
    db_name = settings.mongodb_database
    tenant_id = str(settings.default_tenant_id)
    doc_a_id = str(uuid4())
    doc_b_id = str(uuid4())
    patient_id = str(uuid4())

    await db["clinic_settings"].update_one(
        {"tenant_id": tenant_id},
        {"$set": {
            "timezone": "Asia/Kolkata",
            "appointment_types": ["Follow-up Consultation"],
            "visit_formats": ["Video consultation"],
        }},
        upsert=True,
    )
    await db["doctors"].insert_many([
        {
            "id": doc_a_id,
            "user_id": doc_a_id,
            "tenant_id": tenant_id,
            "full_name": "Dr. Concurrency A",
            "specialty": "General Medicine",
            "approval_status": "approved",
            "active": True,
            "approved_for_consultation": True,
            "suspended": False,
        },
        {
            "id": doc_b_id,
            "user_id": doc_b_id,
            "tenant_id": tenant_id,
            "full_name": "Dr. Concurrency B",
            "specialty": "General Medicine",
            "approval_status": "approved",
            "active": True,
            "approved_for_consultation": True,
            "suspended": False,
        },
    ])
    await db["services"].update_one(
        {"tenant_id": tenant_id, "id": "test-service"},
        {"$addToSet": {"assigned_doctors": doc_a_id}},
    )

    # -------------------------------------------------------------------------
    # 1. Partial unique index creation & compatibility with existing records
    # -------------------------------------------------------------------------
    base = (datetime.now(UTC) + timedelta(days=10)).replace(hour=4, minute=0, second=0, microsecond=0)
    await db["doctor_availability"].delete_many({})
    await db["doctor_availability"].insert_many([
        {
            "id": "compat-del-1",
            "tenant_id": tenant_id,
            "doctor_id": doc_a_id,
            "starts_at": base.isoformat(),
            "ends_at": (base + timedelta(minutes=30)).isoformat(),
            "status": "deleted",
            "booked": False,
        },
        {
            "id": "compat-del-2",
            "tenant_id": tenant_id,
            "doctor_id": doc_a_id,
            "starts_at": base.isoformat(),
            "ends_at": (base + timedelta(minutes=30)).isoformat(),
            "status": "deleted",
            "booked": False,
        },
        {
            "id": "compat-blocked",
            "tenant_id": tenant_id,
            "doctor_id": doc_a_id,
            "starts_at": base.isoformat(),
            "ends_at": (base + timedelta(minutes=30)).isoformat(),
            "status": "blocked",
            "booked": False,
        },
        {
            "id": "compat-active-doc-a",
            "tenant_id": tenant_id,
            "doctor_id": doc_a_id,
            "starts_at": base.isoformat(),
            "ends_at": (base + timedelta(minutes=30)).isoformat(),
            "status": "available",
            "booked": False,
        },
        {
            "id": "compat-active-doc-b",
            "tenant_id": tenant_id,
            "doctor_id": doc_b_id,
            "starts_at": base.isoformat(),
            "ends_at": (base + timedelta(minutes=30)).isoformat(),
            "status": "available",
            "booked": False,
        },
    ])

    await ensure_schema(db)
    idx_info = await db["doctor_availability"].index_information()
    assert "uq_active_doctor_availability_start" in idx_info
    partial_idx = idx_info["uq_active_doctor_availability_start"]
    assert partial_idx.get("unique") is True
    assert partial_idx.get("partialFilterExpression") == {
        "status": {"$in": ["available", "reserved", "booked"]}
    }

    lock_idx_info = await db["doctor_availability_locks"].index_information()
    assert "uq_doctor_availability_lock" in lock_idx_info
    assert lock_idx_info["uq_doctor_availability_lock"].get("unique") is True

    # Direct DB duplicate active insert MUST fail with DuplicateKeyError
    with pytest.raises(DuplicateKeyError):
        await db["doctor_availability"].insert_one({
            "id": "dup-active-should-fail",
            "tenant_id": tenant_id,
            "doctor_id": doc_a_id,
            "starts_at": base.isoformat(),
            "ends_at": (base + timedelta(minutes=30)).isoformat(),
            "status": "available",
            "booked": False,
        })

    # A deleted record at the same starts_at MUST succeed under partial filter
    await db["doctor_availability"].insert_one({
        "id": "compat-del-3",
        "tenant_id": tenant_id,
        "doctor_id": doc_a_id,
        "starts_at": base.isoformat(),
        "ends_at": (base + timedelta(minutes=30)).isoformat(),
        "status": "deleted",
        "booked": False,
    })

    # -------------------------------------------------------------------------
    # 2. Two independent processes: IDENTICAL slot creation
    # -------------------------------------------------------------------------
    same_start = (datetime.now(UTC) + timedelta(days=11)).replace(hour=4, minute=0, second=0, microsecond=0)
    res_a, res_b = _run_two_processes(
        uri,
        db_name,
        tenant_id,
        {"action": "create_single", "doctor_id": doc_a_id, "starts_at": same_start.isoformat(), "ends_at": (same_start + timedelta(minutes=30)).isoformat()},
        {"action": "create_single", "doctor_id": doc_a_id, "starts_at": same_start.isoformat(), "ends_at": (same_start + timedelta(minutes=30)).isoformat()},
    )
    assert sorted([res_a["status"], res_b["status"]]) == [201, 409]
    active_same = await db["doctor_availability"].find({
        "tenant_id": tenant_id,
        "doctor_id": doc_a_id,
        "starts_at": same_start.isoformat(),
        "status": {"$in": ["available", "reserved", "booked"]},
    }).to_list(10)
    assert len(active_same) == 1

    # -------------------------------------------------------------------------
    # 3. Two independent processes: PARTIALLY overlapping slot creation
    # -------------------------------------------------------------------------
    ov_start = (datetime.now(UTC) + timedelta(days=12)).replace(hour=5, minute=0, second=0, microsecond=0)
    ov_a, ov_b = _run_two_processes(
        uri,
        db_name,
        tenant_id,
        {"action": "create_single", "doctor_id": doc_a_id, "starts_at": ov_start.isoformat(), "ends_at": (ov_start + timedelta(minutes=30)).isoformat()},
        {"action": "create_single", "doctor_id": doc_a_id, "starts_at": (ov_start + timedelta(minutes=15)).isoformat(), "ends_at": (ov_start + timedelta(minutes=45)).isoformat()},
    )
    assert sorted([ov_a["status"], ov_b["status"]]) == [201, 409]
    ov_slots = await db["doctor_availability"].find({
        "tenant_id": tenant_id,
        "doctor_id": doc_a_id,
        "starts_at": {"$gte": ov_start.isoformat(), "$lt": (ov_start + timedelta(hours=1)).isoformat()},
        "status": {"$in": ["available", "reserved", "booked"]},
    }).to_list(10)
    assert len(ov_slots) == 1
    _assert_no_overlaps(ov_slots)

    # -------------------------------------------------------------------------
    # 4. Two independent processes: SINGLE vs RECURRING creation
    # -------------------------------------------------------------------------
    ist = get_safe_timezone("Asia/Kolkata")
    rec_day = (datetime.now(ist) + timedelta(days=14)).date()
    single_0930_utc = datetime(rec_day.year, rec_day.month, rec_day.day, 9, 30, tzinfo=ist).astimezone(UTC)
    day_start_utc = datetime(rec_day.year, rec_day.month, rec_day.day, 0, 0, tzinfo=ist).astimezone(UTC)
    day_end_utc = day_start_utc + timedelta(days=1)

    sr_single, sr_rec = _run_two_processes(
        uri,
        db_name,
        tenant_id,
        {
            "action": "create_single",
            "doctor_id": doc_a_id,
            "starts_at": single_0930_utc.isoformat(),
            "ends_at": (single_0930_utc + timedelta(minutes=30)).isoformat(),
        },
        {
            "action": "create_recurring",
            "doctor_id": doc_a_id,
            "payload": {
                "days_of_week": [rec_day.weekday()],
                "start_date": rec_day.isoformat(),
                "end_date": rec_day.isoformat(),
                "start_time": "09:00",
                "end_time": "11:00",
                "slot_duration_minutes": 30,
            },
        },
    )
    assert sr_rec["status"] == 201
    if sr_single["status"] == 201:
        assert sr_rec["slots_created"] == 3
        assert sr_rec["conflicting_count"] == 1
    else:
        assert sr_single["status"] == 409
        assert sr_rec["slots_created"] == 4
        assert sr_rec["conflicting_count"] == 0

    day_slots = await db["doctor_availability"].find({
        "tenant_id": tenant_id,
        "doctor_id": doc_a_id,
        "starts_at": {"$gte": day_start_utc.isoformat(), "$lt": day_end_utc.isoformat()},
        "status": {"$in": ["available", "reserved", "booked"]},
    }).to_list(20)
    assert len(day_slots) == 4
    _assert_no_overlaps(day_slots)

    # -------------------------------------------------------------------------
    # 5. Two independent processes: SIMULTANEOUS booking vs slot deletion (5 rounds)
    # -------------------------------------------------------------------------
    for round_idx in range(5):
        slot_id = f"slot-book-del-{round_idx}-{secrets.token_hex(3)}"
        s_utc = (datetime.now(UTC) + timedelta(days=16 + round_idx)).replace(hour=6, minute=0, second=0, microsecond=0)
        await db["doctor_availability"].insert_one({
            "id": slot_id,
            "tenant_id": tenant_id,
            "doctor_id": doc_a_id,
            "starts_at": s_utc.isoformat(),
            "ends_at": (s_utc + timedelta(minutes=30)).isoformat(),
            "duration_minutes": 30,
            "status": "available",
            "booked": False,
        })
        book_res, del_res = _run_two_processes(
            uri,
            db_name,
            tenant_id,
            {
                "action": "book_slot",
                "doctor_id": doc_a_id,
                "patient_id": patient_id,
                "starts_at": s_utc.isoformat(),
                "duration_minutes": 30,
            },
            {
                "action": "delete_slot",
                "doctor_id": doc_a_id,
                "slot_id": slot_id,
            },
        )
        slot_after = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": slot_id})
        apt_after = await db["appointments"].find_one({"tenant_id": tenant_id, "slot_id": slot_id})

        if book_res["status"] == 201:
            assert del_res["status"] == 409, f"Round {round_idx}: booked slot must reject delete ({del_res})"
            assert slot_after is not None, f"Round {round_idx}: booked slot was deleted!"
            assert slot_after["status"] in {"reserved", "booked"} and slot_after["booked"] is True
            assert apt_after is not None
        else:
            assert book_res["status"] == 409, f"Round {round_idx}: unexpected booking error {book_res}"
            assert del_res["status"] == 200, f"Round {round_idx}: delete should succeed when booking lost ({del_res})"
            assert slot_after is None
            assert apt_after is None

    # -------------------------------------------------------------------------
    # 6. Post-insert rollback MUST NOT delete or invalidate an already-booked slot
    # -------------------------------------------------------------------------
    booked_slot_id = f"slot-protected-{secrets.token_hex(4)}"
    b_utc = (datetime.now(UTC) + timedelta(days=25)).replace(hour=7, minute=0, second=0, microsecond=0)
    await db["doctor_availability"].insert_one({
        "id": booked_slot_id,
        "tenant_id": tenant_id,
        "doctor_id": doc_a_id,
        "starts_at": b_utc.isoformat(),
        "ends_at": (b_utc + timedelta(minutes=30)).isoformat(),
        "duration_minutes": 30,
        "status": "reserved",
        "booked": True,
    })
    rolled_back = await doctor_routes._safe_rollback_unbooked_slot(db, tenant_id, doc_a_id, booked_slot_id)
    assert rolled_back is False
    protected = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": booked_slot_id})
    assert protected is not None
    assert protected["status"] == "reserved"
    assert protected["booked"] is True

    # -------------------------------------------------------------------------
    # 7. Expired lease recovery & zero leaked locks
    # -------------------------------------------------------------------------
    lock_id = f"{tenant_id}:{doc_a_id}"
    await db["doctor_availability_locks"].insert_one({
        "_id": lock_id,
        "tenant_id": tenant_id,
        "doctor_id": doc_a_id,
        "owner": "dead-worker-owner",
        "acquired_at": datetime.now(UTC) - timedelta(minutes=5),
        "expires_at": datetime.now(UTC) - timedelta(minutes=1),
    })
    recover_start = (datetime.now(UTC) + timedelta(days=26)).replace(hour=8, minute=0, second=0, microsecond=0)
    from teleconsult.kernel.authz.policy import Principal
    doc_principal = Principal(
        user_id=doc_a_id,
        tenant_id=tenant_id,
        roles=frozenset({"doctor"}),
        permissions=frozenset({"doctor:availability:read", "doctor:availability:write"}),
    )
    recovered = await doctor_routes.create_availability(
        doctor_routes.DoctorSlot(starts_at=recover_start, ends_at=recover_start + timedelta(minutes=30)),
        principal=doc_principal,
    )
    assert recovered["status"] == "available"
    leaked_locks = await db["doctor_availability_locks"].find({}).to_list(10)
    assert leaked_locks == [], f"Leaked locks found: {leaked_locks}"

    # Verify zero overlaps across ALL active slots for doc_a
    all_doc_a_active = await db["doctor_availability"].find({
        "tenant_id": tenant_id,
        "doctor_id": doc_a_id,
        "status": {"$in": ["available", "reserved", "booked"]},
    }).to_list(500)
    _assert_no_overlaps(all_doc_a_active)

    # Emit compact structured summary for test reporting
    print(json.dumps({
        "identical_race": [res_a["status"], res_b["status"]],
        "partial_overlap_race": [ov_a["status"], ov_b["status"]],
        "single_vs_recurring": {"single": sr_single["status"], "recurring": sr_rec},
        "total_active_slots_doc_a": len(all_doc_a_active),
        "leaked_locks": len(leaked_locks),
    }))

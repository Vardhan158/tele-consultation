import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.kernel.mongodb.in_memory import InMemoryDatabase
from teleconsult.main import app
from teleconsult.modules.admin import support_dashboard_routes
from teleconsult.modules.admin.support_dashboard_routes import AppointmentSupportAction
from teleconsult.services.appointment_lifecycle import (
    cancel_appointment_core,
    reschedule_appointment_core,
)

TENANT_ID = "test-tenant"
DOCTOR_ID = "test-doctor"
PATIENT_ID = "test-patient"
SUPPORT_ID = "test-support"
APPOINTMENT_ID = "test-appointment"
TICKET_ID = "SUP-TEST-1"
PRINCIPAL = MongoPrincipal(
    user_id=SUPPORT_ID, tenant_id=TENANT_ID, role="support",
    department_ids=("dept-general",), modules=frozenset({"appointments"}),
)


def _future_start(days: int = 3) -> datetime:
    return (datetime.now(UTC) + timedelta(days=days)).replace(second=0, microsecond=0)


async def _seed_lifecycle(db: InMemoryDatabase, *, appointment_id: str = APPOINTMENT_ID, ticket_id: str = TICKET_ID):
    original_start = _future_start()
    replacement_start = _future_start(5)
    await db["users"].insert_one({
        "id": SUPPORT_ID,
        "tenant_id": TENANT_ID,
        "role": "support",
        "active": True,
    })
    await db["clinic_settings"].insert_one({
        "tenant_id": TENANT_ID,
        "timezone": "Asia/Kolkata",
        "max_reschedules": 3,
        "cancellation_deadline_hours": 0,
    })
    await db["support_tickets"].insert_one({
        "id": ticket_id,
        "tenant_id": TENANT_ID,
        "appointment_id": appointment_id,
        "patient_id": PATIENT_ID,
        "requester_role": "patient",
        "history": [],
    })
    await db["appointments"].insert_one({
        "id": appointment_id,
        "tenant_id": TENANT_ID,
        "patient_id": PATIENT_ID,
        "doctor_id": DOCTOR_ID,
        "slot_id": f"{appointment_id}-old-slot",
        "starts_at": original_start.isoformat(),
        "ends_at": (original_start + timedelta(minutes=30)).isoformat(),
        "duration_minutes": 30,
        "status": "confirmed",
        "payment_status": "captured",
    })
    await db["doctor_availability"].insert_many([
        {
            "id": f"{appointment_id}-old-slot",
            "tenant_id": TENANT_ID,
            "doctor_id": DOCTOR_ID,
            "starts_at": original_start.isoformat(),
            "ends_at": (original_start + timedelta(minutes=30)).isoformat(),
            "status": "booked",
            "booked": True,
            "is_booked": True,
            "reservation_id": appointment_id,
        },
        {
            "id": f"{appointment_id}-new-slot",
            "tenant_id": TENANT_ID,
            "doctor_id": DOCTOR_ID,
            "starts_at": replacement_start.isoformat(),
            "ends_at": (replacement_start + timedelta(minutes=30)).isoformat(),
            "status": "available",
        },
    ])
    return original_start, replacement_start


@pytest.mark.asyncio
async def test_support_reschedule_releases_and_reserves_slots_with_ist_normalization(monkeypatch):
    db = InMemoryDatabase()
    original_start, replacement_start = await _seed_lifecycle(db)
    monkeypatch.setattr(mongo_database, "database", lambda: db)
    app.dependency_overrides[support_dashboard_routes.support_agent] = lambda: PRINCIPAL
    try:
        replacement_local = replacement_start.astimezone(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
        payload = {
            "action": "reschedule",
            "starts_at": replacement_local.isoformat(),
            "reason": "Patient requested a different time",
            "ticket_id": TICKET_ID,
            "idempotency_key": "reschedule-request-1",
        }
        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
            api_response = await client.post(
                f"/api/v1/support-dashboard/appointments/{APPOINTMENT_ID}/action",
                json=payload,
            )
            response = api_response.json()
            duplicate_response = await client.post(
                f"/api/v1/support-dashboard/appointments/{APPOINTMENT_ID}/action",
                json=payload,
            )
    finally:
        app.dependency_overrides.pop(support_dashboard_routes.support_agent, None)

    appointment = await db["appointments"].find_one({"id": APPOINTMENT_ID})
    old_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-old-slot"})
    new_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-new-slot"})
    audit = await db["audit_logs"].find_one({"target_id": APPOINTMENT_ID})
    event = await db["appointment_events"].find_one({"appointment_id": APPOINTMENT_ID})

    assert api_response.status_code == 200
    assert response["status"] == "success"
    assert response["appointment_status"] == "rescheduled"
    assert datetime.fromisoformat(response["starts_at"]) == replacement_start
    assert datetime.fromisoformat(appointment["starts_at"]) == replacement_start
    assert datetime.fromisoformat(appointment["starts_at"]).astimezone(ZoneInfo("Asia/Kolkata")).hour == replacement_local.hour
    assert old_slot["status"] == "available"
    assert new_slot["status"] == "booked" and new_slot["reservation_id"] == APPOINTMENT_ID
    assert appointment["payment_status"] == "captured"
    assert audit["metadata"]["support_agent_id"] == SUPPORT_ID
    assert audit["metadata"]["ticket_id"] == TICKET_ID
    assert audit["metadata"]["original_slot"]["starts_at"] == original_start.isoformat()
    assert audit["metadata"]["replacement_slot"]["slot_id"] == f"{APPOINTMENT_ID}-new-slot"
    assert audit["metadata"]["reason"] == "Patient requested a different time"
    assert audit["metadata"]["timestamp"]
    assert event["idempotency_key"] == "reschedule-request-1"

    assert duplicate_response.status_code == 409


@pytest.mark.asyncio
async def test_concurrent_reschedules_cannot_reserve_the_same_slot():
    db = InMemoryDatabase()
    await _seed_lifecycle(db)
    second_id = "test-appointment-2"
    second_ticket = "SUP-TEST-2"
    original_start = _future_start(2)
    await db["support_tickets"].insert_one({
        "id": second_ticket,
        "tenant_id": TENANT_ID,
        "appointment_id": second_id,
        "patient_id": PATIENT_ID,
        "requester_role": "patient",
        "history": [],
    })
    await db["appointments"].insert_one({
        "id": second_id,
        "tenant_id": TENANT_ID,
        "patient_id": PATIENT_ID,
        "doctor_id": DOCTOR_ID,
        "slot_id": f"{second_id}-old-slot",
        "starts_at": original_start.isoformat(),
        "ends_at": (original_start + timedelta(minutes=30)).isoformat(),
        "duration_minutes": 30,
        "status": "confirmed",
    })
    await db["doctor_availability"].insert_one({
        "id": f"{second_id}-old-slot",
        "tenant_id": TENANT_ID,
        "doctor_id": DOCTOR_ID,
        "starts_at": original_start.isoformat(),
        "status": "booked",
        "reservation_id": second_id,
    })
    replacement = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-new-slot"})

    async def reschedule(appointment_id: str, ticket_id: str):
        return await reschedule_appointment_core(
            db,
            tenant_id=TENANT_ID,
            appointment_id=appointment_id,
            actor_id=SUPPORT_ID,
            actor_role="support",
            slot_id=replacement["id"],
            ticket_id=ticket_id,
            reason="Concurrent request test",
            override_policy=True,
        )

    results = await asyncio.gather(
        reschedule(APPOINTMENT_ID, TICKET_ID),
        reschedule(second_id, second_ticket),
        return_exceptions=True,
    )
    assert sum(isinstance(result, dict) for result in results) == 1
    failures = [result for result in results if isinstance(result, HTTPException)]
    assert len(failures) == 1 and failures[0].status_code == 409
    reserved = await db["doctor_availability"].find_one({"id": replacement["id"]})
    assert reserved["status"] == "booked"


@pytest.mark.asyncio
async def test_failed_reschedule_restores_appointment_slots_ticket_and_events(monkeypatch):
    db = InMemoryDatabase()
    original_start, replacement_start = await _seed_lifecycle(db)
    ticket_before = await db["support_tickets"].find_one({"id": TICKET_ID})
    db["audit_logs"].insert_one = AsyncMock(side_effect=RuntimeError("synthetic audit write failure"))

    with pytest.raises(RuntimeError, match="synthetic audit write failure"):
        await reschedule_appointment_core(
            db,
            tenant_id=TENANT_ID,
            appointment_id=APPOINTMENT_ID,
            actor_id=SUPPORT_ID,
            actor_role="support",
            starts_at=replacement_start.astimezone(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None).isoformat(),
            reason="Rollback verification",
            ticket_id=TICKET_ID,
        )

    appointment = await db["appointments"].find_one({"id": APPOINTMENT_ID})
    old_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-old-slot"})
    new_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-new-slot"})
    ticket_after = await db["support_tickets"].find_one({"id": TICKET_ID})
    assert datetime.fromisoformat(appointment["starts_at"]) == original_start
    assert appointment["status"] == "confirmed"
    assert old_slot["status"] == "booked" and old_slot["reservation_id"] == APPOINTMENT_ID
    assert new_slot == {
        "id": f"{APPOINTMENT_ID}-new-slot",
        "tenant_id": TENANT_ID,
        "doctor_id": DOCTOR_ID,
        "starts_at": replacement_start.isoformat(),
        "ends_at": (replacement_start + timedelta(minutes=30)).isoformat(),
        "status": "available",
        "_id": f"{APPOINTMENT_ID}-new-slot",
    }
    assert ticket_after == ticket_before
    assert await db["appointment_events"].count_documents({"appointment_id": APPOINTMENT_ID}) == 0
    assert await db["notifications"].count_documents({"event_type": "appointment_rescheduled"}) == 0


@pytest.mark.asyncio
async def test_reschedule_rejects_unavailable_slot_without_releasing_original():
    db = InMemoryDatabase()
    original_start, replacement_start = await _seed_lifecycle(db)
    await db["doctor_availability"].update_one(
        {"id": f"{APPOINTMENT_ID}-new-slot"},
        {"$set": {"status": "booked", "reservation_id": "another-appointment"}},
    )

    with pytest.raises(HTTPException) as unavailable:
        await reschedule_appointment_core(
            db,
            tenant_id=TENANT_ID,
            appointment_id=APPOINTMENT_ID,
            actor_id=SUPPORT_ID,
            actor_role="support",
            starts_at=replacement_start.isoformat(),
            reason="Unavailable slot attempt",
            ticket_id=TICKET_ID,
        )

    appointment = await db["appointments"].find_one({"id": APPOINTMENT_ID})
    old_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-old-slot"})
    assert unavailable.value.status_code == 409
    assert datetime.fromisoformat(appointment["starts_at"]) == original_start
    assert old_slot["status"] == "booked" and old_slot["reservation_id"] == APPOINTMENT_ID


@pytest.mark.asyncio
async def test_cancellation_deadline_policy_rejects_without_mutating_records():
    db = InMemoryDatabase()
    original_start, _ = await _seed_lifecycle(db)
    await db["clinic_settings"].update_one(
        {"tenant_id": TENANT_ID},
        {"$set": {"cancellation_deadline_hours": 72}},
    )

    with pytest.raises(HTTPException) as policy_error:
        await cancel_appointment_core(
            db,
            tenant_id=TENANT_ID,
            appointment_id=APPOINTMENT_ID,
            actor_id=SUPPORT_ID,
            actor_role="support",
            reason="Too close to the appointment",
            ticket_id=TICKET_ID,
        )

    appointment = await db["appointments"].find_one({"id": APPOINTMENT_ID})
    old_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-old-slot"})
    assert policy_error.value.status_code == 409
    assert datetime.fromisoformat(appointment["starts_at"]) == original_start
    assert appointment["status"] == "confirmed"
    assert old_slot["status"] == "booked"


@pytest.mark.asyncio
async def test_support_cancellation_releases_slot_without_changing_payment_record(monkeypatch):
    db = InMemoryDatabase()
    await _seed_lifecycle(db)
    payment = {
        "id": "synthetic-payment",
        "tenant_id": TENANT_ID,
        "appointment_id": APPOINTMENT_ID,
        "status": "captured",
        "amount_paise": 47500,
    }
    await db["payments"].insert_one(payment)
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    response = await support_dashboard_routes.support_appointment_action(
        APPOINTMENT_ID,
        AppointmentSupportAction(
            action="cancel",
            reason="Synthetic cancellation policy test",
            ticket_id=TICKET_ID,
        ),
        PRINCIPAL,
    )

    appointment = await db["appointments"].find_one({"id": APPOINTMENT_ID})
    old_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-old-slot"})
    payment_after = await db["payments"].find_one({"id": "synthetic-payment"})
    assert response["appointment_status"] == "cancelled"
    assert appointment["status"] == "cancelled"
    assert old_slot["status"] == "available"
    assert appointment["payment_status"] == "captured"
    assert payment_after == payment | {"_id": "synthetic-payment"}


@pytest.mark.asyncio
async def test_failed_cancellation_restores_appointment_slot_and_ticket(monkeypatch):
    db = InMemoryDatabase()
    await _seed_lifecycle(db)
    ticket_before = await db["support_tickets"].find_one({"id": TICKET_ID})
    db["audit_logs"].insert_one = AsyncMock(side_effect=RuntimeError("synthetic audit write failure"))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    with pytest.raises(RuntimeError, match="synthetic audit write failure"):
        await support_dashboard_routes.support_appointment_action(
            APPOINTMENT_ID,
            AppointmentSupportAction(
                action="cancel",
                reason="Rollback verification",
                ticket_id=TICKET_ID,
            ),
            PRINCIPAL,
        )

    appointment = await db["appointments"].find_one({"id": APPOINTMENT_ID})
    old_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-old-slot"})
    ticket_after = await db["support_tickets"].find_one({"id": TICKET_ID})
    assert appointment["status"] == "confirmed"
    assert old_slot["status"] == "booked" and old_slot["reservation_id"] == APPOINTMENT_ID
    assert ticket_after == ticket_before
    assert await db["appointment_events"].count_documents({"appointment_id": APPOINTMENT_ID}) == 0
    assert await db["notifications"].count_documents({"event_type": "appointment_cancelled"}) == 0


@pytest.mark.asyncio
async def test_support_lifecycle_rejects_cross_tenant_and_unlinked_ticket(monkeypatch):
    db = InMemoryDatabase()
    await _seed_lifecycle(db)
    await db["support_tickets"].insert_one({
        "id": "SUP-WRONG-PATIENT",
        "tenant_id": TENANT_ID,
        "appointment_id": APPOINTMENT_ID,
        "patient_id": "another-patient",
        "requester_role": "patient",
        "history": [],
    })
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    with pytest.raises(HTTPException) as cross_tenant:
        await support_dashboard_routes.support_appointment_action(
            APPOINTMENT_ID,
            AppointmentSupportAction(
                action="cancel",
                reason="Cross-tenant attempt",
                ticket_id=TICKET_ID,
            ),
            MongoPrincipal(user_id=SUPPORT_ID, tenant_id="other-tenant", role="support"),
        )
    assert cross_tenant.value.status_code == 404

    with pytest.raises(HTTPException) as unlinked:
        await support_dashboard_routes.support_appointment_action(
            APPOINTMENT_ID,
            AppointmentSupportAction(
                action="cancel",
                reason="Ticket ownership test",
                ticket_id="missing-ticket",
            ),
            PRINCIPAL,
        )
    assert unlinked.value.status_code == 404

    with pytest.raises(HTTPException) as wrong_patient:
        await support_dashboard_routes.support_appointment_action(
            APPOINTMENT_ID,
            AppointmentSupportAction(
                action="cancel",
                reason="Patient authorization test",
                ticket_id="SUP-WRONG-PATIENT",
            ),
            PRINCIPAL,
        )
    assert wrong_patient.value.status_code == 403


@pytest.mark.asyncio
async def test_booking_diagnostics_and_booking_action_enforce_slot_and_clinic_scope(monkeypatch):
    db = InMemoryDatabase()
    original_start, replacement_start = await _seed_lifecycle(db)
    blocked_start = _future_start(6)
    past_start = (datetime.now(UTC) - timedelta(hours=3)).replace(second=0, microsecond=0)
    await db["appointments"].update_one({"id": APPOINTMENT_ID}, {"$set": {"clinic_id": "clinic-a"}})
    await db["support_tickets"].update_one({"id": TICKET_ID}, {"$set": {"clinic_id": "clinic-a"}})
    await db["doctor_availability"].insert_many([
        {
            "id": "slot-blocked",
            "tenant_id": TENANT_ID,
            "doctor_id": DOCTOR_ID,
            "starts_at": blocked_start.isoformat(),
            "ends_at": (blocked_start + timedelta(minutes=30)).isoformat(),
            "status": "available",
            "blocked": True,
        },
        {
            "id": "slot-past",
            "tenant_id": TENANT_ID,
            "doctor_id": DOCTOR_ID,
            "starts_at": past_start.isoformat(),
            "ends_at": (past_start + timedelta(minutes=30)).isoformat(),
            "status": "available",
        },
    ])
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    other_clinic_principal = MongoPrincipal(
        user_id=SUPPORT_ID,
        tenant_id=TENANT_ID,
        role="support",
        clinic_id="clinic-b",
        modules=frozenset({"bookings"}),
    )
    with pytest.raises(HTTPException) as cross_clinic:
        await support_dashboard_routes.booking_diagnostics(APPOINTMENT_ID, other_clinic_principal)
    assert cross_clinic.value.status_code == 404

    same_clinic_principal = MongoPrincipal(
        user_id=SUPPORT_ID,
        tenant_id=TENANT_ID,
        role="support",
        clinic_id="clinic-a",
        modules=frozenset({"bookings"}),
    )
    diag = await support_dashboard_routes.booking_diagnostics(APPOINTMENT_ID, same_clinic_principal)
    assert diag["booking_id"] == APPOINTMENT_ID
    assert diag["clinic_timezone"] == "Asia/Kolkata"
    assert [s["id"] for s in diag["available_doctor_slots"]] == [f"{APPOINTMENT_ID}-new-slot"]

    action_res = await support_dashboard_routes.booking_support_action(
        support_dashboard_routes.BookingActionRequest(
            appointment_id=APPOINTMENT_ID,
            action="reschedule",
            slot_id=f"{APPOINTMENT_ID}-new-slot",
            starts_at=replacement_start.astimezone(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None).isoformat(),
            reason="Rescheduled via booking diagnostics",
            ticket_id=TICKET_ID,
            idempotency_key="booking-action-idem-1",
        ),
        same_clinic_principal,
    )
    assert action_res["status"] == "success"
    assert action_res["appointment_status"] == "rescheduled"
    assert action_res["slot_id"] == f"{APPOINTMENT_ID}-new-slot"
    old_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-old-slot"})
    new_slot = await db["doctor_availability"].find_one({"id": f"{APPOINTMENT_ID}-new-slot"})
    assert old_slot["status"] == "available"
    assert new_slot["status"] == "booked" and new_slot["reservation_id"] == APPOINTMENT_ID


@pytest.mark.asyncio
async def test_support_policy_enforcement_and_deactivated_agent_rejection(monkeypatch):
    db = InMemoryDatabase()
    await _seed_lifecycle(db)
    await db["clinic_settings"].update_one(
        {"tenant_id": TENANT_ID},
        {"$set": {"cancellation_deadline_hours": 100, "max_reschedules": 1}},
    )
    await db["appointments"].update_one({"id": APPOINTMENT_ID}, {"$set": {"reschedule_count": 1}})
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    # 1. Exceeded max_reschedules without override_policy=True -> 409
    with pytest.raises(HTTPException) as max_err:
        await support_dashboard_routes.support_appointment_action(
            APPOINTMENT_ID,
            AppointmentSupportAction(
                action="reschedule",
                slot_id=f"{APPOINTMENT_ID}-new-slot",
                reason="Exceeds limit without override",
                ticket_id=TICKET_ID,
            ),
            PRINCIPAL,
        )
    assert max_err.value.status_code == 409

    # 2. Within cancellation deadline without override_policy=True -> 409
    with pytest.raises(HTTPException) as deadline_err:
        await support_dashboard_routes.support_appointment_action(
            APPOINTMENT_ID,
            AppointmentSupportAction(
                action="cancel",
                reason="Within deadline without override",
                ticket_id=TICKET_ID,
            ),
            PRINCIPAL,
        )
    assert deadline_err.value.status_code == 409

    # 3. Deactivated support agent rejected even if calling core directly
    await db["users"].update_one({"id": SUPPORT_ID}, {"$set": {"active": False}})
    with pytest.raises(HTTPException) as inactive_err:
        await support_dashboard_routes.support_appointment_action(
            APPOINTMENT_ID,
            AppointmentSupportAction(
                action="cancel",
                reason="Deactivated agent",
                ticket_id=TICKET_ID,
                override_policy=True,
            ),
            PRINCIPAL,
        )
    assert inactive_err.value.status_code == 401

    # 4. Active supervisor with override_policy=True and linked ticket succeeds
    supervisor_id = "sup-supervisor-1"
    await db["users"].insert_one({
        "id": supervisor_id,
        "tenant_id": TENANT_ID,
        "role": "support_supervisor",
        "active": True,
    })
    sup_principal = MongoPrincipal(
        user_id=supervisor_id,
        tenant_id=TENANT_ID,
        role="support_supervisor",
        modules=frozenset({"appointments"}),
    )
    ok_res = await support_dashboard_routes.support_appointment_action(
        APPOINTMENT_ID,
        AppointmentSupportAction(
            action="cancel",
            reason="Supervisor policy override cancellation",
            ticket_id=TICKET_ID,
            override_policy=True,
        ),
        sup_principal,
    )
    assert ok_res["appointment_status"] == "cancelled"
    audit = await db["audit_logs"].find_one({"target_id": APPOINTMENT_ID})
    assert audit["metadata"]["policy_override"] is True
    assert audit["metadata"]["support_agent_id"] == supervisor_id


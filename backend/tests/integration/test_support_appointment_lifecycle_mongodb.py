import asyncio
import json
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import password_hash, token_hash
from teleconsult.modules.patient_portal.appointment_access import utc_datetime
from teleconsult.services import appointment_lifecycle
from tests.conftest import TEST_DOCTOR_ID, grant_support_access


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_support_appointment_lifecycle_api_atomicity_and_portal_sync(mongodb_test_database, monkeypatch):
    db = mongodb_test_database
    settings = get_settings()
    assert settings.mongodb_database == "teleconsult_test"

    tenant_id = str(settings.default_tenant_id)
    patient_id = f"pat-c3-{secrets.token_hex(5)}"
    support_id = f"sup-c3-{secrets.token_hex(5)}"
    doctor_id = TEST_DOCTOR_ID
    support_email = f"{support_id}@teleconsult.local"
    patient_email = f"{patient_id}@teleconsult.local"
    doctor_email = f"{doctor_id}@teleconsult.local"
    support_token = f"session-{secrets.token_hex(16)}"
    now = datetime.now(UTC)
    ist = ZoneInfo("Asia/Kolkata")
    future = (now + timedelta(days=4)).replace(second=0, microsecond=0)
    rep_day = (now + timedelta(days=7)).astimezone(ist).date()
    replacement = datetime(rep_day.year, rep_day.month, rep_day.day, 11, 30, tzinfo=ist).astimezone(UTC)
    cancelled_start = (now + timedelta(days=9)).replace(second=0, microsecond=0)
    patient_password = f"Synthetic-{secrets.token_urlsafe(12)}!"
    doctor_password = f"Synthetic-{secrets.token_urlsafe(12)}!"
    appointment_id = f"apt-c3-{secrets.token_hex(5)}"
    cancel_appointment_id = f"apt-c3-cancel-{secrets.token_hex(5)}"
    ticket_id = f"SUP-C3-{secrets.token_hex(5)}"
    cancel_ticket_id = f"SUP-C3-CANCEL-{secrets.token_hex(5)}"
    old_slot_id = f"slot-c3-old-{secrets.token_hex(5)}"
    replacement_slot_id = f"slot-c3-new-{secrets.token_hex(5)}"
    cancel_slot_id = f"slot-c3-cancel-{secrets.token_hex(5)}"
    concurrent_ids = [f"apt-c3-race-{secrets.token_hex(5)}" for _ in range(2)]
    concurrent_ticket_ids = [f"SUP-C3-RACE-{secrets.token_hex(5)}" for _ in range(2)]
    concurrent_slot_ids = [f"slot-c3-race-{secrets.token_hex(5)}" for _ in range(2)]
    concurrent_target_id = f"slot-c3-race-target-{secrets.token_hex(5)}"
    other_tenant_id = f"tenant-c3-{secrets.token_hex(5)}"
    other_tenant_appointment_id = f"apt-c3-other-tenant-{secrets.token_hex(5)}"
    other_tenant_ticket_id = f"SUP-C3-OTHER-TENANT-{secrets.token_hex(5)}"
    raw_appointment_ids = [appointment_id, cancel_appointment_id, *concurrent_ids]

    original_clinic_settings = await db["clinic_settings"].find_one({"tenant_id": tenant_id})
    original_doctor = await db["doctors"].find_one({"tenant_id": tenant_id, "id": doctor_id})
    await db["clinic_settings"].update_one(
        {"tenant_id": tenant_id},
        {"$set": {"timezone": "Asia/Kolkata", "max_reschedules": 3, "cancellation_deadline_hours": 0}},
        upsert=True,
    )
    await db["users"].insert_many([
        {
            "id": support_id,
            "user_id": support_id,
            "tenant_id": tenant_id,
            "full_name": "Synthetic Support Agent",
            "email": support_email,
            "role": "support",
            "active": True,
            "verified_at": now,
            "must_change_password": False,
        },
        {
            "id": patient_id,
            "user_id": patient_id,
            "tenant_id": tenant_id,
            "full_name": "Synthetic Appointment Patient",
            "email": patient_email,
            "password_hash": password_hash(patient_password),
            "role": "patient",
            "active": True,
            "verified_at": now,
        },
        {
            "id": doctor_id,
            "user_id": doctor_id,
            "tenant_id": tenant_id,
            "full_name": "Synthetic Appointment Doctor",
            "email": doctor_email,
            "password_hash": password_hash(doctor_password),
            "role": "doctor",
            "active": True,
            "verified_at": now,
        },
    ])
    # Checkpoint 7: appointment operations belong to the General department.
    await grant_support_access(db, tenant_id, support_id, role="support", department_keys=("general",))
    await db["user_sessions"].insert_one({
        "id": f"session-c3-{secrets.token_hex(5)}",
        "tenant_id": tenant_id,
        "user_id": support_id,
        "token_hash": token_hash(support_token),
        "expires_at": now + timedelta(hours=4),
    })
    await db["doctors"].update_one(
        {"tenant_id": tenant_id, "id": doctor_id},
        {"$set": {
            "id": doctor_id,
            "user_id": doctor_id,
            "user_account_id": doctor_id,
            "tenant_id": tenant_id,
            "full_name": "Synthetic Appointment Doctor",
            "specialty": "General Medicine",
            "active": True,
            "approval_status": "approved",
            "approved_for_consultation": True,
        }},
        upsert=True,
    )
    await db["patients"].insert_one({
        "id": patient_id,
        "user_id": patient_id,
        "user_account_id": patient_id,
        "tenant_id": tenant_id,
        "full_name": "Synthetic Appointment Patient",
        "email": patient_email,
    })
    await db["appointments"].insert_many([
        {
            "id": appointment_id,
            "tenant_id": tenant_id,
            "patient_id": patient_id,
            "doctor_id": doctor_id,
            "slot_id": old_slot_id,
            "starts_at": future.isoformat(),
            "ends_at": (future + timedelta(minutes=30)).isoformat(),
            "duration_minutes": 30,
            "status": "confirmed",
            "payment_status": "captured",
            "total_payable_paise": 47500,
        },
        {
            "id": cancel_appointment_id,
            "tenant_id": tenant_id,
            "patient_id": patient_id,
            "doctor_id": doctor_id,
            "slot_id": cancel_slot_id,
            "starts_at": cancelled_start.isoformat(),
            "ends_at": (cancelled_start + timedelta(minutes=30)).isoformat(),
            "duration_minutes": 30,
            "status": "confirmed",
            "payment_status": "captured",
        },
    ])
    await db["doctor_availability"].insert_many([
        {
            "id": old_slot_id,
            "tenant_id": tenant_id,
            "doctor_id": doctor_id,
            "starts_at": future.isoformat(),
            "ends_at": (future + timedelta(minutes=30)).isoformat(),
            "status": "booked",
            "booked": True,
            "is_booked": True,
            "reservation_id": appointment_id,
        },
        {
            "id": replacement_slot_id,
            "tenant_id": tenant_id,
            "doctor_id": doctor_id,
            "starts_at": replacement.isoformat(),
            "ends_at": (replacement + timedelta(minutes=30)).isoformat(),
            "status": "available",
        },
        {
            "id": cancel_slot_id,
            "tenant_id": tenant_id,
            "doctor_id": doctor_id,
            "starts_at": cancelled_start.isoformat(),
            "ends_at": (cancelled_start + timedelta(minutes=30)).isoformat(),
            "status": "booked",
            "booked": True,
            "reservation_id": cancel_appointment_id,
        },
    ])
    await db["support_tickets"].insert_many([
        {
            "id": ticket_id,
            "tenant_id": tenant_id,
            "patient_id": patient_id,
            "requester_id": patient_id,
            "requester_role": "patient",
            "appointment_id": appointment_id,
            "history": [],
        },
        {
            "id": cancel_ticket_id,
            "tenant_id": tenant_id,
            "patient_id": patient_id,
            "requester_id": patient_id,
            "requester_role": "patient",
            "appointment_id": cancel_appointment_id,
            "history": [],
        },
    ])
    await db["payments"].insert_one({
        "id": f"payment-c3-{secrets.token_hex(5)}",
        "tenant_id": tenant_id,
        "appointment_id": appointment_id,
        "status": "captured",
        "amount_paise": 47500,
    })

    transport = ASGITransport(app=app)
    try:
        async with (
            AsyncClient(transport=transport, base_url="https://test", cookies={"teleconsult_session": support_token}) as support_client,
            AsyncClient(transport=transport, base_url="https://test") as patient_client,
            AsyncClient(transport=transport, base_url="https://test") as doctor_client,
            AsyncClient(transport=transport, base_url="https://test") as admin_client,
        ):
            assert (await patient_client.post("/api/v1/auth/login", json={"email": patient_email, "password": patient_password})).status_code == 200
            assert (await doctor_client.post("/api/v1/auth/login", json={"email": doctor_email, "password": doctor_password})).status_code == 200
            assert (await admin_client.post("/api/v1/auth/login", json={"email": "clinic-admin@teleconsult.local", "password": "AdminPassword123!"})).status_code == 200

            before_appointment = await db["appointments"].find_one({"tenant_id": tenant_id, "id": appointment_id})
            before_old_slot = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": old_slot_id})
            before_new_slot = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": replacement_slot_id})
            assert before_appointment["status"] == "confirmed"
            assert before_old_slot["status"] == "booked"
            assert before_new_slot["status"] == "available"

            local_replacement = replacement.astimezone(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
            payload = {
                "action": "reschedule",
                "starts_at": local_replacement.isoformat(),
                "slot_id": replacement_slot_id,
                "reason": "Synthetic support reschedule",
                "ticket_id": ticket_id,
                "idempotency_key": f"idem-{secrets.token_hex(5)}",
            }
            reschedule_response = await support_client.post(
                f"/api/v1/support-dashboard/appointments/{appointment_id}/action",
                json=payload,
            )
            assert reschedule_response.status_code == 200, reschedule_response.text
            reschedule_body = reschedule_response.json()
            after_appointment = await db["appointments"].find_one({"tenant_id": tenant_id, "id": appointment_id})
            after_old_slot = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": old_slot_id})
            after_new_slot = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": replacement_slot_id})
            assert reschedule_body["appointment_status"] == "rescheduled"
            assert utc_datetime(after_appointment["starts_at"]) == replacement
            assert utc_datetime(after_appointment["starts_at"]).astimezone(ZoneInfo("Asia/Kolkata")).hour == local_replacement.hour
            assert after_old_slot["status"] == "available"
            assert after_new_slot["status"] == "booked"
            assert after_new_slot["reservation_id"] == appointment_id
            assert after_appointment["payment_status"] == "captured"

            duplicate_response = await support_client.post(
                f"/api/v1/support-dashboard/appointments/{appointment_id}/action",
                json=payload,
            )
            assert duplicate_response.status_code == 409

            await db["appointments"].insert_one({
                "id": other_tenant_appointment_id,
                "tenant_id": other_tenant_id,
                "patient_id": f"patient-{other_tenant_id}",
                "doctor_id": doctor_id,
                "starts_at": future.isoformat(),
                "ends_at": (future + timedelta(minutes=30)).isoformat(),
                "status": "confirmed",
            })
            await db["support_tickets"].insert_one({
                "id": other_tenant_ticket_id,
                "tenant_id": other_tenant_id,
                "patient_id": f"patient-{other_tenant_id}",
                "requester_id": f"patient-{other_tenant_id}",
                "requester_role": "patient",
                "appointment_id": other_tenant_appointment_id,
            })
            cross_tenant_response = await support_client.post(
                f"/api/v1/support-dashboard/appointments/{other_tenant_appointment_id}/action",
                json={
                    "action": "cancel",
                    "reason": "Synthetic cross-tenant rejection",
                    "ticket_id": other_tenant_ticket_id,
                },
            )
            assert cross_tenant_response.status_code == 404
            other_tenant_appointment = await db["appointments"].find_one({
                "tenant_id": other_tenant_id,
                "id": other_tenant_appointment_id,
            })
            assert other_tenant_appointment["status"] == "confirmed"

            patient_appointments = (await patient_client.get("/patient/appointments")).json()
            patient_avail = (await patient_client.get(f"/patient/doctors/{doctor_id}/availability")).json()
            doctor_appointments = (await doctor_client.get("/doctor/appointments")).json()
            doctor_avail = (await doctor_client.get("/doctor/availability")).json()
            admin_appointments = (await admin_client.get("/admin/appointments")).json()
            clinic_admin_response = await admin_client.get("/clinic-admin/appointments")
            assert clinic_admin_response.status_code == 200, clinic_admin_response.text
            clinic_admin_appointments = clinic_admin_response.json()["items"]
            support_appts_response = await support_client.get("/api/v1/support-dashboard/appointments")
            assert support_appts_response.status_code == 200, support_appts_response.text
            support_appointments = support_appts_response.json()["items"]
            diag_response = await support_client.get(f"/api/v1/support-dashboard/booking-diagnostics?query={appointment_id}")
            assert diag_response.status_code == 200, diag_response.text
            diag_body = diag_response.json()

            patient_record = next(item for item in patient_appointments if item["id"] == appointment_id)
            doctor_record = next(item for item in doctor_appointments if item["id"] == appointment_id)
            admin_record = next(item for item in admin_appointments if item["id"] == appointment_id)
            clinic_admin_record = next(item for item in clinic_admin_appointments if item["id"] == appointment_id)
            support_record = next(item for item in support_appointments if item["id"] == appointment_id)

            assert patient_record["status"] == doctor_record["status"] == admin_record["status"] == clinic_admin_record["status"] == support_record["status"] == diag_body["booking_status"] == "rescheduled"
            assert (
                utc_datetime(patient_record["starts_at"])
                == utc_datetime(doctor_record["starts_at"])
                == utc_datetime(admin_record["starts_at"])
                == utc_datetime(clinic_admin_record["starts_at"])
                == utc_datetime(support_record["starts_at"])
                == utc_datetime(diag_body["starts_at"])
                == replacement
            )
            assert utc_datetime(after_appointment["starts_at"]).hour == 6
            assert utc_datetime(after_appointment["starts_at"]).minute == 0
            assert any(s["id"] == old_slot_id for s in patient_avail)
            assert all(s["id"] != replacement_slot_id for s in patient_avail)
            doc_slot_map = {s["id"]: s["status"] for s in doctor_avail}
            assert doc_slot_map[old_slot_id] == "available"
            assert doc_slot_map[replacement_slot_id] == "booked"

            reschedule_audit = await db["audit_logs"].find_one({"tenant_id": tenant_id, "target_id": appointment_id, "action": "support.appointment.rescheduled"})
            assert reschedule_audit is not None
            assert reschedule_audit["metadata"]["support_agent_id"] == support_id
            assert reschedule_audit["metadata"]["ticket_id"] == ticket_id
            assert reschedule_audit["metadata"]["original_slot"]["slot_id"] == old_slot_id
            assert reschedule_audit["metadata"]["replacement_slot"]["slot_id"] == replacement_slot_id
            assert reschedule_audit["metadata"]["reason"] == "Synthetic support reschedule"
            assert reschedule_audit["metadata"]["timestamp"]

            cancel_before = await db["appointments"].find_one({"tenant_id": tenant_id, "id": cancel_appointment_id})
            cancel_slot_before = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": cancel_slot_id})
            cancel_response = await support_client.post(
                f"/api/v1/support-dashboard/appointments/{cancel_appointment_id}/action",
                json={
                    "action": "cancel",
                    "reason": "Synthetic support cancellation",
                    "ticket_id": cancel_ticket_id,
                },
            )
            assert cancel_response.status_code == 200, cancel_response.text
            cancelled = await db["appointments"].find_one({"tenant_id": tenant_id, "id": cancel_appointment_id})
            released = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": cancel_slot_id})
            assert cancel_response.json()["appointment_status"] == "cancelled"
            assert cancelled["status"] == "cancelled"
            assert cancelled["payment_status"] == "captured"
            assert released["status"] == "available"

            # Verify rollback on real MongoDB failure (mid-transaction failure rolls back slot & appointment)
            rollback_slot_id = f"slot-c3-rb-{secrets.token_hex(4)}"
            rollback_slot_start = (now + timedelta(days=10)).replace(second=0, microsecond=0)
            await db["doctor_availability"].insert_one({
                "id": rollback_slot_id,
                "tenant_id": tenant_id,
                "doctor_id": doctor_id,
                "starts_at": rollback_slot_start.isoformat(),
                "ends_at": (rollback_slot_start + timedelta(minutes=30)).isoformat(),
                "status": "available",
            })
            before_rb_apt = await db["appointments"].find_one({"tenant_id": tenant_id, "id": appointment_id})
            before_rb_old_slot = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": replacement_slot_id})
            before_rb_new_slot = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": rollback_slot_id})
            monkeypatch.setattr(
                appointment_lifecycle,
                "_sync_ticket_after_action",
                AsyncMock(side_effect=RuntimeError("synthetic mongodb failure")),
            )
            with pytest.raises(RuntimeError, match="synthetic mongodb failure"):
                await support_client.post(
                    f"/api/v1/support-dashboard/appointments/{appointment_id}/action",
                    json={
                        "action": "reschedule",
                        "slot_id": rollback_slot_id,
                        "reason": "Rollback verification on Atlas",
                        "ticket_id": ticket_id,
                    },
                )
            monkeypatch.undo()
            after_rb_apt = await db["appointments"].find_one({"tenant_id": tenant_id, "id": appointment_id})
            after_rb_old_slot = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": replacement_slot_id})
            after_rb_new_slot = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": rollback_slot_id})
            assert after_rb_apt["starts_at"] == before_rb_apt["starts_at"]
            assert after_rb_apt["slot_id"] == before_rb_apt["slot_id"]
            assert after_rb_old_slot["status"] == before_rb_old_slot["status"] == "booked"
            assert after_rb_new_slot["status"] == before_rb_new_slot["status"] == "available"
            await db["doctor_availability"].delete_one({"tenant_id": tenant_id, "id": rollback_slot_id})

            race_target_start = (now + timedelta(days=12)).replace(second=0, microsecond=0)
            race_starts = [
                (now + timedelta(days=2)).replace(second=0, microsecond=0),
                (now + timedelta(days=3)).replace(second=0, microsecond=0),
            ]
            await db["appointments"].insert_many([
                {
                    "id": concurrent_ids[index],
                    "tenant_id": tenant_id,
                    "patient_id": patient_id,
                    "doctor_id": doctor_id,
                    "slot_id": concurrent_slot_ids[index],
                    "starts_at": race_starts[index].isoformat(),
                    "ends_at": (race_starts[index] + timedelta(minutes=30)).isoformat(),
                    "duration_minutes": 30,
                    "status": "confirmed",
                }
                for index in range(2)
            ])
            await db["doctor_availability"].insert_many([
                {
                    "id": concurrent_slot_ids[index],
                    "tenant_id": tenant_id,
                    "doctor_id": doctor_id,
                    "starts_at": race_starts[index].isoformat(),
                    "status": "booked",
                    "reservation_id": concurrent_ids[index],
                }
                for index in range(2)
            ] + [{
                "id": concurrent_target_id,
                "tenant_id": tenant_id,
                "doctor_id": doctor_id,
                "starts_at": race_target_start.isoformat(),
                "ends_at": (race_target_start + timedelta(minutes=30)).isoformat(),
                "status": "available",
            }])
            await db["support_tickets"].insert_many([
                {
                    "id": concurrent_ticket_ids[index],
                    "tenant_id": tenant_id,
                    "patient_id": patient_id,
                    "requester_id": patient_id,
                    "requester_role": "patient",
                    "appointment_id": concurrent_ids[index],
                    "history": [],
                }
                for index in range(2)
            ])
            race_local_start = race_target_start.astimezone(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
            race_responses = await asyncio.gather(*[
                support_client.post(
                    f"/api/v1/support-dashboard/appointments/{concurrent_ids[index]}/action",
                    json={
                        "action": "reschedule",
                        "starts_at": race_local_start.isoformat(),
                        "slot_id": concurrent_target_id,
                        "reason": "Synthetic concurrent slot reservation",
                        "ticket_id": concurrent_ticket_ids[index],
                    },
                )
                for index in range(2)
            ])
            assert sorted(response.status_code for response in race_responses) == [200, 409]
            raced_slot = await db["doctor_availability"].find_one({"tenant_id": tenant_id, "id": concurrent_target_id})
            assert raced_slot["status"] == "booked"
            assert raced_slot["reservation_id"] in concurrent_ids

            evidence = {
                "reschedule_api_200": reschedule_body,
                "duplicate_api_status": duplicate_response.status_code,
                "cross_tenant_api_status": cross_tenant_response.status_code,
                "cancel_api_200": cancel_response.json(),
                "race_statuses": sorted(r.status_code for r in race_responses),
                "before_reschedule": {
                    "appointment": {k: before_appointment.get(k) for k in ("id", "status", "slot_id", "starts_at", "payment_status")},
                    "old_slot": {k: before_old_slot.get(k) for k in ("id", "status", "booked", "reservation_id")},
                    "new_slot": {k: before_new_slot.get(k) for k in ("id", "status", "booked", "reservation_id")},
                },
                "after_reschedule": {
                    "appointment": {k: after_appointment.get(k) for k in ("id", "status", "slot_id", "starts_at", "payment_status")},
                    "old_slot": {k: after_old_slot.get(k) for k in ("id", "status", "booked", "reservation_id")},
                    "new_slot": {k: after_new_slot.get(k) for k in ("id", "status", "booked", "reservation_id")},
                    "audit_metadata": reschedule_audit["metadata"],
                },
                "before_cancel": {
                    "appointment": {k: cancel_before.get(k) for k in ("id", "status", "slot_id", "payment_status")},
                    "slot": {k: cancel_slot_before.get(k) for k in ("id", "status", "booked", "reservation_id")},
                },
                "after_cancel": {
                    "appointment": {k: cancelled.get(k) for k in ("id", "status", "slot_id", "payment_status")},
                    "slot": {k: released.get(k) for k in ("id", "status", "booked", "reservation_id")},
                },
                "portal_sync": {
                    "patient": {"status": patient_record["status"], "starts_at": str(patient_record["starts_at"])},
                    "doctor": {"status": doctor_record["status"], "starts_at": str(doctor_record["starts_at"])},
                    "admin": {"status": admin_record["status"], "starts_at": str(admin_record["starts_at"])},
                    "clinic_admin": {"status": clinic_admin_record["status"], "starts_at": str(clinic_admin_record["starts_at"])},
                    "support": {"status": support_record["status"], "starts_at": str(support_record["starts_at"])},
                },
            }
            print("CP3_EVIDENCE=" + json.dumps(evidence, default=str))

    finally:
        await db["appointments"].delete_many({"tenant_id": tenant_id, "id": {"$in": raw_appointment_ids}})
        await db["doctor_availability"].delete_many({"tenant_id": tenant_id, "id": {"$in": [old_slot_id, replacement_slot_id, cancel_slot_id, *concurrent_slot_ids, concurrent_target_id]}})
        await db["support_tickets"].delete_many({"tenant_id": tenant_id, "id": {"$in": [ticket_id, cancel_ticket_id, *concurrent_ticket_ids]}})
        await db["support_ticket_events"].delete_many({"tenant_id": tenant_id, "ticket_id": {"$in": [ticket_id, cancel_ticket_id, *concurrent_ticket_ids]}})
        await db["appointment_events"].delete_many({"tenant_id": tenant_id, "appointment_id": {"$in": raw_appointment_ids}})
        await db["audit_logs"].delete_many({"tenant_id": tenant_id, "target_id": {"$in": raw_appointment_ids}})
        await db["notifications"].delete_many({"tenant_id": tenant_id, "recipient_id": {"$in": [patient_id, doctor_id]}})
        await db["payments"].delete_many({"tenant_id": tenant_id, "appointment_id": {"$in": raw_appointment_ids}})
        await db["patients"].delete_many({"tenant_id": tenant_id, "id": patient_id})
        await db["users"].delete_many({"tenant_id": tenant_id, "id": {"$in": [patient_id, support_id, doctor_id]}})
        await db["user_sessions"].delete_many({"tenant_id": tenant_id, "user_id": support_id})
        await db["appointments"].delete_many({"tenant_id": other_tenant_id, "id": other_tenant_appointment_id})
        await db["support_tickets"].delete_many({"tenant_id": other_tenant_id, "id": other_tenant_ticket_id})
        if original_clinic_settings:
            await db["clinic_settings"].replace_one(
                {"_id": original_clinic_settings["_id"]},
                original_clinic_settings,
            )
        else:
            await db["clinic_settings"].delete_many({"tenant_id": tenant_id})
        if original_doctor:
            await db["doctors"].replace_one({"_id": original_doctor["_id"]}, original_doctor)
        else:
            await db["doctors"].delete_many({"tenant_id": tenant_id, "id": doctor_id})

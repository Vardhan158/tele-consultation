from datetime import UTC, datetime, timedelta
import secrets

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.kernel.timezone import get_ist_timezone, to_utc_datetime
from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import password_hash
from tests.conftest import TEST_DOCTOR_ID, TEST_TENANT


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_end_to_end_reschedule_1130_ist_on_isolated_test_db(mongodb_test_database) -> None:
    """Verify full HTTP reschedule lifecycle against the isolated teleconsult_test MongoDB."""
    db = mongodb_test_database
    ist = get_ist_timezone()
    now_utc = datetime.now(UTC)
    future_day = (datetime.now(ist) + timedelta(days=4)).date()

    # Configure Asia/Kolkata clinic timezone in isolated test DB
    await db["clinic_settings"].update_one(
        {"tenant_id": TEST_TENANT},
        {
            "$set": {
                "timezone": "Asia/Kolkata",
                "appointment_types": [{"label": "Follow-up Consultation", "enabled": True}],
                "visit_formats": [{"label": "Video consultation", "enabled": True}],
            }
        },
        upsert=True,
    )

    doctor_user_id = TEST_DOCTOR_ID
    patient_user_id = "10000000-0000-0000-0000-000000000101"
    other_patient_id = "10000000-0000-0000-0000-000000000102"

    await db["doctors"].update_one(
        {"tenant_id": TEST_TENANT, "id": TEST_DOCTOR_ID},
        {
            "$set": {
                "id": TEST_DOCTOR_ID,
                "user_id": doctor_user_id,
                "user_account_id": doctor_user_id,
                "tenant_id": TEST_TENANT,
                "full_name": "Dr. Synthetic IST",
                "email": "doctor-ist@teleconsult.local",
                "specialty": "General Medicine",
                "timezone": "Asia/Kolkata",
                "active": True,
                "approval_status": "approved",
                "approved_for_consultation": True,
            }
        },
        upsert=True,
    )

    await db["users"].insert_one({
        "id": doctor_user_id,
        "user_id": doctor_user_id,
        "tenant_id": TEST_TENANT,
        "full_name": "Dr. Synthetic IST",
        "email": "doctor-ist@teleconsult.local",
        "mobile_number": "+919999999901",
        "password_hash": password_hash("DoctorPassword123!"),
        "role": "doctor",
        "verified_at": now_utc,
        "mfa_enabled": False,
        "created_at": now_utc,
    })

    for pid, email, name, phone in (
        (patient_user_id, "patient-ist@teleconsult.local", "Patient IST", "+919999999902"),
        (other_patient_id, "other-ist@teleconsult.local", "Other Patient", "+919999999903"),
    ):
        await db["users"].insert_one({
            "id": pid,
            "user_id": pid,
            "tenant_id": TEST_TENANT,
            "full_name": name,
            "email": email,
            "mobile_number": phone,
            "password_hash": password_hash("PatientPassword123!"),
            "role": "patient",
            "verified_at": now_utc,
            "mfa_enabled": False,
            "created_at": now_utc,
        })
        await db["patients"].insert_one({
            "id": pid,
            "user_id": pid,
            "tenant_id": TEST_TENANT,
            "full_name": name,
            "email": email,
        })

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as admin_client, \
        AsyncClient(transport=transport, base_url="https://test") as patient_client, \
        AsyncClient(transport=transport, base_url="https://test") as doctor_client:

        # 1. Login across all 3 portals
        assert (await admin_client.post("/api/v1/auth/login", json={"email": "clinic-admin@teleconsult.local", "password": "AdminPassword123!"})).status_code == 200
        assert (await patient_client.post("/api/v1/auth/login", json={"email": "patient-ist@teleconsult.local", "password": "PatientPassword123!"})).status_code == 200
        assert (await doctor_client.post("/api/v1/auth/login", json={"email": "doctor-ist@teleconsult.local", "password": "DoctorPassword123!"})).status_code == 200

        # 2. Clinic Admin creates shift 09:30 - 12:30 IST (with no break) -> slots at 09:30, 10:00, 10:30, 11:00, 11:30, 12:00 IST
        shift_res = await admin_client.post(
            "/admin/schedules/shifts",
            json={
                "doctor_id": TEST_DOCTOR_ID,
                "date": future_day.isoformat(),
                "start_time": "09:30",
                "end_time": "12:30",
                "slot_duration_minutes": 30,
                "break_duration_minutes": 0,
            },
        )
        assert shift_res.status_code == 200, shift_res.text
        assert shift_res.json()["created_slots_count"] == 6

        # 3. Patient fetches availability -> 11:30 AM IST slot must be stored & returned as 06:00 UTC with timezone Asia/Kolkata
        avail_res = await patient_client.get(f"/patient/doctors/{TEST_DOCTOR_ID}/availability")
        assert avail_res.status_code == 200, avail_res.text
        avail_slots = avail_res.json()
        assert len(avail_slots) == 6

        slot_0930 = next(s for s in avail_slots if to_utc_datetime(s["starts_at"]).astimezone(ist).hour == 9 and to_utc_datetime(s["starts_at"]).astimezone(ist).minute == 30)
        slot_1130 = next(s for s in avail_slots if to_utc_datetime(s["starts_at"]).astimezone(ist).hour == 11 and to_utc_datetime(s["starts_at"]).astimezone(ist).minute == 30)
        slot_1030 = next(s for s in avail_slots if to_utc_datetime(s["starts_at"]).astimezone(ist).hour == 10 and to_utc_datetime(s["starts_at"]).astimezone(ist).minute == 30)

        assert to_utc_datetime(slot_1130["starts_at"]).hour == 6
        assert to_utc_datetime(slot_1130["starts_at"]).minute == 0
        assert slot_1130["timezone"] == "Asia/Kolkata"

        # 4. Patient books 09:30 AM IST slot with 45-min duration & captured payment
        apt_id = f"apt-e2e-{secrets.token_hex(4)}"
        orig_utc = to_utc_datetime(slot_0930["starts_at"])
        await db["appointments"].insert_one({
            "id": apt_id,
            "tenant_id": TEST_TENANT,
            "patient_id": patient_user_id,
            "doctor_id": TEST_DOCTOR_ID,
            "slot_id": slot_0930["id"],
            "starts_at": orig_utc.isoformat(),
            "ends_at": (orig_utc + timedelta(minutes=45)).isoformat(),
            "duration_minutes": 45,
            "status": "confirmed",
            "payment_status": "captured",
            "total_payable_paise": 47500,
            "idempotency_key": f"idemp-{apt_id}",
        })
        await db["doctor_availability"].update_one(
            {"id": slot_0930["id"]},
            {"$set": {"status": "booked", "booked": True, "is_booked": True}},
        )

        # Create another patient's active appointment at 10:30 AM IST to test double-booking prevention
        other_utc = to_utc_datetime(slot_1030["starts_at"])
        await db["appointments"].insert_one({
            "id": f"apt-other-{secrets.token_hex(4)}",
            "tenant_id": TEST_TENANT,
            "patient_id": other_patient_id,
            "doctor_id": TEST_DOCTOR_ID,
            "slot_id": slot_1030["id"],
            "starts_at": other_utc.isoformat(),
            "ends_at": (other_utc + timedelta(minutes=30)).isoformat(),
            "duration_minutes": 30,
            "status": "confirmed",
            "payment_status": "captured",
            "idempotency_key": f"idemp-other-{secrets.token_hex(4)}",
        })
        await db["doctor_availability"].update_one(
            {"id": slot_1030["id"]},
            {"$set": {"status": "booked", "booked": True, "is_booked": True}},
        )

        # 5. Double-booking attempt to 10:30 AM IST must fail with 409
        conflict_res = await patient_client.post(
            f"/patient/appointments/{apt_id}/reschedule",
            json={"slot_id": slot_1030["id"], "starts_at": slot_1030["starts_at"]},
        )
        assert conflict_res.status_code == 409, conflict_res.text

        # 6. Patient reschedules to 11:30 AM IST
        resched_res = await patient_client.post(
            f"/patient/appointments/{apt_id}/reschedule",
            json={"slot_id": slot_1130["id"], "starts_at": slot_1130["starts_at"]},
        )
        assert resched_res.status_code == 200, resched_res.text
        resched_body = resched_res.json()

        # Verify 11:30 AM IST == 06:00 UTC (never 5:00 PM IST / 11:30 UTC), ID, duration, payment status preserved
        resched_utc = to_utc_datetime(resched_body["starts_at"])
        resched_end_utc = to_utc_datetime(resched_body["ends_at"])
        assert resched_utc.hour == 6 and resched_utc.minute == 0
        assert resched_utc.astimezone(ist).hour == 11 and resched_utc.astimezone(ist).minute == 30
        assert int((resched_end_utc - resched_utc).total_seconds() // 60) == 45
        assert resched_body["id"] == apt_id
        assert resched_body["payment_status"] == "captured"
        assert resched_body["status"] == "rescheduled"

        # 7. Verify slot lifecycle: 09:30 AM IST released, 11:30 AM IST reserved
        db_orig_slot = await db["doctor_availability"].find_one({"id": slot_0930["id"]})
        db_new_slot = await db["doctor_availability"].find_one({"id": slot_1130["id"]})
        assert db_orig_slot["status"] == "available" and db_orig_slot["booked"] is False
        assert db_new_slot["status"] == "booked" and db_new_slot["booked"] is True

        # 8. Cross-portal synchronization: Patient, Doctor, and Clinic Admin APIs all agree on 11:30 AM IST (06:00 UTC)
        p_apts = (await patient_client.get("/patient/appointments")).json()
        d_apts = (await doctor_client.get("/doctor/appointments")).json()
        a_apts = (await admin_client.get("/admin/appointments")).json()

        p_item = next(a for a in p_apts if a["id"] == apt_id)
        d_item = next(a for a in d_apts if a["id"] == apt_id)
        a_item = next(a for a in a_apts if a["id"] == apt_id)

        assert to_utc_datetime(p_item["starts_at"]) == resched_utc
        assert to_utc_datetime(d_item["starts_at"]) == resched_utc
        assert to_utc_datetime(a_item["starts_at"]) == resched_utc
        assert p_item["status"] == d_item["status"] == a_item["status"] == "rescheduled"
        assert a_item["timezone"] == "Asia/Kolkata"
        assert a_item["duration_minutes"] == 45

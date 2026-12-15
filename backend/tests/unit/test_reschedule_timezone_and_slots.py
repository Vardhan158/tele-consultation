from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal
from teleconsult.kernel.authz.policy import Principal
from teleconsult.kernel.timezone import get_ist_timezone, to_utc_datetime
from teleconsult.modules.admin import routes as admin_routes
from teleconsult.modules.consultation import doctor_routes
from teleconsult.modules.patient_portal import routes as patient_routes
from teleconsult.modules.patient_portal.schemas import AppointmentReschedule
from teleconsult.modules.tenancy import clinic_admin_routes


PATIENT_ID = "00000000-0000-0000-0000-000000000003"
OTHER_PATIENT_ID = "00000000-0000-0000-0000-000000000004"
DOCTOR_ID = "00000000-0000-0000-0000-000000000002"
ADMIN_ID = "00000000-0000-0000-0000-000000000001"
TENANT_ID = "1"


def _matches(document, query):
    for key, value in (query or {}).items():
        if key == "$or":
            if not any(_matches(document, clause) for clause in value):
                return False
        elif isinstance(value, dict):
            doc_val = document.get(key)
            if "$in" in value and doc_val not in value["$in"]:
                return False
            if "$nin" in value and doc_val in value["$nin"]:
                return False
            if "$ne" in value and doc_val == value["$ne"]:
                return False
            if "$lt" in value and not (doc_val is not None and doc_val < value["$lt"]):
                return False
            if "$gt" in value and not (doc_val is not None and doc_val > value["$gt"]):
                return False
            if "$lte" in value and not (doc_val is not None and doc_val <= value["$lte"]):
                return False
            if "$exists" in value:
                exists = key in document and doc_val is not None
                if exists != value["$exists"]:
                    return False
        elif document.get(key) != value:
            return False
    return True


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, field, direction=1):
        self.rows.sort(
            key=lambda r: str(r.get(field) or ""),
            reverse=(direction == -1),
        )
        return self

    def skip(self, count):
        self.rows = self.rows[count:]
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    async def to_list(self, count=None):
        return deepcopy(self.rows if count is None else self.rows[:count])

    def __aiter__(self):
        self._iter = iter(deepcopy(self.rows))
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


class FakeCollection:
    def __init__(self, rows=None):
        self.rows = rows if rows is not None else []

    def find(self, query=None):
        return FakeCursor([row for row in self.rows if _matches(row, query)])

    async def find_one(self, query=None, **kwargs):
        rows = [row for row in self.rows if _matches(row, query)]
        if kwargs.get("sort") and rows:
            field, direction = kwargs["sort"][0]
            rows.sort(key=lambda r: str(r.get(field) or ""), reverse=(direction == -1))
        return deepcopy(rows[0]) if rows else None

    async def insert_one(self, document):
        doc = deepcopy(document)
        doc.setdefault("_id", f"oid-{len(self.rows) + 1}")
        self.rows.append(doc)
        return SimpleNamespace(inserted_id=doc["_id"])

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query):
                row.update(deepcopy(update.get("$set", {})))
                for unset_key in update.get("$unset", {}):
                    row.pop(unset_key, None)
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def delete_one(self, query):
        for idx, row in enumerate(self.rows):
            if _matches(row, query):
                self.rows.pop(idx)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    async def find_one_and_update(self, query, update, return_document=None, **kwargs):
        for row in self.rows:
            if _matches(row, query):
                before = deepcopy(row)
                row.update(deepcopy(update.get("$set", {})))
                for unset_key in update.get("$unset", {}):
                    row.pop(unset_key, None)
                return deepcopy(row) if return_document else before
        return None


class FakeDb(dict):
    def __getitem__(self, name):
        if name not in self:
            self[name] = FakeCollection()
        return super().__getitem__(name)


@pytest.fixture
def isolated_db(monkeypatch):
    db = FakeDb({
        "clinic_settings": FakeCollection([{"tenant_id": TENANT_ID, "timezone": "Asia/Kolkata"}]),
        "doctors": FakeCollection([{
            "id": DOCTOR_ID,
            "user_id": DOCTOR_ID,
            "tenant_id": TENANT_ID,
            "full_name": "Dr. Ananya Sharma",
            "specialty": "General Medicine",
            "timezone": "Asia/Kolkata",
            "active": True,
            "approved_for_consultation": True,
            "approval_status": "approved",
        }]),
        "patients": FakeCollection([{
            "id": PATIENT_ID,
            "user_id": PATIENT_ID,
            "tenant_id": TENANT_ID,
            "full_name": "Rohan Verma",
        }]),
        "users": FakeCollection([
            {"id": PATIENT_ID, "tenant_id": TENANT_ID},
            {"id": OTHER_PATIENT_ID, "tenant_id": TENANT_ID},
            {"id": ADMIN_ID, "tenant_id": TENANT_ID, "role": "clinic_admin"},
        ]),
        "appointments": FakeCollection(),
        "doctor_availability": FakeCollection(),
        "payments": FakeCollection(),
        "blocked_dates": FakeCollection(),
        "notifications": FakeCollection(),
        "appointment_events": FakeCollection(),
        "audit_logs": FakeCollection(),
    })

    for mod in (patient_routes, doctor_routes, admin_routes, clinic_admin_routes):
        monkeypatch.setattr(mod.mongo_database, "database", lambda: db)
    monkeypatch.setattr(type(doctor_routes.mongo_database), "enabled", property(lambda self: True))

    settings = SimpleNamespace(
        mongodb_enabled=True,
        default_tenant_id=TENANT_ID,
        video_join_window_minutes=15,
    )
    for mod in (patient_routes, doctor_routes, admin_routes, clinic_admin_routes):
        monkeypatch.setattr(mod, "get_settings", lambda: settings)

    return db


async def test_reschedule_to_1130_ist_does_not_shift_to_1700_ist(isolated_db):
    ist = get_ist_timezone()
    future_day = (datetime.now(ist) + timedelta(days=5)).date()
    orig_ist = datetime(future_day.year, future_day.month, future_day.day, 9, 30, tzinfo=ist)
    target_ist = datetime(future_day.year, future_day.month, future_day.day, 11, 30, tzinfo=ist)

    orig_utc = orig_ist.astimezone(UTC)
    target_utc = target_ist.astimezone(UTC)
    assert target_utc.hour == 6 and target_utc.minute == 0  # 11:30 AM IST == 06:00 UTC

    # Simulate legacy admin shift slot stored with +05:30 offset (exact trigger of 11:30 -> 5:00 PM bug)
    await isolated_db["doctor_availability"].insert_one({
        "id": "slot-orig",
        "tenant_id": TENANT_ID,
        "doctor_id": DOCTOR_ID,
        "starts_at": orig_utc.isoformat(),
        "ends_at": (orig_utc + timedelta(minutes=30)).isoformat(),
        "status": "booked",
        "booked": True,
        "is_booked": True,
    })
    await isolated_db["doctor_availability"].insert_one({
        "id": "slot-1130-ist",
        "tenant_id": TENANT_ID,
        "doctor_id": DOCTOR_ID,
        "starts_at": target_ist.isoformat(),
        "ends_at": (target_ist + timedelta(minutes=30)).isoformat(),
        "status": "available",
        "booked": False,
    })

    # 45-minute paid appointment originally at 09:30 AM IST
    await isolated_db["appointments"].insert_one({
        "id": "apt-1130-bug",
        "tenant_id": TENANT_ID,
        "patient_id": PATIENT_ID,
        "doctor_id": DOCTOR_ID,
        "slot_id": "slot-orig",
        "starts_at": orig_utc.isoformat(),
        "ends_at": (orig_utc + timedelta(minutes=45)).isoformat(),
        "duration_minutes": 45,
        "status": "confirmed",
        "payment_status": "captured",
        "total_payable_paise": 57500,
    })
    await isolated_db["payments"].insert_one({
        "id": "pay-1",
        "tenant_id": TENANT_ID,
        "appointment_id": "apt-1130-bug",
        "status": "captured",
        "amount_paise": 57500,
        "created_at": datetime.now(UTC).isoformat(),
    })

    patient_principal = Principal(
        PATIENT_ID, TENANT_ID, frozenset({"patient"}), frozenset({"appointment:write", "appointment:read", "directory:read"})
    )

    res = await patient_routes.reschedule_appointment(
        "apt-1130-bug",
        AppointmentReschedule(slot_id="slot-1130-ist", starts_at=target_utc),
        principal=patient_principal,
    )

    # 1. Exact UTC storage and single conversion: 11:30 AM IST == 06:00 UTC (never 11:30 UTC / 5:00 PM IST)
    assert res.starts_at == target_utc
    assert res.starts_at.astimezone(ist).hour == 11
    assert res.starts_at.astimezone(ist).minute == 30

    # 2. Preserves appointment ID, duration (45 mins), and payment status
    assert res.id == "apt-1130-bug"
    assert int((res.ends_at - res.starts_at).total_seconds() // 60) == 45
    assert res.payment_status == "captured"
    assert res.status == "rescheduled"

    stored_apt = await isolated_db["appointments"].find_one({"id": "apt-1130-bug"})
    assert to_utc_datetime(stored_apt["starts_at"]) == target_utc
    assert to_utc_datetime(stored_apt["ends_at"]) == target_utc + timedelta(minutes=45)
    assert stored_apt["duration_minutes"] == 45
    assert stored_apt["slot_id"] == "slot-1130-ist"
    assert stored_apt["payment_status"] == "captured"

    # 3. Original slot released & new slot reserved
    orig_slot = await isolated_db["doctor_availability"].find_one({"id": "slot-orig"})
    new_slot = await isolated_db["doctor_availability"].find_one({"id": "slot-1130-ist"})
    assert orig_slot["status"] == "available" and orig_slot["booked"] is False
    assert new_slot["status"] == "booked" and new_slot["booked"] is True

    # 4. Notification shows 11:30 AM IST
    notif = isolated_db["notifications"].rows[-1]
    assert "11:30 AM IST" in notif["body"]

    # 5. Cross-portal synchronization: Patient, Doctor, and Clinic Admin all see 11:30 AM IST (06:00 UTC)
    patient_apts = await patient_routes.list_appointments(None, patient_principal)
    doctor_principal = Principal(DOCTOR_ID, TENANT_ID, frozenset({"doctor"}), frozenset({"doctor:appointment:read", "doctor:availability:read"}))
    doctor_apts = await doctor_routes.doctor_appointments(None, doctor_principal)
    admin_principal = Principal(ADMIN_ID, TENANT_ID, frozenset({"clinic_admin"}), frozenset({"clinic:admin", "clinic:doctor:approve"}))

    async def fake_verify_admin(_request):
        return admin_principal

    old_verify = admin_routes._verify_admin
    admin_routes._verify_admin = fake_verify_admin
    try:
        admin_apts = await admin_routes.get_appointments(MagicMock())
    finally:
        admin_routes._verify_admin = old_verify

    assert len(patient_apts) == 1
    assert len(doctor_apts) == 1
    assert len(admin_apts) == 1
    assert patient_apts[0].starts_at == target_utc
    assert doctor_apts[0]["starts_at"] == target_utc
    assert to_utc_datetime(admin_apts[0]["starts_at"]) == target_utc
    assert admin_apts[0]["timezone"] == "Asia/Kolkata"
    assert admin_apts[0]["duration_minutes"] == 45

    # Availability across Patient & Doctor reflects released original slot and booked new slot
    p_avail = await patient_routes.doctor_availability(DOCTOR_ID, patient_principal)
    d_avail = await doctor_routes.doctor_availability(doctor_principal)
    assert [s.id for s in p_avail] == ["slot-orig"]
    assert {s["id"]: s["status"] for s in d_avail} == {
        "slot-orig": "available",
        "slot-1130-ist": "booked",
    }


async def test_slot_creation_endpoints_store_utc_for_asia_kolkata(isolated_db, monkeypatch):
    ist = get_ist_timezone()
    future_day = (datetime.now(ist) + timedelta(days=3)).date()

    # 1. Admin shift creation for 11:30 - 12:00 IST
    admin_principal = Principal(ADMIN_ID, TENANT_ID, frozenset({"clinic_admin"}), frozenset({"clinic:admin", "clinic:doctor:approve"}))
    monkeypatch.setattr(admin_routes, "_verify_admin", lambda _req: _async_val(admin_principal))
    shift_res = await admin_routes.create_doctor_shift(
        admin_routes.AddShiftPayload(
            doctor_id=DOCTOR_ID,
            date=future_day.isoformat(),
            start_time="11:30",
            end_time="12:00",
            slot_duration_minutes=30,
            break_duration_minutes=0,
        ),
        MagicMock(),
    )
    assert shift_res["created_slots_count"] == 1
    shift_slot = isolated_db["doctor_availability"].rows[-1]
    assert shift_slot["starts_at"].endswith("+00:00")
    assert to_utc_datetime(shift_slot["starts_at"]).astimezone(ist).hour == 11
    assert to_utc_datetime(shift_slot["starts_at"]).astimezone(ist).minute == 30

    # 2. Doctor recurring availability for 11:30 - 12:00 IST
    next_day = future_day + timedelta(days=1)
    doctor_principal = Principal(DOCTOR_ID, TENANT_ID, frozenset({"doctor"}), frozenset({"doctor:availability:write"}))
    rec_res = await doctor_routes.create_recurring_availability(
        doctor_routes.RecurringAvailabilityPayload(
            days_of_week=[next_day.weekday()],
            start_time="11:30",
            end_time="12:00",
            slot_duration_minutes=30,
            weeks_ahead=1,
        ),
        principal=doctor_principal,
    )
    assert rec_res["slots_created"] == 1
    rec_slot = isolated_db["doctor_availability"].rows[-1]
    assert rec_slot["starts_at"].endswith("+00:00")
    assert to_utc_datetime(rec_slot["starts_at"]).astimezone(ist).hour == 11
    assert to_utc_datetime(rec_slot["starts_at"]).astimezone(ist).minute == 30

    # 3. Doctor single naive slot at 14:00 - 14:30 (interpreted in Asia/Kolkata -> 08:30 UTC)
    naive_start = datetime(next_day.year, next_day.month, next_day.day, 14, 0)
    naive_end = datetime(next_day.year, next_day.month, next_day.day, 14, 30)
    single_res = await doctor_routes.create_availability(
        doctor_routes.DoctorSlot(starts_at=naive_start, ends_at=naive_end),
        principal=doctor_principal,
    )
    assert single_res["starts_at"].endswith("+00:00")
    assert to_utc_datetime(single_res["starts_at"]).hour == 8
    assert to_utc_datetime(single_res["starts_at"]).minute == 30


async def test_reschedule_prevents_double_booking_and_blocked_dates(isolated_db):
    ist = get_ist_timezone()
    future_day = (datetime.now(ist) + timedelta(days=6)).date()
    slot_a_utc = datetime(future_day.year, future_day.month, future_day.day, 10, 0, tzinfo=ist).astimezone(UTC)
    slot_b_utc = datetime(future_day.year, future_day.month, future_day.day, 11, 30, tzinfo=ist).astimezone(UTC)
    slot_c_ist = datetime(future_day.year, future_day.month, future_day.day, 15, 0, tzinfo=ist)

    await isolated_db["doctor_availability"].insert_one({
        "id": "slot-a", "tenant_id": TENANT_ID, "doctor_id": DOCTOR_ID,
        "starts_at": slot_a_utc.isoformat(), "ends_at": (slot_a_utc + timedelta(minutes=30)).isoformat(),
        "status": "booked", "booked": True,
    })
    await isolated_db["doctor_availability"].insert_one({
        "id": "slot-b", "tenant_id": TENANT_ID, "doctor_id": DOCTOR_ID,
        "starts_at": slot_b_utc.isoformat(), "ends_at": (slot_b_utc + timedelta(minutes=30)).isoformat(),
        "status": "booked", "booked": True,
    })
    await isolated_db["doctor_availability"].insert_one({
        "id": "slot-c", "tenant_id": TENANT_ID, "doctor_id": DOCTOR_ID,
        "starts_at": slot_c_ist.astimezone(UTC).isoformat(),
        "ends_at": (slot_c_ist.astimezone(UTC) + timedelta(minutes=30)).isoformat(),
        "status": "available", "booked": False,
    })

    # Appointment 1 (mine) at 10:00 AM IST; Appointment 2 (other patient) at 11:30 AM IST (stored with Z)
    await isolated_db["appointments"].insert_one({
        "id": "apt-mine", "tenant_id": TENANT_ID, "patient_id": PATIENT_ID, "doctor_id": DOCTOR_ID,
        "slot_id": "slot-a", "starts_at": slot_a_utc.isoformat(),
        "ends_at": (slot_a_utc + timedelta(minutes=30)).isoformat(),
        "duration_minutes": 30, "status": "confirmed", "payment_status": "not_required",
    })
    await isolated_db["appointments"].insert_one({
        "id": "apt-other", "tenant_id": TENANT_ID, "patient_id": OTHER_PATIENT_ID, "doctor_id": DOCTOR_ID,
        "slot_id": "slot-b", "starts_at": slot_b_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ends_at": (slot_b_utc + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration_minutes": 30, "status": "pending_payment", "payment_status": "pending",
    })

    principal = Principal(PATIENT_ID, TENANT_ID, frozenset({"patient"}), frozenset({"appointment:write"}))

    # 1. Booked slot rejected
    with pytest.raises(HTTPException) as exc1:
        await patient_routes.reschedule_appointment(
            "apt-mine",
            AppointmentReschedule(slot_id="slot-b", starts_at=slot_b_utc),
            principal=principal,
        )
    assert exc1.value.status_code == 409

    # 2. Overlapping starts_at without slot_id rejected even when existing appointment is pending_payment with Z format
    with pytest.raises(HTTPException) as exc2:
        await patient_routes.reschedule_appointment(
            "apt-mine",
            AppointmentReschedule(starts_at=slot_b_utc + timedelta(minutes=15)),
            principal=principal,
        )
    assert exc2.value.status_code == 409

    # 3. Blocked clinic date rejected
    await isolated_db["blocked_dates"].insert_one({
        "id": "blk-1", "tenant_id": TENANT_ID, "date": future_day.isoformat(), "reason": "Holiday",
    })
    with pytest.raises(HTTPException) as exc3:
        await patient_routes.reschedule_appointment(
            "apt-mine",
            AppointmentReschedule(slot_id="slot-c", starts_at=slot_c_ist.astimezone(UTC)),
            principal=principal,
        )
    assert exc3.value.status_code == 409


async def test_clinic_admin_reschedule_normalizes_utc_and_preserves_duration(isolated_db):
    ist = get_ist_timezone()
    future_day = (datetime.now(ist) + timedelta(days=4)).date()
    orig_utc = datetime(future_day.year, future_day.month, future_day.day, 10, 0, tzinfo=ist).astimezone(UTC)
    target_ist = datetime(future_day.year, future_day.month, future_day.day, 11, 30, tzinfo=ist)

    await isolated_db["appointments"].insert_one({
        "id": "apt-admin-1", "tenant_id": TENANT_ID, "patient_id": PATIENT_ID, "doctor_id": DOCTOR_ID,
        "starts_at": orig_utc.isoformat(),
        "ends_at": (orig_utc + timedelta(minutes=45)).isoformat(),
        "duration_minutes": 45, "status": "confirmed", "payment_status": "captured",
    })
    await isolated_db["doctor_availability"].insert_one({
        "id": "slot-admin-1",
        "tenant_id": TENANT_ID,
        "doctor_id": DOCTOR_ID,
        "starts_at": target_ist.isoformat(),
        "ends_at": (target_ist + timedelta(minutes=30)).isoformat(),
        "status": "available",
        "booked": False,
    })

    admin_principal = MongoPrincipal(user_id=ADMIN_ID, tenant_id=TENANT_ID, role="clinic_admin")
    res = await clinic_admin_routes.reschedule_appointment(
        "apt-admin-1",
        clinic_admin_routes.AppointmentUpdate(starts_at=target_ist.isoformat(), reason="Doctor requested"),
        principal=admin_principal,
    )
    assert res["status"] == "rescheduled"
    updated = await isolated_db["appointments"].find_one({"id": "apt-admin-1"})
    assert to_utc_datetime(updated["starts_at"]) == target_ist.astimezone(UTC)
    assert to_utc_datetime(updated["ends_at"]) == target_ist.astimezone(UTC) + timedelta(minutes=45)
    assert updated["duration_minutes"] == 45


async def _async_val(val):
    return val

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from teleconsult.kernel.authz.policy import Principal
from teleconsult.kernel.mongodb.client import MongoDatabase, mongo_database
from teleconsult.kernel.timezone import get_safe_timezone, to_utc_datetime
from teleconsult.modules.consultation import doctor_routes
from teleconsult.modules.consultation.doctor_routes import (
    DoctorSlot,
    RecurringAvailabilityPayload,
    create_availability,
    create_recurring_availability,
    delete_availability,
    doctor_availability,
    preview_recurring_availability,
)
from teleconsult.modules.patient_portal import routes as patient_routes

TENANT_ID = "ten-avail-test"
DOC_A_ID = str(uuid4())
DOC_B_ID = str(uuid4())
DOC_PENDING_ID = str(uuid4())
PATIENT_ID = str(uuid4())


def _match_condition(doc_val, cond):
    if isinstance(cond, dict):
        for op, target in cond.items():
            if op == "$in":
                if doc_val not in target:
                    return False
            elif op == "$nin":
                if doc_val in target:
                    return False
            elif op == "$ne":
                if doc_val == target:
                    return False
            elif op == "$lt":
                if doc_val is None or str(doc_val) >= str(target):
                    return False
            elif op == "$gt":
                if doc_val is None or str(doc_val) <= str(target):
                    return False
            elif op == "$lte":
                if doc_val is None or str(doc_val) > str(target):
                    return False
            elif op == "$gte":
                if doc_val is None or str(doc_val) < str(target):
                    return False
            elif op == "$type":
                continue
        return True
    return doc_val == cond


def _matches(doc, query):
    for key, val in (query or {}).items():
        if key == "$or":
            if not any(_matches(doc, sub) for sub in val):
                return False
        elif not _match_condition(doc.get(key), val):
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def sort(self, field, direction=1):
        self.rows.sort(key=lambda r: str(r.get(field) or ""), reverse=(direction == -1))
        return self

    def skip(self, n):
        self.rows = self.rows[n:]
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    async def to_list(self, count=None):
        return deepcopy(self.rows if count is None else self.rows[:count])

    def __aiter__(self):
        self._iter = iter(deepcopy(self.rows))
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class _Collection:
    def __init__(self):
        self.rows = []

    def find(self, query=None):
        return _Cursor([r for r in self.rows if _matches(r, query)])

    async def find_one(self, query=None):
        for r in self.rows:
            if _matches(r, query):
                return deepcopy(r)
        return None

    async def insert_one(self, doc):
        self.rows.append(deepcopy(doc))
        return SimpleNamespace(inserted_id=doc.get("id"))

    async def update_one(self, query, update, upsert=False):
        for r in self.rows:
            if _matches(r, query):
                r.update(deepcopy(update.get("$set", {})))
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:
            new_doc = {k: v for k, v in query.items() if not k.startswith("$")}
            new_doc.update(deepcopy(update.get("$set", {})))
            self.rows.append(new_doc)
            return SimpleNamespace(matched_count=0, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def update_many(self, query, update):
        count = 0
        for r in self.rows:
            if _matches(r, query):
                r.update(deepcopy(update.get("$set", {})))
                count += 1
        return SimpleNamespace(matched_count=count, modified_count=count)

    async def delete_one(self, query):
        for idx, r in enumerate(self.rows):
            if _matches(r, query):
                self.rows.pop(idx)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    async def find_one_and_update(self, query, update, return_document=None):
        for r in self.rows:
            if _matches(r, query):
                before = deepcopy(r)
                r.update(deepcopy(update.get("$set", {})))
                return deepcopy(r) if return_document else before
        return None


class _FakeDb:
    def __init__(self):
        self.cols = {}

    def __getitem__(self, name):
        return self.cols.setdefault(name, _Collection())


def _doc_principal(doc_id=DOC_A_ID, tenant_id=TENANT_ID):
    return Principal(
        user_id=doc_id,
        tenant_id=tenant_id,
        roles=frozenset({"doctor"}),
        permissions=frozenset({"doctor:availability:read", "doctor:availability:write"}),
    )


def _patient_principal(tenant_id=TENANT_ID):
    return Principal(
        user_id=PATIENT_ID,
        tenant_id=tenant_id,
        roles=frozenset({"patient"}),
        permissions=frozenset({"directory:read"}),
    )


@pytest.fixture
def avail_db(monkeypatch):
    db = _FakeDb()
    monkeypatch.setattr(mongo_database, "database", lambda: db)
    monkeypatch.setattr(MongoDatabase, "enabled", property(lambda self: True))
    monkeypatch.setattr(patient_routes, "public_tenant_id", lambda: TENANT_ID)
    from teleconsult.config import settings as settings_mod

    monkeypatch.setattr(
        doctor_routes,
        "get_settings",
        lambda: SimpleNamespace(mongodb_enabled=True, default_tenant_id=TENANT_ID),
    )
    monkeypatch.setattr(
        patient_routes,
        "get_settings",
        lambda: SimpleNamespace(mongodb_enabled=True, default_tenant_id=TENANT_ID),
    )
    _ = settings_mod

    db["clinic_settings"].rows.append({
        "tenant_id": TENANT_ID,
        "timezone": "Asia/Kolkata",
    })
    db["doctors"].rows.extend([
        {
            "id": DOC_A_ID,
            "user_id": DOC_A_ID,
            "tenant_id": TENANT_ID,
            "full_name": "Dr. Ananya Hegde",
            "approval_status": "approved",
            "active": True,
            "approved_for_consultation": True,
            "suspended": False,
        },
        {
            "id": DOC_B_ID,
            "user_id": DOC_B_ID,
            "tenant_id": TENANT_ID,
            "full_name": "Dr. Ravi Kumar",
            "timezone": "America/New_York",
            "approval_status": "approved",
            "active": True,
            "approved_for_consultation": True,
            "suspended": False,
        },
        {
            "id": DOC_PENDING_ID,
            "user_id": DOC_PENDING_ID,
            "tenant_id": TENANT_ID,
            "full_name": "Dr. Pending User",
            "approval_status": "pending",
            "active": True,
            "approved_for_consultation": False,
            "suspended": False,
        },
    ])
    return db


def test_doctor_slot_schema_validation() -> None:
    now = datetime.now(UTC)
    later = now + timedelta(hours=1)
    slot = DoctorSlot(starts_at=now, ends_at=later)
    assert slot.starts_at == now
    assert slot.ends_at == later

    with pytest.raises(ValidationError):
        DoctorSlot(starts_at="not-a-datetime", ends_at=later)


@pytest.mark.asyncio
async def test_single_slot_validation_rules(avail_db):
    principal = _doc_principal()
    future_base = (datetime.now(UTC) + timedelta(days=3)).replace(hour=4, minute=0, second=0, microsecond=0)

    # End before start -> 422
    with pytest.raises(HTTPException) as exc:
        await create_availability(
            DoctorSlot(starts_at=future_base, ends_at=future_base - timedelta(minutes=30)),
            principal=principal,
        )
    assert exc.value.status_code == 422

    # Start in the past -> 422
    past = datetime.now(UTC) - timedelta(hours=2)
    with pytest.raises(HTTPException) as exc:
        await create_availability(
            DoctorSlot(starts_at=past, ends_at=past + timedelta(minutes=30)),
            principal=principal,
        )
    assert exc.value.status_code == 422

    # Disallowed duration (22 min) -> 422
    with pytest.raises(HTTPException) as exc:
        await create_availability(
            DoctorSlot(starts_at=future_base, ends_at=future_base + timedelta(minutes=22)),
            principal=principal,
        )
    assert exc.value.status_code == 422

    # Valid 30-min slot -> 201
    created = await create_availability(
        DoctorSlot(starts_at=future_base, ends_at=future_base + timedelta(minutes=30)),
        principal=principal,
    )
    assert created["status"] == "available"
    assert created["duration_minutes"] == 30
    assert created["timezone"] == "Asia/Kolkata"

    # Duplicate exact slot -> 409
    with pytest.raises(HTTPException) as exc:
        await create_availability(
            DoctorSlot(starts_at=future_base, ends_at=future_base + timedelta(minutes=30)),
            principal=principal,
        )
    assert exc.value.status_code == 409
    assert "identical" in exc.value.detail.lower()

    # Partial overlap -> 409
    with pytest.raises(HTTPException) as exc:
        await create_availability(
            DoctorSlot(
                starts_at=future_base + timedelta(minutes=15),
                ends_at=future_base + timedelta(minutes=45),
            ),
            principal=principal,
        )
    assert exc.value.status_code == 409

    # Adjacent non-overlapping slot -> 201 allowed
    adjacent = await create_availability(
        DoctorSlot(
            starts_at=future_base + timedelta(minutes=30),
            ends_at=future_base + timedelta(minutes=60),
        ),
        principal=principal,
    )
    assert adjacent["id"] != created["id"]


@pytest.mark.asyncio
async def test_custom_clinic_duration_rules_enforced(avail_db):
    avail_db["clinic_settings"].rows[0]["allowed_slot_durations"] = [20, 40]
    principal = _doc_principal()
    future_base = (datetime.now(UTC) + timedelta(days=4)).replace(hour=5, minute=0, second=0, microsecond=0)

    with pytest.raises(HTTPException) as exc:
        await create_availability(
            DoctorSlot(starts_at=future_base, ends_at=future_base + timedelta(minutes=30)),
            principal=principal,
        )
    assert exc.value.status_code == 422

    ok = await create_availability(
        DoctorSlot(starts_at=future_base, ends_at=future_base + timedelta(minutes=40)),
        principal=principal,
    )
    assert ok["duration_minutes"] == 40


@pytest.mark.asyncio
async def test_overlap_detection_exceeds_1000_records(avail_db):
    principal = _doc_principal()
    base = (datetime.now(UTC) + timedelta(days=5)).replace(hour=0, minute=0, second=0, microsecond=0)

    # Seed 1,250 sequential 30-minute slots (previously capped at 1,000!)
    for i in range(1250):
        s = base + timedelta(minutes=i * 30)
        e = s + timedelta(minutes=30)
        avail_db["doctor_availability"].rows.append({
            "id": f"seed-{i}",
            "tenant_id": TENANT_ID,
            "doctor_id": DOC_A_ID,
            "starts_at": s.isoformat(),
            "ends_at": e.isoformat(),
            "status": "available",
            "booked": False,
        })

    # Target slot #1,249 (well beyond 1,000!) -> MUST be rejected with 409
    target_start = base + timedelta(minutes=1249 * 30)
    with pytest.raises(HTTPException) as exc:
        await create_availability(
            DoctorSlot(starts_at=target_start, ends_at=target_start + timedelta(minutes=30)),
            principal=principal,
        )
    assert exc.value.status_code == 409

    # Slot immediately after #1,249 -> MUST succeed
    after_end = base + timedelta(minutes=1250 * 30)
    created = await create_availability(
        DoctorSlot(starts_at=after_end, ends_at=after_end + timedelta(minutes=30)),
        principal=principal,
    )
    assert created["status"] == "available"


@pytest.mark.asyncio
async def test_concurrent_slot_creation_prevents_duplicates_and_overlaps(avail_db):
    principal = _doc_principal()
    base = (datetime.now(UTC) + timedelta(days=6)).replace(hour=6, minute=0, second=0, microsecond=0)

    # Concurrent identical requests
    results = await asyncio.gather(
        create_availability(DoctorSlot(starts_at=base, ends_at=base + timedelta(minutes=30)), principal=principal),
        create_availability(DoctorSlot(starts_at=base, ends_at=base + timedelta(minutes=30)), principal=principal),
        create_availability(DoctorSlot(starts_at=base + timedelta(minutes=15), ends_at=base + timedelta(minutes=45)), principal=principal),
        return_exceptions=True,
    )
    successes = [r for r in results if isinstance(r, dict)]
    conflicts = [r for r in results if isinstance(r, HTTPException) and r.status_code == 409]
    assert len(successes) == 1
    assert len(conflicts) == 2


@pytest.mark.asyncio
async def test_doctor_isolation_and_booked_protection(avail_db):
    doc_a = _doc_principal(DOC_A_ID)
    doc_b = _doc_principal(DOC_B_ID)
    base = (datetime.now(UTC) + timedelta(days=7)).replace(hour=14, minute=0, second=0, microsecond=0)

    slot_a = await create_availability(
        DoctorSlot(starts_at=base, ends_at=base + timedelta(minutes=30)),
        principal=doc_a,
    )
    # Doctor B can create the exact same UTC window independently (and uses own America/New_York tz)
    slot_b = await create_availability(
        DoctorSlot(starts_at=base, ends_at=base + timedelta(minutes=30)),
        principal=doc_b,
    )
    assert slot_b["timezone"] == "America/New_York"

    # Doctor B cannot delete Doctor A's slot
    with pytest.raises(HTTPException) as exc:
        await delete_availability(slot_a["id"], principal=doc_b)
    assert exc.value.status_code == 404

    # Slot overlapping an active appointment cannot be created
    apt_start = base + timedelta(hours=2)
    avail_db["appointments"].rows.append({
        "id": "apt-active-1",
        "tenant_id": TENANT_ID,
        "doctor_id": DOC_A_ID,
        "patient_id": PATIENT_ID,
        "starts_at": apt_start.isoformat(),
        "ends_at": (apt_start + timedelta(minutes=30)).isoformat(),
        "status": "confirmed",
    })
    with pytest.raises(HTTPException) as exc:
        await create_availability(
            DoctorSlot(starts_at=apt_start, ends_at=apt_start + timedelta(minutes=30)),
            principal=doc_a,
        )
    assert exc.value.status_code == 409

    # Historical expired slot cannot be deleted
    past_start = datetime.now(UTC) - timedelta(days=2)
    avail_db["doctor_availability"].rows.append({
        "id": "slot-expired-1",
        "tenant_id": TENANT_ID,
        "doctor_id": DOC_A_ID,
        "starts_at": past_start.isoformat(),
        "ends_at": (past_start + timedelta(minutes=30)).isoformat(),
        "status": "available",
        "booked": False,
    })
    with pytest.raises(HTTPException) as exc:
        await delete_availability("slot-expired-1", principal=doc_a)
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_recurring_preview_conflict_skip_and_date_range(avail_db):
    principal = _doc_principal()
    ist = get_safe_timezone("Asia/Kolkata")
    start_d = (datetime.now(ist) + timedelta(days=3)).date()
    end_d = start_d + timedelta(days=1)  # 2 consecutive days

    # Pre-seed a conflicting slot at 09:30–10:00 IST on start_d
    conflict_start_utc = datetime(start_d.year, start_d.month, start_d.day, 9, 30, tzinfo=ist).astimezone(UTC)
    avail_db["doctor_availability"].rows.append({
        "id": "existing-conflict",
        "tenant_id": TENANT_ID,
        "doctor_id": DOC_A_ID,
        "starts_at": conflict_start_utc.isoformat(),
        "ends_at": (conflict_start_utc + timedelta(minutes=30)).isoformat(),
        "status": "available",
        "booked": False,
    })

    # Pre-seed a booked appointment at 10:00–10:30 IST on start_d
    apt_start_utc = datetime(start_d.year, start_d.month, start_d.day, 10, 0, tzinfo=ist).astimezone(UTC)
    avail_db["appointments"].rows.append({
        "id": "apt-block-rec",
        "tenant_id": TENANT_ID,
        "doctor_id": DOC_A_ID,
        "patient_id": PATIENT_ID,
        "starts_at": apt_start_utc.isoformat(),
        "ends_at": (apt_start_utc + timedelta(minutes=30)).isoformat(),
        "status": "confirmed",
    })

    payload = RecurringAvailabilityPayload(
        days_of_week=[start_d.weekday(), end_d.weekday()],
        start_date=start_d.isoformat(),
        end_date=end_d.isoformat(),
        start_time="09:00",
        end_time="11:00",
        slot_duration_minutes=30,
    )

    # Preview MUST NOT insert any rows
    before_count = len(avail_db["doctor_availability"].rows)
    preview = await preview_recurring_availability(payload, principal=principal)
    assert len(avail_db["doctor_availability"].rows) == before_count
    assert preview["dry_run"] is True
    assert preview["total_candidates"] == 8  # 4 per day * 2 days
    assert preview["slots_to_create_count"] == 6
    assert preview["conflicting_count"] == 2
    reasons = {c["reason"] for c in preview["conflicting_slots"]}
    assert "duplicate_slot" in reasons
    assert "overlaps_booked_appointment" in reasons

    # Confirm creation inserts ONLY the 6 non-conflicting slots
    created = await create_recurring_availability(payload, principal=principal)
    assert created["slots_created"] == 6
    assert created["conflicting_count"] == 2
    assert len(avail_db["doctor_availability"].rows) == before_count + 6

    # Re-running the exact same payload creates 0 and skips all 8
    rerun = await create_recurring_availability(payload, principal=principal)
    assert rerun["slots_created"] == 0
    assert rerun["conflicting_count"] == 8


@pytest.mark.asyncio
async def test_recurring_invalid_inputs_rejected(avail_db):
    principal = _doc_principal()
    today_iso = datetime.now(UTC).date().isoformat()
    yesterday_iso = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()

    # Empty weekdays
    with pytest.raises(HTTPException):
        await create_recurring_availability(
            RecurringAvailabilityPayload(days_of_week=[], start_time="09:00", end_time="12:00"),
            principal=principal,
        )

    # End date before start date
    with pytest.raises(HTTPException):
        await create_recurring_availability(
            RecurringAvailabilityPayload(
                days_of_week=[0],
                start_date=today_iso,
                end_date=yesterday_iso,
                start_time="09:00",
                end_time="12:00",
            ),
            principal=principal,
        )

    # Disallowed duration
    with pytest.raises(HTTPException):
        await create_recurring_availability(
            RecurringAvailabilityPayload(
                days_of_week=[0],
                start_time="09:00",
                end_time="12:00",
                slot_duration_minutes=25,
            ),
            principal=principal,
        )

    # Shift shorter than slot duration
    with pytest.raises(HTTPException):
        await create_recurring_availability(
            RecurringAvailabilityPayload(
                days_of_week=[0],
                start_time="09:00",
                end_time="09:15",
                slot_duration_minutes=30,
            ),
            principal=principal,
        )


@pytest.mark.asyncio
async def test_availability_counts_sorting_pagination_and_patient_sync(avail_db):
    doc_principal = _doc_principal()
    pat_principal = _patient_principal()
    now = datetime.now(UTC).replace(second=0, microsecond=0)

    # Seed 12 available future slots, 2 booked future slots, and 3 expired slots
    for i in range(12):
        s = now + timedelta(hours=2 + i)
        avail_db["doctor_availability"].rows.append({
            "id": f"av-{i}",
            "tenant_id": TENANT_ID,
            "doctor_id": DOC_A_ID,
            "starts_at": s.isoformat(),
            "ends_at": (s + timedelta(minutes=30)).isoformat(),
            "status": "available",
            "booked": False,
        })
    for i in range(2):
        s = now + timedelta(hours=20 + i)
        avail_db["doctor_availability"].rows.append({
            "id": f"bk-{i}",
            "tenant_id": TENANT_ID,
            "doctor_id": DOC_A_ID,
            "starts_at": s.isoformat(),
            "ends_at": (s + timedelta(minutes=30)).isoformat(),
            "status": "booked",
            "booked": True,
        })
    for i in range(3):
        s = now - timedelta(days=i + 1)
        avail_db["doctor_availability"].rows.append({
            "id": f"ex-{i}",
            "tenant_id": TENANT_ID,
            "doctor_id": DOC_A_ID,
            "starts_at": s.isoformat(),
            "ends_at": (s + timedelta(minutes=30)).isoformat(),
            "status": "available",
            "booked": False,
        })

    # Page 1 of available (default 10/page)
    page1 = await doctor_availability(
        principal=doc_principal,
        status_filter="available",
        page=1,
        page_size=10,
        include_meta=True,
    )
    assert page1["counts"]["all"] == 17
    assert page1["counts"]["available"] == 12
    assert page1["counts"]["booked"] == 2
    assert page1["counts"]["expired"] == 3
    assert page1["total"] == 12
    assert page1["total_pages"] == 2
    assert len(page1["items"]) == 10
    # Available sorted nearest upcoming first (ascending)
    assert [i["id"] for i in page1["items"]] == [f"av-{i}" for i in range(10)]

    page2 = await doctor_availability(
        principal=doc_principal,
        status_filter="available",
        page=2,
        page_size=10,
        include_meta=True,
    )
    assert [i["id"] for i in page2["items"]] == ["av-10", "av-11"]

    # Expired sorted newest first (descending)
    expired_meta = await doctor_availability(
        principal=doc_principal,
        status_filter="expired",
        page=1,
        page_size=10,
        include_meta=True,
    )
    assert [i["id"] for i in expired_meta["items"]] == ["ex-0", "ex-1", "ex-2"]

    # Patient portal sees ONLY the 12 available future slots (never booked or expired)
    pub_slots = await patient_routes.public_doctor_availability(DOC_A_ID)
    auth_slots = await patient_routes.doctor_availability(DOC_A_ID, principal=pat_principal)
    assert {s.id for s in pub_slots} == {f"av-{i}" for i in range(12)}
    assert {s.id for s in auth_slots} == {f"av-{i}" for i in range(12)}

    # Delete av-0 -> disappears from patient portal immediately
    await delete_availability("av-0", principal=doc_principal)
    pub_after = await patient_routes.public_doctor_availability(DOC_A_ID)
    assert "av-0" not in {s.id for s in pub_after}
    assert len(pub_after) == 11

    # Unparameterized doctor_availability still returns list (backward compatibility)
    legacy_list = await doctor_availability(principal=doc_principal)
    assert isinstance(legacy_list, list)
    assert len(legacy_list) == 16
    assert all(to_utc_datetime(x["starts_at"]) for x in legacy_list)


@pytest.mark.asyncio
async def test_pending_doctor_cannot_manage_availability(avail_db):
    pending = _doc_principal(DOC_PENDING_ID)
    future = datetime.now(UTC) + timedelta(days=2)

    with pytest.raises(HTTPException) as exc:
        await doctor_availability(principal=pending)
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc:
        await create_availability(
            DoctorSlot(starts_at=future, ends_at=future + timedelta(minutes=30)),
            principal=pending,
        )
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc:
        await preview_recurring_availability(
            RecurringAvailabilityPayload(days_of_week=[0], start_time="09:00", end_time="11:00"),
            principal=pending,
        )
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc:
        await create_recurring_availability(
            RecurringAvailabilityPayload(days_of_week=[0], start_time="09:00", end_time="11:00"),
            principal=pending,
        )
    assert exc.value.status_code == 403

"""Isolated unit tests for Doctor Dashboard KPIs, timezone rules, past checked-in handling, and Urgent Care."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal
from teleconsult.kernel.mongodb.client import MongoDatabase, mongo_database
from teleconsult.kernel.timezone import get_safe_timezone
from teleconsult.modules.consultation.doctor_routes import (
    UrgentCareToggle,
    claim_urgent_care_ticket,
    dashboard,
    doctor_appointments,
    get_urgent_care_queue,
    toggle_urgent_care,
)
from teleconsult.modules.patient_portal.routes import get_urgent_care_status


class FakeCursor:
    def __init__(self, docs: list[dict]):
        self._docs = list(docs)
        self._idx = 0

    def sort(self, field: str, direction: int = 1):
        reverse = direction < 0
        self._docs.sort(key=lambda d: str(d.get(field) or ""), reverse=reverse)
        return self

    def limit(self, n: int):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, n: int | None = None):
        return list(self._docs if n is None else self._docs[:n])

    def __aiter__(self):
        self._idx = 0
        return self

    async def __anext__(self):
        if self._idx < len(self._docs):
            doc = self._docs[self._idx]
            self._idx += 1
            return doc
        raise StopAsyncIteration


class FakeCollection:
    def __init__(self):
        self.docs: list[dict] = []

    def _matches(self, doc: dict, query: dict) -> bool:
        for k, v in query.items():
            if k == "$or":
                if not any(self._matches(doc, sub) for sub in v):
                    return False
            elif k == "tenant_id":
                if str(doc.get("tenant_id")) != str(v):
                    return False
            elif isinstance(v, dict):
                if "$in" in v and doc.get(k) not in v["$in"]:
                    return False
                if "$lt" in v and not (str(doc.get(k) or "") < str(v["$lt"])):
                    return False
            elif doc.get(k) != v:
                return False
        return True

    async def insert_one(self, doc: dict):
        d = dict(doc)
        d.setdefault("id", str(uuid4()))
        self.docs.append(d)
        return type("Result", (), {"inserted_id": d["id"]})()

    async def find_one(self, query: dict, sort=None):
        matches = [dict(d) for d in self.docs if self._matches(d, query)]
        if not matches:
            return None
        if sort:
            field, direction = sort[0]
            matches.sort(key=lambda d: str(d.get(field) or ""), reverse=direction < 0)
        return matches[0]

    def find(self, query: dict):
        return FakeCursor([dict(d) for d in self.docs if self._matches(d, query)])

    async def count_documents(self, query: dict) -> int:
        return sum(1 for d in self.docs if self._matches(d, query))

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(update["$set"])
                return type("Result", (), {"matched_count": 1, "modified_count": 1})()
        if upsert:
            new_doc = dict(query)
            if "$setOnInsert" in update:
                new_doc.update(update["$setOnInsert"])
            if "$set" in update:
                new_doc.update(update["$set"])
            self.docs.append(new_doc)
            return type("Result", (), {"matched_count": 1, "modified_count": 1})()
        return type("Result", (), {"matched_count": 0, "modified_count": 0})()

    async def find_one_and_update(self, query: dict, update: dict, return_document=True):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(update["$set"])
                return dict(doc)
        return None


class FakeDb:
    def __init__(self):
        self.cols: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        if name not in self.cols:
            self.cols[name] = FakeCollection()
        return self.cols[name]


@pytest.fixture
def isolated_db(monkeypatch):
    db = FakeDb()
    monkeypatch.setattr(MongoDatabase, "enabled", property(lambda self: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)
    monkeypatch.setattr(get_settings(), "mongodb_enabled", True)
    return db


def _doctor_principal(user_id="doc-1", tenant_id="ten-1") -> Principal:
    return Principal(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=frozenset({"doctor"}),
        permissions=frozenset({"doctor:appointment:read", "doctor:appointment:write"}),
    )


def _patient_principal(user_id="pat-1", tenant_id="ten-1") -> Principal:
    return Principal(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=frozenset({"patient"}),
        permissions=frozenset({"appointment:read", "appointment:create"}),
    )


@pytest.mark.asyncio
async def test_dashboard_kpis_timezone_and_past_checked_in(isolated_db):
    db = isolated_db
    tenant_id = "ten-1"
    doc_id = "doc-1"
    tz = get_safe_timezone("Asia/Kolkata")
    now_utc = datetime.now(UTC)
    now_ist = now_utc.astimezone(tz)

    await db["clinic_settings"].insert_one({"tenant_id": tenant_id, "timezone": "Asia/Kolkata"})
    await db["doctors"].insert_one({
        "id": doc_id,
        "user_id": doc_id,
        "tenant_id": tenant_id,
        "full_name": "Dr.Ananya hegde",
        "approval_status": "approved",
        "approved_for_consultation": True,
        "active": True,
        "urgent_care_duty": False,
    })

    # 1. Today in IST, future (confirmed) -> counts in today + upcoming
    start_today_future = (now_utc + timedelta(minutes=30))
    if start_today_future.astimezone(tz).date() != now_ist.date():
        # Near midnight IST edge: anchor safely at 23:45 IST
        start_today_future = now_ist.replace(hour=23, minute=45, second=0, microsecond=0).astimezone(UTC)

    await db["appointments"].insert_one({
        "id": "apt-today-future",
        "tenant_id": tenant_id,
        "doctor_id": doc_id,
        "patient_id": "pat-1",
        "starts_at": start_today_future.isoformat(),
        "ends_at": (start_today_future + timedelta(minutes=30)).isoformat(),
        "status": "confirmed",
        "payment_status": "captured",
        "type": "General Consultation",
    })

    # 2. Past checked_in (yesterday) -> MUST NOT count in upcoming or completed; counts in expired_checked_in_count
    past_start = now_utc - timedelta(days=2)
    await db["appointments"].insert_one({
        "id": "apt-past-checked-in",
        "tenant_id": tenant_id,
        "doctor_id": doc_id,
        "patient_id": "pat-2",
        "starts_at": past_start.isoformat(),
        "ends_at": (past_start + timedelta(minutes=30)).isoformat(),
        "status": "checked_in",
        "payment_status": "captured",
        "type": "Video Consultation",
    })

    # 3. Future cancelled -> MUST NOT count in today or upcoming
    tomorrow = now_utc + timedelta(days=1)
    await db["appointments"].insert_one({
        "id": "apt-future-cancelled",
        "tenant_id": tenant_id,
        "doctor_id": doc_id,
        "patient_id": "pat-3",
        "starts_at": tomorrow.isoformat(),
        "ends_at": (tomorrow + timedelta(minutes=30)).isoformat(),
        "status": "cancelled",
        "payment_status": "refunded",
    })

    # 4. Completed appointment (3 days ago) -> counts in completed only
    old_done = now_utc - timedelta(days=3)
    await db["appointments"].insert_one({
        "id": "apt-completed-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_id,
        "patient_id": "pat-4",
        "starts_at": old_done.isoformat(),
        "ends_at": (old_done + timedelta(minutes=30)).isoformat(),
        "status": "completed",
        "payment_status": "captured",
    })

    # 5. Future confirmed tomorrow -> counts in upcoming only
    await db["appointments"].insert_one({
        "id": "apt-tomorrow-ok",
        "tenant_id": tenant_id,
        "doctor_id": doc_id,
        "patient_id": "pat-5",
        "starts_at": tomorrow.isoformat(),
        "ends_at": (tomorrow + timedelta(minutes=30)).isoformat(),
        "status": "confirmed",
        "payment_status": "captured",
    })

    # 6. Draft + finalized clinical notes -> only draft counts in pending_notes
    await db["clinical_notes"].insert_one({
        "id": "note-draft-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_id,
        "appointment_id": "apt-past-checked-in",
        "status": "draft",
    })
    await db["clinical_notes"].insert_one({
        "id": "note-final-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_id,
        "appointment_id": "apt-completed-1",
        "status": "finalized",
    })

    res = await dashboard(principal=_doctor_principal())
    assert res["today"] == 1
    assert res["upcoming"] == 2
    assert res["completed"] == 1
    assert res["pending_notes"] == 1
    assert res["expired_checked_in_count"] == 1
    assert res["timezone"] == "Asia/Kolkata"
    assert res["avg_rating"] is None
    assert res["ratings_count"] == 0
    assert res["on_time_rate"] is None

    # Past checked-in appointment MUST NOT be auto-completed or have payment altered
    past_doc = await db["appointments"].find_one({"id": "apt-past-checked-in"})
    assert past_doc["status"] == "checked_in"
    assert past_doc["payment_status"] == "captured"

    # Check real ratings calculation when actual feedback exists
    await db["consultation_feedback"].insert_one({
        "id": "fb-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_id,
        "appointment_id": "apt-completed-1",
        "rating": 4.5,
        "created_at": now_utc.isoformat(),
    })
    await db["consultation_feedback"].insert_one({
        "id": "fb-2",
        "tenant_id": tenant_id,
        "doctor_id": doc_id,
        "appointment_id": "apt-completed-2",
        "rating": 5.0,
        "created_at": now_utc.isoformat(),
    })
    await db["doctors"].update_one({"id": doc_id}, {"$set": {"punctuality_rate": 0.94}})

    res_rated = await dashboard(principal=_doctor_principal())
    assert res_rated["avg_rating"] == 4.8
    assert res_rated["ratings_count"] == 2
    assert res_rated["on_time_rate"] == 94.0

    # Appointments endpoint returns timezone, is_session_ended, and no hardcoded Emma Mitchell
    apts = await doctor_appointments(principal=_doctor_principal())
    by_id = {a["id"]: a for a in apts}
    assert by_id["apt-past-checked-in"]["is_session_ended"] is True
    assert by_id["apt-past-checked-in"]["patient_name"] == "Patient"
    assert by_id["apt-past-checked-in"]["timezone"] == "Asia/Kolkata"
    assert by_id["apt-tomorrow-ok"]["is_session_ended"] is False


@pytest.mark.asyncio
async def test_urgent_care_eligibility_and_patient_sync(isolated_db):
    db = isolated_db
    tenant_id = "ten-1"

    # Seed pending/unapproved doctor
    await db["doctors"].insert_one({
        "id": "doc-pending",
        "user_id": "doc-pending",
        "tenant_id": tenant_id,
        "full_name": "Dr. Pending User",
        "approval_status": "pending",
        "active": True,
        "urgent_care_duty": False,
    })

    pending_principal = _doctor_principal(user_id="doc-pending", tenant_id=tenant_id)
    with pytest.raises(HTTPException) as exc:
        await toggle_urgent_care(UrgentCareToggle(active=True), principal=pending_principal)
    assert exc.value.status_code == 403

    # Must NOT have auto-approved the doctor
    pending_doc = await db["doctors"].find_one({"id": "doc-pending"})
    assert pending_doc["approval_status"] == "pending"
    assert pending_doc["urgent_care_duty"] is False

    with pytest.raises(HTTPException) as q_exc:
        await get_urgent_care_queue(principal=pending_principal)
    assert q_exc.value.status_code == 403

    # Seed a waiting ticket; unapproved doctor cannot claim it or view queue
    await db["urgent_care_queue"].insert_one({
        "id": "urg-t1",
        "tenant_id": tenant_id,
        "patient_id": "pat-1",
        "patient_name": "Test Patient",
        "chief_complaint": "Mild fever",
        "status": "waiting",
        "created_at": datetime.now(UTC).isoformat(),
    })
    with pytest.raises(HTTPException) as claim_exc:
        await claim_urgent_care_ticket("urg-t1", principal=pending_principal)
    assert claim_exc.value.status_code == 403

    # Seed approved active doctor and toggle on/off duty with patient sync
    await db["doctors"].insert_one({
        "id": "doc-approved",
        "user_id": "doc-approved",
        "tenant_id": tenant_id,
        "full_name": "Dr. Ananya Hegde",
        "approval_status": "approved",
        "approved_for_consultation": True,
        "active": True,
        "urgent_care_duty": False,
    })
    approved_principal = _doctor_principal(user_id="doc-approved", tenant_id=tenant_id)
    patient_principal = _patient_principal(user_id="pat-99", tenant_id=tenant_id)

    before_sync = await get_urgent_care_status(principal=patient_principal)
    assert before_sync["on_duty_doctors_count"] == 0
    assert before_sync["doctors_available"] is False

    on_res = await toggle_urgent_care(UrgentCareToggle(active=True), principal=approved_principal)
    assert on_res["urgent_care_duty"] is True
    assert on_res["urgent_care_eligible"] is True

    during_sync = await get_urgent_care_status(principal=patient_principal)
    assert during_sync["on_duty_doctors_count"] == 1
    assert during_sync["doctors_available"] is True

    off_res = await toggle_urgent_care(UrgentCareToggle(active=False), principal=approved_principal)
    assert off_res["urgent_care_duty"] is False

    after_sync = await get_urgent_care_status(principal=patient_principal)
    assert after_sync["on_duty_doctors_count"] == 0
    assert after_sync["doctors_available"] is False

    # No notifications should have been emitted
    assert len(db["notifications"].docs) == 0


class AggregateFakeCollection(FakeCollection):
    """Fake MongoDB collection that executes the dashboard $facet aggregation pipeline."""

    def __init__(self):
        super().__init__()
        self.aggregate_calls: list[list[dict]] = []
        self.find_queries: list[dict] = []

    def find(self, query: dict):
        self.find_queries.append(dict(query))
        return super().find(query)

    def aggregate(self, pipeline: list[dict]):
        self.aggregate_calls.append(pipeline)
        match_stage = pipeline[0]["$match"]
        facet_stage = pipeline[-1]["$facet"]
        docs = [d for d in self.docs if self._matches(d, match_stage)]

        def _parse_dt(val):
            if val is None:
                return None
            if isinstance(val, datetime):
                return val.astimezone(UTC) if val.tzinfo else val.replace(tzinfo=UTC)
            try:
                dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
                return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
            except (TypeError, ValueError):
                return None

        enriched = []
        for d in docs:
            starts_dt = _parse_dt(d.get("starts_at"))
            ends_raw = _parse_dt(d.get("ends_at"))
            try:
                dur_min = float(d.get("duration_minutes") if d.get("duration_minutes") is not None else 30)
            except (TypeError, ValueError):
                dur_min = 30.0
            ends_dt = ends_raw or (starts_dt + timedelta(minutes=dur_min) if starts_dt is not None else None)
            enriched.append({
                "_status_norm": str(d.get("status") or "").strip().lower(),
                "_starts_dt": starts_dt,
                "_ends_dt": ends_dt,
            })

        def _match_enriched(row: dict, cond: dict) -> bool:
            for field, rule in cond.items():
                val = row.get(field)
                if isinstance(rule, dict):
                    if "$ne" in rule and val == rule["$ne"]:
                        return False
                    if "$in" in rule and val not in rule["$in"]:
                        return False
                    if "$nin" in rule and val in rule["$nin"]:
                        return False
                    if "$gte" in rule and (val is None or not (val >= rule["$gte"])):
                        return False
                    if "$lt" in rule and (val is None or not (val < rule["$lt"])):
                        return False
                    if "$gt" in rule and (val is None or not (val > rule["$gt"])):
                        return False
                    if "$lte" in rule and (val is None or not (val <= rule["$lte"])):
                        return False
                elif val != rule:
                    return False
            return True

        result = {}
        for key, stages in facet_stage.items():
            cond = stages[0]["$match"]
            cnt = sum(1 for row in enriched if _match_enriched(row, cond))
            result[key] = [{"count": cnt}] if cnt else []
        return FakeCursor([result])


async def _seed_large_appointments(db, tenant_id: str, doc_id: str, tz_name: str = "Asia/Kolkata"):
    tz = get_safe_timezone(tz_name)
    now_utc = datetime.now(UTC)
    now_local = now_utc.astimezone(tz)
    today_date = now_local.date()

    await db["clinic_settings"].insert_one({"tenant_id": tenant_id, "timezone": tz_name})
    await db["doctors"].insert_one({
        "id": doc_id,
        "user_id": doc_id,
        "tenant_id": tenant_id,
        "full_name": "Dr. Ananya Hegde",
        "approval_status": "approved",
        "active": True,
        "approved_for_consultation": True,
        "timezone": tz_name,
    })

    # 1,050 completed appointments in the past (exceeds legacy 1,000 cap)
    past_base = now_utc - timedelta(days=30)
    for i in range(1050):
        start = past_base - timedelta(minutes=30 * i)
        await db["appointments"].insert_one({
            "id": f"apt-comp-{i}",
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "patient_id": f"pat-{i % 20}",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(minutes=30)).isoformat(),
            "status": "COMPLETED" if i % 2 == 0 else "completed",
            "payment_status": "captured",
        })

    # 20 appointments strictly today in Asia/Kolkata (spread from 00:05 to 23:55 IST)
    # 12 past-today completed? No, keep them confirmed future/past-today so we verify today & upcoming separately:
    # Make 15 confirmed strictly in the future of today? Or across today's IST day safely by shifting starts_at:
    # Anchor 10 earlier today (status="no_show"? no, no_show excluded from today; use "confirmed" with explicit past end if needed)
    # Actually, to be clock-independent within the day: put 10 confirmed at today 00:05 IST (may be past),
    # and compute exact expected upcoming from the seeded timestamps.
    expected_upcoming = 0
    expected_today = 20
    expected_expired_checked_in = 50
    for i in range(expected_today):
        local_dt = datetime(today_date.year, today_date.month, today_date.day, i, 15, 0, tzinfo=tz)
        start_utc = local_dt.astimezone(UTC)
        end_utc = start_utc + timedelta(minutes=30)
        if end_utc > now_utc:
            expected_upcoming += 1
        apt_doc = {
            "id": f"apt-today-{i}",
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "patient_id": f"pat-today-{i}",
            "starts_at": local_dt.isoformat(),  # explicit +05:30 offset string
            "status": "confirmed",
            "payment_status": "captured",
        }
        if i % 2 == 0:
            apt_doc["ends_at"] = end_utc.isoformat()
        else:
            apt_doc["duration_minutes"] = 30
        await db["appointments"].insert_one(apt_doc)

    # 100 future confirmed appointments over coming days -> all upcoming, none today
    tomorrow_base = now_utc + timedelta(days=2)
    for i in range(100):
        start = tomorrow_base + timedelta(hours=i + 1)
        await db["appointments"].insert_one({
            "id": f"apt-future-{i}",
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "patient_id": f"pat-fut-{i}",
            "starts_at": start if i % 3 == 0 else start.isoformat().replace("+00:00", "Z"),
            "ends_at": (start + timedelta(minutes=30)).isoformat(),
            "status": "confirmed",
            "payment_status": "captured",
        })
    expected_upcoming += 100

    # 50 past checked_in appointments -> expired_checked_in_count only
    expired_base = now_utc - timedelta(days=5)
    for i in range(expected_expired_checked_in):
        start = expired_base - timedelta(hours=i + 1)
        await db["appointments"].insert_one({
            "id": f"apt-exp-ci-{i}",
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "patient_id": f"pat-ci-{i}",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(minutes=30)).isoformat(),
            "status": "checked_in",
            "payment_status": "captured",
        })

    # 30 future cancelled appointments -> excluded from today and upcoming
    for i in range(30):
        start = tomorrow_base + timedelta(days=10, hours=i)
        await db["appointments"].insert_one({
            "id": f"apt-cancel-{i}",
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "patient_id": f"pat-c-{i}",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(minutes=30)).isoformat(),
            "status": "cancelled",
            "payment_status": "refunded",
        })

    # 15 appointments for another doctor -> MUST NOT be counted
    for i in range(15):
        start = tomorrow_base + timedelta(hours=i)
        await db["appointments"].insert_one({
            "id": f"apt-other-doc-{i}",
            "tenant_id": tenant_id,
            "doctor_id": "doc-other",
            "patient_id": "pat-other",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(minutes=30)).isoformat(),
            "status": "completed",
            "payment_status": "captured",
        })

    # 7 draft notes + 12 finalized notes
    for i in range(7):
        await db["clinical_notes"].insert_one({
            "id": f"note-draft-{i}",
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "appointment_id": f"apt-exp-ci-{i}",
            "status": "draft",
        })
    for i in range(12):
        await db["clinical_notes"].insert_one({
            "id": f"note-final-{i}",
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "appointment_id": f"apt-comp-{i}",
            "status": "finalized",
        })

    return {
        "today": expected_today,
        "upcoming": expected_upcoming,
        "completed": 1050,
        "expired_checked_in_count": expected_expired_checked_in,
        "pending_notes": 7,
    }


@pytest.mark.asyncio
async def test_dashboard_kpis_over_1000_appointments_streaming_fallback(isolated_db):
    """Streaming fallback (no .aggregate) must count all 1,250 appointments accurately without a 1,000 cap."""
    db = isolated_db
    expected = await _seed_large_appointments(db, "ten-1", "doc-1")
    assert len(db["appointments"].docs) == 1265  # 1,250 for doc-1 + 15 for doc-other

    res = await dashboard(principal=_doctor_principal())
    assert res["today"] == expected["today"]
    assert res["upcoming"] == expected["upcoming"]
    assert res["completed"] == expected["completed"]
    assert res["expired_checked_in_count"] == expected["expired_checked_in_count"]
    assert res["pending_notes"] == expected["pending_notes"]


@pytest.mark.asyncio
async def test_dashboard_kpis_over_1000_appointments_aggregate_pipeline(isolated_db):
    """When .aggregate() is available, dashboard uses $facet DB aggregation without scanning all records."""
    db = isolated_db
    agg_col = AggregateFakeCollection()
    db.cols["appointments"] = agg_col
    expected = await _seed_large_appointments(db, "ten-1", "doc-1")
    assert len(agg_col.docs) == 1265

    res = await dashboard(principal=_doctor_principal())
    assert res["today"] == expected["today"]
    assert res["upcoming"] == expected["upcoming"]
    assert res["completed"] == expected["completed"]
    assert res["expired_checked_in_count"] == expected["expired_checked_in_count"]
    assert res["pending_notes"] == expected["pending_notes"]

    # Confirm aggregation pipeline ran with $facet and no unbounded appointments find() occurred
    assert len(agg_col.aggregate_calls) == 1
    assert "$facet" in agg_col.aggregate_calls[0][-1]
    assert len(agg_col.find_queries) == 1
    assert "$or" in agg_col.find_queries[0]


class AsyncAggregateFakeCollection(AggregateFakeCollection):
    """Matches pymongo.AsyncMongoClient where .aggregate() is async def and returns a coroutine."""

    async def aggregate(self, pipeline: list[dict]):
        return super().aggregate(pipeline)


@pytest.mark.asyncio
async def test_dashboard_kpis_aggregate_coroutine_matches_pymongo_async(isolated_db):
    """Regression test: dashboard() must await coroutine-returning AsyncCollection.aggregate()."""
    db = isolated_db
    agg_col = AsyncAggregateFakeCollection()
    db.cols["appointments"] = agg_col
    expected = await _seed_large_appointments(db, "ten-1", "doc-1")
    assert len(agg_col.docs) == 1265

    res = await dashboard(principal=_doctor_principal())
    assert res["today"] == expected["today"]
    assert res["upcoming"] == expected["upcoming"]
    assert res["completed"] == expected["completed"]
    assert res["expired_checked_in_count"] == expected["expired_checked_in_count"]
    assert res["pending_notes"] == expected["pending_notes"]
    assert len(agg_col.aggregate_calls) == 1
    assert "$facet" in agg_col.aggregate_calls[0][-1]



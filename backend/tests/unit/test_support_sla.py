"""Unit tests for Checkpoint 10 — Dynamic SLA Management and Business Hours."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from teleconsult.services import support_sla
from teleconsult.workers import sla_worker


class MockCollection:
    def __init__(self, name: str, docs: list[dict] | None = None):
        self.name = name
        self.docs = docs or []

    async def find_one(self, query: dict, session=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    def find(self, query: dict):
        matched = [dict(d) for d in self.docs if self._matches(d, query)]
        class Cursor:
            def __init__(self, items):
                self.items = items
            async def to_list(self, length=2000):
                return self.items
        return Cursor(matched)

    async def update_one(self, query: dict, update: dict, upsert=False, session=None):
        matched = 0
        for doc in self.docs:
            if self._matches(doc, query):
                matched += 1
                if "$set" in update:
                    doc.update(update["$set"])
                if "$setOnInsert" in update and not doc.get("_inserted_before"):
                    pass # Existing doc
                if "$inc" in update:
                    for k, v in update["$inc"].items():
                        doc[k] = doc.get(k, 0) + v
                if "$push" in update:
                    for k, v in update["$push"].items():
                        if k not in doc:
                            doc[k] = []
                        if isinstance(v, dict) and "$each" in v:
                            doc[k].extend(v["$each"])
                        else:
                            doc[k].append(v)
                break
        if matched == 0 and upsert:
            new_doc = dict(query)
            if "$setOnInsert" in update:
                new_doc.update(update["$setOnInsert"])
            if "$set" in update:
                new_doc.update(update["$set"])
            new_doc["_inserted_before"] = True
            self.docs.append(new_doc)
            matched = 1
            class Res:
                pass
            r = Res()
            r.matched_count = 0
            r.upserted_id = new_doc.get("id") or "upserted"
            return r
        class Res:
            pass
        r = Res()
        r.matched_count = matched
        r.upserted_id = None
        return r

    async def insert_one(self, doc: dict, session=None):
        self.docs.append(dict(doc))

    def _matches(self, doc: dict, query: dict) -> bool:
        if "$and" in query:
            return all(self._matches(doc, q) for q in query["$and"])
        if "$or" in query:
            return any(self._matches(doc, q) for q in query["$or"])
        for k, v in query.items():
            if k in ("$or", "$and"):
                continue
            if isinstance(v, dict):
                if "$nin" in v:
                    if doc.get(k) in v["$nin"]:
                        return False
                if "$in" in v:
                    if doc.get(k) not in v["$in"]:
                        return False
                if "$exists" in v:
                    exists = k in doc
                    if v["$exists"] != exists:
                        return False
            elif doc.get(k) != v:
                return False
        return True


class MockDB(dict):
    def __init__(self):
        super().__init__()
        self["sla_config"] = MockCollection("sla_config")
        self["support_tickets"] = MockCollection("support_tickets")
        self["support_ticket_events"] = MockCollection("support_ticket_events")
        self["notifications"] = MockCollection("notifications")
        self["audit_logs"] = MockCollection("audit_logs")
        self["users"] = MockCollection("users")
        self["support_departments"] = MockCollection("support_departments")


def test_business_hours_deadline_calculation_24_7():
    start = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    config = {"business_hours_enabled": False}
    deadline = support_sla.calculate_sla_deadline_with_schedule(start, 4.0, config)
    assert deadline == datetime(2026, 12, 1, 14, 0, tzinfo=UTC)


def test_business_hours_deadline_calculation_working_days():
    start_utc = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)  # Friday Dec 4 16:00 IST
    config = {
        "business_hours_enabled": True,
        "timezone": "Asia/Kolkata",
        "start_time": "09:00",
        "end_time": "18:00",
        "working_days": [1, 2, 3, 4, 5],
        "holidays": [],
    }
    deadline_utc = support_sla.calculate_sla_deadline_with_schedule(start_utc, 4.0, config)

    ist = ZoneInfo("Asia/Kolkata")
    deadline_ist = deadline_utc.astimezone(ist)
    assert deadline_ist.strftime("%Y-%m-%d %H:%M") == "2026-12-07 11:00"


def test_business_hours_deadline_calculation_with_holiday():
    start_utc = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)  # Friday Dec 4 16:00 IST
    config = {
        "business_hours_enabled": True,
        "timezone": "Asia/Kolkata",
        "start_time": "09:00",
        "end_time": "18:00",
        "working_days": [1, 2, 3, 4, 5],
        "holidays": ["2026-12-07"],
    }
    deadline_utc = support_sla.calculate_sla_deadline_with_schedule(start_utc, 4.0, config)

    ist = ZoneInfo("Asia/Kolkata")
    deadline_ist = deadline_utc.astimezone(ist)
    assert deadline_ist.strftime("%Y-%m-%d %H:%M") == "2026-12-08 11:00"


def test_friday_5pm_pause_monday_10am_resume_business_hours():
    """Verify pause/resume preserves remaining SLA working-time budget (2 working hours, NOT 65 wall-clock hours)."""
    ist = ZoneInfo("Asia/Kolkata")
    start_utc = datetime(2026, 12, 4, 9, 30, tzinfo=UTC)
    config = {
        "business_hours_enabled": True,
        "timezone": "Asia/Kolkata",
        "start_time": "09:00",
        "end_time": "18:00",
        "working_days": [1, 2, 3, 4, 5],
        "holidays": [],
    }

    res_due = support_sla.calculate_sla_deadline_with_schedule(start_utc, 4.0, config)
    assert res_due.astimezone(ist).strftime("%Y-%m-%d %H:%M") == "2026-12-07 10:00"

    ticket = {
        "resolution_due_at": res_due.isoformat(),
        "first_response_due_at": (start_utc + timedelta(hours=1)).isoformat(),
        "first_response_at": start_utc.isoformat(),
        "sla_paused": False,
        "sla_paused_at": None,
        "sla_pause_history": [],
    }

    pause_time_utc = datetime(2026, 12, 4, 11, 30, tzinfo=UTC)
    p_res = support_sla.handle_sla_pause_and_resume(ticket, "waiting_for_user", "Awaiting patient logs", config, pause_time_utc)

    assert p_res["updates"]["sla_paused_working_budget_remaining"] == 7200.0

    ticket["sla_paused"] = True
    ticket["sla_paused_at"] = pause_time_utc
    ticket["sla_paused_working_budget_remaining"] = 7200.0
    ticket["sla_pause_history"] = [p_res["updates"]["$push_pause"]]

    resume_time_utc = datetime(2026, 12, 7, 4, 30, tzinfo=UTC)
    r_res = support_sla.handle_sla_pause_and_resume(ticket, "in_progress", "Logs received", config, resume_time_utc)

    assert r_res["updates"]["sla_paused"] is False
    new_due_utc = r_res["updates"]["resolution_due_at"]
    new_due_ist = new_due_utc.astimezone(ist)

    assert new_due_ist.strftime("%Y-%m-%d %H:%M") == "2026-12-07 12:00"


def test_department_specific_override_targets():
    """Verify non-empty department_targets overrides global priority targets."""
    start_utc = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    config = {
        "business_hours_enabled": False,
        "is_configured": True,
        "targets": {
            "urgent": {"first_response_hours": 1.0, "resolution_hours": 2.0},
        },
        "department_targets": {
            "dept-tech-01": {
                "urgent": {"first_response_hours": 0.5, "resolution_hours": 0.75},
            }
        },
    }
    ticket_doc = {"priority": "urgent", "department_id": "dept-tech-01"}
    sla_init = support_sla.init_ticket_sla_snapshot(ticket_doc, config, start_utc)
    assert sla_init["first_response_due_at"] == start_utc + timedelta(minutes=30)
    assert sla_init["resolution_due_at"] == start_utc + timedelta(minutes=45)
    assert sla_init["sla_snapshot"]["resolution_hours"] == 0.75


def test_qualifying_first_response_and_clinic_admin_requester_filtering():
    """Verify internal notes, requester replies, and Clinic Admin requester replies cannot satisfy first-response SLA."""
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    ticket = {
        "requester_id": "clinic-admin-user-1",
        "created_by": "clinic-admin-user-1",
        "first_response_due_at": (now + timedelta(hours=1)).isoformat(),
        "first_response_at": None,
    }

    internal_reply = {"author_role": "support", "internal_only": True, "message": "Checking logs"}
    assert support_sla.record_qualifying_first_response(ticket, internal_reply, now) is None

    clinic_admin_requester_reply = {
        "author_id": "clinic-admin-user-1",
        "author_role": "clinic_admin",
        "internal_only": False,
        "message": "Adding extra billing context to my ticket",
    }
    assert support_sla.record_qualifying_first_response(ticket, clinic_admin_requester_reply, now) is None

    staff_reply = {"author_id": "support-agent-99", "author_name": "Support Desk Agent", "author_role": "support", "internal_only": False, "message": "Hi, we are checking."}
    res = support_sla.record_qualifying_first_response(ticket, staff_reply, now)
    assert res is not None
    assert res["first_response_status"] == "met"
    assert res["first_response_at"] == now


@pytest.mark.asyncio
async def test_atomic_deduplication_and_crash_recovery():
    """Verify database-level atomic deduplication and notification recovery across crashes and restarts."""
    db = MockDB()
    now = datetime.now(UTC)
    past_due = now - timedelta(hours=2)

    ticket_doc = {
        "id": "TICK-CRASH-002",
        "tenant_id": "tenant-test",
        "status": "in_progress",
        "priority": "urgent",
        "assigned_to": "agent-99",
        "created_at": past_due - timedelta(hours=5),
        "first_response_at": (past_due - timedelta(hours=4)).isoformat(),
        "first_response_status": "met",
        "resolution_due_at": past_due,
        "reopened_count": 0,
    }
    config = support_sla.DEFAULT_SLA_CONFIG

    # 1. Worker 1 evaluates ticket and atomically upserts event with notification_status='pending'
    created1 = await sla_worker.evaluate_ticket_sla_durably(db, ticket_doc, config, now)
    assert created1 is True

    dedup_id = "tenant-test:TICK-CRASH-002:resolution:breached:0"
    event_rec = await db["support_ticket_events"].find_one({"tenant_id": "tenant-test", "sla_dedup_id": dedup_id})
    assert event_rec is not None
    assert event_rec["notification_status"] == "sent"

    notifications = db["notifications"].docs
    assert len(notifications) == 1
    assert notifications[0]["recipient_id"] == "agent-99"

    # 2. Worker Crash Simulation: Manually revert notification_status back to 'pending'
    await db["support_ticket_events"].update_one(
        {"tenant_id": "tenant-test", "sla_dedup_id": dedup_id},
        {"$set": {"notification_status": "pending"}},
    )

    # 3. Next worker run after crash -> recovers pending notification WITHOUT inserting duplicate event
    created_after_crash = await sla_worker.evaluate_ticket_sla_durably(db, ticket_doc, config, now)
    assert created_after_crash is False  # Zero duplicate event created!

    # Event count is EXACTLY 1
    event_count = len([e for e in db["support_ticket_events"].docs if e["ticket_id"] == "TICK-CRASH-002"])
    assert event_count == 1


@pytest.mark.asyncio
async def test_separate_first_response_and_resolution_breaches_across_reopen_cycles():
    """Verify distinct SLA types and reopening cycles produce separate deduplication identities."""
    now = datetime.now(UTC)
    past_due = now - timedelta(hours=2)

    t_cycle0 = {
        "id": "TICK-CYCLE-001",
        "tenant_id": "tenant-test",
        "status": "in_progress",
        "priority": "urgent",
        "created_at": past_due - timedelta(hours=5),
        "first_response_due_at": past_due,
        "first_response_at": None,
        "resolution_due_at": past_due,
        "reopened_count": 0,
    }

    t_cycle1 = dict(t_cycle0)
    t_cycle1["reopened_count"] = 1

    id_fr = sla_worker.build_sla_dedup_id("tenant-test", "TICK-CYCLE-001", "first_response", "breached", 0)
    id_res0 = sla_worker.build_sla_dedup_id("tenant-test", "TICK-CYCLE-001", "resolution", "breached", 0)
    id_res1 = sla_worker.build_sla_dedup_id("tenant-test", "TICK-CYCLE-001", "resolution", "breached", 1)

    assert id_fr == "tenant-test:TICK-CYCLE-001:first_response:breached:0"
    assert id_res0 == "tenant-test:TICK-CYCLE-001:resolution:breached:0"
    assert id_res1 == "tenant-test:TICK-CYCLE-001:resolution:breached:1"
    assert len({id_fr, id_res0, id_res1}) == 3  # All distinct!

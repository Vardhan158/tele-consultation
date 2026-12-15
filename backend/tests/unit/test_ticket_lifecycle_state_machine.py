"""Unit tests for Checkpoint 9 — Ticket Lifecycle State Machine & Resolution Confirmation."""

from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from teleconsult.services import ticket_lifecycle as lifecycle

TENANT = "tenant-cp9-unit"


class MockCollection:
    def __init__(self, name: str, docs: list[dict] | None = None):
        self.name = name
        self.docs = docs or []

    async def find_one(self, query: dict, session=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    async def update_one(self, query: dict, update: dict, session=None):
        matched = 0
        for doc in self.docs:
            if self._matches(doc, query):
                matched += 1
                if "$set" in update:
                    doc.update(update["$set"])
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
        class Res:
            pass
        r = Res()
        r.matched_count = matched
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
                if "$exists" in v:
                    exists = k in doc
                    if v["$exists"] != exists:
                        return False
                if "$nin" in v:
                    if doc.get(k) in v["$nin"]:
                        return False
            elif doc.get(k) != v:
                return False
        return True


class MockDB(dict):
    def __init__(self):
        super().__init__()
        self["support_tickets"] = MockCollection("support_tickets")
        self["support_ticket_events"] = MockCollection("support_ticket_events")
        self["sla_config"] = MockCollection("sla_config")
        self["audit_logs"] = MockCollection("audit_logs")
        self["users"] = MockCollection("users")
        self["support_workload_settings"] = MockCollection("support_workload_settings")
        self["support_departments"] = MockCollection("support_departments")


@pytest.mark.asyncio
async def test_valid_ticket_lifecycle_transitions():
    db = MockDB()
    now = datetime.now(UTC)
    ticket_doc = {
        "id": "TICK-CP9-001",
        "tenant_id": TENANT,
        "requester_id": "req-user-1",
        "status": "open",
        "version": 1,
        "created_at": now,
    }
    db["support_tickets"].docs.append(ticket_doc)

    # 1. OPEN -> IN_PROGRESS
    res1 = await lifecycle.transition_ticket_status(
        db,
        tenant_id=TENANT,
        ticket_id="TICK-CP9-001",
        target_status="in_progress",
        actor_id="agent-1",
        actor_name="Agent One",
        actor_role="support",
        actor_category="agent",
    )
    assert res1["new_status"] == "in_progress"
    assert db["support_tickets"].docs[0]["status"] == "in_progress"

    # 2. IN_PROGRESS -> WAITING_FOR_USER (requires reason)
    res2 = await lifecycle.transition_ticket_status(
        db,
        tenant_id=TENANT,
        ticket_id="TICK-CP9-001",
        target_status="waiting_for_user",
        actor_id="agent-1",
        actor_name="Agent One",
        actor_role="support",
        actor_category="agent",
        reason="Awaiting patient response regarding device details.",
    )
    assert res2["new_status"] == "waiting_for_user"

    # 3. WAITING_FOR_USER -> IN_PROGRESS
    res3 = await lifecycle.transition_ticket_status(
        db,
        tenant_id=TENANT,
        ticket_id="TICK-CP9-001",
        target_status="in_progress",
        actor_id="agent-1",
        actor_name="Agent One",
        actor_role="support",
        actor_category="agent",
    )
    assert res3["new_status"] == "in_progress"

    # 4. IN_PROGRESS -> RESOLVED (requires resolution_summary >= 10 chars)
    res4 = await lifecycle.transition_ticket_status(
        db,
        tenant_id=TENANT,
        ticket_id="TICK-CP9-001",
        target_status="resolved",
        actor_id="agent-1",
        actor_name="Agent One",
        actor_role="support",
        actor_category="agent",
        resolution_summary="Resolved camera permissions after setting browser media access.",
    )
    assert res4["new_status"] == "resolved"
    assert db["support_tickets"].docs[0]["resolution_summary"] == "Resolved camera permissions after setting browser media access."
    assert len(db["support_tickets"].docs[0]["resolutions"]) == 1

    # 5. RESOLVED -> CLOSED (by requester acceptance)
    res5 = await lifecycle.transition_ticket_status(
        db,
        tenant_id=TENANT,
        ticket_id="TICK-CP9-001",
        target_status="closed",
        actor_id="req-user-1",
        actor_name="Requester User",
        actor_role="patient",
        actor_category="requester",
        reason="Resolution accepted by ticket requester",
    )
    assert res5["new_status"] == "closed"
    assert db["support_tickets"].docs[0]["resolution_accepted"] is True

    # 6. CLOSED -> REOPENED (by requester with reason)
    res6 = await lifecycle.transition_ticket_status(
        db,
        tenant_id=TENANT,
        ticket_id="TICK-CP9-001",
        target_status="reopened",
        actor_id="req-user-1",
        actor_name="Requester User",
        actor_role="patient",
        actor_category="requester",
        reason="Camera still fails on Safari browser.",
    )
    assert res6["new_status"] == "reopened"
    assert db["support_tickets"].docs[0]["last_reopen_reason"] == "Camera still fails on Safari browser."
    # Previous resolution preserved intact!
    assert len(db["support_tickets"].docs[0]["resolutions"]) == 1


@pytest.mark.asyncio
async def test_invalid_status_transition_rejection():
    db = MockDB()
    ticket_doc = {
        "id": "TICK-CP9-002",
        "tenant_id": TENANT,
        "requester_id": "req-user-1",
        "status": "open",
        "version": 1,
    }
    db["support_tickets"].docs.append(ticket_doc)

    # Cannot jump directly from OPEN to CLOSED
    with pytest.raises(HTTPException) as exc:
        await lifecycle.transition_ticket_status(
            db,
            tenant_id=TENANT,
            ticket_id="TICK-CP9-002",
            target_status="closed",
            actor_id="sup-1",
            actor_name="Supervisor One",
            actor_role="support_supervisor",
            actor_category="supervisor",
            reason="Direct closing",
        )
    assert exc.value.status_code == 409
    assert "cannot transition from OPEN to CLOSED" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_resolution_without_meaningful_summary_rejection():
    db = MockDB()
    ticket_doc = {
        "id": "TICK-CP9-003",
        "tenant_id": TENANT,
        "status": "in_progress",
        "version": 1,
    }
    db["support_tickets"].docs.append(ticket_doc)

    # Empty / short summary rejected
    with pytest.raises(HTTPException) as exc1:
        await lifecycle.transition_ticket_status(
            db,
            tenant_id=TENANT,
            ticket_id="TICK-CP9-003",
            target_status="resolved",
            actor_id="agent-1",
            actor_name="Agent One",
            actor_role="support",
            actor_category="agent",
            resolution_summary="Done",
        )
    assert exc1.value.status_code == 422
    assert "meaningful resolution_summary" in str(exc1.value.detail)


@pytest.mark.asyncio
async def test_reason_required_for_waiting_statuses():
    db = MockDB()
    ticket_doc = {
        "id": "TICK-CP9-004",
        "tenant_id": TENANT,
        "status": "in_progress",
        "version": 1,
    }
    db["support_tickets"].docs.append(ticket_doc)

    # Missing reason when moving to waiting_for_user
    with pytest.raises(HTTPException) as exc:
        await lifecycle.transition_ticket_status(
            db,
            tenant_id=TENANT,
            ticket_id="TICK-CP9-004",
            target_status="waiting_for_user",
            actor_id="agent-1",
            actor_name="Agent One",
            actor_role="support",
            actor_category="agent",
            reason="",
        )
    assert exc.value.status_code == 422
    assert "meaningful reason" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_ordinary_agent_closure_rejection():
    db = MockDB()
    ticket_doc = {
        "id": "TICK-CP9-005",
        "tenant_id": TENANT,
        "status": "resolved",
        "version": 1,
        "resolution_summary": "Resolved issue after checking configuration.",
    }
    db["support_tickets"].docs.append(ticket_doc)

    # Ordinary agent trying to close directly is blocked (403)
    with pytest.raises(HTTPException) as exc:
        await lifecycle.transition_ticket_status(
            db,
            tenant_id=TENANT,
            ticket_id="TICK-CP9-005",
            target_status="closed",
            actor_id="agent-1",
            actor_name="Agent One",
            actor_role="support",
            actor_category="agent",
            reason="Closing ticket",
        )
    assert exc.value.status_code == 403
    assert "Ordinary support agents cannot close tickets" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_concurrent_status_update_protection():
    db = MockDB()
    ticket_doc = {
        "id": "TICK-CP9-006",
        "tenant_id": TENANT,
        "status": "open",
        "version": 1,
    }
    db["support_tickets"].docs.append(ticket_doc)

    # Request with stale expected version is rejected (409)
    with pytest.raises(HTTPException) as exc:
        await lifecycle.transition_ticket_status(
            db,
            tenant_id=TENANT,
            ticket_id="TICK-CP9-006",
            target_status="in_progress",
            actor_id="agent-1",
            actor_name="Agent One",
            actor_role="support",
            actor_category="agent",
            expected_version=99,
        )
    assert exc.value.status_code == 409
    assert "Ticket was updated concurrently" in str(exc.value.detail)

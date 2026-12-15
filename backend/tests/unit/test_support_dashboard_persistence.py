from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal
from teleconsult.modules.admin import support_dashboard_routes
from teleconsult.modules.admin.support_dashboard_routes import (
    EscalationUpdate,
    TicketUpdate,
    ensure_ticket_escalation,
    get_sla_info,
    update_escalation,
    update_support_ticket,
)


SUPERVISOR = MongoPrincipal(
    user_id="manager-1", tenant_id="tenant-1", role="support_supervisor",
    department_ids=("dept-general",), modules=frozenset({"tickets", "escalations"}),
)


def _in_scope(monkeypatch) -> None:
    """Department scoping has dedicated tests; these tests cover persistence and state rules."""
    monkeypatch.setattr(support_dashboard_routes.rbac, "ticket_in_scope", AsyncMock(return_value=True))
    monkeypatch.setattr(
        support_dashboard_routes.rbac, "effective_ticket_department",
        AsyncMock(return_value={"id": "dept-general", "name": "General"}),
    )


def test_sla_accepts_naive_mongodb_datetime() -> None:
    mongo_timestamp = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5)

    result = get_sla_info(mongo_timestamp, "MEDIUM", "OPEN")

    assert result["hours_target"] == 12
    assert result["status"] == "on_track"
    assert datetime.fromisoformat(result["due_at"]).tzinfo == UTC


def test_resolved_ticket_remains_breached_when_resolved_after_deadline() -> None:
    old_mongo_timestamp = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=2)

    result = get_sla_info(old_mongo_timestamp, "HIGH", "RESOLVED")

    assert result["hours_target"] == 4
    assert result["status"] == "breached"


def test_resolved_ticket_uses_persisted_original_sla_deadline() -> None:
    created_at = datetime.now(UTC) - timedelta(hours=3)
    original_due_at = created_at + timedelta(hours=2)
    resolved_at = created_at + timedelta(hours=2, minutes=5)

    result = get_sla_info(
        created_at,
        "low",
        "resolved",
        resolved_at_val=resolved_at,
        due_at_val=original_due_at,
        sla_priority="urgent",
    )

    assert result["due_at"] == original_due_at.isoformat()
    assert result["hours_target"] == 2
    assert result["status"] == "breached"


def test_resolved_ticket_is_met_when_resolved_before_original_deadline() -> None:
    created_at = datetime.now(UTC) - timedelta(hours=1)
    due_at = created_at + timedelta(hours=2)

    result = get_sla_info(
        created_at,
        "urgent",
        "RESOLVED",
        resolved_at_val=created_at + timedelta(minutes=45),
        due_at_val=due_at,
        sla_priority="urgent",
    )

    assert result["status"] == "met"


@pytest.mark.asyncio
async def test_reassignment_persists_and_records_ticket_and_audit_history(monkeypatch) -> None:
    ticket = {
        "id": "SUP-123456",
        "tenant_id": "tenant-1",
        "subject": "Help needed",
        "assigned_to": "agent-1",
        "assigned_to_name": "Agent One",
        "status": "OPEN",
        "priority": "MEDIUM",
        "created_at": datetime.now(UTC),
    }
    updated_ticket = {
        **ticket,
        "assigned_to": "agent-2",
        "assigned_to_name": "Agent Two",
    }
    class _AsyncCursor:
        def __init__(self, items):
            self._items = items

        async def to_list(self, _limit=None):
            return list(self._items)

    tickets = MagicMock()
    tickets.find_one = AsyncMock(side_effect=[ticket, ticket, updated_ticket])
    tickets.find = MagicMock(return_value=_AsyncCursor([]))
    tickets.update_one = AsyncMock()
    users = MagicMock()
    users.find_one = AsyncMock(return_value={
        "id": "agent-2",
        "tenant_id": "tenant-1",
        "role": "support",
        "active": True,
        "availability_status": "available",
        "full_name": "Agent Two",
        "department_ids": ["dept-general"],
    })
    users.update_one = AsyncMock(return_value=MagicMock(matched_count=1))
    user_sessions = MagicMock()
    user_sessions.find = MagicMock(return_value=_AsyncCursor([{
        "id": "sess-agent-2",
        "tenant_id": "tenant-1",
        "user_id": "agent-2",
        "expires_at": datetime.now(UTC) + timedelta(hours=2),
        "last_seen_at": datetime.now(UTC),
    }]))
    events = MagicMock()
    events.insert_one = AsyncMock()
    notifications = MagicMock()
    notifications.insert_one = AsyncMock()
    audit_logs = MagicMock()
    audit_logs.insert_one = AsyncMock()
    database = {
        "support_tickets": tickets,
        "users": users,
        "user_sessions": user_sessions,
        "support_ticket_events": events,
        "notifications": notifications,
        "audit_logs": audit_logs,
    }
    monkeypatch.setattr(support_dashboard_routes.mongo_database, "database", lambda: database)
    _in_scope(monkeypatch)

    result = await update_support_ticket(
        "SUP-123456",
        TicketUpdate(assigned_to="agent-2"),
        SUPERVISOR,
    )

    update = tickets.update_one.await_args.args[1]
    assert update["$set"]["assigned_to"] == "agent-2"
    assert update["$set"]["assigned_to_name"] == "Agent Two"
    assert update["$push"]["history"]["$each"][0]["action"] == "reassigned"
    audit = audit_logs.insert_one.await_args.args[0]
    assert audit["action"] == "support_ticket.assignment_changed"
    assert audit["metadata"]["previous_assigned_to"] == "agent-1"
    assert audit["metadata"]["assigned_to"] == "agent-2"
    assert result["assigned_to"] == "agent-2"


@pytest.mark.asyncio
async def test_ticket_escalation_is_persisted_once_and_linked_to_ticket() -> None:
    ticket = {
        "id": "SUP-950477",
        "tenant_id": "tenant-1",
        "subject": "Video consultation disconnects",
        "description": "The consultation disconnects after joining.",
        "category": "technical",
        "priority": "urgent",
        "escalated_to": "Engineering",
    }
    existing = {
        "id": "ESC-123456",
        "tenant_id": "tenant-1",
        "original_ticket_id": "SUP-950477",
    }
    escalations = MagicMock()
    escalations.find_one = AsyncMock(side_effect=[None, existing])
    insert_result = MagicMock()
    insert_result.acknowledged = True
    escalations.insert_one = AsyncMock(return_value=insert_result)
    tickets = MagicMock()
    tickets.update_one = AsyncMock()
    audit_logs = MagicMock()
    audit_logs.insert_one = AsyncMock()
    database = {
        "support_escalations": escalations,
        "support_tickets": tickets,
        "audit_logs": audit_logs,
    }

    created = await ensure_ticket_escalation(database, ticket, actor_id="agent-1")
    duplicate = await ensure_ticket_escalation(database, ticket, actor_id="agent-1")

    escalations.insert_one.assert_awaited_once()
    inserted = escalations.insert_one.await_args.args[0]
    assert inserted["original_ticket_id"] == "SUP-950477"
    assert inserted["ticket_subject"] == "Video consultation disconnects"
    assert inserted["destination_team"] == "Engineering"
    assert inserted["priority"] == "urgent"
    assert inserted["status"] == "PENDING"
    assert inserted["escalation_timestamp"] == inserted["created_at"]
    assert created == inserted
    assert duplicate == existing


@pytest.mark.asyncio
async def test_resolving_escalation_requires_summary(monkeypatch) -> None:
    escalations = MagicMock()
    escalations.find_one = AsyncMock(return_value={
        "id": "ESC-123456",
        "tenant_id": "tenant-1",
        "original_ticket_id": "SUP-950477",
    })
    monkeypatch.setattr(
        support_dashboard_routes.mongo_database,
        "database",
        lambda: {"support_escalations": escalations},
    )
    _in_scope(monkeypatch)

    with pytest.raises(HTTPException) as exc_info:
        await update_escalation(
            "ESC-123456",
            EscalationUpdate(status="RESOLVED", resolution_summary="   "),
            SUPERVISOR,
        )

    assert exc_info.value.status_code == 422
    assert exc_info.value.detail == "A resolution_summary is required when status is RESOLVED"


@pytest.mark.asyncio
async def test_resolved_escalation_rejects_invalid_status_transition(monkeypatch) -> None:
    escalations = MagicMock()
    escalations.find_one = AsyncMock(return_value={
        "id": "ESC-123456",
        "tenant_id": "tenant-1",
        "original_ticket_id": "SUP-950477",
        "status": "RESOLVED",
        "resolution_summary": "Service restored and verified.",
    })
    escalations.update_one = AsyncMock()
    monkeypatch.setattr(
        support_dashboard_routes.mongo_database,
        "database",
        lambda: {"support_escalations": escalations},
    )
    _in_scope(monkeypatch)

    with pytest.raises(HTTPException) as exc_info:
        await update_escalation(
            "ESC-123456",
            EscalationUpdate(status="REJECTED", rejection_reason="Invalid request"),
            SUPERVISOR,
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Escalation cannot transition from RESOLVED to REJECTED"
    escalations.update_one.assert_not_awaited()

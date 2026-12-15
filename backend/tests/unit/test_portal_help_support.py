from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from teleconsult.kernel.authz.policy import Principal
from teleconsult.modules.support_access import routes as portal_support_routes
from teleconsult.modules.support_access.routes import (
    PortalTicketCreate,
    PortalTicketReplyCreate,
    create_portal_support_ticket,
    get_my_support_ticket,
    list_my_support_tickets,
    reply_to_my_support_ticket,
)


class _CursorStub:
    def __init__(self, docs: list[dict]):
        self._docs = docs

    def sort(self, *_args, **_kwargs):
        return self

    async def to_list(self, _limit: int):
        return list(self._docs)


def _mock_db(tickets_docs: list[dict] | None = None):
    docs = list(tickets_docs or [])
    tickets_col = MagicMock()
    tickets_col.find = MagicMock(return_value=_CursorStub(docs))
    tickets_col.find_one = AsyncMock(return_value=docs[0] if docs else None)
    insert_res = MagicMock()
    insert_res.acknowledged = True
    tickets_col.insert_one = AsyncMock(return_value=insert_res)
    tickets_col.update_one = AsyncMock()

    users_col = MagicMock()
    users_col.find_one = AsyncMock(return_value={
        "id": "usr-1",
        "tenant_id": "1",
        "full_name": "Dr. Test",
        "email": "doctor@teleconsult.local",
        "role": "doctor",
    })
    patients_col = MagicMock()
    patients_col.find = MagicMock(return_value=_CursorStub([]))
    doctors_col = MagicMock()
    doctors_col.find = MagicMock(return_value=_CursorStub([
        {"id": "doc-1", "user_id": "usr-1", "tenant_id": "1", "full_name": "Dr. Test"}
    ]))
    escalations_col = MagicMock()
    escalations_col.find_one = AsyncMock(return_value=None)
    events_col = MagicMock()
    events_col.insert_one = AsyncMock()
    audit_col = MagicMock()
    audit_col.insert_one = AsyncMock()
    notif_col = MagicMock()
    notif_col.insert_one = AsyncMock()

    return {
        "support_tickets": tickets_col,
        "users": users_col,
        "patients": patients_col,
        "doctors": doctors_col,
        "support_escalations": escalations_col,
        "support_ticket_events": events_col,
        "audit_logs": audit_col,
        "notifications": notif_col,
    }


@pytest.mark.asyncio
async def test_support_staff_and_secops_cannot_use_portal_self_service_routes() -> None:
    support_principal = Principal(
        user_id="sup-1",
        tenant_id="1",
        roles=frozenset({"support"}),
        permissions=frozenset({"support:read", "support:create"}),
    )
    secops_principal = Principal(
        user_id="sec-1",
        tenant_id="1",
        roles=frozenset({"secops"}),
        permissions=frozenset({"support:read", "support:create"}),
    )

    with pytest.raises(HTTPException) as exc1:
        await list_my_support_tickets(principal=support_principal)
    assert exc1.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        await create_portal_support_ticket(
            PortalTicketCreate(category="general", priority="medium", subject="Test", description="Detailed description"),
            principal=secops_principal,
        )
    assert exc2.value.status_code == 403


@pytest.mark.asyncio
async def test_portal_ticket_hides_internal_staff_notes_and_enforces_tenant_and_owner_scope(monkeypatch) -> None:
    now = datetime.now(UTC)
    ticket_doc = {
        "id": "SUP-111222",
        "ticket_id": "SUP-111222",
        "tenant_id": "1",
        "requester_id": "usr-1",
        "requester_name": "Dr. Test",
        "requester_email": "doctor@teleconsult.local",
        "requester_role": "DOCTOR",
        "user_type": "doctor",
        "category": "technical",
        "priority": "high",
        "status": "resolved",
        "subject": "WebRTC audio drop",
        "description": "Audio drops after 2 minutes",
        "notes": [{"id": "n-1", "author_id": "sup-1", "text": "INTERNAL ONLY: check TURN server", "created_at": now.isoformat()}],
        "replies": [{"id": "r-1", "author_id": "sup-1", "author_name": "Support Agent", "author_role": "support", "message": "Please retry now.", "created_at": now.isoformat()}],
        "history": [
            {"id": "h-1", "action": "ticket_created", "actor_name": "Dr. Test", "details": "Ticket submitted", "created_at": now.isoformat()},
            {"id": "h-2", "action": "note_added", "actor_name": "Support Agent", "details": "Internal support note added", "created_at": now.isoformat()},
            {"id": "h-3", "action": "ticket_resolution_verified", "actor_name": "Support Agent", "details": "Ticket Resolution Verified", "created_at": now.isoformat()},
        ],
        "resolution_summary": "TURN relay restarted and verified.",
        "resolved_at": now,
        "resolved_by_name": "Support Agent",
        "created_at": now,
        "updated_at": now,
    }
    db = _mock_db([ticket_doc])
    monkeypatch.setattr(type(portal_support_routes.mongo_database), "enabled", property(lambda _self: True))
    monkeypatch.setattr(portal_support_routes.mongo_database, "database", lambda: db)

    doctor_principal = Principal(
        user_id="usr-1",
        tenant_id="1",
        roles=frozenset({"doctor"}),
        permissions=frozenset({"support:read", "support:create"}),
    )
    detail = await get_my_support_ticket("SUP-111222", principal=doctor_principal)

    assert "notes" not in detail
    assert all(e["action"] != "note_added" for e in detail["resolution_history"])
    assert detail["resolution_summary"] == "TURN relay restarted and verified."
    assert len(detail["replies"]) == 1
    assert detail["replies"][0]["message"] == "Please retry now."

    # Verify tenant + owner isolation query shape when another user/tenant queries
    db["support_tickets"].find_one = AsyncMock(return_value=None)
    other_tenant_admin = Principal(
        user_id="usr-1",
        tenant_id="tenant-2",
        roles=frozenset({"clinic_admin"}),
        permissions=frozenset({"support:read", "support:create"}),
    )
    with pytest.raises(HTTPException) as exc:
        await get_my_support_ticket("SUP-111222", principal=other_tenant_admin)
    assert exc.value.status_code == 404
    find_query = db["support_tickets"].find_one.await_args.args[0]
    assert find_query["$and"][0]["tenant_id"] == "tenant-2"


@pytest.mark.asyncio
async def test_reply_to_closed_ticket_rejected_with_409(monkeypatch) -> None:
    now = datetime.now(UTC)
    db = _mock_db([
        {
            "id": "SUP-999000",
            "tenant_id": "1",
            "requester_id": "pat-1",
            "status": "closed",
            "created_at": now,
        }
    ])
    monkeypatch.setattr(type(portal_support_routes.mongo_database), "enabled", property(lambda _self: True))
    monkeypatch.setattr(portal_support_routes.mongo_database, "database", lambda: db)

    patient_principal = Principal(
        user_id="pat-1",
        tenant_id="1",
        roles=frozenset({"patient"}),
        permissions=frozenset({"support:read", "support:create"}),
    )
    with pytest.raises(HTTPException) as exc:
        await reply_to_my_support_ticket(
            "SUP-999000",
            PortalTicketReplyCreate(message="Hello?"),
            principal=patient_principal,
        )
    assert exc.value.status_code == 409

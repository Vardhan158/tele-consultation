"""Unit tests for Checkpoint 8 support agent availability, presence, capacity, and assignment."""

from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal
from teleconsult.kernel.mongodb.in_memory import InMemoryDatabase
from teleconsult.services import support_workload as workload


def test_auth_routes_unused_imports_removed() -> None:
    """Requirement 16: UUID and Depends must be removed from auth_routes.py."""
    auth_path = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "teleconsult"
        / "modules"
        / "identity"
        / "auth_routes.py"
    )
    tree = ast.parse(auth_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imported.add(alias.asname or alias.name)
    assert "UUID" not in imported
    assert "Depends" not in imported


def test_normalize_availability_statuses() -> None:
    assert workload.normalize_availability_status(None) == "available"
    assert workload.normalize_availability_status("Available") == "available"
    assert workload.normalize_availability_status(" BUSY ") == "busy"
    assert workload.normalize_availability_status("away") == "away"
    assert workload.normalize_availability_status("Offline") == "offline"
    with pytest.raises(HTTPException) as exc:
        workload.normalize_availability_status("on_vacation")
    assert exc.value.status_code == 422


def test_presence_separation_multi_session_and_stale_handling() -> None:
    now = datetime.now(UTC)
    user = {"id": "agent-1", "availability_status": "busy", "last_activity_at": now - timedelta(minutes=10)}

    # Disconnected + stale + revoked -> offline, yet manual availability stays "busy"
    sessions_offline = [
        {"user_id": "agent-1", "created_at": now - timedelta(hours=1), "disconnected_at": now - timedelta(minutes=2), "expires_at": now + timedelta(hours=1)},
        {"user_id": "agent-1", "created_at": now - timedelta(hours=1), "last_seen_at": now - timedelta(minutes=20), "expires_at": now + timedelta(hours=1)},
        {"user_id": "agent-1", "created_at": now - timedelta(hours=1), "revoked_at": now - timedelta(minutes=1), "expires_at": now + timedelta(hours=1)},
    ]
    pres_off = workload.evaluate_agent_presence(user, sessions_offline, now=now, stale_seconds=300)
    assert pres_off["is_online"] is False
    assert pres_off["presence_status"] == "offline"
    assert pres_off["active_session_count"] == 0

    # Multi-session: one disconnected session + one active session -> stays online
    sessions_multi = sessions_offline + [
        {"user_id": "agent-1", "created_at": now - timedelta(minutes=5), "last_seen_at": now - timedelta(seconds=10), "expires_at": now + timedelta(hours=1)},
    ]
    pres_on = workload.evaluate_agent_presence(user, sessions_multi, now=now, stale_seconds=300)
    assert pres_on["is_online"] is True
    assert pres_on["presence_status"] == "online"
    assert pres_on["active_session_count"] == 1


def test_resolve_agent_capacity_never_hardcoded() -> None:
    # Neither agent nor tenant policy configured -> None (no hardcoded capacity)
    assert workload.resolve_agent_capacity({"id": "a1"}, {}) is None
    # Tenant policy configured -> uses tenant policy when agent override is None
    assert workload.resolve_agent_capacity({"id": "a1"}, {"default_agent_max_active_tickets": 7}) == 7
    # Per-agent override takes precedence over tenant policy (including 0)
    assert workload.resolve_agent_capacity({"id": "a1", "max_active_tickets": 3}, {"default_agent_max_active_tickets": 7}) == 3
    assert workload.resolve_agent_capacity({"id": "a1", "max_active_tickets": 0}, {"default_agent_max_active_tickets": 7}) == 0


@pytest.mark.asyncio
async def test_dynamic_workload_and_recommendation_ranking() -> None:
    db = InMemoryDatabase()
    now = datetime.now(UTC)
    tenant = "t-unit"
    dept_id = "dept-tech"

    await db["clinic_settings"].insert_one({
        "tenant_id": tenant,
        "default_agent_max_active_tickets": 4,
        "agent_presence_stale_seconds": 300,
    })
    await db["users"].insert_many([
        {"id": "a-light", "tenant_id": tenant, "role": "support", "full_name": "Agent Light", "department_ids": [dept_id], "availability_status": "available", "active": True, "max_active_tickets": 5},
        {"id": "a-busy-load", "tenant_id": tenant, "role": "support", "full_name": "Agent Heavier", "department_ids": [dept_id], "availability_status": "available", "active": True, "max_active_tickets": 4},
        {"id": "a-full", "tenant_id": tenant, "role": "support", "full_name": "Agent Full", "department_ids": [dept_id], "availability_status": "available", "active": True, "max_active_tickets": 1},
        {"id": "a-away", "tenant_id": tenant, "role": "support", "full_name": "Agent Away", "department_ids": [dept_id], "availability_status": "away", "active": True},
        {"id": "a-offline", "tenant_id": tenant, "role": "support", "full_name": "Agent Offline", "department_ids": [dept_id], "availability_status": "available", "active": True},
        {"id": "a-inactive", "tenant_id": tenant, "role": "support", "full_name": "Agent Inactive", "department_ids": [dept_id], "availability_status": "available", "active": False},
    ])
    for uid in ("a-light", "a-busy-load", "a-full", "a-away", "a-inactive"):
        await db["user_sessions"].insert_one({"id": f"s-{uid}", "tenant_id": tenant, "user_id": uid, "last_seen_at": now, "expires_at": now + timedelta(hours=1)})

    await db["support_tickets"].insert_many([
        {"id": "TK-1", "tenant_id": tenant, "department_id": dept_id, "assigned_to": "a-light", "status": "resolved"},
        {"id": "TK-2", "tenant_id": tenant, "department_id": dept_id, "assigned_to": "a-light", "status": "closed"},
        {"id": "TK-3", "tenant_id": tenant, "department_id": dept_id, "assigned_to": "a-light", "status": "open"},
        {"id": "TK-4", "tenant_id": tenant, "department_id": dept_id, "assigned_to": "a-busy-load", "status": "open"},
        {"id": "TK-5", "tenant_id": tenant, "department_id": dept_id, "assigned_to": "a-busy-load", "status": "in_progress"},
        {"id": "TK-6", "tenant_id": tenant, "department_id": dept_id, "assigned_to": "a-full", "status": "open"},
    ])

    users = await db["users"].find({"tenant_id": tenant}).to_list(20)
    snapshots = await workload.build_agent_snapshots(db, tenant, users, now=now)
    by_id = {s["id"]: s for s in snapshots}

    # Resolved & closed tickets must NOT count toward active workload
    assert by_id["a-light"]["active_ticket_count"] == 1
    assert by_id["a-light"]["remaining_capacity"] == 4
    assert by_id["a-busy-load"]["active_ticket_count"] == 2
    assert by_id["a-full"]["is_overloaded"] is True

    ranked = workload.rank_and_recommend_agents(
        snapshots,
        allowed_roles={"support", "support_supervisor"},
        required_department_id=dept_id,
    )
    assert ranked["recommended_agent_id"] == "a-light"
    assert ranked["eligible_count"] == 2
    ineligible = {i["id"]: i["ineligible_code"] for i in ranked["items"] if not i["eligible_for_assignment"]}
    assert ineligible == {
        "a-full": "agent_capacity_reached",
        "a-away": "agent_unavailable_away",
        "a-offline": "agent_offline",
        "a-inactive": "agent_deactivated",
    }

    # Unassigned fallback when no agents are eligible
    await db["users"].update_many({"tenant_id": tenant, "id": {"$in": ["a-light", "a-busy-load"]}}, {"$set": {"availability_status": "busy"}})
    users_none = await db["users"].find({"tenant_id": tenant}).to_list(20)
    snaps_none = await workload.build_agent_snapshots(db, tenant, users_none, now=now)
    ranked_none = workload.rank_and_recommend_agents(
        snaps_none,
        allowed_roles={"support", "support_supervisor"},
        required_department_id=dept_id,
    )
    assert ranked_none["eligible_count"] == 0
    assert ranked_none["recommended_agent_id"] is None
    assert ranked_none["queue_fallback"] == "unassigned"


@pytest.mark.asyncio
async def test_concurrent_assignments_respect_capacity_guard() -> None:
    db = InMemoryDatabase()
    now = datetime.now(UTC)
    tenant = "t-race"
    dept_id = "dept-gen"

    await db["users"].insert_one({
        "id": "agent-cap1",
        "tenant_id": tenant,
        "role": "support",
        "full_name": "Agent Cap One",
        "department_ids": [dept_id],
        "availability_status": "available",
        "active": True,
        "max_active_tickets": 1,
    })
    await db["user_sessions"].insert_one({
        "id": "sess-cap1",
        "tenant_id": tenant,
        "user_id": "agent-cap1",
        "last_seen_at": now,
        "expires_at": now + timedelta(hours=1),
    })
    for idx in (1, 2):
        await db["support_tickets"].insert_one({
            "id": f"TK-RACE-{idx}",
            "tenant_id": tenant,
            "department_id": dept_id,
            "assigned_to": None,
            "status": "open",
        })

    principal = MongoPrincipal(
        user_id="sup-1",
        tenant_id=tenant,
        role="support_supervisor",
        department_ids=(dept_id,),
    )

    async def try_assign(ticket_id: str):
        try:
            res = await workload.assign_ticket_with_capacity_guard(
                db,
                client=None,
                principal=principal,
                ticket_id=ticket_id,
                new_assignee_id="agent-cap1",
                allowed_roles={"support", "support_supervisor"},
                clinic_id=None,
                routing_department_id=dept_id,
                base_updates={"updated_at": now},
                history_logs=[],
                now=now,
            )
            return ("ok", res["agent_active_ticket_count"])
        except HTTPException as exc:
            return ("denied", exc.status_code)

    results = await asyncio.gather(try_assign("TK-RACE-1"), try_assign("TK-RACE-2"))
    ok_results = [r for r in results if r[0] == "ok"]
    denied_results = [r for r in results if r[0] == "denied"]
    assert len(ok_results) == 1
    assert len(denied_results) == 1
    assert denied_results[0][1] == 409

    assigned_count = await db["support_tickets"].count_documents(
        {"tenant_id": tenant, "assigned_to": "agent-cap1"}
    )
    assert assigned_count == 1

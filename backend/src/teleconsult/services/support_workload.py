"""Support agent availability, actual session presence, dynamic workload, and atomic assignment.

Checkpoint 8:
* Manual availability statuses: Available, Busy, Away, Offline (never overwritten by login/presence).
* Connection presence: derived from live, non-revoked, non-disconnected, non-stale ``user_sessions``.
* Workload & capacity: dynamic counts of unresolved assigned tickets in MongoDB compared against
  administrator-configured capacities (no hardcoded runtime capacity defaults).
* Atomic concurrent assignment: per-agent async lock + MongoDB transaction write-conflict guard so
  simultaneous assignments cannot exceed an agent's configured capacity.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pymongo.errors import OperationFailure, PyMongoError

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import (
    cursor_to_list,
    find_one_with_projection,
    find_with_projection,
)
from teleconsult.services import support_rbac as rbac

AVAILABILITY_STATUSES: tuple[str, ...] = ("available", "busy", "away", "offline")
AVAILABILITY_LABELS: dict[str, str] = {
    "available": "Available",
    "busy": "Busy",
    "away": "Away",
    "offline": "Offline",
}
RESOLVED_OR_CLOSED_STATUSES = frozenset({"resolved", "closed"})

# In-process lock map keyed by (tenant_id, user_id) to serialize concurrent assignments cleanly
# across async tasks (both with InMemoryDatabase and MongoDB transactions).
_ASSIGNMENT_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}


def _get_assignment_lock(tenant_id: str, user_id: str) -> asyncio.Lock:
    key = (str(tenant_id), str(user_id))
    lock = _ASSIGNMENT_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _ASSIGNMENT_LOCKS[key] = lock
    return lock


def _can_use_collection(db: Any, name: str) -> bool:
    if isinstance(db, dict):
        return name in db
    return True


def _as_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    elif isinstance(value, datetime):
        parsed = value
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def normalize_availability_status(value: str | None) -> str:
    if value is None:
        return "available"
    normalized = str(value).strip().lower()
    if normalized not in AVAILABILITY_STATUSES:
        allowed = ", ".join(AVAILABILITY_LABELS[s] for s in AVAILABILITY_STATUSES)
        raise HTTPException(422, f"Invalid availability status '{value}'. Must be one of: {allowed}")
    return normalized


async def _find_one(
    col: Any,
    query: dict[str, Any],
    *,
    projection: dict[str, int] | None = None,
    session: Any = None,
) -> dict[str, Any] | None:
    if session is not None:
        try:
            if projection:
                return await col.find_one(query, projection=projection, session=session)
            return await col.find_one(query, session=session)
        except TypeError:
            pass
    return await find_one_with_projection(col, query, projection=projection)


async def _find_list(
    col: Any,
    query: dict[str, Any],
    *,
    projection: dict[str, int] | None = None,
    session: Any = None,
    limit: int = 2000,
) -> list[dict[str, Any]]:
    if session is not None:
        try:
            cursor = (
                col.find(query, projection=projection, session=session)
                if projection
                else col.find(query, session=session)
            )
        except TypeError:
            cursor = find_with_projection(col, query, projection=projection)
    else:
        cursor = find_with_projection(col, query, projection=projection)
    return await cursor_to_list(cursor, limit)


async def _update_one(
    col: Any,
    query: dict[str, Any],
    update: dict[str, Any],
    *,
    session: Any = None,
) -> Any:
    if session is not None:
        try:
            return await col.update_one(query, update, session=session)
        except TypeError:
            pass
    return await col.update_one(query, update)


async def get_workload_policy(
    db: Any,
    tenant_id: str,
    *,
    session: Any = None,
) -> dict[str, Any]:
    """Read configurable tenant workload & presence thresholds (never hardcodes capacity)."""
    settings = get_settings()
    clinic_settings: dict[str, Any] | None = None
    if _can_use_collection(db, "clinic_settings"):
        clinic_settings = await _find_one(
            db["clinic_settings"],
            {"tenant_id": tenant_id},
            session=session,
        )
    default_cap = (clinic_settings or {}).get("default_agent_max_active_tickets")
    if default_cap is not None:
        try:
            default_cap = int(default_cap)
        except (TypeError, ValueError):
            default_cap = None
    stale_seconds = (clinic_settings or {}).get("agent_presence_stale_seconds")
    if stale_seconds is not None:
        try:
            stale_seconds = max(30, int(stale_seconds))
        except (TypeError, ValueError):
            stale_seconds = settings.support_presence_stale_seconds
    else:
        stale_seconds = settings.support_presence_stale_seconds
    return {
        "default_agent_max_active_tickets": default_cap,
        "agent_presence_stale_seconds": int(stale_seconds),
    }


def resolve_agent_capacity(user: dict[str, Any], policy: dict[str, Any]) -> int | None:
    """Resolve an agent's configured capacity (per-agent override -> tenant setting -> unconfigured)."""
    raw = user.get("max_active_tickets")
    if raw is not None:
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            return None
    default_cap = policy.get("default_agent_max_active_tickets")
    if default_cap is not None:
        try:
            return max(0, int(default_cap))
        except (TypeError, ValueError):
            return None
    return None


def evaluate_agent_presence(
    user: dict[str, Any],
    sessions: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    stale_seconds: int = 300,
) -> dict[str, Any]:
    """Evaluate real connection presence across all sessions for an agent.

    Manual availability is intentionally separate and never mutated here.
    """
    now_dt = now or datetime.now(UTC)
    stale_delta = timedelta(seconds=max(30, int(stale_seconds)))

    active_sessions: list[dict[str, Any]] = []
    saw_disconnected = False
    saw_stale = False
    saw_expired_or_revoked = False

    activity_candidates: list[datetime] = []
    for ts in (_as_utc(user.get("last_activity_at")), _as_utc(user.get("availability_updated_at"))):
        if ts is not None:
            activity_candidates.append(ts)

    for sess in sessions:
        for ts in (
            _as_utc(sess.get("last_seen_at")),
            _as_utc(sess.get("created_at")),
            _as_utc(sess.get("disconnected_at")),
        ):
            if ts is not None:
                activity_candidates.append(ts)

        if sess.get("revoked_at") is not None:
            saw_expired_or_revoked = True
            continue
        if sess.get("disconnected_at") is not None:
            saw_disconnected = True
            continue
        expires_at = _as_utc(sess.get("expires_at"))
        if expires_at is not None and expires_at <= now_dt:
            saw_expired_or_revoked = True
            continue

        heartbeat_ts = _as_utc(sess.get("last_seen_at")) or _as_utc(sess.get("created_at"))
        if heartbeat_ts is not None and (now_dt - heartbeat_ts) > stale_delta:
            saw_stale = True
            continue

        active_sessions.append(sess)

    is_online = len(active_sessions) > 0
    if is_online:
        presence_reason = "online"
    elif saw_stale:
        presence_reason = "stale"
    elif saw_disconnected:
        presence_reason = "disconnected"
    elif saw_expired_or_revoked:
        presence_reason = "session_expired"
    else:
        presence_reason = "no_active_session"

    last_activity_dt = max(activity_candidates) if activity_candidates else None
    return {
        "is_online": is_online,
        "presence_status": "online" if is_online else "offline",
        "active_session_count": len(active_sessions),
        "presence_reason": presence_reason,
        "last_activity_at": last_activity_dt.isoformat() if last_activity_dt else None,
    }


async def count_unresolved_tickets_by_agent(
    db: Any,
    tenant_id: str,
    agent_ids: list[str],
    *,
    exclude_ticket_id: str | None = None,
    session: Any = None,
) -> dict[str, int]:
    """Dynamically count assigned unresolved tickets directly from MongoDB ``support_tickets``."""
    counts: dict[str, int] = {aid: 0 for aid in agent_ids}
    if not agent_ids or not _can_use_collection(db, "support_tickets"):
        return counts
    tickets = await _find_list(
        db["support_tickets"],
        {
            "tenant_id": tenant_id,
            "assigned_to": {"$in": list(agent_ids)},
        },
        projection={"_id": 0, "id": 1, "ticket_id": 1, "status": 1, "assigned_to": 1},
        session=session,
        limit=5000,
    )
    for ticket in tickets:
        tid = str(ticket.get("id") or ticket.get("ticket_id") or "")
        if exclude_ticket_id and tid == str(exclude_ticket_id):
            continue
        status = str(ticket.get("status") or "open").strip().lower()
        if status in RESOLVED_OR_CLOSED_STATUSES:
            continue
        assignee = str(ticket.get("assigned_to") or "")
        if assignee in counts:
            counts[assignee] += 1
    return counts


async def build_agent_snapshots(
    db: Any,
    tenant_id: str,
    users: list[dict[str, Any]],
    *,
    departments_by_id: dict[str, dict[str, Any]] | None = None,
    policy: dict[str, Any] | None = None,
    exclude_ticket_id: str | None = None,
    now: datetime | None = None,
    session: Any = None,
) -> list[dict[str, Any]]:
    """Build live availability, presence, capacity, and workload snapshots for agents."""
    now_dt = now or datetime.now(UTC)
    user_ids = [str(u["id"]) for u in users if u.get("id")]

    async def _load_policy() -> dict[str, Any]:
        if policy is not None:
            return policy
        return await get_workload_policy(db, tenant_id, session=session)

    async def _load_sessions() -> list[dict[str, Any]]:
        if not user_ids or not _can_use_collection(db, "user_sessions"):
            return []
        return await _find_list(
            db["user_sessions"],
            {"tenant_id": tenant_id, "user_id": {"$in": user_ids}},
            projection={
                "_id": 0,
                "user_id": 1,
                "last_seen_at": 1,
                "created_at": 1,
                "disconnected_at": 1,
                "revoked_at": 1,
                "expires_at": 1,
            },
            session=session,
            limit=5000,
        )

    resolved_policy, all_sessions, workload_counts = await asyncio.gather(
        _load_policy(),
        _load_sessions(),
        count_unresolved_tickets_by_agent(
            db,
            tenant_id,
            user_ids,
            exclude_ticket_id=exclude_ticket_id,
            session=session,
        ),
    )
    stale_seconds = int(resolved_policy.get("agent_presence_stale_seconds") or 300)

    sessions_by_user: dict[str, list[dict[str, Any]]] = {uid: [] for uid in user_ids}
    for sess in all_sessions:
        uid = str(sess.get("user_id") or "")
        if uid in sessions_by_user:
            sessions_by_user[uid].append(sess)

    snapshots: list[dict[str, Any]] = []
    for user in users:
        uid = str(user["id"])
        availability = normalize_availability_status(user.get("availability_status"))
        presence = evaluate_agent_presence(
            user,
            sessions_by_user.get(uid, []),
            now=now_dt,
            stale_seconds=stale_seconds,
        )
        configured_capacity = resolve_agent_capacity(user, resolved_policy)
        active_tickets = workload_counts.get(uid, 0)
        remaining_capacity = (
            max(0, configured_capacity - active_tickets)
            if configured_capacity is not None
            else None
        )
        is_overloaded = (
            configured_capacity is not None and active_tickets >= configured_capacity
        )
        dept_ids = list(user.get("department_ids") or [])
        dept_objs = []
        if departments_by_id:
            dept_objs = [
                {
                    "id": did,
                    "name": departments_by_id[did].get("name"),
                    "key": departments_by_id[did].get("key"),
                    "active": departments_by_id[did].get("active", True),
                }
                for did in dept_ids
                if did in departments_by_id
            ]
        avail_updated = _as_utc(user.get("availability_updated_at"))
        last_assigned = _as_utc(user.get("last_assigned_at"))

        snapshots.append({
            "id": uid,
            "full_name": user.get("full_name") or user.get("name") or user.get("email") or "Support Agent",
            "email": user.get("email", ""),
            "role": user.get("role"),
            "active": user.get("active") is not False,
            "clinic_id": user.get("clinic_id"),
            "department_ids": dept_ids,
            "departments": dept_objs,
            "availability_status": availability,
            "availability_label": AVAILABILITY_LABELS[availability],
            "availability_updated_at": avail_updated.isoformat() if avail_updated else None,
            "is_online": presence["is_online"],
            "presence_status": presence["presence_status"],
            "presence_reason": presence["presence_reason"],
            "active_session_count": presence["active_session_count"],
            "active_ticket_count": active_tickets,
            "open_assigned_tickets": active_tickets,
            "configured_capacity": configured_capacity,
            "max_active_tickets": (
                int(user["max_active_tickets"]) if user.get("max_active_tickets") is not None else None
            ),
            "remaining_capacity": remaining_capacity,
            "is_overloaded": is_overloaded,
            "last_activity_at": presence["last_activity_at"],
            "last_assigned_at": last_assigned.isoformat() if last_assigned else None,
        })
    return snapshots


def evaluate_agent_eligibility(
    snapshot: dict[str, Any],
    *,
    allowed_roles: set[str] | frozenset[str],
    clinic_id: str | None = None,
    required_department_id: str | None = None,
) -> tuple[bool, int, str | None, str | None]:
    """Return (eligible, http_status_if_denied, machine_reason, human_detail)."""
    if not snapshot.get("active", True):
        return False, 422, "agent_deactivated", "Agent account is deactivated and cannot receive tickets"

    if snapshot.get("role") not in allowed_roles:
        return False, 422, "assignee_not_eligible", "Assignee must be an active support staff member of the ticket's department"

    agent_clinic = snapshot.get("clinic_id")
    if clinic_id and agent_clinic and str(agent_clinic) != str(clinic_id):
        return False, 422, "assignee_not_in_clinic", "Assignee belongs to a different clinic"

    if snapshot.get("role") in rbac.SUPPORT_DESK_ROLES:
        if not required_department_id or required_department_id not in (snapshot.get("department_ids") or []):
            return (
                False,
                422,
                "assignee_not_in_ticket_department",
                "Assignee must be an active support staff member of the ticket's department",
            )

    availability = snapshot.get("availability_status", "available")
    if availability != "available":
        label = AVAILABILITY_LABELS.get(availability, availability.title())
        return (
            False,
            409,
            f"agent_unavailable_{availability}",
            f"Agent is currently set to {label} and cannot be assigned new tickets",
        )

    if not snapshot.get("is_online"):
        reason = snapshot.get("presence_reason") or "offline"
        detail = (
            "Agent session is stale (no recent heartbeat); cannot assign ticket while offline"
            if reason == "stale"
            else "Agent is currently disconnected/offline and cannot be assigned new tickets"
        )
        return False, 409, "agent_offline", detail

    configured_capacity = snapshot.get("configured_capacity")
    active_tickets = int(snapshot.get("active_ticket_count") or 0)
    if configured_capacity is not None and active_tickets >= configured_capacity:
        return (
            False,
            409,
            "agent_capacity_reached",
            f"Agent has reached configured capacity ({active_tickets}/{configured_capacity} active tickets)",
        )

    return True, 200, None, None


def rank_and_recommend_agents(
    snapshots: list[dict[str, Any]],
    *,
    allowed_roles: set[str] | frozenset[str],
    clinic_id: str | None = None,
    required_department_id: str | None = None,
) -> dict[str, Any]:
    """Evaluate eligibility and rank eligible agents by availability and remaining workload."""
    annotated: list[dict[str, Any]] = []
    eligible_items: list[dict[str, Any]] = []

    for snap in snapshots:
        eligible, denied_status, code, reason = evaluate_agent_eligibility(
            snap,
            allowed_roles=allowed_roles,
            clinic_id=clinic_id,
            required_department_id=required_department_id,
        )
        item = {
            **snap,
            "eligible_for_assignment": eligible,
            "ineligible_code": code,
            "ineligible_reason": reason,
            "denial_status_code": None if eligible else denied_status,
            "recommended": False,
            "recommendation_rank": None,
            "recommendation_reason": None,
        }
        annotated.append(item)
        if eligible:
            eligible_items.append(item)

    # Sort eligible agents: lowest active_ticket_count -> highest remaining_capacity -> oldest assignment -> name
    def _sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
        active = int(item.get("active_ticket_count") or 0)
        rem = item.get("remaining_capacity")
        rem_priority = -(int(rem)) if rem is not None else -999999
        last_assigned = item.get("last_assigned_at") or ""
        return (active, rem_priority, last_assigned, str(item.get("full_name") or "").lower())

    eligible_items.sort(key=_sort_key)
    for idx, item in enumerate(eligible_items, start=1):
        item["recommendation_rank"] = idx
        cap = item.get("configured_capacity")
        active = int(item.get("active_ticket_count") or 0)
        rem = item.get("remaining_capacity")
        cap_desc = f"{active}/{cap} active ({rem} remaining)" if cap is not None else f"{active} active tickets"
        item["recommendation_reason"] = f"Available & Online · {cap_desc}"
        if idx == 1:
            item["recommended"] = True

    ineligible_items = [item for item in annotated if not item["eligible_for_assignment"]]
    ineligible_items.sort(key=lambda x: str(x.get("full_name") or "").lower())

    ordered = eligible_items + ineligible_items
    top = eligible_items[0] if eligible_items else None
    return {
        "items": ordered,
        "eligible_count": len(eligible_items),
        "total_candidates": len(ordered),
        "recommended_agent_id": top["id"] if top else None,
        "recommended_agent": top,
        "queue_fallback": "unassigned" if top is None else None,
        "message": (
            f"Recommended: {top['full_name']} ({top['recommendation_reason']})"
            if top
            else "No eligible agents currently available; retain ticket in unassigned queue."
        ),
    }


class AssignmentRejected(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        reason: str,
        detail: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.reason = reason
        self.detail = detail
        self.metadata = metadata or {}


def _is_transient_tx_error(exc: PyMongoError) -> bool:
    if hasattr(exc, "has_error_label") and (
        exc.has_error_label("TransientTransactionError")
        or exc.has_error_label("UnknownTransactionCommitResult")
    ):
        return True
    return getattr(exc, "code", None) in {112, 251}


def _tx_not_supported(exc: PyMongoError) -> bool:
    code = getattr(exc, "code", None)
    msg = str(exc).lower()
    return code in {20, 263} or "replica set" in msg or "transaction numbers" in msg


async def assign_ticket_with_capacity_guard(
    db: Any,
    *,
    client: Any,
    principal: Any,
    ticket_id: str,
    new_assignee_id: str,
    allowed_roles: set[str] | frozenset[str],
    clinic_id: str | None,
    routing_department_id: str | None,
    base_updates: dict[str, Any],
    history_logs: list[dict[str, Any]],
    note_entry: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically verify eligibility + capacity and assign a ticket without capacity races."""
    now_dt = now or datetime.now(UTC)
    lock = _get_assignment_lock(principal.tenant_id, new_assignee_id)

    async def _attempt(session: Any = None) -> dict[str, Any]:
        ticket_col = db["support_tickets"]
        users_col = db["users"]

        ticket_doc = await _find_one(
            ticket_col,
            {"tenant_id": principal.tenant_id, "id": ticket_id},
            session=session,
        )
        if not ticket_doc:
            raise AssignmentRejected(
                status_code=404,
                reason="ticket_not_found",
                detail="Support ticket not found",
            )

        agent_doc = await _find_one(
            users_col,
            {"tenant_id": principal.tenant_id, "id": new_assignee_id},
            session=session,
        )
        if not agent_doc:
            raise AssignmentRejected(
                status_code=422,
                reason="assignee_not_eligible",
                detail="Assignee must be an active support staff member of the ticket's department",
                metadata={"requested_assignee": new_assignee_id, "department_id": routing_department_id},
            )

        policy = await get_workload_policy(db, principal.tenant_id, session=session)
        snapshots = await build_agent_snapshots(
            db,
            principal.tenant_id,
            [agent_doc],
            policy=policy,
            exclude_ticket_id=ticket_id,
            now=now_dt,
            session=session,
        )
        snap = snapshots[0]
        eligible, denied_status, reason_code, detail = evaluate_agent_eligibility(
            snap,
            allowed_roles=allowed_roles,
            clinic_id=clinic_id,
            required_department_id=routing_department_id,
        )
        if not eligible:
            raise AssignmentRejected(
                status_code=denied_status,
                reason=reason_code or "assignment_denied",
                detail=detail or "Assignee is not eligible for assignment",
                metadata={
                    "requested_assignee": new_assignee_id,
                    "department_id": routing_department_id,
                    "availability_status": snap.get("availability_status"),
                    "is_online": snap.get("is_online"),
                    "presence_reason": snap.get("presence_reason"),
                    "active_ticket_count": snap.get("active_ticket_count"),
                    "configured_capacity": snap.get("configured_capacity"),
                },
            )

        # Touch the agent document inside the transaction so concurrent assignments contend on
        # the same WiredTiger lock/document under snapshot isolation.
        lock_res = await _update_one(
            users_col,
            {"tenant_id": principal.tenant_id, "id": new_assignee_id, "active": {"$ne": False}},
            {"$inc": {"workload_lock_seq": 1}, "$set": {"last_assigned_at": now_dt}},
            session=session,
        )
        if getattr(lock_res, "matched_count", 1) != 1:
            raise AssignmentRejected(
                status_code=422,
                reason="agent_deactivated",
                detail="Agent account is deactivated and cannot receive tickets",
            )

        previous_assignee_id = ticket_doc.get("assigned_to") or None
        previous_name = ticket_doc.get("assigned_to_name") or previous_assignee_id or "Unassigned"
        new_name = snap["full_name"]
        assignment_changed = new_assignee_id != previous_assignee_id

        final_updates = dict(base_updates)
        final_updates["assigned_to"] = new_assignee_id
        final_updates["assigned_to_name"] = new_name

        final_history = list(history_logs)
        if assignment_changed:
            action_label = "reassigned" if previous_assignee_id else "assigned"
            final_history.append({
                "id": str(uuid4()),
                "action": action_label,
                "actor_id": principal.user_id,
                "details": f"Assignment changed from {previous_name} to {new_name}",
                "created_at": now_dt.isoformat(),
            })

        update_doc: dict[str, Any] = {"$set": final_updates}
        push_doc: dict[str, Any] = {}
        if note_entry is not None:
            push_doc["notes"] = note_entry
            final_history.append({
                "id": str(uuid4()),
                "action": "note_added",
                "actor_id": principal.user_id,
                "details": "Internal support note added",
                "created_at": now_dt.isoformat(),
            })
        if final_history:
            push_doc["history"] = {"$each": final_history}
        if push_doc:
            update_doc["$push"] = push_doc

        await _update_one(
            ticket_col,
            {"tenant_id": principal.tenant_id, "id": ticket_id},
            update_doc,
            session=session,
        )

        # New active ticket count for the target agent after this assignment
        ticket_will_be_resolved = str(
            final_updates.get("status") or ticket_doc.get("status") or "open"
        ).strip().lower() in RESOLVED_OR_CLOSED_STATUSES
        new_active_count = snap["active_ticket_count"] + (0 if ticket_will_be_resolved else 1)

        return {
            "assignment_changed": assignment_changed,
            "previous_assigned_to": previous_assignee_id,
            "assigned_to": new_assignee_id,
            "assigned_to_name": new_name,
            "agent_active_ticket_count": new_active_count,
            "agent_configured_capacity": snap.get("configured_capacity"),
            "history_logs": final_history,
        }

    async with lock:
        try:
            can_tx = client is not None and hasattr(client, "start_session")
            if can_tx:
                for attempt in range(3):
                    try:
                        async with client.start_session() as session:
                            async with await session.start_transaction():
                                return await _attempt(session=session)
                    except AssignmentRejected:
                        raise
                    except PyMongoError as exc:
                        if _tx_not_supported(exc):
                            break
                        if _is_transient_tx_error(exc) and attempt < 2:
                            await asyncio.sleep(0.02 * (attempt + 1))
                            continue
                        raise
            return await _attempt(session=None)
        except AssignmentRejected as rej:
            await rbac.record_access_denied(
                db,
                principal,
                action="support_ticket.assignment_denied",
                target_id=ticket_id,
                reason=rej.reason,
                metadata=rej.metadata,
            )
            raise HTTPException(rej.status_code, rej.detail) from None
        except OperationFailure as exc:
            raise HTTPException(409, f"Concurrent assignment conflict: {exc}") from exc

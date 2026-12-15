"""Centralized Support Ticket Lifecycle State Machine & Resolution Confirmation (Checkpoint 9).

Canonical statuses:
    OPEN -> IN_PROGRESS <-> WAITING_FOR_USER / WAITING_FOR_INTERNAL_TEAM -> RESOLVED -> CLOSED
    RESOLVED / CLOSED -> REOPENED -> IN_PROGRESS / WAITING_* / RESOLVED

Legacy statuses (``new``, ``escalated``) remain readable without altering or
deleting historical database records and map safely onto the canonical
transition graph.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pymongo.errors import PyMongoError

from teleconsult.services import support_rbac as rbac
from teleconsult.services import support_sla
from teleconsult.services import support_workload as workload

CANONICAL_STATUSES: tuple[str, ...] = (
    "open",
    "in_progress",
    "waiting_for_user",
    "waiting_for_internal_team",
    "resolved",
    "closed",
    "reopened",
)
CANONICAL_STATUS_SET = frozenset(CANONICAL_STATUSES)

LEGACY_STATUS_EQUIVALENTS: dict[str, str] = {
    "new": "open",
    "escalated": "waiting_for_internal_team",
}

ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "open": ("in_progress", "waiting_for_user", "waiting_for_internal_team", "resolved"),
    "in_progress": ("waiting_for_user", "waiting_for_internal_team", "resolved"),
    "waiting_for_user": ("in_progress", "waiting_for_internal_team", "resolved"),
    "waiting_for_internal_team": ("in_progress", "waiting_for_user", "resolved"),
    "resolved": ("closed", "reopened"),
    "reopened": ("in_progress", "waiting_for_user", "waiting_for_internal_team", "resolved"),
    "closed": ("reopened",),
}

REASON_REQUIRED_STATUSES = frozenset({"waiting_for_user", "waiting_for_internal_team", "reopened"})
NON_MEANINGFUL_SUMMARIES = frozenset({"ok", "done", "fixed", "resolved", "closed", "na", "n/a", "none", "test"})


def status_label(status: str | None) -> str:
    raw = str(status or "open").strip().lower()
    if raw == "waiting_for_internal_team":
        return "Waiting For Internal Team"
    if raw == "waiting_for_user":
        return "Waiting For User"
    return raw.replace("_", " ").title()


def normalize_target_status(value: str | None) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in CANONICAL_STATUS_SET:
        allowed = ", ".join(s.upper() for s in CANONICAL_STATUSES)
        raise HTTPException(
            422,
            f"Invalid target ticket status '{value}'. Allowed statuses: {allowed}",
        )
    return normalized


def effective_status(value: str | None) -> str:
    raw = str(value or "open").strip().lower()
    if raw in CANONICAL_STATUS_SET:
        return raw
    return LEGACY_STATUS_EQUIVALENTS.get(raw, "open")


def is_legacy_status(value: str | None) -> bool:
    return str(value or "").strip().lower() in LEGACY_STATUS_EQUIVALENTS


def actor_category_for_principal(principal: Any, *, is_requester: bool = False) -> str:
    if is_requester:
        return "requester"
    roles = {str(r).lower() for r in (getattr(principal, "roles", ()) or ())}
    role = str(getattr(principal, "role", "") or "").lower()
    if rbac.is_staff_admin(principal) or bool(roles & rbac.STAFF_ADMIN_ROLES) or role in rbac.STAFF_ADMIN_ROLES:
        return "admin"
    if rbac.is_supervisor(principal) or rbac.SUPPORT_SUPERVISOR_ROLE in roles or role == rbac.SUPPORT_SUPERVISOR_ROLE:
        return "supervisor"
    if rbac.is_agent(principal) or rbac.SUPPORT_AGENT_ROLE in roles or role == rbac.SUPPORT_AGENT_ROLE:
        return "agent"
    return "requester"


def serialize_lifecycle_fields(
    ticket: dict[str, Any],
    *,
    actor_category: str,
) -> dict[str, Any]:
    raw_status = str(ticket.get("status") or "open").strip().lower()
    eff = effective_status(raw_status)
    resolutions = ticket.get("resolutions")
    if not isinstance(resolutions, list):
        resolutions = []
    if not resolutions and ticket.get("resolution_summary"):
        resolutions = [{
            "id": f"res-legacy-{ticket.get('id') or 'ticket'}",
            "resolution_summary": str(ticket["resolution_summary"]),
            "resolved_by": ticket.get("resolved_by"),
            "resolved_by_name": ticket.get("resolved_by_name"),
            "resolved_by_role": "support",
            "resolved_at": (
                ticket["resolved_at"].isoformat()
                if hasattr(ticket.get("resolved_at"), "isoformat")
                else ticket.get("resolved_at")
            ),
        }]
    return {
        "version": int(ticket.get("version") or 1),
        "effective_status": eff,
        "is_legacy_status": is_legacy_status(raw_status),
        "allowed_transitions": allowed_transitions_for_actor(raw_status, actor_category),
        "resolutions": resolutions,
        "reopened_count": int(ticket.get("reopened_count") or 0),
        "last_reopen_reason": ticket.get("last_reopen_reason"),
        "closed_at": (
            ticket["closed_at"].isoformat()
            if hasattr(ticket.get("closed_at"), "isoformat")
            else ticket.get("closed_at")
        ),
        "closed_by": ticket.get("closed_by"),
        "closed_by_name": ticket.get("closed_by_name"),
        "closed_by_role": ticket.get("closed_by_role"),
        "closure_reason": ticket.get("closure_reason"),
        "resolution_accepted": bool(ticket.get("resolution_accepted")),
        "resolution_accepted_at": (
            ticket["resolution_accepted_at"].isoformat()
            if hasattr(ticket.get("resolution_accepted_at"), "isoformat")
            else ticket.get("resolution_accepted_at")
        ),
    }


def allowed_transitions_for_actor(
    current_status: str | None,
    actor_category: str,
) -> list[str]:
    eff = effective_status(current_status)
    candidates = ALLOWED_TRANSITIONS.get(eff, ())
    if actor_category == "requester":
        return [
            s for s in candidates
            if (eff == "resolved" and s == "closed")
            or (eff in {"resolved", "closed"} and s == "reopened")
        ]
    if actor_category == "agent":
        return [
            s for s in candidates
            if s != "closed" and not (eff == "closed" and s == "reopened")
        ]
    if actor_category in {"supervisor", "admin", "system"}:
        return list(candidates)
    return []


def _has_meaningful_text(text: str, min_len: int) -> bool:
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if len(cleaned) < min_len:
        return False
    if cleaned.lower() in NON_MEANINGFUL_SUMMARIES:
        return False
    alnum = re.findall(r"[a-zA-Z0-9]", cleaned)
    return len(alnum) >= min(min_len, 4)


def _validate_transition_inputs(
    *,
    raw_current: str,
    eff_current: str,
    target: str,
    actor_category: str,
    resolution_summary: str | None,
    reason: str | None,
) -> tuple[str | None, str | None]:
    if eff_current == target:
        raise HTTPException(409, f"Ticket is already in {target.upper()} status")

    valid_next = ALLOWED_TRANSITIONS.get(eff_current, ())
    if target not in valid_next:
        allowed_desc = ", ".join(s.upper() for s in valid_next) or "none"
        raise HTTPException(
            409,
            f"Ticket cannot transition from {raw_current.upper()} to {target.upper()} "
            f"(allowed next statuses: {allowed_desc})",
        )

    # Role / ownership authorization checks
    if actor_category == "requester":
        allowed_req = (
            (eff_current == "resolved" and target in {"closed", "reopened"})
            or (eff_current == "closed" and target == "reopened")
            or (eff_current == "waiting_for_user" and target == "in_progress")
        )
        if not allowed_req:
            raise HTTPException(403, f"Ticket requesters are not authorized to change status to {target.upper()}")
    elif actor_category == "agent":
        if target == "closed":
            raise HTTPException(
                403,
                "Ordinary support agents cannot close tickets; requester acceptance or authorized supervisor closure is required",
            )
        if eff_current == "closed" and target == "reopened":
            raise HTTPException(
                403,
                "Only the ticket requester or an authorized supervisor/administrator can reopen a closed ticket",
            )
    elif actor_category not in {"supervisor", "admin", "system"}:
        raise HTTPException(403, "Role not authorized to transition ticket status")

    # Mandatory input validations
    clean_summary = (resolution_summary or "").strip() or None
    clean_reason = (reason or "").strip() or None

    if target == "resolved":
        if not clean_summary or not _has_meaningful_text(clean_summary, 10):
            raise HTTPException(
                422,
                "A meaningful resolution_summary (at least 10 characters) is required when marking a ticket RESOLVED",
            )
    elif target in REASON_REQUIRED_STATUSES:
        if not clean_reason or not _has_meaningful_text(clean_reason, 5):
            raise HTTPException(
                422,
                f"A meaningful reason (at least 5 characters) is required when transitioning to {target.upper()}",
            )
    elif target == "closed":
        if actor_category == "requester":
            clean_reason = clean_reason or "Resolution accepted by ticket requester"
        elif not clean_reason or not _has_meaningful_text(clean_reason, 5):
            raise HTTPException(
                422,
                "A mandatory closure audit reason (at least 5 characters) is required when closing a ticket",
            )

    return clean_summary, clean_reason


async def _find_one(col: Any, query: dict[str, Any], *, session: Any = None) -> dict[str, Any] | None:
    if session is not None:
        try:
            return await col.find_one(query, session=session)
        except TypeError:
            pass
    return await col.find_one(query)


async def _update_one(col: Any, query: dict[str, Any], update: dict[str, Any], *, session: Any = None) -> Any:
    if session is not None:
        try:
            return await col.update_one(query, update, session=session)
        except TypeError:
            pass
    return await col.update_one(query, update)


async def _insert_one(col: Any, doc: dict[str, Any], *, session: Any = None) -> Any:
    if session is not None:
        try:
            return await col.insert_one(doc, session=session)
        except TypeError:
            pass
    return await col.insert_one(doc)


def _cas_filter(tenant_id: str, ticket_id: str, raw_status: Any, version: Any) -> dict[str, Any]:
    filt: dict[str, Any] = {
        "tenant_id": tenant_id,
        "id": ticket_id,
    }
    if raw_status is not None:
        filt["status"] = raw_status
    if isinstance(version, int):
        filt["version"] = version
    else:
        filt["$or"] = [
            {"version": {"$exists": False}},
            {"version": None},
            {"version": 0},
        ]
    return filt


async def transition_ticket_status(
    db: Any,
    *,
    client: Any = None,
    tenant_id: str,
    ticket_id: str,
    target_status: str,
    actor_id: str,
    actor_name: str,
    actor_role: str,
    actor_category: str,
    resolution_summary: str | None = None,
    reason: str | None = None,
    expected_version: int | None = None,
    extra_updates: dict[str, Any] | None = None,
    extra_history: list[dict[str, Any]] | None = None,
    extra_replies: list[dict[str, Any]] | None = None,
    extra_notes: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    principal_for_audit: Any = None,
) -> dict[str, Any]:
    """Atomically transition a ticket through the Checkpoint 9 lifecycle state machine."""
    target = normalize_target_status(target_status)
    now_dt = now or datetime.now(UTC)

    async def _run_transition(session: Any = None) -> dict[str, Any]:
        tickets_col = db["support_tickets"]
        ticket = await _find_one(
            tickets_col,
            {"tenant_id": tenant_id, "id": ticket_id},
            session=session,
        )
        if not ticket:
            raise HTTPException(404, "Support ticket not found")

        current_version = ticket.get("version")
        if expected_version is not None and (current_version or 1) != expected_version:
            raise HTTPException(
                409,
                "Ticket was updated concurrently by another request; refresh and retry",
            )

        raw_current = str(ticket.get("status") or "open")
        eff_current = effective_status(raw_current)

        try:
            clean_summary, clean_reason = _validate_transition_inputs(
                raw_current=raw_current,
                eff_current=eff_current,
                target=target,
                actor_category=actor_category,
                resolution_summary=resolution_summary,
                reason=reason,
            )
        except HTTPException as exc:
            if (
                exc.status_code == 403
                and principal_for_audit is not None
                and (not isinstance(db, dict) or "audit_logs" in db)
            ):
                await rbac.record_access_denied(
                    db,
                    principal_for_audit,
                    action="support_ticket.status_transition_denied",
                    target_id=ticket_id,
                    reason=f"forbidden_transition_{eff_current}_to_{target}",
                    metadata={
                        "previous_status": raw_current,
                        "requested_status": target,
                        "actor_role": actor_role,
                    },
                )
            raise

        updates: dict[str, Any] = dict(extra_updates or {})
        updates["status"] = target
        updates["updated_at"] = now_dt

        history_entries: list[dict[str, Any]] = list(extra_history or [])
        reopened_to_unassigned = False
        reopen_capacity_reason: str | None = None
        preserved_previous_assignee = ticket.get("assigned_to")
        preserved_previous_assignee_name = ticket.get("assigned_to_name")

        if target == "resolved":
            assert clean_summary is not None
            updates["resolved_at"] = now_dt
            updates["resolved_by"] = actor_id
            updates["resolved_by_name"] = actor_name
            updates["resolution_summary"] = clean_summary
            updates["resolution_accepted"] = False
            updates["resolution_accepted_at"] = None
            updates["resolution_accepted_by"] = None

            resolution_snapshot = {
                "id": str(uuid4()),
                "resolution_summary": clean_summary,
                "resolved_by": actor_id,
                "resolved_by_name": actor_name,
                "resolved_by_role": actor_role,
                "resolved_at": now_dt.isoformat(),
            }
            history_entries.append({
                "id": str(uuid4()),
                "action": "ticket_resolution_verified",
                "previous_status": raw_current,
                "new_status": target,
                "actor_id": actor_id,
                "actor_name": actor_name,
                "actor_role": actor_role,
                "reason": clean_summary,
                "details": f"Ticket marked RESOLVED by {actor_name} ({actor_role}): {clean_summary}",
                "created_at": now_dt.isoformat(),
                "internal_only": False,
            })
        else:
            resolution_snapshot = None

        if target == "closed":
            assert clean_reason is not None
            updates["closed_at"] = now_dt
            updates["closed_by"] = actor_id
            updates["closed_by_name"] = actor_name
            updates["closed_by_role"] = actor_role
            updates["closure_reason"] = clean_reason
            if actor_category == "requester":
                updates["resolution_accepted"] = True
                updates["resolution_accepted_at"] = now_dt
                updates["resolution_accepted_by"] = actor_id
                action_name = "resolution_accepted"
                detail_msg = (
                    f"Resolution accepted and ticket CLOSED by {actor_name} "
                    f"({actor_role}): {clean_reason}"
                )
            else:
                updates["supervisor_reviewed_by"] = actor_id
                updates["supervisor_reviewed_by_name"] = actor_name
                updates["supervisor_reviewed_at"] = now_dt
                action_name = "ticket_closed"
                detail_msg = (
                    f"Resolution reviewed and ticket CLOSED by {actor_name} "
                    f"({actor_role}): {clean_reason}"
                )
            history_entries.append({
                "id": str(uuid4()),
                "action": action_name,
                "previous_status": raw_current,
                "new_status": target,
                "actor_id": actor_id,
                "actor_name": actor_name,
                "actor_role": actor_role,
                "reason": clean_reason,
                "details": detail_msg,
                "created_at": now_dt.isoformat(),
                "internal_only": False,
            })

        if target == "reopened":
            assert clean_reason is not None
            # Clear active resolved_at so SLA & active counts reflect reopened status,
            # while preserving resolution_summary & resolutions history intact (Req 8).
            updates["resolved_at"] = None
            updates["closed_at"] = None
            updates["resolution_accepted"] = False
            updates["reopened_at"] = now_dt
            updates["reopened_by"] = actor_id
            updates["reopened_by_name"] = actor_name
            updates["last_reopen_reason"] = clean_reason

            # Req 13: Check agent capacity & department eligibility before keeping assignee active.
            if preserved_previous_assignee and (not isinstance(db, dict) or "users" in db):
                agent_doc = await _find_one(
                    db["users"],
                    {"tenant_id": tenant_id, "id": preserved_previous_assignee},
                    session=session,
                )
                ticket_dept = await rbac.effective_ticket_department(db, ticket)
                ticket_dept_id = (ticket_dept or {}).get("id") or ticket.get("department_id")
                policy = await workload.get_workload_policy(db, tenant_id, session=session)
                if agent_doc:
                    snapshots = await workload.build_agent_snapshots(
                        db,
                        tenant_id,
                        [agent_doc],
                        policy=policy,
                        exclude_ticket_id=ticket_id,
                        now=now_dt,
                        session=session,
                    )
                    snap = snapshots[0]
                    configured_cap = snap.get("configured_capacity")
                    active_cnt = int(snap.get("active_ticket_count") or 0)
                    in_dept = (
                        not ticket_dept_id
                        or ticket_dept_id in (snap.get("department_ids") or [])
                    )
                    if not snap.get("active", True):
                        reopened_to_unassigned = True
                        reopen_capacity_reason = "previous_agent_deactivated"
                    elif not in_dept:
                        reopened_to_unassigned = True
                        reopen_capacity_reason = "previous_agent_department_changed"
                    elif configured_cap is not None and active_cnt >= configured_cap:
                        reopened_to_unassigned = True
                        reopen_capacity_reason = (
                            f"agent_capacity_exhausted ({active_cnt}/{configured_cap})"
                        )
                else:
                    reopened_to_unassigned = True
                    reopen_capacity_reason = "previous_agent_not_found"

            if reopened_to_unassigned:
                updates["assigned_to"] = None
                updates["assigned_to_name"] = None

            history_entries.append({
                "id": str(uuid4()),
                "action": "ticket_reopened",
                "previous_status": raw_current,
                "new_status": target,
                "actor_id": actor_id,
                "actor_name": actor_name,
                "actor_role": actor_role,
                "reason": clean_reason,
                "details": f"Ticket REOPENED by {actor_name} ({actor_role}): {clean_reason}",
                "created_at": now_dt.isoformat(),
                "internal_only": False,
            })
            if reopened_to_unassigned:
                history_entries.append({
                    "id": str(uuid4()),
                    "action": "reopened_to_unassigned_queue",
                    "previous_status": raw_current,
                    "new_status": target,
                    "actor_id": actor_id,
                    "actor_name": actor_name,
                    "actor_role": actor_role,
                    "reason": reopen_capacity_reason or "capacity_limit",
                    "details": (
                        f"Ticket safely returned to authorized unassigned queue because "
                        f"{preserved_previous_assignee_name or preserved_previous_assignee} "
                        f"could not absorb reopened capacity ({reopen_capacity_reason})"
                    ),
                    "created_at": (now_dt + timedelta_ms(5)).isoformat(),
                    "internal_only": False,
                })

        if target not in {"resolved", "closed", "reopened"}:
            detail_suffix = f": {clean_reason}" if clean_reason else ""
            history_entries.append({
                "id": str(uuid4()),
                "action": "status_changed",
                "previous_status": raw_current,
                "new_status": target,
                "actor_id": actor_id,
                "actor_name": actor_name,
                "actor_role": actor_role,
                "reason": clean_reason,
                "details": (
                    f"Status transitioned from {status_label(raw_current)} to "
                    f"{status_label(target)} by {actor_name} ({actor_role}){detail_suffix}"
                ),
                "created_at": now_dt.isoformat(),
                "internal_only": False,
            })

        # SLA Pause & Resume Logic
        sla_cfg = await support_sla.get_tenant_sla_config(db, tenant_id)
        pause_res = support_sla.handle_sla_pause_and_resume(
            ticket=ticket,
            target_status=target,
            reason=clean_reason or clean_summary,
            config=sla_cfg,
            now=now_dt,
        )
        pause_updates = pause_res.get("updates") or {}
        push_pause = pause_updates.pop("$push_pause", None)
        updates.update(pause_updates)
        if pause_res.get("history_events"):
            history_entries.extend(pause_res["history_events"])

        update_op: dict[str, Any] = {
            "$set": updates,
            "$inc": {"version": 1},
        }
        if target == "reopened":
            update_op["$inc"]["reopened_count"] = 1

        push_op: dict[str, Any] = {}
        if history_entries:
            push_op["history"] = {"$each": history_entries}
        if push_pause is not None:
            push_op["sla_pause_history"] = push_pause
        if resolution_snapshot is not None:
            push_op["resolutions"] = resolution_snapshot
        if extra_replies:
            push_op["replies"] = {"$each": list(extra_replies)}
        if extra_notes:
            push_op["notes"] = {"$each": list(extra_notes)}
        if push_op:
            update_op["$push"] = push_op

        cas_query = _cas_filter(tenant_id, ticket_id, ticket.get("status"), current_version)
        update_res = await _update_one(tickets_col, cas_query, update_op, session=session)
        matched = getattr(update_res, "matched_count", 1)
        if isinstance(matched, int) and matched == 0:
            raise HTTPException(
                409,
                "Concurrent status update detected; ticket state has already changed",
            )

        # Persist immutable events & audit logs
        if not isinstance(db, dict) or "support_ticket_events" in db:
            for entry in history_entries:
                await _insert_one(
                    db["support_ticket_events"],
                    {
                        "id": entry["id"],
                        "tenant_id": tenant_id,
                        "ticket_id": ticket_id,
                        "action": entry["action"],
                        "previous_status": entry.get("previous_status"),
                        "new_status": entry.get("new_status"),
                        "actor_id": actor_id,
                        "actor_name": actor_name,
                        "actor_role": actor_role,
                        "reason": entry.get("reason"),
                        "details": entry["details"],
                        "created_at": entry["created_at"],
                    },
                    session=session,
                )

        if not isinstance(db, dict) or "audit_logs" in db:
            await _insert_one(
                db["audit_logs"],
                {
                    "id": str(uuid4()),
                    "tenant_id": tenant_id,
                    "clinic_id": ticket.get("clinic_id"),
                    "actor_id": actor_id,
                    "actor_name": actor_name,
                    "actor_role": actor_role,
                    "action": (
                        "support_ticket.reopened_unassigned_capacity"
                        if reopened_to_unassigned
                        else f"support_ticket.{target}"
                        if target in {"resolved", "closed", "reopened"}
                        else "support_ticket.status_changed"
                    ),
                    "target_id": ticket_id,
                    "metadata": {
                        "previous_status": raw_current,
                        "new_status": target,
                        "reason": clean_reason or clean_summary,
                        "reopened_to_unassigned_queue": reopened_to_unassigned,
                        "reopen_capacity_reason": reopen_capacity_reason,
                        "previous_assigned_to": preserved_previous_assignee,
                    },
                    "created_at": now_dt,
                },
                session=session,
            )

        updated = await _find_one(
            tickets_col,
            {"tenant_id": tenant_id, "id": ticket_id},
            session=session,
        )
        return {
            "ticket": updated or {**ticket, **updates},
            "previous_status": raw_current,
            "new_status": target,
            "reason": clean_reason or clean_summary,
            "reopened_to_unassigned_queue": reopened_to_unassigned,
            "reopen_capacity_reason": reopen_capacity_reason,
            "previous_assigned_to": preserved_previous_assignee,
            "history_entries": history_entries,
        }

    # Pre-read assigned_to so reopen capacity check runs under the agent's workload lock.
    pre_ticket = await _find_one(db["support_tickets"], {"tenant_id": tenant_id, "id": ticket_id})
    lock_assignee = (pre_ticket or {}).get("assigned_to") if target == "reopened" else None

    async def _execute_with_optional_tx() -> dict[str, Any]:
        can_tx = client is not None and hasattr(client, "start_session")
        if can_tx:
            for attempt in range(3):
                try:
                    async with client.start_session() as session:
                        async with await session.start_transaction():
                            return await _run_transition(session=session)
                except HTTPException:
                    raise
                except PyMongoError as exc:
                    if workload._tx_not_supported(exc):
                        break
                    if workload._is_transient_tx_error(exc) and attempt < 2:
                        await asyncio.sleep(0.02 * (attempt + 1))
                        continue
                    raise
        return await _run_transition(session=None)

    if lock_assignee:
        lock = workload._get_assignment_lock(tenant_id, str(lock_assignee))
        async with lock:
            return await _execute_with_optional_tx()
    return await _execute_with_optional_tx()


def timedelta_ms(ms: int):
    from datetime import timedelta

    return timedelta(milliseconds=ms)

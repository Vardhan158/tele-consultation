"""Centralized Support Ticket Dynamic SLA Management & Business Hours (Checkpoint 10).

Features:
- Separate First-Response and Resolution SLA targets.
- Configurable 24/7 vs Business Hours, working days, working hours, timezone and holidays.
- Working-time SLA budget preservation on pause & resume (e.g. Friday 5 PM pause, Monday 10 AM resume).
- Immutable policy snapshotting on ticket creation so existing tickets preserve initial deadlines.
- Dynamic SLA states: within_sla (on_track), at_risk (near_breach), breached, paused, completed (met/breached), not_configured.
- Department and priority SLA policy overrides.
- Background worker tick for at-risk and breach notifications with atomic deduplication.
- Supervisor department SLA performance aggregation with accurate compliance denominators.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field

from teleconsult.services import support_rbac as rbac

DEFAULT_SLA_CONFIG: dict[str, Any] = {
    "version": 1,
    "business_hours_enabled": False,
    "timezone": "Asia/Kolkata",
    "start_time": "09:00",
    "end_time": "18:00",
    "working_days": [1, 2, 3, 4, 5],
    "holidays": [],
    "at_risk_threshold_pct": 80.0,
    "at_risk_threshold_minutes": 60,
    "pause_statuses": ["waiting_for_user", "waiting_for_internal_team"],
    "targets": {
        "urgent": {"first_response_hours": 1.0, "resolution_hours": 2.0},
        "high": {"first_response_hours": 2.0, "resolution_hours": 4.0},
        "medium": {"first_response_hours": 4.0, "resolution_hours": 12.0},
        "low": {"first_response_hours": 8.0, "resolution_hours": 24.0},
    },
    "department_targets": {},
}


class TargetHours(BaseModel):
    first_response_hours: float = Field(ge=0.1, le=720.0)
    resolution_hours: float = Field(ge=0.1, le=720.0)


class SLAConfigUpdate(BaseModel):
    business_hours_enabled: bool = False
    timezone: str = Field(default="Asia/Kolkata", max_length=50)
    start_time: str = Field(default="09:00", pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(default="18:00", pattern=r"^\d{2}:\d{2}$")
    working_days: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5])
    holidays: list[str] = Field(default_factory=list)
    at_risk_threshold_pct: float = Field(default=80.0, ge=50.0, le=95.0)
    at_risk_threshold_minutes: int = Field(default=60, ge=5, le=1440)
    pause_statuses: list[str] = Field(
        default_factory=lambda: ["waiting_for_user", "waiting_for_internal_team"]
    )
    targets: dict[str, TargetHours] = Field(
        default_factory=lambda: {
            "urgent": TargetHours(first_response_hours=1.0, resolution_hours=2.0),
            "high": TargetHours(first_response_hours=2.0, resolution_hours=4.0),
            "medium": TargetHours(first_response_hours=4.0, resolution_hours=12.0),
            "low": TargetHours(first_response_hours=8.0, resolution_hours=24.0),
        }
    )
    department_targets: dict[str, dict[str, TargetHours]] = Field(default_factory=dict)


def _as_utc(value: Any, *, fallback: datetime | None = None) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            parsed = fallback or datetime.now(UTC)
    else:
        parsed = fallback or datetime.now(UTC)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _get_tz(tz_name: str | None) -> ZoneInfo:
    if not tz_name:
        return ZoneInfo("Asia/Kolkata")
    try:
        return ZoneInfo(tz_name.strip())
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _parse_time(time_str: str | None, default_val: time) -> time:
    if not time_str or ":" not in time_str:
        return default_val
    try:
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))
    except Exception:
        return default_val


async def get_tenant_sla_config(db: Any, tenant_id: str) -> dict[str, Any]:
    """Retrieve tenant SLA policy from MongoDB sla_config or fallback to DEFAULT_SLA_CONFIG."""
    col = db["sla_config"]
    doc = await col.find_one({"tenant_id": tenant_id})
    if not doc:
        return {**DEFAULT_SLA_CONFIG, "tenant_id": tenant_id, "is_configured": False}

    merged = dict(DEFAULT_SLA_CONFIG)
    merged.update({k: v for k, v in doc.items() if k != "_id"})
    merged["tenant_id"] = tenant_id
    merged["is_configured"] = True
    return merged


async def update_tenant_sla_config(
    db: Any,
    tenant_id: str,
    payload: SLAConfigUpdate,
    actor_id: str,
) -> dict[str, Any]:
    """Persist updated SLA policy for a tenant."""
    col = db["sla_config"]
    existing = await col.find_one({"tenant_id": tenant_id})
    new_version = int((existing or {}).get("version") or 0) + 1
    now = datetime.now(UTC)

    doc = payload.model_dump()
    doc["tenant_id"] = tenant_id
    doc["version"] = new_version
    doc["updated_at"] = now
    doc["updated_by"] = actor_id
    doc["is_configured"] = True

    await col.update_one({"tenant_id": tenant_id}, {"$set": doc}, upsert=True)

    if not isinstance(db, dict) or "audit_logs" in db:
        await db["audit_logs"].insert_one({
            "id": str(uuid4()),
            "tenant_id": tenant_id,
            "actor_id": actor_id,
            "action": "support.sla_config.updated",
            "target_id": "sla_config",
            "metadata": {"version": new_version, **payload.model_dump()},
            "created_at": now,
        })
    return doc


def calculate_sla_deadline_with_schedule(
    start_dt: datetime,
    target_hours: float,
    config: dict[str, Any],
) -> datetime:
    """Calculate target SLA deadline accounting for business hours, working days, holidays, and timezone."""
    start_utc = _as_utc(start_dt)
    if target_hours <= 0:
        return start_utc

    if not config.get("business_hours_enabled", False):
        return start_utc + timedelta(hours=target_hours)

    tz = _get_tz(config.get("timezone"))
    start_time_val = _parse_time(config.get("start_time"), time(9, 0))
    end_time_val = _parse_time(config.get("end_time"), time(18, 0))
    working_days_set = set(config.get("working_days") or [1, 2, 3, 4, 5])
    holidays_set = {
        h.strip() for h in (config.get("holidays") or []) if isinstance(h, str) and h.strip()
    }

    curr_local = start_utc.astimezone(tz)
    remaining_mins = float(target_hours) * 60.0

    # Max iteration cap (e.g. 180 days) to prevent infinite loops
    for _ in range(180):
        if remaining_mins <= 0:
            break

        # Check day-of-week (1=Monday .. 7=Sunday)
        iso_day = curr_local.isoweekday()
        date_str = curr_local.strftime("%Y-%m-%d")

        if iso_day in working_days_set and date_str not in holidays_set:
            dt_work_start = datetime.combine(curr_local.date(), start_time_val, tzinfo=tz)
            dt_work_end = datetime.combine(curr_local.date(), end_time_val, tzinfo=tz)

            if curr_local < dt_work_start:
                curr_local = dt_work_start

            if curr_local < dt_work_end:
                avail_mins = (dt_work_end - curr_local).total_seconds() / 60.0
                if remaining_mins <= avail_mins:
                    curr_local += timedelta(minutes=remaining_mins)
                    remaining_mins = 0.0
                    break
                else:
                    remaining_mins -= avail_mins
                    curr_local = dt_work_end

        # Advance to start of next day (00:00 local time)
        next_day = curr_local.date() + timedelta(days=1)
        curr_local = datetime.combine(next_day, time(0, 0), tzinfo=tz)

    return curr_local.astimezone(UTC)


def calculate_working_seconds_between(
    start_dt: datetime,
    end_dt: datetime,
    config: dict[str, Any],
) -> float:
    """Calculate exact accumulated working seconds between two datetimes under configured schedule."""
    start_utc = _as_utc(start_dt)
    end_utc = _as_utc(end_dt)
    if end_utc <= start_utc:
        return 0.0

    if not config.get("business_hours_enabled", False):
        return (end_utc - start_utc).total_seconds()

    tz = _get_tz(config.get("timezone"))
    start_time_val = _parse_time(config.get("start_time"), time(9, 0))
    end_time_val = _parse_time(config.get("end_time"), time(18, 0))
    working_days_set = set(config.get("working_days") or [1, 2, 3, 4, 5])
    holidays_set = {
        h.strip() for h in (config.get("holidays") or []) if isinstance(h, str) and h.strip()
    }

    start_local = start_utc.astimezone(tz)
    end_local = end_utc.astimezone(tz)

    total_seconds = 0.0
    curr_date = start_local.date()
    end_date = end_local.date()

    while curr_date <= end_date:
        iso_day = curr_date.isoweekday()
        date_str = curr_date.strftime("%Y-%m-%d")

        if iso_day in working_days_set and date_str not in holidays_set:
            dt_work_start = datetime.combine(curr_date, start_time_val, tzinfo=tz)
            dt_work_end = datetime.combine(curr_date, end_time_val, tzinfo=tz)

            overlap_start = max(start_local, dt_work_start)
            overlap_end = min(end_local, dt_work_end)

            if overlap_end > overlap_start:
                total_seconds += (overlap_end - overlap_start).total_seconds()

        curr_date += timedelta(days=1)

    return total_seconds


def init_ticket_sla_snapshot(
    ticket_doc: dict[str, Any],
    config: dict[str, Any],
    created_at: datetime,
) -> dict[str, Any]:
    """Generate initial SLA snapshot and target deadlines for a new support ticket."""
    priority = str(ticket_doc.get("priority") or "medium").lower()
    dept_id = ticket_doc.get("department_id")

    if not config.get("is_configured", True):
        return {
            "sla_priority": priority,
            "sla_due_at": None,
            "first_response_due_at": None,
            "resolution_due_at": None,
            "first_response_at": None,
            "first_response_status": "unmeasured",
            "sla_paused": False,
            "sla_paused_at": None,
            "total_paused_seconds": 0.0,
            "sla_pause_history": [],
            "sla_snapshot": None,
        }

    targets = config.get("targets") or DEFAULT_SLA_CONFIG["targets"]
    dept_targets = (config.get("department_targets") or {}).get(dept_id or "") or {}

    prio_target = dept_targets.get(priority) or targets.get(priority) or targets.get("medium") or {"first_response_hours": 4.0, "resolution_hours": 12.0}
    if isinstance(prio_target, BaseModel):
        prio_target = prio_target.model_dump()

    fr_hours = float(prio_target.get("first_response_hours") or 4.0)
    res_hours = float(prio_target.get("resolution_hours") or 12.0)

    fr_due_at = calculate_sla_deadline_with_schedule(created_at, fr_hours, config)
    res_due_at = calculate_sla_deadline_with_schedule(created_at, res_hours, config)

    snapshot = {
        "policy_version": int(config.get("version") or 1),
        "sla_priority": priority,
        "department_id": dept_id,
        "first_response_hours": fr_hours,
        "resolution_hours": res_hours,
        "business_hours_enabled": bool(config.get("business_hours_enabled")),
        "timezone": config.get("timezone", "Asia/Kolkata"),
        "start_time": config.get("start_time", "09:00"),
        "end_time": config.get("end_time", "18:00"),
        "working_days": config.get("working_days", [1, 2, 3, 4, 5]),
        "holidays": config.get("holidays", []),
    }

    return {
        "sla_priority": priority,
        "sla_due_at": res_due_at,
        "first_response_due_at": fr_due_at,
        "resolution_due_at": res_due_at,
        "first_response_at": None,
        "first_response_status": "pending",
        "sla_paused": False,
        "sla_paused_at": None,
        "total_paused_seconds": 0.0,
        "sla_pause_history": [],
        "sla_snapshot": snapshot,
    }


def record_qualifying_first_response(
    ticket: dict[str, Any],
    reply_entry: dict[str, Any],
    now: datetime,
) -> dict[str, Any] | None:
    """Record first-response timestamp if this reply is a qualifying public human support response."""
    if ticket.get("first_response_at"):
        return None

    author_id = reply_entry.get("author_id") or reply_entry.get("author_user_id") or reply_entry.get("user_id")
    requester_id = ticket.get("requester_id") or ticket.get("created_by") or ticket.get("patient_id")

    # Requester's own replies (even if author's role is clinic_admin or admin) do NOT qualify as support response
    if author_id and requester_id and str(author_id) == str(requester_id):
        return None

    author_role = str(reply_entry.get("author_role") or reply_entry.get("role") or "").lower()
    is_internal = bool(reply_entry.get("internal_only"))
    is_auto = bool(reply_entry.get("is_automated") or reply_entry.get("is_system"))

    if is_internal or is_auto or author_role not in {"support", "support_supervisor", "admin", "clinic_admin"}:
        return None

    if not ticket.get("first_response_due_at"):
        return {
            "first_response_at": now,
            "first_response_status": "unmeasured",
            "first_response_by": author_id,
            "first_response_by_name": reply_entry.get("author_name"),
        }

    fr_due_at = _as_utc(ticket["first_response_due_at"])
    fr_status = "met" if now <= fr_due_at else "breached"

    return {
        "first_response_at": now,
        "first_response_status": fr_status,
        "first_response_by": author_id,
        "first_response_by_name": reply_entry.get("author_name"),
    }


def handle_sla_pause_and_resume(
    ticket: dict[str, Any],
    target_status: str,
    reason: str | None,
    config: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    """Manage pause/resume state and deadline shifting when entering or leaving waiting statuses."""
    pause_statuses = set(config.get("pause_statuses") or DEFAULT_SLA_CONFIG["pause_statuses"])
    currently_paused = bool(ticket.get("sla_paused"))
    entering_pause = target_status in pause_statuses
    updates: dict[str, Any] = {}
    history_events: list[dict[str, Any]] = []

    if entering_pause and not currently_paused:
        updates["sla_paused"] = True
        updates["sla_paused_at"] = now

        # Calculate remaining working seconds budget at pause time
        res_due = _as_utc(ticket["resolution_due_at"]) if ticket.get("resolution_due_at") else None
        if res_due and now < res_due:
            res_budget_sec = calculate_working_seconds_between(now, res_due, config)
        else:
            res_budget_sec = 0.0
        updates["sla_paused_working_budget_remaining"] = res_budget_sec

        fr_due = _as_utc(ticket["first_response_due_at"]) if ticket.get("first_response_due_at") else None
        if fr_due and not ticket.get("first_response_at") and now < fr_due:
            fr_budget_sec = calculate_working_seconds_between(now, fr_due, config)
        else:
            fr_budget_sec = 0.0
        updates["sla_paused_fr_working_budget_remaining"] = fr_budget_sec

        pause_item = {
            "id": str(uuid4()),
            "status": target_status,
            "reason": reason or f"Paused during {target_status}",
            "paused_at": now.isoformat(),
            "resumed_at": None,
            "wall_pause_seconds": None,
            "working_pause_seconds": None,
        }
        updates["$push_pause"] = pause_item
        history_events.append({
            "id": str(uuid4()),
            "action": "sla_paused",
            "actor_id": "system",
            "actor_name": "SLA Engine",
            "actor_role": "system",
            "reason": reason,
            "details": f"SLA timer PAUSED for status {target_status.upper()}",
            "created_at": now.isoformat(),
            "internal_only": False,
        })

    elif not entering_pause and currently_paused:
        paused_at = _as_utc(ticket.get("sla_paused_at"), fallback=now)
        wall_pause_seconds = max(0.0, (now - paused_at).total_seconds())
        working_pause_seconds = calculate_working_seconds_between(paused_at, now, config)
        total_paused = float(ticket.get("total_paused_seconds") or 0.0) + wall_pause_seconds

        updates["sla_paused"] = False
        updates["sla_paused_at"] = None
        updates["total_paused_seconds"] = total_paused

        # Recalculate new resolution deadline preserving remaining working-time budget
        res_budget = ticket.get("sla_paused_working_budget_remaining")
        if res_budget is None and ticket.get("resolution_due_at"):
            res_due_old = _as_utc(ticket["resolution_due_at"])
            res_budget = calculate_working_seconds_between(paused_at, res_due_old, config) if paused_at < res_due_old else 0.0

        if res_budget is not None and res_budget > 0:
            res_hours_budget = res_budget / 3600.0
            new_res_due = calculate_sla_deadline_with_schedule(now, res_hours_budget, config)
            updates["resolution_due_at"] = new_res_due
            updates["sla_due_at"] = new_res_due

        # Recalculate first response deadline if still pending
        if ticket.get("first_response_due_at") and not ticket.get("first_response_at"):
            fr_budget = ticket.get("sla_paused_fr_working_budget_remaining")
            if fr_budget is None:
                fr_due_old = _as_utc(ticket["first_response_due_at"])
                fr_budget = calculate_working_seconds_between(paused_at, fr_due_old, config) if paused_at < fr_due_old else 0.0
            if fr_budget > 0:
                fr_hours_budget = fr_budget / 3600.0
                new_fr_due = calculate_sla_deadline_with_schedule(now, fr_hours_budget, config)
                updates["first_response_due_at"] = new_fr_due

        history_events.append({
            "id": str(uuid4()),
            "action": "sla_resumed",
            "actor_id": "system",
            "actor_name": "SLA Engine",
            "actor_role": "system",
            "reason": reason,
            "details": f"SLA timer RESUMED (working pause: {int(working_pause_seconds // 60)}m, wall-clock pause: {int(wall_pause_seconds // 60)}m)",
            "created_at": now.isoformat(),
            "internal_only": False,
        })

    return {"updates": updates, "history_events": history_events}


def calculate_ticket_sla_info(
    ticket: dict[str, Any],
    config: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute complete dynamic SLA metrics for ticket detail and API serialization."""
    now_dt = now or datetime.now(UTC)

    created_at_val = ticket.get("created_at")
    priority = str(ticket.get("sla_priority") or ticket.get("priority") or "medium").lower()

    snapshot = ticket.get("sla_snapshot")
    has_due = bool(ticket.get("resolution_due_at") or ticket.get("sla_due_at"))
    is_cfg = bool(config.get("is_configured")) if config else (snapshot is not None or has_due)

    if not is_cfg and not snapshot and not has_due:
        return {
            "status": "not_configured",
            "is_configured": False,
            "priority": priority,
            "first_response_due_at": None,
            "first_response_at": _as_utc(ticket["first_response_at"]).isoformat() if ticket.get("first_response_at") else None,
            "first_response_status": ticket.get("first_response_status") or "unmeasured",
            "resolution_due_at": None,
            "resolved_at": _as_utc(ticket["resolved_at"]).isoformat() if ticket.get("resolved_at") else None,
            "remaining_seconds": None,
            "elapsed_seconds": None,
            "breach_duration_seconds": None,
            "is_paused": False,
            "pause_reason": None,
            "total_paused_seconds": 0,
            "business_hours_enabled": False,
            "timezone": None,
            "hours_target": None,
        }

    created_dt = _as_utc(created_at_val) if created_at_val else now_dt
    status_val = str(ticket.get("status") or "open").lower()

    snapshot = snapshot or {}
    tz_name = snapshot.get("timezone") or (config or {}).get("timezone") or "Asia/Kolkata"
    biz_enabled = bool(snapshot.get("business_hours_enabled") if "business_hours_enabled" in snapshot else (config or {}).get("business_hours_enabled"))

    fr_due = (
        _as_utc(ticket["first_response_due_at"])
        if ticket.get("first_response_due_at")
        else calculate_sla_deadline_with_schedule(created_dt, float(snapshot.get("first_response_hours") or 4.0), config or DEFAULT_SLA_CONFIG)
    )

    res_due = (
        _as_utc(ticket["resolution_due_at"])
        if ticket.get("resolution_due_at")
        else (_as_utc(ticket["sla_due_at"]) if ticket.get("sla_due_at") else calculate_sla_deadline_with_schedule(created_dt, float(snapshot.get("resolution_hours") or 12.0), config or DEFAULT_SLA_CONFIG))
    )

    fr_at = _as_utc(ticket["first_response_at"]) if ticket.get("first_response_at") else None
    resolved_at = _as_utc(ticket["resolved_at"]) if ticket.get("resolved_at") else None
    closed_at = _as_utc(ticket["closed_at"]) if ticket.get("closed_at") else None

    # First response status
    if fr_at:
        fr_status = ticket.get("first_response_status") or ("met" if fr_at <= fr_due else "breached")
    elif now_dt > fr_due and status_val not in {"resolved", "closed"}:
        fr_status = "breached"
    else:
        fr_status = "pending"

    # Resolution SLA status calculation
    is_paused = bool(ticket.get("sla_paused"))
    paused_at = _as_utc(ticket["sla_paused_at"]) if ticket.get("sla_paused_at") else None
    total_paused_sec = float(ticket.get("total_paused_seconds") or 0.0)

    if is_paused and paused_at:
        active_pause_sec = max(0.0, (now_dt - paused_at).total_seconds())
        curr_total_paused = total_paused_sec + active_pause_sec
    else:
        curr_total_paused = total_paused_sec

    at_risk_mins = int((config or {}).get("at_risk_threshold_minutes") or 60)
    at_risk_sec = float(at_risk_mins * 60)

    end_eval_dt = resolved_at or closed_at or now_dt
    elapsed_sec = max(0.0, (end_eval_dt - created_dt).total_seconds() - curr_total_paused)
    remaining_sec = (res_due - now_dt).total_seconds() if not (resolved_at or closed_at) else 0.0

    if status_val in {"resolved", "closed"}:
        eval_dt = resolved_at or closed_at or now_dt
        if eval_dt <= res_due:
            sla_state = "completed"
        else:
            sla_state = "completed_breached"
        breach_duration = max(0.0, (eval_dt - res_due).total_seconds()) if eval_dt > res_due else 0.0
    elif is_paused:
        sla_state = "paused"
        breach_duration = 0.0
    elif now_dt > res_due or (not fr_at and now_dt > fr_due):
        sla_state = "breached"
        breach_duration = max(0.0, (now_dt - res_due).total_seconds())
    elif remaining_sec <= at_risk_sec:
        sla_state = "at_risk"
        breach_duration = 0.0
    else:
        sla_state = "within_sla"
        breach_duration = 0.0

    pause_history = ticket.get("sla_pause_history") or []
    last_pause = pause_history[-1] if pause_history else {}
    pause_reason = last_pause.get("reason") if is_paused else None

    raw_hours = float(snapshot.get("resolution_hours") or (2.0 if priority == "urgent" else 4.0 if priority == "high" else 12.0 if priority == "medium" else 24.0))
    hours_tgt = int(raw_hours) if raw_hours.is_integer() else raw_hours

    return {
        "due_at": res_due.isoformat(),
        "resolution_due_at": res_due.isoformat(),
        "status": sla_state,
        "is_configured": True,
        "priority": priority,
        "first_response_due_at": fr_due.isoformat(),
        "first_response_at": fr_at.isoformat() if fr_at else None,
        "first_response_status": fr_status,
        "resolved_at": resolved_at.isoformat() if resolved_at else None,
        "remaining_seconds": int(max(0.0, remaining_sec)),
        "elapsed_seconds": int(elapsed_sec),
        "breach_duration_seconds": int(breach_duration),
        "is_paused": is_paused,
        "pause_reason": pause_reason,
        "total_paused_seconds": int(curr_total_paused),
        "business_hours_enabled": biz_enabled,
        "timezone": tz_name,
        "hours_target": hours_tgt,
    }


async def evaluate_tenant_ticket_slas(db: Any, tenant_id: str) -> dict[str, Any]:
    """Background evaluator tick: scans active tickets and emits at-risk and breach notifications ONCE with atomic deduplication."""
    config = await get_tenant_sla_config(db, tenant_id)
    now = datetime.now(UTC)

    active_tickets = await db["support_tickets"].find({
        "tenant_id": tenant_id,
        "status": {"$nin": ["resolved", "closed"]},
    }).to_list(1000)

    at_risk_count = 0
    breached_count = 0
    notifications_sent = 0

    for ticket in active_tickets:
        ticket_id = ticket.get("id")
        if not ticket_id:
            continue

        sla_info = calculate_ticket_sla_info(ticket, config=config, now=now)
        sla_status = sla_info["status"]

        if sla_status == "at_risk":
            # Atomic check-and-set
            upd = await db["support_tickets"].update_one(
                {
                    "tenant_id": tenant_id,
                    "id": ticket_id,
                    "status": {"$nin": ["resolved", "closed"]},
                    "$or": [{"at_risk_notified": {"$exists": False}}, {"at_risk_notified": False}],
                },
                {"$set": {"at_risk_notified": True, "updated_at": now}},
            )
            if getattr(upd, "matched_count", 0) > 0:
                at_risk_count += 1
                evt_id = str(uuid4())
                detail_msg = f"SLA Warning: Ticket #{ticket_id} is AT RISK ({sla_info['remaining_seconds'] // 60}m remaining)"
                if not isinstance(db, dict) or "support_ticket_events" in db:
                    await db["support_ticket_events"].insert_one({
                        "id": evt_id,
                        "tenant_id": tenant_id,
                        "ticket_id": ticket_id,
                        "action": "support_ticket_at_risk",
                        "actor_id": "system",
                        "actor_name": "SLA Worker",
                        "actor_role": "system",
                        "details": detail_msg,
                        "created_at": now.isoformat(),
                    })
                notifications_sent += 1

        elif sla_status == "breached":
            # Atomic check-and-set
            upd = await db["support_tickets"].update_one(
                {
                    "tenant_id": tenant_id,
                    "id": ticket_id,
                    "status": {"$nin": ["resolved", "closed"]},
                    "$or": [{"breach_notified": {"$exists": False}}, {"breach_notified": False}],
                },
                {"$set": {"breach_notified": True, "updated_at": now}},
            )
            if getattr(upd, "matched_count", 0) > 0:
                breached_count += 1
                evt_id = str(uuid4())
                detail_msg = f"SLA Breach: Ticket #{ticket_id} has BREACHED resolution target deadline ({sla_info['breach_duration_seconds'] // 60}m overdue)"
                if not isinstance(db, dict) or "support_ticket_events" in db:
                    await db["support_ticket_events"].insert_one({
                        "id": evt_id,
                        "tenant_id": tenant_id,
                        "ticket_id": ticket_id,
                        "action": "support_ticket_breached",
                        "actor_id": "system",
                        "actor_name": "SLA Worker",
                        "actor_role": "system",
                        "details": detail_msg,
                        "created_at": now.isoformat(),
                    })
                notifications_sent += 1

    return {
        "tenant_id": tenant_id,
        "scanned_count": len(active_tickets),
        "at_risk_count": at_risk_count,
        "breached_count": breached_count,
        "notifications_sent": notifications_sent,
    }


async def get_department_sla_performance(
    db: Any,
    tenant_id: str,
    principal: Any,
) -> dict[str, Any]:
    """Calculate supervisor department SLA performance metrics with correct compliance denominators."""
    config = await get_tenant_sla_config(db, tenant_id)
    if rbac.is_staff_admin(principal):
        departments = await rbac.list_departments(db, tenant_id)
    else:
        departments = await rbac.active_departments_for_ids(db, tenant_id, principal.department_ids)
    dept_ids = {d["id"] for d in departments}

    query: dict[str, Any] = {"tenant_id": tenant_id}
    if not rbac.is_staff_admin(principal):
        query["$or"] = [
            {"department_id": {"$in": list(dept_ids)}},
            {"department_id": None},
            {"department_id": ""},
        ]

    tickets = await db["support_tickets"].find(query).to_list(2000)
    now = datetime.now(UTC)

    fr_eligible = 0
    fr_completed = 0
    fr_met = 0
    fr_breached = 0
    fr_pending = 0
    fr_unmeasured = 0
    fr_durations: list[float] = []

    res_eligible = 0
    res_completed = 0
    res_met = 0
    res_breached = 0
    res_pending = 0
    res_unmeasured = 0
    res_durations: list[float] = []

    for t in tickets:
        sla_info = calculate_ticket_sla_info(t, config=config, now=now)
        is_cfg = sla_info.get("is_configured", True)
        st = sla_info.get("status")

        # First Response Breakdown
        if not is_cfg or st == "not_configured":
            fr_unmeasured += 1
        else:
            fr_eligible += 1
            fr_st = sla_info.get("first_response_status")
            if t.get("first_response_at"):
                fr_completed += 1
                if fr_st == "met":
                    fr_met += 1
                else:
                    fr_breached += 1
                created_dt = _as_utc(t["created_at"])
                fr_dt = _as_utc(t["first_response_at"])
                fr_durations.append(max(0.0, (fr_dt - created_dt).total_seconds()))
            elif fr_st == "breached":
                fr_breached += 1
            else:
                fr_pending += 1

        # Resolution Breakdown
        if not is_cfg or st == "not_configured":
            res_unmeasured += 1
        else:
            res_eligible += 1
            t_status = str(t.get("status") or "open").lower()
            if t_status in {"resolved", "closed"}:
                res_completed += 1
                if st == "completed":
                    res_met += 1
                else:
                    res_breached += 1
                created_dt = _as_utc(t["created_at"])
                res_dt = _as_utc(t.get("resolved_at") or t.get("closed_at"))
                paused_sec = float(t.get("total_paused_seconds") or 0.0)
                res_durations.append(max(0.0, (res_dt - created_dt).total_seconds() - paused_sec))
            elif st == "breached":
                res_breached += 1
            else:
                res_pending += 1

    fr_pct = round((fr_met / fr_completed * 100.0), 1) if fr_completed > 0 else None
    fr_avg = round(sum(fr_durations) / len(fr_durations) / 60.0, 1) if fr_completed > 0 else None

    res_pct = round((res_met / res_completed * 100.0), 1) if res_completed > 0 else None
    res_avg = round(sum(res_durations) / len(res_durations) / 60.0, 1) if res_completed > 0 else None

    return {
        "tenant_id": tenant_id,
        "is_configured": config.get("is_configured", False),
        "total_tickets": len(tickets),
        "first_response": {
            "eligible": fr_eligible,
            "completed": fr_completed,
            "met": fr_met,
            "breached": fr_breached,
            "pending": fr_pending,
            "unmeasured": fr_unmeasured,
            "compliance_pct": fr_pct,
            "avg_minutes": fr_avg,
        },
        "resolution": {
            "eligible": res_eligible,
            "completed": res_completed,
            "met": res_met,
            "breached": res_breached,
            "pending": res_pending,
            "unmeasured": res_unmeasured,
            "compliance_pct": res_pct,
            "avg_minutes": res_avg,
        },
        "departments": [
            {"id": d["id"], "name": d["name"], "key": d.get("key")} for d in departments
        ],
    }

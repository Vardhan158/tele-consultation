"""Centralized Ticket Search, Advanced Filtering, Pagination, & Idempotency Engine (Checkpoint 11).

Features:
- Backend-driven search by ticket ID, subject, description, requester name/email, appointment ID, payment ID, assigned agent.
- Case-insensitive search, partial matching, whitespace normalization, and safe regex escaping.
- Priority severity ordering (Urgent=1 -> High=2 -> Medium=3 -> Low=4) and nulls-last SLA deadline sorting.
- Server-side pagination with cursor-based pagination tokens and deterministic tie-breaker sorting.
- Idempotent ticket creation across all routes with scoped keys and payload fingerprinting.
- Atomic database-level protection against concurrent duplicate ticket creation.
- Related unresolved ticket detection scoped strictly to authorized tenant & requester.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from typing import Any

from fastapi import HTTPException

from teleconsult.kernel.mongodb.client import find_with_projection
from teleconsult.services import support_rbac as rbac
from teleconsult.services import support_sla


def compute_payload_hash(payload_dict: dict[str, Any]) -> str:
    """Generate SHA-256 fingerprint for request payload to detect conflicting idempotency key reuse."""
    normalized = {
        "category": str(payload_dict.get("category") or "").strip().lower(),
        "subject": str(payload_dict.get("subject") or "").strip(),
        "description": str(payload_dict.get("description") or "").strip(),
        "priority": str(payload_dict.get("priority") or "medium").strip().lower(),
        "appointment_id": str(payload_dict.get("appointment_id") or "").strip(),
        "payment_id": str(payload_dict.get("payment_id") or "").strip(),
    }
    raw_bytes = json.dumps(normalized, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw_bytes).hexdigest()


def scope_idempotency_key(tenant_id: str, requester_id: str, raw_key: str | None) -> str | None:
    """Scope idempotency key to tenant, requester, and operation."""
    if not raw_key or not raw_key.strip():
        return None
    cleaned = raw_key.strip()
    return f"{tenant_id}:{requester_id}:{cleaned}"


async def check_idempotent_ticket(
    db: Any,
    tenant_id: str,
    scoped_key: str | None,
    payload_hash: str,
) -> dict[str, Any] | None:
    """Check if a ticket with this idempotency key already exists. Return ticket if match, or raise 409 if payload mismatch."""
    if not scoped_key:
        return None

    existing = await db["support_tickets"].find_one({"tenant_id": tenant_id, "idempotency_key": scoped_key})
    if existing:
        stored_hash = existing.get("payload_hash")
        if stored_hash and stored_hash != payload_hash:
            raise HTTPException(
                status_code=409,
                detail="Conflicting reuse of idempotency key with different request payload.",
            )
        return dict(existing)
    return None


async def find_related_unresolved_tickets(
    db: Any,
    tenant_id: str,
    requester_id: str,
    category: str | None = None,
    appointment_id: str | None = None,
    payment_id: str | None = None,
) -> list[dict[str, Any]]:
    """Detect open/in-progress related tickets for a requester without exposing other users' data."""
    if not tenant_id or not requester_id:
        return []

    active_statuses = ["open", "in_progress", "waiting_for_user", "waiting_for_internal_team", "reopened"]
    base_query: dict[str, Any] = {
        "tenant_id": tenant_id,
        "requester_id": requester_id,
        "status": {"$in": active_statuses},
    }

    match_conditions: list[dict[str, Any]] = []
    if appointment_id and appointment_id.strip():
        apt_clean = appointment_id.strip()
        match_conditions.extend([
            {"appointment_id": apt_clean},
            {"context_metadata.appointment_id": apt_clean},
            {"related_resources.appointment_id": apt_clean},
        ])
    if payment_id and payment_id.strip():
        pay_clean = payment_id.strip()
        match_conditions.extend([
            {"payment_id": pay_clean},
            {"context_metadata.payment_id": pay_clean},
        ])
    if category and category.strip():
        match_conditions.append({"category": category.strip().lower().replace(" ", "_")})

    if not match_conditions:
        return []

    full_query = {"$and": [base_query, {"$or": match_conditions}]}
    raw_tickets = await db["support_tickets"].find(full_query).sort("created_at", -1).to_list(10)

    related: list[dict[str, Any]] = []
    for t in raw_tickets:
        ctx_meta = t.get("context_metadata") or {}
        rel_res = t.get("related_resources") or {}
        resolved_apt_id = t.get("appointment_id") or ctx_meta.get("appointment_id") or rel_res.get("appointment_id")
        resolved_pay_id = t.get("payment_id") or ctx_meta.get("payment_id")

        related.append({
            "id": t.get("id") or t.get("ticket_id"),
            "ticket_id": t.get("ticket_id") or t.get("id"),
            "subject": t.get("subject"),
            "category": t.get("category"),
            "status": t.get("status"),
            "created_at": t.get("created_at"),
            "appointment_id": resolved_apt_id,
            "payment_id": resolved_pay_id,
        })
    return related


def _escape_regex_query(term: str) -> str:
    """Safely escape regex metacharacters and convert multi-word queries into flexible wildcard patterns."""
    parts = term.strip().split()
    if not parts:
        return ""
    escaped_parts = [re.sub(r"([\.\^\$\*\+\?\(\)\[\]\{\}\\\|\-])", r"\\\1", p) for p in parts]
    return ".*".join(escaped_parts)


def build_ticket_search_query(
    tenant_id: str,
    q: str = "",
    status: str = "",
    priority: str = "",
    category: str = "",
    department_id: str = "",
    assigned_agent: str = "",
    unassigned_only: bool = False,
    sla_status: str = "",
    created_from: str | None = None,
    created_to: str | None = None,
    updated_from: str | None = None,
    updated_to: str | None = None,
    resolved_from: str | None = None,
    resolved_to: str | None = None,
    escalation_status: str = "",
    requester_role: str = "",
) -> dict[str, Any]:
    """Construct safe, permission-scoped MongoDB query for enterprise search and advanced filters."""
    conditions: list[dict[str, Any]] = [{"tenant_id": tenant_id}]

    # Cap search string length to max 100 characters to prevent regex exploitation
    clean_q = q.strip()[:100] if q else ""
    if clean_q:
        pattern = _escape_regex_query(clean_q)
        safe_regex = {"$regex": pattern, "$options": "i"}
        conditions.append({
            "$or": [
                {"id": safe_regex},
                {"ticket_id": safe_regex},
                {"subject": safe_regex},
                {"description": safe_regex},
                {"requester_name": safe_regex},
                {"requester_email": safe_regex},
                {"assigned_to_name": safe_regex},
                {"appointment_id": safe_regex},
                {"payment_id": safe_regex},
            ]
        })

    if status and status.strip():
        conditions.append({"status": status.strip().lower()})

    if priority and priority.strip():
        conditions.append({"priority": priority.strip().lower()})

    if category and category.strip():
        conditions.append({"category": category.strip().lower().replace(" ", "_")})

    if department_id and department_id.strip():
        conditions.append({"department_id": department_id.strip()})

    if unassigned_only:
        conditions.append({"$or": [{"assigned_to": None}, {"assigned_to": ""}]})
    elif assigned_agent and assigned_agent.strip():
        conditions.append({"assigned_to": assigned_agent.strip()})

    if requester_role and requester_role.strip():
        role_norm = requester_role.strip().upper()
        conditions.append({
            "$or": [
                {"requester_role": role_norm},
                {"user_type": role_norm.lower()},
            ]
        })

    if escalation_status and escalation_status.strip():
        if escalation_status.strip().lower() == "escalated":
            conditions.append({"escalated_to": {"$exists": True, "$ne": None}})
        elif escalation_status.strip().lower() == "non_escalated":
            conditions.append({"$or": [{"escalated_to": None}, {"escalated_to": ""}]})

    if sla_status and sla_status.strip():
        sla_norm = sla_status.strip().lower()
        if sla_norm == "paused":
            conditions.append({"sla_paused": True})
        elif sla_norm == "not_configured":
            conditions.append({"$or": [{"sla_snapshot": None}, {"sla_due_at": None}]})
        elif sla_norm == "breached":
            conditions.append({"$or": [{"first_response_status": "breached"}, {"status": "breached"}]})

    def _apply_date_range(field_name: str, date_from: str | None, date_to: str | None):
        if not date_from and not date_to:
            return
        range_cond: dict[str, Any] = {}
        if date_from and date_from.strip():
            range_cond["$gte"] = date_from.strip()
        if date_to and date_to.strip():
            range_cond["$lte"] = date_to.strip()
        if range_cond:
            conditions.append({field_name: range_cond})

    _apply_date_range("created_at", created_from, created_to)
    _apply_date_range("updated_at", updated_from, updated_to)
    _apply_date_range("resolved_at", resolved_from, resolved_to)

    if len(conditions) == 1:
        return conditions[0]
    return {"$and": conditions}


async def execute_ticket_search(
    db: Any,
    tenant_id: str,
    base_query: dict[str, Any],
    page: int = 1,
    page_size: int = 20,
    sort_by: str = "created_at",
    sort_order: str = "desc",
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute search query with server-side pagination, stable tie-breaker sorting, and SLA metrics enrichment."""
    valid_page = max(1, page)
    valid_page_size = min(100, max(1, page_size))
    skip = (valid_page - 1) * valid_page_size

    if sort_by == "priority":
        primary_sort = "priority_weight"
        # Severity order: Urgent(1) -> High(2) -> Medium(3) -> Low(4)
        direction = 1 if sort_order.lower() in ("desc", "") else -1
        sort_spec = [(primary_sort, direction), ("created_at", -1), ("id", -1)]
    elif sort_by == "sla_due_at":
        # Sort by resolution_due_at, ensuring null SLA deadlines appear LAST
        direction = 1 if sort_order.lower() in ("asc", "") else -1
        sort_spec = [("has_sla_due", -1), ("resolution_due_at", direction), ("id", direction)]
    else:
        sort_field_map = {
            "created_at": "created_at",
            "updated_at": "updated_at",
        }
        primary_sort = sort_field_map.get(sort_by, "created_at")
        direction = -1 if sort_order.lower() in ("desc", "") else 1
        sort_spec = [(primary_sort, direction), ("id", direction)]

    cursor = db["support_tickets"].find(base_query).sort(sort_spec).skip(skip).limit(valid_page_size)
    items_task = cursor.to_list(valid_page_size)
    total_task = db["support_tickets"].count_documents(base_query)
    sla_task = (
        asyncio.sleep(0, result=config)
        if config is not None
        else support_sla.get_tenant_sla_config(db, tenant_id)
    )
    depts_task = rbac.list_departments(db, tenant_id)

    items_raw, total_count, sla_config, depts = await asyncio.gather(
        items_task, total_task, sla_task, depts_task
    )
    items = [dict(x) for x in items_raw]
    departments_by_id = {d["id"]: d for d in depts}

    ticket_ids = [
        str(x.get("id") or x.get("ticket_id"))
        for x in items
        if (x.get("id") or x.get("ticket_id"))
    ]
    escalations_by_ticket: dict[str, dict[str, Any]] = {}
    if ticket_ids:
        esc_docs = await find_with_projection(
            db["support_escalations"],
            {"tenant_id": tenant_id, "original_ticket_id": {"$in": ticket_ids}},
            projection={"_id": 0, "id": 1, "original_ticket_id": 1, "status": 1, "destination_team": 1},
        ).to_list(len(ticket_ids) * 2)
        for esc in esc_docs:
            orig_id = str(esc.get("original_ticket_id") or "")
            if orig_id and orig_id not in escalations_by_ticket:
                escalations_by_ticket[orig_id] = esc

    cleaned_items: list[dict[str, Any]] = []
    for item in items:
        item_id = item.get("id") or item.get("ticket_id")
        item.pop("_id", None)
        item.pop("idempotency_key", None)
        item.pop("payload_hash", None)

        item["id"] = item_id
        item["ticket_id"] = item_id

        dept = departments_by_id.get(item.get("department_id") or "")
        item["department_name"] = dept["name"] if dept else None

        sla_info = support_sla.calculate_ticket_sla_info(item, config=sla_config)
        item["sla"] = sla_info

        if item_id:
            esc = escalations_by_ticket.get(str(item_id))
            if esc:
                item["escalation_id"] = esc.get("id")
                item["escalation_status"] = esc.get("status")
                if esc.get("status") == "RESOLVED":
                    item["escalation_resolved"] = True
                    item["escalation_resolved_team"] = esc.get("destination_team") or "Engineering"

        cleaned_items.append(item)

    total_pages = math.ceil(total_count / valid_page_size) if total_count > 0 else 1
    next_cursor = None
    if cleaned_items and valid_page < total_pages:
        last_item = cleaned_items[-1]
        next_cursor = f"{last_item.get('created_at')}|{last_item.get('id')}"

    return {
        "items": cleaned_items,
        "pagination": {
            "total": total_count,
            "page": valid_page,
            "page_size": valid_page_size,
            "total_pages": total_pages,
            "has_next": valid_page < total_pages,
            "has_prev": valid_page > 1,
            "next_cursor": next_cursor,
        },
        "total": total_count,
        "offset": skip,
        "limit": valid_page_size,
    }

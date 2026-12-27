"""Support desk RBAC: roles, configurable departments and ticket scoping (Checkpoint 7).

Roles
* ``support``            – support agent: tickets assigned to them in their departments.
* ``support_supervisor`` – supervisor: all tickets in their departments, may assign,
                           reassign, transfer and manage escalations; monitors their team.
* ``clinic_admin``/``admin`` – staff administrators: full tenant/clinic scope.

Supervisors are *not* granted refund approval or clinical record access.

Departments live in ``support_departments`` (MongoDB). Default departments are
seeded idempotently per tenant and remain editable by administrators. Each
department lists the ticket categories it owns and the support-desk modules its
members may use.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

SUPPORT_AGENT_ROLE = "support"
SUPPORT_SUPERVISOR_ROLE = "support_supervisor"
SUPPORT_DESK_ROLES = frozenset({SUPPORT_AGENT_ROLE, SUPPORT_SUPERVISOR_ROLE})
STAFF_ADMIN_ROLES = frozenset({"clinic_admin", "admin"})
SUPPORT_PORTAL_ROLES = SUPPORT_DESK_ROLES | STAFF_ADMIN_ROLES

SUPPORT_MODULES = (
    "overview", "tickets", "escalations", "accounts", "bookings", "patients",
    "doctors", "appointments", "payments", "video", "audit", "team",
)
SUPERVISOR_MODULES = frozenset({"overview", "tickets", "escalations", "team", "audit"})

# Seed configuration only: persisted to MongoDB and editable afterwards.
DEFAULT_DEPARTMENTS: tuple[dict[str, Any], ...] = (
    {"key": "general", "name": "General",
     "ticket_categories": ["general", "appointment", "appointments", "schedule", "other"],
     "modules": ["overview", "tickets", "escalations", "patients", "doctors", "appointments", "bookings"]},
    {"key": "technical", "name": "Technical",
     "ticket_categories": ["technical", "video_connection", "video", "availability"],
     "modules": ["overview", "tickets", "escalations", "video", "accounts"]},
    {"key": "finance", "name": "Finance",
     "ticket_categories": ["billing", "finance", "payment", "refund", "payout", "tds", "payment_deducted_unconfirmed", "duplicate_payment", "invoice_unavailable", "refund_enquiry", "doctor_earnings_discrepancy", "payout_delayed", "payout_failed", "tds_clarification"],
     "modules": ["overview", "tickets", "escalations", "payments"]},
    {"key": "clinical", "name": "Clinical",
     "ticket_categories": ["clinical", "records", "prescription"],
     "modules": ["overview", "tickets", "escalations", "doctors", "appointments"]},
    {"key": "insurance", "name": "Insurance",
     "ticket_categories": ["insurance", "claim", "reimbursement", "insurance_reimbursement_enquiry", "missing_insurance_documents", "insurance_claim_status"],
     "modules": ["overview", "tickets", "escalations", "patients"]},
    {"key": "security", "name": "Security",
     "ticket_categories": ["security", "account_access", "privacy"],
     "modules": ["overview", "tickets", "escalations", "accounts", "audit"]},
)

# Patient-record fields that support-desk roles must never receive.
CLINICAL_PATIENT_FIELDS = frozenset({
    "allergies", "blood_group", "blood_type", "medications", "current_medications",
    "medical_conditions", "medical_history", "chronic_conditions", "conditions",
    "medical_intakes", "intake", "health_details", "diagnoses", "diagnosis",
    "family_history", "past_surgeries", "clinical_notes",
})

KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


def is_staff_admin(principal: Any) -> bool:
    return getattr(principal, "role", None) in STAFF_ADMIN_ROLES


def is_supervisor(principal: Any) -> bool:
    return getattr(principal, "role", None) == SUPPORT_SUPERVISOR_ROLE


def is_agent(principal: Any) -> bool:
    return getattr(principal, "role", None) == SUPPORT_AGENT_ROLE


def capabilities(principal: Any) -> dict[str, bool]:
    admin, supervisor = is_staff_admin(principal), is_supervisor(principal)
    return {
        "can_assign": admin or supervisor,
        "can_transfer_department": admin or supervisor,
        "can_manage_escalations": admin or supervisor,
        "can_view_team": admin or supervisor,
        "can_manage_staff": admin,
        # Never implied by the supervisor role.
        "can_approve_refunds": False,
        "can_view_clinical_records": False,
    }


def has_module(principal: Any, module: str) -> bool:
    if is_staff_admin(principal):
        return True
    modules = set(getattr(principal, "modules", ()) or ())
    if is_supervisor(principal):
        modules |= SUPERVISOR_MODULES
    return module in modules


def _department_visibility(tenant_id: str, clinic_id: str | None) -> dict[str, Any]:
    query: dict[str, Any] = {"tenant_id": tenant_id}
    if clinic_id:
        query["$or"] = [{"clinic_id": clinic_id}, {"clinic_id": None}]
    return query


async def ensure_default_departments(db: Any, tenant_id: str, actor_id: str | None = None) -> None:
    """Idempotently seed the default departments for a tenant (never overwrites edits)."""
    default_keys = [template["key"] for template in DEFAULT_DEPARTMENTS]
    try:
        existing_count = await db["support_departments"].count_documents(
            {"tenant_id": tenant_id, "key": {"$in": default_keys}},
        )
        if existing_count >= len(DEFAULT_DEPARTMENTS):
            return
    except Exception:
        pass
    now = datetime.now(UTC)

    async def _upsert_default(template: dict[str, Any]) -> None:
        await db["support_departments"].update_one(
            {"tenant_id": tenant_id, "key": template["key"]},
            {"$setOnInsert": {
                "id": f"dept-{uuid4().hex[:12]}",
                "tenant_id": tenant_id,
                "clinic_id": None,
                "key": template["key"],
                "name": template["name"],
                "ticket_categories": list(template["ticket_categories"]),
                "modules": list(template["modules"]),
                "active": True,
                "is_default": True,
                "created_by": actor_id or "system",
                "created_at": now,
                "updated_at": now,
            }},
            upsert=True,
        )

    await asyncio.gather(*(_upsert_default(template) for template in DEFAULT_DEPARTMENTS))


async def list_departments(
    db: Any,
    tenant_id: str,
    clinic_id: str | None = None,
    *,
    active_only: bool = False,
) -> list[dict[str, Any]]:
    query = _department_visibility(tenant_id, clinic_id)
    if active_only:
        query["active"] = True
    return [d async for d in db["support_departments"].find(query, {"_id": 0}).sort("name", 1)]


async def active_departments_for_ids(
    db: Any,
    tenant_id: str,
    department_ids: list[str] | tuple[str, ...],
) -> list[dict[str, Any]]:
    if not department_ids:
        return []
    return [
        d async for d in db["support_departments"].find(
            {"tenant_id": tenant_id, "id": {"$in": list(department_ids)}, "active": True},
            {"_id": 0},
        )
    ]


async def resolve_ticket_department(db: Any, tenant_id: str, category: str | None) -> dict[str, Any] | None:
    """Route a ticket category to an active department (General as fallback)."""
    await ensure_default_departments(db, tenant_id)
    normalized = str(category or "general").strip().lower()
    department = await db["support_departments"].find_one(
        {"tenant_id": tenant_id, "active": True, "ticket_categories": normalized}, {"_id": 0},
    )
    if department is None:
        department = await db["support_departments"].find_one(
            {"tenant_id": tenant_id, "active": True, "key": "general"}, {"_id": 0},
        )
    return department


def _category_patterns(categories: set[str]) -> list[re.Pattern[str]]:
    return [re.compile(f"^{re.escape(c)}$", re.IGNORECASE) for c in sorted(categories)]


async def ticket_scope_clause(db: Any, principal: Any) -> dict[str, Any] | None:
    """MongoDB filter limiting tickets to the principal's departments (None = unrestricted).

    Tickets created before departments existed have no ``department_id``; they
    are matched through the department's configured ticket categories.
    """
    if is_staff_admin(principal):
        return None
    departments = await active_departments_for_ids(db, principal.tenant_id, principal.department_ids)
    if not departments:
        return {"id": {"$in": []}}
    department_ids = [d["id"] for d in departments]
    categories = {c.lower() for d in departments for c in d.get("ticket_categories", [])}
    clauses: list[dict[str, Any]] = [{"department_id": {"$in": department_ids}}]
    if categories:
        clauses.append({"department_id": None, "category": {"$in": _category_patterns(categories)}})
    if any(d.get("key") == "general" for d in departments):
        # Uncategorised legacy tickets route to General, mirroring resolve_ticket_department.
        clauses.append({"department_id": None, "category": {"$in": [None, ""]}})
    department_clause: dict[str, Any] = {"$or": clauses}
    if is_agent(principal):
        return {"$and": [department_clause, {"assigned_to": principal.user_id}]}
    return department_clause


def merge_scope(base: dict[str, Any], scope: dict[str, Any] | None) -> dict[str, Any]:
    if scope is None:
        return base
    if not base:
        return scope
    return {"$and": [base, scope]}


async def ticket_in_scope(db: Any, principal: Any, ticket_id: str) -> bool:
    scope = await ticket_scope_clause(db, principal)
    query = merge_scope({"tenant_id": principal.tenant_id, "id": ticket_id}, scope)
    return await db["support_tickets"].count_documents(query, limit=1) == 1


async def effective_ticket_department(db: Any, ticket: dict[str, Any]) -> dict[str, Any] | None:
    tenant_id = str(ticket.get("tenant_id") or "")
    if ticket.get("department_id"):
        return await db["support_departments"].find_one(
            {"tenant_id": tenant_id, "id": ticket["department_id"]}, {"_id": 0},
        )
    return await resolve_ticket_department(db, tenant_id, ticket.get("category"))


async def team_member_ids(db: Any, principal: Any) -> list[str] | None:
    """User IDs whose activity the principal may monitor (None = unrestricted)."""
    if is_staff_admin(principal):
        return None
    if is_agent(principal) or not principal.department_ids:
        return [principal.user_id]
    members = await db["users"].distinct("id", {
        "tenant_id": principal.tenant_id,
        "role": {"$in": sorted(SUPPORT_DESK_ROLES)},
        "department_ids": {"$in": list(principal.department_ids)},
    })
    return sorted({*members, principal.user_id})


def redact_clinical_fields(document: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in document.items() if k not in CLINICAL_PATIENT_FIELDS}


async def record_access_denied(
    db: Any,
    principal: Any,
    *,
    action: str,
    target_id: str | None,
    reason: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": getattr(principal, "clinic_id", None),
        "actor_id": principal.user_id,
        "actor_role": principal.role,
        "action": action,
        "target_id": target_id,
        "result": "DENIED",
        "metadata": {"reason": reason, **(metadata or {})},
        "created_at": datetime.now(UTC),
    })

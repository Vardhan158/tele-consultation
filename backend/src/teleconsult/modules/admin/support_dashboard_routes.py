"""Platform Support Dashboard API routes.

Provides support agents and administrators with full operational oversight:
1. Live Operations Queue & Overview
2. Patient Support & Profiles
3. Doctor Assistance & Roster
4. Appointment Operations (Reschedule/Cancel)
5. Payment & Refund Triage
6. Video Consultation Diagnostics & Control
7. Support Ticket & Escalation Desk
"""
import asyncio
import hashlib
import os
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal
from teleconsult.kernel.authz.policy import Principal, get_principal
from teleconsult.kernel.mongodb.client import (
    cursor_to_list,
    find_one_with_projection,
    find_with_projection,
    mongo_database,
)
from teleconsult.kernel.timezone import (
    DEFAULT_CLINIC_TIMEZONE,
    get_safe_timezone,
    to_utc_datetime,
)
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.modules.patient_portal.appointment_access import appointment_times
from teleconsult.services import ai_assistance, outage_detector, support_sla, ticket_search
from teleconsult.services import knowledge_base as kb
from teleconsult.services import support_rbac as rbac
from teleconsult.services import support_workload as workload
from teleconsult.services import ticket_lifecycle as lifecycle
from teleconsult.services import video_diagnostics as video_diag
from teleconsult.services.appointment_lifecycle import (
    ACTIVE_BOOKING_STATUSES,
    cancel_appointment_core,
    reschedule_appointment_core,
)
from teleconsult.services.refund_workflow import (
    create_refund_request,
    decide_refund_request,
)

router = APIRouter(prefix="/api/v1/support-dashboard", tags=["platform-support"])


async def support_agent(request: Request) -> MongoPrincipal:
    cached = getattr(request.state, "_teleconsult_support_principal", None)
    if cached is not None:
        return cached
    settings = get_settings()
    if not settings.mongodb_enabled or not mongo_database.enabled:
        raise HTTPException(503, "MongoDB platform support is not enabled")
    raw = request.cookies.get("teleconsult_session")
    if not raw:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            raw = auth_header[7:].strip() or None
    if not raw:
        raise HTTPException(401, "Authentication required")
    db = mongo_database.database()
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    raw_token_hash = token_hash(raw)
    session = await find_one_with_projection(
        db["user_sessions"],
        {
            "token_hash": raw_token_hash,
            "revoked_at": {"$exists": False},
            "$or": [
                {"expires_at": {"$gt": now_dt}},
                {"expires_at": {"$gt": now_iso}},
                {"expires_at": {"$exists": False}},
            ],
        },
        projection={"_id": 0, "user_id": 1, "tenant_id": 1},
    )
    if not session:
        raise HTTPException(401, "Session expired or invalid")
    user = await find_one_with_projection(
        db["users"],
        {
            "tenant_id": session.get("tenant_id", settings.default_tenant_id),
            "$or": [{"id": session["user_id"]}, {"user_id": session["user_id"]}],
        },
        projection={
            "_id": 0,
            "id": 1,
            "tenant_id": 1,
            "role": 1,
            "clinic_id": 1,
            "department_ids": 1,
            "active": 1,
            "restricted_until": 1,
            "must_change_password": 1,
        },
    )
    if not user:
        raise HTTPException(401, "Session expired or invalid")
    if user.get("active") is False:
        raise HTTPException(403, "Account is deactivated")
    restricted_until = user.get("restricted_until")
    if restricted_until:
        if isinstance(restricted_until, str):
            try:
                restricted_until = datetime.fromisoformat(restricted_until.replace("Z", "+00:00"))
            except ValueError:
                restricted_until = None
        if restricted_until is not None:
            if getattr(restricted_until, "tzinfo", None) is None:
                restricted_until = restricted_until.replace(tzinfo=UTC)
            if restricted_until > now_dt:
                raise HTTPException(423, "Account temporarily restricted")
    if user.get("must_change_password"):
        raise HTTPException(403, "Password change required on first login before accessing Support Portal")
    if user.get("role") not in rbac.SUPPORT_PORTAL_ROLES:
        raise HTTPException(403, "Platform support access required")

    async def _touch_presence() -> None:
        try:
            await asyncio.gather(
                db["user_sessions"].update_one(
                    {"token_hash": raw_token_hash, "revoked_at": {"$exists": False}},
                    {"$set": {"last_seen_at": now_dt}, "$unset": {"disconnected_at": ""}},
                ),
                db["users"].update_one(
                    {"tenant_id": user["tenant_id"], "id": user["id"]},
                    {"$set": {"last_activity_at": now_dt}},
                ),
            )
        except Exception:
            pass

    async def _load_depts() -> list[dict[str, Any]]:
        if user.get("role") in rbac.SUPPORT_DESK_ROLES:
            return await rbac.active_departments_for_ids(db, user["tenant_id"], user.get("department_ids") or [])
        return []

    _, departments = await asyncio.gather(_touch_presence(), _load_depts())
    department_ids: tuple[str, ...] = ()
    modules: frozenset[str] = frozenset()
    if user.get("role") in rbac.SUPPORT_DESK_ROLES:
        # Resolved from MongoDB on every request: role/department changes apply
        # immediately to existing sessions without re-login.
        department_ids = tuple(d["id"] for d in departments)
        modules = frozenset(m for d in departments for m in d.get("modules", []))
    principal = MongoPrincipal(
        user_id=user["id"],
        tenant_id=user["tenant_id"],
        role=user["role"],
        clinic_id=user.get("clinic_id"),
        department_ids=department_ids,
        modules=modules,
    )
    request.state._teleconsult_support_principal = principal
    return principal


setattr(support_agent, "_is_authz", True)  # noqa: B010 - marker checked by architecture test


def support_module(module: str):
    """Dependency factory: support principal that may use a support-desk module."""

    async def _dependency(
        request: Request,
        principal: MongoPrincipal = Depends(support_agent),  # noqa: B008 - FastAPI idiom
    ) -> MongoPrincipal:
        if not rbac.has_module(principal, module):
            await rbac.record_access_denied(
                mongo_database.database(), principal,
                action="support.module.access_denied", target_id=module,
                reason="module_not_permitted_for_departments",
                metadata={"path": request.url.path},
            )
            raise HTTPException(403, f"Your support role or department does not permit access to {module}")
        return principal

    setattr(_dependency, "_is_authz", True)  # noqa: B010 - marker checked by architecture test
    return _dependency


SENSITIVE_FIELDS = {
    "password_hash", "mfa_secret", "mfa_recovery_codes", "mfa_recovery_code_hashes",
    "token_hash", "session_token", "verification_token_hash", "otp_code", "secret", "private_key"
}


def _clean(doc: dict[str, Any]) -> dict[str, Any]:
    if not doc:
        return {}
    doc.pop("_id", None)
    for field in SENSITIVE_FIELDS:
        doc.pop(field, None)
    for k, v in list(doc.items()):
        if hasattr(v, "isoformat"):
            doc[k] = v.isoformat()
    return doc


def _support_scope(principal: MongoPrincipal) -> dict[str, Any]:
    scope = {"tenant_id": principal.tenant_id}
    if principal.clinic_id:
        scope["clinic_id"] = principal.clinic_id
    return scope


def _scoped_query(principal: MongoPrincipal, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    clauses: list[dict[str, Any]] = [{"tenant_id": principal.tenant_id}]
    if principal.clinic_id:
        clauses.append({
            "$or": [
                {"clinic_id": principal.clinic_id},
                {"clinic_id": None},
                {"clinic_id": {"$exists": False}},
            ]
        })
    if extra:
        clauses.append(extra)
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


def _clinic_accessible(record: dict[str, Any] | None, principal: MongoPrincipal) -> bool:
    if not record:
        return False
    if str(record.get("tenant_id") or "") != str(principal.tenant_id):
        return False
    rec_clinic = record.get("clinic_id")
    if principal.clinic_id and rec_clinic and str(rec_clinic) != str(principal.clinic_id):
        return False
    return True


async def _get_scoped_ticket(db: Any, principal: MongoPrincipal, ticket_id: str) -> dict[str, Any]:
    """Load a ticket the principal may act on (tenant, clinic, department and assignment scope)."""
    ticket = await db["support_tickets"].find_one({"tenant_id": principal.tenant_id, "id": ticket_id})
    if not _clinic_accessible(ticket, principal):
        raise HTTPException(404, "Support ticket not found")
    if not await rbac.ticket_in_scope(db, principal, ticket_id):
        await rbac.record_access_denied(
            db, principal, action="support_ticket.access_denied", target_id=ticket_id,
            reason="outside_department_or_assignment",
        )
        raise HTTPException(404, "Support ticket not found")
    return ticket


def _build_tenant_query(principal: MongoPrincipal) -> dict[str, Any]:
    settings = get_settings()
    default_tenants = {str(settings.default_tenant_id), "1", "default"}
    if str(principal.tenant_id) in default_tenants:
        tenant_clause: dict[str, Any] = {
            "$or": [
                {"tenant_id": {"$in": list(default_tenants)}},
                {"tenant_id": {"$exists": False}},
            ]
        }
    else:
        tenant_clause = {"tenant_id": principal.tenant_id}
    if principal.clinic_id:
        return {
            "$and": [
                tenant_clause,
                {
                    "$or": [
                        {"clinic_id": principal.clinic_id},
                        {"clinic_id": None},
                        {"clinic_id": {"$exists": False}},
                    ]
                },
            ]
        }
    return tenant_clause


def compute_resource_category(action: str) -> str:
    act = str(action or "").lower()
    if "escalation" in act:
        return "escalation"
    if "ticket" in act:
        return "ticket"
    if "account" in act or "auth" in act:
        return "account"
    if "booking" in act or "appointment" in act:
        return "booking"
    if "payment" in act or "refund" in act:
        return "payment"
    if "video" in act or "consultation" in act:
        return "video_session"
    return "general"


def compute_event_result(log: dict[str, Any]) -> str:
    res = str(log.get("result") or "").strip().upper()
    act = str(log.get("action") or "").lower()
    if res in {"FAILED", "DENIED", "FAIL", "ERROR"}:
        return "Failed"
    if "failed" in act or "denied" in act or "error" in act or "rejected" in act:
        return "Failed"
    if res in {"SUCCESS", "OK", "PASSED"}:
        return "Success"
    return log.get("result") or "Success"


async def resolve_actor_name(db: Any, tenant_id: str, actor_id: str | None) -> str:
    if not actor_id or actor_id in {"system", "Unassigned", "—"}:
        return actor_id or "System"
    if len(actor_id) < 20 and not actor_id.startswith("0000") and "-" not in actor_id:
        return actor_id
    try:
        user = await db["users"].find_one({"$or": [{"id": actor_id}, {"user_id": actor_id}]})
        if user:
            return user.get("full_name") or user.get("name") or user.get("email") or actor_id
    except Exception:
        pass
    return actor_id


async def resolve_patient_name(db: Any, tenant_id: str, patient_id: str | None) -> str:
    if not patient_id:
        return "Patient"
    if len(patient_id) < 20 and not patient_id.startswith(("0000", "usr-", "pat-")) and "-" not in patient_id:
        return patient_id
    try:
        patient_doc = await db["patients"].find_one({"$or": [{"id": patient_id}, {"user_id": patient_id}]})
        if patient_doc and patient_doc.get("full_name"):
            return patient_doc["full_name"]
        user_doc = await db["users"].find_one({"$or": [{"id": patient_id}, {"user_id": patient_id}]})
        if user_doc and user_doc.get("full_name"):
            return user_doc["full_name"]
        if user_doc and user_doc.get("email"):
            return user_doc["email"]
    except Exception:
        pass
    return f"Patient ({patient_id[:8]})"


async def resolve_doctor_name(db: Any, tenant_id: str, doctor_id: str | None) -> str:
    if not doctor_id:
        return "Doctor"
    if len(doctor_id) < 20 and not doctor_id.startswith(("0000", "usr-", "doc-")) and "-" not in doctor_id:
        return doctor_id
    try:
        doctor_doc = await db["doctors"].find_one({"$or": [{"id": doctor_id}, {"user_id": doctor_id}]})
        if doctor_doc and doctor_doc.get("full_name"):
            name = doctor_doc["full_name"]
            return name if name.startswith("Dr.") else f"Dr. {name}"
        user_doc = await db["users"].find_one({"$or": [{"id": doctor_id}, {"user_id": doctor_id}]})
        if user_doc and user_doc.get("full_name"):
            name = user_doc["full_name"]
            return name if name.startswith("Dr.") else f"Dr. {name}"
        if user_doc and user_doc.get("email"):
            return user_doc["email"]
    except Exception:
        pass
    return f"Doctor ({doctor_id[:8]})"


class TicketCreate(BaseModel):
    subject: str = Field(min_length=3, max_length=150)
    description: str = Field(min_length=5, max_length=5000)
    category: str = Field(default="general", max_length=50)  # billing, technical, appointment, account_access, clinical, general
    priority: str = Field(default="medium", max_length=20)   # low, medium, high, urgent, critical
    requester_id: str | None = None
    requester_name: str | None = None
    requester_email: str | None = None
    requester_role: str | None = Field(default="patient", max_length=30)  # patient, doctor, clinic_admin, other
    patient_id: str | None = None
    doctor_id: str | None = None
    appointment_id: str | None = None
    related_record_id: str | None = None
    reporter_name: str | None = None
    reporter_email: str | None = None
    user_type: str | None = Field(default="patient", max_length=30)  # patient, doctor, clinic_admin, other


class TicketUpdate(BaseModel):
    status: str | None = Field(
        default=None,
        pattern="^(NEW|OPEN|IN_PROGRESS|WAITING_FOR_USER|WAITING_FOR_INTERNAL_TEAM|ESCALATED|RESOLVED|CLOSED|REOPENED|new|open|in_progress|waiting_for_user|waiting_for_internal_team|escalated|resolved|closed|reopened)$",
    )
    priority: str | None = Field(default=None, max_length=20)
    assigned_to: str | None = None
    department_id: str | None = Field(default=None, max_length=64)  # department transfer (supervisor/admin)
    escalated_to: str | None = None                          # Engineering, Billing Operations, Clinical Lead, System Admin
    note: str | None = Field(default=None, max_length=1000)
    resolution_summary: str | None = Field(default=None, max_length=2000)
    reason: str | None = Field(default=None, max_length=1000)
    expected_version: int | None = Field(default=None, ge=1)


def _enrich_ticket_response(res: dict[str, Any], principal: MongoPrincipal) -> dict[str, Any]:
    res.update(
        lifecycle.serialize_lifecycle_fields(
            res,
            actor_category=lifecycle.actor_category_for_principal(principal),
        )
    )
    res["sla"] = ticket_sla_info(res)
    return res


class SLAConfigUpdate(BaseModel):
    critical_hours: float = Field(default=2.0, ge=0.25, le=72.0)
    high_hours: float = Field(default=4.0, ge=0.5, le=168.0)
    medium_hours: float = Field(default=12.0, ge=1.0, le=336.0)
    low_hours: float = Field(default=24.0, ge=2.0, le=720.0)


def auto_triage_ticket(category: str, subject: str, description: str, current_priority: str = "medium") -> tuple[str, str]:
    text = f"{subject} {description}".lower()
    cat = category
    prio = current_priority

    if any(k in text for k in ["payment", "refund", "charged", "receipt", "transaction", "billing", "money", "failed payment"]):
        cat = "billing"
        prio = "high" if prio != "urgent" else "urgent"
    elif any(k in text for k in ["video", "webrtc", "camera", "microphone", "mic", "cannot join", "call dropped", "black screen", "audio"]):
        cat = "technical"
        prio = "urgent"
    elif any(k in text for k in ["login", "password", "blocked", "account", "unauthorized", "verify", "access"]):
        cat = "account_access"
        prio = "high"
    elif any(k in text for k in ["doctor", "prescription", "medicine", "dosage", "clinical", "summary"]):
        cat = "clinical"

    return cat, prio


def calculate_sla_due_at(created_at: datetime, priority: str) -> datetime:
    hours_map = {"urgent": 1.0, "high": 2.0, "medium": 4.0, "low": 8.0}
    hours = hours_map.get(priority.lower(), 4.0)
    return support_sla.calculate_sla_deadline_with_schedule(created_at, hours, support_sla.DEFAULT_SLA_CONFIG)


def _as_utc_datetime(value: Any, *, fallback: datetime | None = None) -> datetime:
    """Normalize Mongo BSON and legacy ISO timestamps to aware UTC datetimes."""
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            parsed = fallback or datetime.now(UTC)
    elif isinstance(value, datetime):
        parsed = value
    else:
        parsed = fallback or datetime.now(UTC)

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def get_sla_info(
    created_at_val: Any,
    priority: str,
    status: str,
    *,
    resolved_at_val: Any = None,
    due_at_val: Any = None,
    sla_priority: str | None = None,
) -> dict[str, Any]:
    norm_prio = str(sla_priority or priority or "medium").lower()
    ticket_mock = {
        "created_at": created_at_val,
        "priority": norm_prio,
        "sla_priority": norm_prio,
        "status": status,
        "resolved_at": resolved_at_val,
        "sla_due_at": due_at_val,
        "resolution_due_at": due_at_val,
    }
    config = {**support_sla.DEFAULT_SLA_CONFIG, "is_configured": True}
    res = support_sla.calculate_ticket_sla_info(ticket_mock, config=config)
    if res["status"] == "within_sla":
        res["status"] = "on_track"
    elif res["status"] == "completed":
        res["status"] = "met"
    elif res["status"] == "completed_breached":
        res["status"] = "breached"
    elif res["status"] == "at_risk":
        res["status"] = "near_breach"
    return res


def ticket_sla_info(ticket: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
    return support_sla.calculate_ticket_sla_info(ticket, config=config)


async def preserve_ticket_sla_deadline(db: Any, ticket: dict[str, Any]) -> None:
    """Backfill legacy tickets once so later status/priority changes cannot move the SLA."""
    if ticket.get("sla_due_at"):
        return
    ticket_id = ticket.get("id") or ticket.get("ticket_id")
    tenant_id = ticket.get("tenant_id")
    if not ticket_id or not tenant_id:
        return

    original_priority = str(ticket.get("sla_priority") or ticket.get("priority") or "medium").lower()
    created_at = _as_utc_datetime(ticket.get("created_at"))
    due_at = calculate_sla_due_at(created_at, original_priority)
    await db["support_tickets"].update_one(
        {
            "tenant_id": tenant_id,
            "id": ticket_id,
            "$or": [
                {"sla_due_at": {"$exists": False}},
                {"sla_due_at": None},
                {"sla_due_at": ""},
            ],
        },
        {"$set": {"sla_due_at": due_at, "sla_priority": original_priority}},
    )
    ticket["sla_due_at"] = due_at
    ticket["sla_priority"] = original_priority


class AppointmentSupportAction(BaseModel):
    action: str = Field(pattern="^(reschedule|cancel)$")
    starts_at: str | None = None
    slot_id: str | None = None
    reason: str = Field(min_length=3, max_length=500)
    ticket_id: str | None = Field(default=None, max_length=100)
    idempotency_key: str | None = Field(default=None, max_length=200)
    override_policy: bool = False


async def _apply_support_appointment_lifecycle(
    *,
    appointment_id: str,
    action: str,
    starts_at: str | None,
    slot_id: str | None,
    reason: str,
    ticket_id: str | None,
    idempotency_key: str | None,
    override_policy: bool = False,
    principal: MongoPrincipal,
) -> dict[str, Any]:
    if not ticket_id or not ticket_id.strip():
        raise HTTPException(422, "ticket_id is required for support appointment changes")
    db = mongo_database.database()
    common = {
        "db": db,
        "client": mongo_database.client,
        "tenant_id": str(principal.tenant_id),
        "clinic_id": principal.clinic_id,
        "appointment_id": appointment_id,
        "actor_id": str(principal.user_id),
        "actor_role": str(principal.role),
        "reason": reason,
        "ticket_id": ticket_id,
        "idempotency_key": idempotency_key,
        "override_policy": override_policy,
        "audit_action": {
            "cancel": "support.appointment.cancelled",
            "reschedule": "support.appointment.rescheduled",
        }[action],
    }
    if action == "reschedule":
        if not starts_at and not slot_id:
            raise HTTPException(422, "starts_at or slot_id is required for rescheduling")
        result = await reschedule_appointment_core(
            **common,
            starts_at=starts_at,
            slot_id=slot_id,
            require_available_slot_when_configured=True,
        )
    else:
        result = await cancel_appointment_core(**common)
    return {
        "status": "success",
        "action": action,
        "appointment_id": result["appointment_id"],
        "starts_at": result["starts_at"].isoformat(),
        "ends_at": result["ends_at"].isoformat(),
        "slot_id": result.get("replacement_slot_id") if action == "reschedule" else result.get("released_slot_id"),
        "appointment_status": result["status"],
        "timezone": result["clinic_timezone"],
    }


class PaymentRefundRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    amount_paise: int | None = Field(default=None, gt=0)


async def refund_viewer(principal: Principal = Depends(get_principal)) -> Principal:
    allowed_roles = {
        "support",
        "clinic_admin",
        "admin",
        "support_supervisor",
        "refund_supervisor",
        "supervisor",
        "finance",
    }
    if not principal.roles.intersection(allowed_roles):
        raise HTTPException(403, "Refund request access required")
    return principal


async def refund_approver(principal: Principal = Depends(get_principal)) -> Principal:
    approver_roles = {"refund_supervisor", "supervisor", "finance"}
    if not principal.roles.intersection(approver_roles) or "refund:approve" not in principal.permissions:
        raise HTTPException(403, "Supervisor or Finance approval permission required")
    return principal


# Configurable SLA Endpoint (PRD Section 12.1)
@router.get("/sla-config")
async def get_sla_config(principal: MongoPrincipal = Depends(support_agent)) -> dict[str, Any]:
    db = mongo_database.database()
    config = await support_sla.get_tenant_sla_config(db, principal.tenant_id)
    return _clean(config)


@router.patch("/sla-config")
async def update_sla_config(
    payload: support_sla.SLAConfigUpdate,
    principal: MongoPrincipal = Depends(support_agent),
) -> dict[str, Any]:
    db = mongo_database.database()
    if not rbac.is_staff_admin(principal):
        await rbac.record_access_denied(
            db, principal, action="support.sla_config.update_denied", target_id="sla_config",
            reason="administrator_required",
        )
        raise HTTPException(403, "Only administrators can change tenant SLA configuration")
    doc = await support_sla.update_tenant_sla_config(db, principal.tenant_id, payload, principal.user_id)
    return _clean(doc)


@router.get("/sla-performance")
async def get_sla_performance(principal: MongoPrincipal = Depends(support_agent)) -> dict[str, Any]:
    db = mongo_database.database()
    caps = rbac.capabilities(principal)
    if not caps.get("can_manage_sla") and not rbac.is_supervisor(principal) and not rbac.is_staff_admin(principal):
        raise HTTPException(403, "Only supervisors and administrators can view SLA performance metrics")
    return await support_sla.get_department_sla_performance(db, principal.tenant_id, principal)


@router.post("/sla/evaluate")
async def evaluate_sla_tick(principal: MongoPrincipal = Depends(support_agent)) -> dict[str, Any]:
    db = mongo_database.database()
    return await support_sla.evaluate_tenant_ticket_slas(db, principal.tenant_id)


# Secure Attachment Upload & Download (PRD Section 12.2)
#
# Attachments are protected by strict content validation, private storage and
# safe download headers. Malware scanning is NOT performed: new attachments are
# recorded with ``scan_status="not_scanned"`` and are never described as
# malware-free. Scanning is a documented future enhancement
# (docs/security/support-attachments.md).
PRIVATE_TICKET_ATTACHMENT_ROOT = (
    Path(__file__).resolve().parents[4] / "private_storage" / "support_ticket_attachments"
)
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
ATTACHMENT_TYPES_BY_EXTENSION = {
    ".pdf": ("application/pdf",),
    ".png": ("image/png",),
    ".jpg": ("image/jpeg",),
    ".jpeg": ("image/jpeg",),
    ".webp": ("image/webp",),
    ".txt": ("text/plain",),
}
ALLOWED_ATTACHMENT_MIME_TYPES = frozenset(
    mime_type
    for mime_types in ATTACHMENT_TYPES_BY_EXTENSION.values()
    for mime_type in mime_types
)
# Extensions that are executable, scriptable or renderable as active content.
# They are rejected anywhere in the filename (e.g. ``invoice.exe.pdf``).
BLOCKED_ATTACHMENT_EXTENSIONS = frozenset({
    ".app", ".apk", ".appx", ".bat", ".bin", ".cmd", ".com", ".cpl", ".dll",
    ".dmg", ".deb", ".elf", ".exe", ".gadget", ".hta", ".htm", ".html", ".inf",
    ".ins", ".iso", ".jar", ".js", ".jse", ".ksh", ".lnk", ".mht", ".mhtml",
    ".msc", ".msi", ".msix", ".msp", ".mst", ".pif", ".php", ".pl", ".ps1",
    ".ps2", ".psm1", ".py", ".pyc", ".rb", ".reg", ".rpm", ".scf", ".scr",
    ".sct", ".sh", ".bash", ".so", ".svg", ".url", ".vb", ".vbe", ".vbs",
    ".ws", ".wsc", ".wsf", ".wsh", ".xhtml", ".xml", ".xsl", ".dylib",
})
# Leading bytes of executable, script and container formats.
EXECUTABLE_SIGNATURES = (
    b"MZ",                    # Windows PE / DOS executable
    b"\x7fELF",               # Linux ELF
    b"\xfe\xed\xfa\xce",      # Mach-O 32-bit
    b"\xfe\xed\xfa\xcf",      # Mach-O 64-bit
    b"\xce\xfa\xed\xfe",      # Mach-O 32-bit (reversed)
    b"\xcf\xfa\xed\xfe",      # Mach-O 64-bit (reversed)
    b"\xca\xfe\xba\xbe",      # Mach-O universal / Java class
    b"#!",                    # Script with interpreter line
    b"PK\x03\x04",            # ZIP container (JAR, APK, Office macros)
    b"\xd0\xcf\x11\xe0",      # OLE compound file (legacy Office, MSI)
    b"dex\n",                 # Android DEX
)
# PDF name objects that trigger scripts, launch programs or embed payloads.
PDF_ACTIVE_CONTENT_NAMES = frozenset({
    b"/javascript", b"/js", b"/launch", b"/embeddedfile", b"/embeddedfiles",
    b"/richmedia", b"/xfa",
})
_PDF_NAME_TOKEN = re.compile(rb"/[A-Za-z0-9#]+")
_PDF_HEX_ESCAPE = re.compile(rb"#([0-9A-Fa-f]{2})")
ATTACHMENT_VALIDATION_CHECKS = (
    "size_limit_10mb",
    "filename_sanitized",
    "blocked_extension",
    "extension_allowlist",
    "mime_type_match",
    "executable_signature",
    "magic_bytes",
    "content_structure",
)
ATTACHMENT_SCAN_STATUS_NOT_SCANNED = "not_scanned"
VALIDATED_STORAGE_DIR = "validated"
LEGACY_SCANNED_STORAGE_DIR = "clean"
ATTACHMENT_DOWNLOAD_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox; frame-ancestors 'none'",
    "X-Frame-Options": "DENY",
    "Cache-Control": "private, no-store, max-age=0",
    "Pragma": "no-cache",
    "X-Download-Options": "noopen",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
}


class AttachmentValidationError(ValueError):
    def __init__(self, detail: str, reason: str, status_code: int = 415) -> None:
        super().__init__(detail)
        self.reason = reason
        self.status_code = status_code


def _sanitize_attachment_filename(raw_filename: str) -> str:
    """Return a safe display filename or raise; the name never reaches disk."""
    filename = unicodedata.normalize("NFC", raw_filename or "").strip()
    if (
        not filename
        or len(filename) > 255
        or filename in {".", ".."}
        or filename.startswith(".")
        or filename.endswith((".", " "))
        or any(char in filename for char in '/\\:*?"<>|')
        # Control, format (e.g. right-to-left override), surrogate, private-use
        # and unassigned characters can disguise the real extension.
        or any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Co", "Cn"} for char in filename)
        or not Path(filename).stem
    ):
        raise AttachmentValidationError("Invalid attachment filename.", "invalid_filename", 400)
    return filename


def _pdf_has_active_content(content: bytes) -> bool:
    """Best-effort detection of PDF active content in uncompressed name objects.

    This is structural validation, not malware scanning: names hidden inside
    compressed object streams are not inspected.
    """
    for token in _PDF_NAME_TOKEN.findall(content):
        name = _PDF_HEX_ESCAPE.sub(lambda match: bytes([int(match.group(1), 16)]), token)
        if name.lower() in PDF_ACTIVE_CONTENT_NAMES:
            return True
    return False


def _validate_ticket_attachment(filename: str, content_type: str, content: bytes) -> str:
    filename = _sanitize_attachment_filename(filename)
    if not content:
        raise AttachmentValidationError("Attachment must not be empty.", "empty_file", 422)

    suffixes = [suffix.lower() for suffix in Path(filename).suffixes]
    if any(suffix in BLOCKED_ATTACHMENT_EXTENSIONS for suffix in suffixes):
        raise AttachmentValidationError(
            "Executable or script files are not allowed.",
            "executable_file_rejected",
        )

    extension = Path(filename).suffix.lower()
    allowed_mime_types = ATTACHMENT_TYPES_BY_EXTENSION.get(extension)
    supplied_mime_type = content_type.split(";", 1)[0].strip().lower()
    if not allowed_mime_types or supplied_mime_type not in allowed_mime_types:
        raise AttachmentValidationError(
            "File extension and MIME type must match an allowed attachment format "
            "(PDF, PNG, JPEG, WEBP or plain text).",
            "mime_extension_mismatch",
        )

    if content.startswith(EXECUTABLE_SIGNATURES):
        raise AttachmentValidationError(
            "Executable or script content is not allowed.",
            "executable_content_rejected",
            422,
        )

    signatures = {
        ".pdf": content.startswith(b"%PDF-"),
        ".png": content.startswith(b"\x89PNG\r\n\x1a\n"),
        ".jpg": content.startswith(b"\xff\xd8\xff"),
        ".jpeg": content.startswith(b"\xff\xd8\xff"),
        ".webp": len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP",
    }
    if extension in signatures and not signatures[extension]:
        raise AttachmentValidationError(
            "File contents do not match the declared file type.",
            "magic_bytes_mismatch",
            422,
        )

    if extension == ".pdf" and _pdf_has_active_content(content):
        raise AttachmentValidationError(
            "PDF files containing scripts, launch actions or embedded files are not allowed.",
            "pdf_active_content_rejected",
            422,
        )

    if extension == ".txt":
        try:
            decoded = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise AttachmentValidationError(
                "Text attachments must use UTF-8 encoding.",
                "invalid_text_encoding",
                422,
            ) from exc
        if any(ord(char) < 32 and char not in "\r\n\t" for char in decoded):
            raise AttachmentValidationError(
                "Binary content is not allowed in text attachments.",
                "binary_text_content",
                422,
            )

    return allowed_mime_types[0]


async def _record_attachment_event(
    db: Any,
    principal: MongoPrincipal,
    ticket_id: str,
    action: str,
    metadata: dict[str, Any],
) -> None:
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "actor_role": principal.role,
        "action": action,
        "target_type": "support_ticket",
        "target_id": ticket_id,
        "metadata": metadata,
        "created_at": datetime.now(UTC),
    })


def _ticket_attachment_query(ticket_id: str, principal: MongoPrincipal) -> dict[str, Any]:
    query: dict[str, Any] = {"tenant_id": principal.tenant_id, "id": ticket_id}
    if principal.clinic_id:
        query["clinic_id"] = principal.clinic_id
    return query


async def _get_attachment_ticket(
    db: Any,
    ticket_id: str,
    principal: MongoPrincipal,
) -> dict[str, Any]:
    ticket = await db["support_tickets"].find_one(_ticket_attachment_query(ticket_id, principal))
    if not _clinic_accessible(ticket, principal) or (
        principal.clinic_id
        and str(ticket.get("clinic_id") or "") != str(principal.clinic_id)
    ) or not await rbac.ticket_in_scope(db, principal, ticket_id):
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_access_denied",
            {"reason": "ticket_not_accessible"},
        )
        raise HTTPException(404, "Support ticket not found")
    return ticket


def _attachment_storage_paths(attachment_id: str, extension: str) -> tuple[Path, Path, str]:
    root = PRIVATE_TICKET_ATTACHMENT_ROOT.resolve()
    staging_dir = root / "staging"
    validated_dir = root / VALIDATED_STORAGE_DIR
    staging_dir.mkdir(parents=True, exist_ok=True)
    validated_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        root.chmod(0o700)
        staging_dir.chmod(0o700)
        validated_dir.chmod(0o700)
    staging_path = (staging_dir / f"{attachment_id}.upload").resolve()
    final_path = (validated_dir / f"{attachment_id}{extension}").resolve()
    if root not in staging_path.parents or root not in final_path.parents:
        raise OSError("Attachment storage path is outside the private storage root")
    return staging_path, final_path, f"{VALIDATED_STORAGE_DIR}/{attachment_id}{extension}"


def _resolve_private_attachment(storage_key: Any, allowed_dirs: set[str]) -> Path | None:
    if not isinstance(storage_key, str) or "\\" in storage_key:
        return None
    parts = storage_key.split("/")
    if len(parts) != 2 or parts[0] not in allowed_dirs or parts[1] in {"", ".", ".."}:
        return None
    root = PRIVATE_TICKET_ATTACHMENT_ROOT.resolve()
    path = (root / parts[0] / parts[1]).resolve()
    if root not in path.parents or not path.is_file():
        return None
    return path


def _attachment_release_directory(attachment: dict[str, Any]) -> str | None:
    """Return the storage directory a downloadable attachment may be served from.

    Only two kinds of records are released:
    * attachments accepted by the current validation pipeline, and
    * attachments that previously received a genuine clean verdict from a scanner.
    Legacy inline (``data_b64``), quarantined, unscanned or deleted records stay
    unavailable; nothing here promotes them.
    """
    if (
        attachment.get("status") == "deleted"
        or attachment.get("deleted_at")
        or attachment.get("scan_status") == "deleted"
    ):
        return None
    if attachment.get("status") == "available" and attachment.get("validation_status") == "passed":
        return VALIDATED_STORAGE_DIR
    if (
        attachment.get("scan_status") == "clean"
        and attachment.get("scan_engine")
        and attachment.get("scanned_at")
    ):
        return LEGACY_SCANNED_STORAGE_DIR
    return None


def _ascii_download_filename(filename: str) -> str:
    fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", filename).strip(" .") or "attachment"
    return fallback[:150]


@router.post("/tickets/{ticket_id}/attachments")
async def upload_ticket_attachment(
    ticket_id: str,
    file: UploadFile = File(...),
    principal: MongoPrincipal = Depends(support_agent),
) -> dict[str, Any]:
    db = mongo_database.database()
    ticket = await _get_attachment_ticket(db, ticket_id, principal)
    raw_filename = file.filename or ""
    content = await file.read(MAX_ATTACHMENT_BYTES + 1)
    if len(content) > MAX_ATTACHMENT_BYTES:
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_rejected",
            {"filename": raw_filename[:255], "reason": "size_limit_exceeded"},
        )
        raise HTTPException(413, "Attachment exceeds maximum size limit of 10 MB.")
    try:
        content_type = _validate_ticket_attachment(
            raw_filename,
            file.content_type or "",
            content,
        )
    except AttachmentValidationError as exc:
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_rejected",
            {"filename": raw_filename[:255], "reason": exc.reason},
        )
        raise HTTPException(exc.status_code, str(exc)) from exc

    filename = _sanitize_attachment_filename(raw_filename)
    attachment_id = str(uuid4())
    now = datetime.now(UTC)
    extension = Path(filename).suffix.lower()
    sha256 = hashlib.sha256(content).hexdigest()
    staging_path: Path | None = None
    try:
        staging_path, final_path, storage_key = _attachment_storage_paths(
            attachment_id,
            extension,
        )
        with staging_path.open("xb") as staging_file:
            staging_file.write(content)
            staging_file.flush()
            os.fsync(staging_file.fileno())
        if os.name != "nt":
            staging_path.chmod(0o600)
        staging_path.replace(final_path)
    except OSError as exc:
        if staging_path is not None:
            staging_path.unlink(missing_ok=True)
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_rejected",
            {"filename": filename, "reason": "private_storage_unavailable"},
        )
        raise HTTPException(500, "Attachment could not be stored securely.") from exc

    attachment_doc = {
        "id": attachment_id,
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id or ticket.get("clinic_id"),
        "ticket_id": ticket_id,
        "filename": filename,
        "content_type": content_type,
        "size": len(content),
        "storage_key": storage_key,
        "sha256": sha256,
        "status": "available",
        "validation_status": "passed",
        "validation_checks": list(ATTACHMENT_VALIDATION_CHECKS),
        "validated_at": now,
        "scan_status": ATTACHMENT_SCAN_STATUS_NOT_SCANNED,
        "uploaded_by": principal.user_id,
        "created_at": now,
    }

    attachment_summary = {
        "id": attachment_id,
        "filename": filename,
        "size": len(content),
        "content_type": content_type,
        "created_at": now.isoformat(),
        "validation_status": "passed",
        "scan_status": ATTACHMENT_SCAN_STATUS_NOT_SCANNED,
    }

    try:
        await db["ticket_attachments"].insert_one(attachment_doc)
        update_result = await db["support_tickets"].update_one(
            _ticket_attachment_query(ticket_id, principal),
            {"$push": {"attachments": attachment_summary}, "$set": {"updated_at": now}},
        )
        if update_result.matched_count != 1:
            raise HTTPException(404, "Support ticket not found")
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_uploaded",
            {
                "attachment_id": attachment_id,
                "filename": filename,
                "size": len(content),
                "content_type": content_type,
                "sha256": sha256,
                "validation_status": "passed",
                "validation_checks": list(ATTACHMENT_VALIDATION_CHECKS),
                "scan_status": ATTACHMENT_SCAN_STATUS_NOT_SCANNED,
            },
        )
    except Exception:
        try:
            await db["support_tickets"].update_one(
                _ticket_attachment_query(ticket_id, principal),
                {"$pull": {"attachments": {"id": attachment_id}}},
            )
        finally:
            try:
                await db["ticket_attachments"].delete_one({
                    "tenant_id": principal.tenant_id,
                    "ticket_id": ticket_id,
                    "id": attachment_id,
                })
            finally:
                final_path.unlink(missing_ok=True)
        raise

    return attachment_summary


@router.get("/tickets/{ticket_id}/attachments/{attachment_id}")
async def download_ticket_attachment(
    ticket_id: str,
    attachment_id: str,
    principal: MongoPrincipal = Depends(support_agent),
):
    db = mongo_database.database()
    await _get_attachment_ticket(db, ticket_id, principal)
    att = await db["ticket_attachments"].find_one({"tenant_id": principal.tenant_id, "ticket_id": ticket_id, "id": attachment_id})
    if not att:
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_access_denied",
            {"attachment_id": attachment_id, "reason": "attachment_not_found"},
        )
        raise HTTPException(404, "Attachment file not found")
    release_dir = _attachment_release_directory(att)
    if release_dir is None:
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_access_denied",
            {"attachment_id": attachment_id, "reason": "attachment_not_released"},
        )
        raise HTTPException(
            410,
            "This attachment is unavailable pending security review. Please re-upload the file.",
        )

    attachment_path = _resolve_private_attachment(att.get("storage_key"), {release_dir})
    if not attachment_path or att.get("content_type") not in ALLOWED_ATTACHMENT_MIME_TYPES:
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_access_denied",
            {"attachment_id": attachment_id, "reason": "private_file_missing"},
        )
        raise HTTPException(404, "Attachment file not found")
    try:
        binary_data = attachment_path.read_bytes()
    except OSError as exc:
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_access_denied",
            {"attachment_id": attachment_id, "reason": "private_file_unreadable"},
        )
        raise HTTPException(404, "Attachment file not found") from exc
    if hashlib.sha256(binary_data).hexdigest() != att.get("sha256"):
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_access_denied",
            {"attachment_id": attachment_id, "reason": "file_integrity_check_failed"},
        )
        raise HTTPException(404, "Attachment file integrity check failed")

    try:
        filename = _sanitize_attachment_filename(str(att.get("filename") or ""))
    except AttachmentValidationError:
        filename = f"attachment{Path(attachment_path.name).suffix}"
    await _record_attachment_event(
        db,
        principal,
        ticket_id,
        "support_ticket.attachment_downloaded",
        {
            "attachment_id": attachment_id,
            "filename": filename,
            "sha256": att.get("sha256"),
            "scan_status": att.get("scan_status"),
        },
    )
    media_type = att["content_type"]
    if media_type == "text/plain":
        media_type = "text/plain; charset=utf-8"
    return Response(
        content=binary_data,
        media_type=media_type,
        headers={
            **ATTACHMENT_DOWNLOAD_SECURITY_HEADERS,
            "Content-Disposition": (
                f'attachment; filename="{_ascii_download_filename(filename)}"; '
                f"filename*=UTF-8''{quote(filename)}"
            ),
        },
    )


@router.delete("/tickets/{ticket_id}/attachments/{attachment_id}", status_code=204)
async def delete_ticket_attachment(
    ticket_id: str,
    attachment_id: str,
    principal: MongoPrincipal = Depends(support_agent),
) -> Response:
    db = mongo_database.database()
    await _get_attachment_ticket(db, ticket_id, principal)
    attachment_query = {
        "tenant_id": principal.tenant_id,
        "ticket_id": ticket_id,
        "id": attachment_id,
        "status": {"$ne": "deleted"},
        "deleted_at": {"$exists": False},
    }
    attachment = await db["ticket_attachments"].find_one(attachment_query)
    if not attachment:
        await _record_attachment_event(
            db,
            principal,
            ticket_id,
            "support_ticket.attachment_access_denied",
            {"attachment_id": attachment_id, "reason": "attachment_not_available"},
        )
        raise HTTPException(404, "Attachment file not found")

    now = datetime.now(UTC)
    delete_result = await db["ticket_attachments"].update_one(
        attachment_query,
        {
            "$set": {
                "status": "deleted",
                "deleted_at": now,
                "deleted_by": principal.user_id,
            },
            "$unset": {"data_b64": ""},
        },
    )
    if delete_result.matched_count != 1:
        raise HTTPException(404, "Attachment file not found")
    await db["support_tickets"].update_one(
        _ticket_attachment_query(ticket_id, principal),
        {"$pull": {"attachments": {"id": attachment_id}}, "$set": {"updated_at": now}},
    )

    attachment_path = _resolve_private_attachment(
        attachment.get("storage_key"),
        {VALIDATED_STORAGE_DIR, LEGACY_SCANNED_STORAGE_DIR},
    )
    if attachment_path:
        try:
            attachment_path.unlink(missing_ok=True)
        except OSError as exc:
            await _record_attachment_event(
                db,
                principal,
                ticket_id,
                "support_ticket.attachment_deletion_failed",
                {"attachment_id": attachment_id},
            )
            raise HTTPException(500, "Attachment was removed from the ticket but private cleanup failed.") from exc

    await _record_attachment_event(
        db,
        principal,
        ticket_id,
        "support_ticket.attachment_deleted",
        {"attachment_id": attachment_id, "filename": attachment.get("filename")},
    )
    return Response(status_code=204)


# ============================================================================
# Screen 1: Live Operations & Overview
# ============================================================================

@router.get("/overview")
async def support_overview(principal: MongoPrincipal = Depends(support_agent)) -> dict[str, Any]:
    db = mongo_database.database()
    try:
        scope_clause, departments_list, visible_actors = await asyncio.gather(
            rbac.ticket_scope_clause(db, principal),
            rbac.list_departments(db, principal.tenant_id, principal.clinic_id),
            rbac.team_member_ids(db, principal),
        )
        tenant_scope = rbac.merge_scope(_build_tenant_query(principal), scope_clause)
        now_dt = datetime.now(UTC)
        today = now_dt.isoformat()[:10]
        start_of_today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        departments_by_id = {d["id"]: d for d in departments_list}
        department_summary: dict[str, int] = {}

        active_statuses = {"OPEN", "NEW", "IN_PROGRESS", "WAITING_FOR_USER", "WAITING_FOR_INTERNAL_TEAM", "ESCALATED", "REOPENED"}
        queue_statuses = sorted(active_statuses | {status.lower() for status in active_statuses})
        kpi_projection = {
            "_id": 0,
            "id": 1,
            "ticket_id": 1,
            "tenant_id": 1,
            "status": 1,
            "priority": 1,
            "sla_priority": 1,
            "sla_due_at": 1,
            "resolution_due_at": 1,
            "first_response_due_at": 1,
            "sla_paused": 1,
            "sla_breached": 1,
            "created_at": 1,
            "updated_at": 1,
            "resolved_at": 1,
            "assigned_to": 1,
            "category": 1,
            "department_id": 1,
        }

        async def _load_scoped_tickets() -> list[dict[str, Any]]:
            return [_clean(x) async for x in db["support_tickets"].find(tenant_scope, kpi_projection)]

        async def _count_resolved_today() -> int:
            try:
                return await db["support_tickets"].count_documents({"$and": [
                    tenant_scope,
                    {"status": {"$in": ["resolved", "closed", "RESOLVED", "CLOSED"]}},
                    {"$or": [
                        {"resolved_at": {"$gte": start_of_today}},
                        {"updated_at": {"$gte": start_of_today}},
                        {"resolved_at": {"$gte": today}},
                        {"updated_at": {"$gte": today}},
                    ]},
                ]})
            except Exception:
                return 0

        async def _load_recent_tickets() -> list[dict[str, Any]]:
            return [_clean(x) async for x in db["support_tickets"].find(tenant_scope).sort("created_at", -1).limit(6)]

        async def _load_my_tickets() -> list[dict[str, Any]]:
            return [_clean(x) async for x in db["support_tickets"].find({"$and": [tenant_scope, {"assigned_to": principal.user_id, "status": {"$in": queue_statuses}}]}).sort("created_at", -1).limit(6)]

        async def _load_recent_activity() -> list[dict[str, Any]]:
            activity_query: dict[str, Any] = _build_tenant_query(principal)
            if visible_actors is not None:
                activity_query = {"$and": [activity_query, {"actor_id": {"$in": visible_actors}}]}
            return [_clean(x) async for x in db["audit_logs"].find(activity_query).sort("created_at", -1).limit(8)]

        async def _count_active_video_rooms() -> int:
            # Session records in an admitted state; this is workflow status, not media connectivity.
            video_room_query: dict[str, Any] = {"tenant_id": principal.tenant_id, "status": "in_progress"}
            if principal.clinic_id:
                clinic_appointment_ids = await db["appointments"].distinct(
                    "id", {"tenant_id": principal.tenant_id, "clinic_id": principal.clinic_id}
                )
                video_room_query["appointment_id"] = {"$in": clinic_appointment_ids}
            return await db["video_sessions"].count_documents(video_room_query)

        scoped_tickets, resolved_today, recent_tickets, my_tickets, recent_activity, active_video_rooms = await asyncio.gather(
            _load_scoped_tickets(),
            _count_resolved_today(),
            _load_recent_tickets(),
            _load_my_tickets(),
            _load_recent_activity(),
            _count_active_video_rooms(),
        )

        missing_sla = [t for t in scoped_tickets if not t.get("sla_due_at")]
        if missing_sla:
            await asyncio.gather(*(preserve_ticket_sla_deadline(db, t) for t in missing_sla))

        open_tickets = 0
        unassigned_tickets = 0
        urgent_tickets = 0
        sla_breaches = 0
        my_assigned_tickets = 0
        category_summary: dict[str, int] = {}

        for t in scoped_tickets:
            status = str(t.get("status") or "OPEN").upper()
            if status not in active_statuses:
                continue
            priority = str(t.get("priority") or "MEDIUM").upper()
            assigned = t.get("assigned_to")
            category = str(t.get("category") or "general").lower()

            open_tickets += 1

            if not assigned or assigned == "unassigned":
                unassigned_tickets += 1

            if priority in {"URGENT", "HIGH", "CRITICAL"}:
                urgent_tickets += 1

            if assigned == principal.user_id and status not in {"RESOLVED", "CLOSED"}:
                my_assigned_tickets += 1

            category_summary[category] = category_summary.get(category, 0) + 1
            dept = departments_by_id.get(t.get("department_id") or "")
            dept_name = dept["name"] if dept else "Unrouted (legacy)"
            department_summary[dept_name] = department_summary.get(dept_name, 0) + 1

            sla = ticket_sla_info(t)
            t["sla"] = sla
            if sla.get("status") == "breached":
                sla_breaches += 1

        for t in recent_tickets:
            t["sla"] = ticket_sla_info(t)

        for t in my_tickets:
            t["sla"] = ticket_sla_info(t)

        return {
            "kpis": {
                "open_tickets": open_tickets,
                "unassigned_tickets": unassigned_tickets,
                "urgent_tickets": urgent_tickets,
                "resolved_today": resolved_today,
                "sla_breaches": sla_breaches,
                "my_assigned_tickets": my_assigned_tickets,
                "active_video_rooms": active_video_rooms,
            },
            "category_summary": category_summary,
            "department_summary": department_summary,
            "scope": {
                "role": principal.role,
                "department_ids": list(principal.department_ids),
                "restricted": not rbac.is_staff_admin(principal),
            },
            "recent_tickets": recent_tickets,
            "my_tickets": my_tickets,
            "recent_activity": recent_activity,
        }
    except Exception as exc:
        import logging
        logging.getLogger("uvicorn").exception("Support overview query failed")
        raise HTTPException(503, "Support dashboard data is temporarily unavailable") from exc


def mask_email(email: str) -> str:
    if not email or "@" not in email:
        return "—"
    name, domain = email.split("@", 1)
    if len(name) <= 2:
        masked_name = name[0] + "*"
    else:
        masked_name = name[0] + "*" * (len(name) - 2) + name[-1]
    return f"{masked_name}@{domain}"


class AccountActionRequest(BaseModel):
    user_id: str
    action: str = Field(pattern="^(resend_verification|send_troubleshooting|refer_to_clinic_admin|escalate_security)$")
    ticket_id: str | None = None
    note: str | None = None


# ============================================================================
# Screen 2: Account & Access Diagnostics & Support
# ============================================================================

@router.get("/account-diagnostics")
async def account_diagnostics(
    query: str = Query(..., min_length=2),
    principal: MongoPrincipal = Depends(support_module("accounts")),
) -> dict[str, Any]:
    db = mongo_database.database()
    search_term = query.strip().lower()

    user = await db["users"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [
            {"id": search_term},
            {"email": search_term},
            {"full_name": {"$regex": search_term, "$options": "i"}},
        ],
    })

    if not user:
        raise HTTPException(404, "User account not found for diagnostics")

    user_id = user["id"]
    email = user.get("email", "")

    last_login_audit = await db["audit_logs"].find_one(
        {"tenant_id": principal.tenant_id, "actor_id": user_id, "action": "auth.login.success"},
        sort=[("created_at", -1)],
    )

    last_error_audit = await db["audit_logs"].find_one(
        {"tenant_id": principal.tenant_id, "$or": [{"actor_id": user_id}, {"target_id": email}], "action": {"$regex": r"^auth\.login\.failed"}},
        sort=[("created_at", -1)],
    )

    recent_error_category = "None"
    if last_error_audit:
        action_name = last_error_audit.get("action", "")
        if "unverified" in action_name or not user.get("verified_at"):
            recent_error_category = "Email Verification Required"
        elif "mfa" in action_name:
            recent_error_category = "MFA / 2FA Code Required"
        elif "restricted" in action_name:
            recent_error_category = "Account Restricted / Locked"
        else:
            recent_error_category = "Invalid Password / Credentials"
    elif not user.get("verified_at"):
        recent_error_category = "Email Verification Pending"

    linked_tickets = [_clean(x) async for x in db["support_tickets"].find({
        "tenant_id": principal.tenant_id,
        "$or": [{"patient_id": user_id}, {"doctor_id": user_id}, {"reporter_email": email}],
    }).sort("created_at", -1)]

    # Important security restriction: NEVER reveal password_hash, OTPs, MFA secret, or tokens
    return {
        "user_id": user_id,
        "full_name": user.get("full_name", ""),
        "role": user.get("role", "patient"),
        "masked_email": mask_email(email),
        "account_status": "restricted" if user.get("restricted_until") and user["restricted_until"] > datetime.now(UTC) else "active" if user.get("active", True) else "inactive",
        "email_verified": bool(user.get("verified_at")),
        "verified_at": user.get("verified_at").isoformat() if hasattr(user.get("verified_at"), "isoformat") else user.get("verified_at"),
        "last_successful_login": _clean(last_login_audit).get("created_at") if last_login_audit else None,
        "recent_login_error_category": recent_error_category,
        "linked_tickets": linked_tickets,
    }


@router.post("/account-action")
async def account_support_action(
    payload: AccountActionRequest,
    principal: MongoPrincipal = Depends(support_module("accounts")),
) -> dict[str, str]:
    import secrets
    db = mongo_database.database()
    user = await db["users"].find_one({"tenant_id": principal.tenant_id, "id": payload.user_id})
    if not user:
        raise HTTPException(404, "User account not found")

    now = datetime.now(UTC)
    action_type = payload.action

    if action_type == "resend_verification":
        code = f"{secrets.randbelow(1_000_000):06d}"
        await db["recovery_tokens"].insert_one({
            "id": str(uuid4()),
            "user_id": payload.user_id,
            "token_hash": token_hash(code),
            "expires_at": now + timedelta(minutes=10),
            "used_at": None,
            "created_at": now,
        })
        from teleconsult.modules.identity.auth_routes import send_verification_email
        await send_verification_email(user["email"], code)

    elif action_type == "send_troubleshooting":
        await db["notifications"].insert_one({
            "id": str(uuid4()),
            "tenant_id": principal.tenant_id,
            "recipient_id": payload.user_id,
            "type": "support_troubleshooting",
            "title": "Account Access Troubleshooting Guide",
            "message": "Please clear your browser cookies/cache, check your spam folder, or use the Forgot Password link to reset access.",
            "read_at": None,
            "created_at": now,
        })

    elif action_type == "refer_to_clinic_admin":
        if payload.ticket_id:
            await db["support_tickets"].update_one(
                {"tenant_id": principal.tenant_id, "id": payload.ticket_id},
                {"$set": {"status": "escalated", "escalated_to": "Clinic Admin", "updated_at": now}},
            )

    elif action_type == "escalate_security":
        if payload.ticket_id:
            await db["support_tickets"].update_one(
                {"tenant_id": principal.tenant_id, "id": payload.ticket_id},
                {"$set": {"status": "escalated", "escalated_to": "Security & Operations", "priority": "urgent", "updated_at": now}},
            )

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": f"support.account.{action_type}",
        "target_id": payload.user_id,
        "metadata": {"ticket_id": payload.ticket_id, "note": payload.note},
        "created_at": now,
    })

    return {"status": "success", "action": action_type}


class BookingActionRequest(BaseModel):
    appointment_id: str
    action: str = Field(pattern="^(reschedule|cancel|send_instructions|escalate_scheduling)$")
    starts_at: str | None = None
    slot_id: str | None = None
    reason: str = Field(min_length=3, max_length=500)
    ticket_id: str | None = None
    idempotency_key: str | None = Field(default=None, max_length=200)
    override_policy: bool = False


# ============================================================================
# Screen 3: Booking Issues & Appointment Diagnostics
# ============================================================================

@router.get("/booking-diagnostics")
async def booking_diagnostics(
    query: str = Query(..., min_length=2),
    principal: MongoPrincipal = Depends(support_module("bookings")),
) -> dict[str, Any]:
    db = mongo_database.database()
    search_term = query.strip()

    appointment = await db["appointments"].find_one(_scoped_query(
        principal,
        {
            "$or": [
                {"id": search_term},
                {"id": {"$regex": search_term, "$options": "i"}},
                {"patient_name": {"$regex": search_term, "$options": "i"}},
                {"doctor_name": {"$regex": search_term, "$options": "i"}},
            ],
        },
    ))

    if not _clinic_accessible(appointment, principal):
        raise HTTPException(404, "Booking record not found for diagnostics")

    appointment_id = appointment["id"]
    patient_id = appointment.get("patient_id")
    doctor_id = appointment.get("doctor_id")

    patient = await db["patients"].find_one({"tenant_id": principal.tenant_id, "id": patient_id}) if patient_id else None
    doctor = await db["doctors"].find_one({"tenant_id": principal.tenant_id, "id": doctor_id}) if doctor_id else None
    payment = await db["payments"].find_one({"tenant_id": principal.tenant_id, "$or": [{"appointment_id": appointment_id}, {"id": appointment.get("payment_id")}]})

    booking_history = [_clean(x) async for x in db["audit_logs"].find({
        "tenant_id": principal.tenant_id,
        "target_id": appointment_id,
    }).sort("created_at", -1)]

    linked_tickets = [
        _clean(x)
        async for x in db["support_tickets"].find({
            "tenant_id": principal.tenant_id,
            "$or": [
                {"appointment_id": appointment_id},
                {"related_resources.appointment_id": appointment_id},
                {"related_record_id": appointment_id},
            ],
        }).sort("created_at", -1)
        if _clinic_accessible(x, principal)
    ]

    clinic_settings = await db["clinic_settings"].find_one({"tenant_id": principal.tenant_id})
    clinic_timezone = (clinic_settings or {}).get("timezone") or DEFAULT_CLINIC_TIMEZONE
    clinic_zone = get_safe_timezone(clinic_timezone)
    now_utc = datetime.now(UTC)

    upcoming_slots: list[dict[str, Any]] = []
    if doctor_id:
        blocked_docs = await db["blocked_dates"].find({"tenant_id": principal.tenant_id}).to_list(500)
        blocked_dates_set = {str(b.get("date")) for b in blocked_docs if b.get("date")}
        active_appointments = await db["appointments"].find({
            "tenant_id": principal.tenant_id,
            "doctor_id": doctor_id,
            "status": {"$in": list(ACTIVE_BOOKING_STATUSES)},
        }).to_list(500)
        raw_slots = await db["doctor_availability"].find({
            "tenant_id": principal.tenant_id,
            "doctor_id": doctor_id,
            "status": "available",
        }).sort("starts_at", 1).to_list(200)
        for slot in raw_slots:
            if slot.get("booked") is True or slot.get("is_booked") is True or slot.get("blocked") is True:
                continue
            try:
                slot_start = to_utc_datetime(slot.get("starts_at"), default_tz=clinic_zone)
                slot_end = (
                    to_utc_datetime(slot.get("ends_at"), default_tz=clinic_zone)
                    if slot.get("ends_at")
                    else slot_start + timedelta(minutes=int(slot.get("duration_minutes") or 30))
                )
            except (ValueError, TypeError):
                continue
            if slot_start <= now_utc or slot_end <= now_utc:
                continue
            if slot_start.astimezone(clinic_zone).date().isoformat() in blocked_dates_set:
                continue
            overlaps = False
            for active_apt in active_appointments:
                try:
                    apt_start, apt_end = appointment_times(active_apt)
                except (ValueError, TypeError, KeyError):
                    continue
                if apt_start < slot_end and apt_end > slot_start:
                    overlaps = True
                    break
            if overlaps:
                continue
            cleaned_slot = _clean(dict(slot))
            cleaned_slot["starts_at"] = slot_start.isoformat()
            cleaned_slot["ends_at"] = slot_end.isoformat()
            cleaned_slot["timezone"] = clinic_timezone
            upcoming_slots.append(cleaned_slot)
            if len(upcoming_slots) >= 10:
                break

    return {
        "booking_id": appointment_id,
        "patient": {
            "id": patient_id,
            "name": patient.get("full_name") if patient else appointment.get("patient_name", "—"),
            "email": patient.get("email") if patient else "—",
            "phone": patient.get("phone") if patient else "—",
        },
        "doctor": {
            "id": doctor_id,
            "name": doctor.get("full_name") if doctor else appointment.get("doctor_name", "—"),
            "specialty": doctor.get("specialty") if doctor else "General Medicine",
        },
        "clinic_id": appointment.get("clinic_id") or principal.clinic_id or "default",
        "slot_id": appointment.get("slot_id"),
        "starts_at": appointment.get("starts_at"),
        "ends_at": appointment.get("ends_at"),
        "duration_minutes": appointment.get("duration_minutes", 30),
        "clinic_timezone": clinic_timezone,
        "appointment_type": appointment.get("appointment_type") or appointment.get("visit_type") or "Video Visit",
        "booking_status": appointment.get("status", "booked"),
        "payment": {
            "id": payment.get("id") if payment else None,
            "status": payment.get("status", "pending") if payment else ("paid" if appointment.get("status") == "booked" else "pending"),
            "amount": payment.get("amount") if payment else appointment.get("fee", 0),
        },
        "booking_history": booking_history,
        "linked_tickets": linked_tickets,
        "available_doctor_slots": upcoming_slots,
    }


@router.post("/booking-action")
async def booking_support_action(
    payload: BookingActionRequest,
    principal: MongoPrincipal = Depends(support_module("bookings")),
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    db = mongo_database.database()
    appointment = await db["appointments"].find_one(_scoped_query(
        principal,
        {"id": payload.appointment_id},
    ))
    if not _clinic_accessible(appointment, principal):
        raise HTTPException(404, "Appointment not found")

    now = datetime.now(UTC)
    action_type = payload.action

    if action_type in {"cancel", "reschedule"}:
        result = await _apply_support_appointment_lifecycle(
            appointment_id=payload.appointment_id,
            action=action_type,
            starts_at=payload.starts_at,
            slot_id=payload.slot_id,
            reason=payload.reason,
            ticket_id=payload.ticket_id,
            idempotency_key=payload.idempotency_key or idempotency_header,
            override_policy=payload.override_policy,
            principal=principal,
        )
        return result

    if action_type == "send_instructions":
        recipient_id = appointment.get("patient_id")
        if recipient_id:
            await db["notifications"].insert_one({
                "id": str(uuid4()),
                "tenant_id": principal.tenant_id,
                "recipient_id": recipient_id,
                "type": "booking_instructions",
                "title": f"Appointment #{payload.appointment_id} Booking Confirmation & Access Guide",
                "message": f"Your appointment is confirmed for {appointment.get('starts_at')}. Access your video room from My Appointments 10 minutes prior.",
                "read_at": None,
                "created_at": now,
            })

    elif action_type == "escalate_scheduling":
        if payload.ticket_id:
            await db["support_tickets"].update_one(
                {"tenant_id": principal.tenant_id, "id": payload.ticket_id},
                {"$set": {"status": "escalated", "escalated_to": "Clinic Admin", "priority": "high", "updated_at": now}},
            )

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": f"support.booking.{action_type}",
        "target_id": payload.appointment_id,
        "metadata": {"reason": payload.reason, "starts_at": payload.starts_at, "ticket_id": payload.ticket_id},
        "created_at": now,
    })

    return {"status": "success", "action": action_type}


class VideoActionRequest(BaseModel):
    session_id: str
    action: str = Field(pattern="^(send_permission_guide|send_connectivity_guide|end_stalled_session|escalate_technical_ops)$")
    ticket_id: str | None = None
    note: str | None = None


# ============================================================================
# Screen 5: Video Consultation & WebRTC Diagnostics
#
# Evidence-based only (Checkpoint 6): values come from video_sessions and
# video_session_events. Appointment, payment and session-record status are
# reported separately and never used to infer camera/microphone permission or
# media connectivity. Missing evidence is reported as Unknown / Not Measured.
# ============================================================================

VIDEO_SESSION_OPEN_STATUSES = {"waiting", "connecting", "in_progress", "disconnected"}


async def _scoped_appointment(db: Any, principal: MongoPrincipal, appointment_id: str) -> dict[str, Any] | None:
    if not appointment_id:
        return None
    appointment = await db["appointments"].find_one({"tenant_id": principal.tenant_id, "id": appointment_id})
    return appointment if _clinic_accessible(appointment, principal) else None


async def _find_scoped_video_session(
    db: Any,
    principal: MongoPrincipal,
    search_term: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve a video session and its appointment within the caller's tenant and clinic.

    Exact identifier matches only. Returns ``(None, None)`` when nothing in scope matches.
    """
    session = await db["video_sessions"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": search_term}, {"appointment_id": search_term}],
    })
    appointment_id = str(session.get("appointment_id") or "") if session else search_term
    appointment = await _scoped_appointment(db, principal, appointment_id)
    if session and principal.clinic_id and appointment is None:
        return None, None  # session belongs to another clinic (or an unscoped appointment)
    if session is None and appointment is None:
        return None, None
    return session, appointment


async def _record_video_access_denied(db: Any, principal: MongoPrincipal, target: str, reason: str) -> None:
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "actor_role": principal.role,
        "action": "support.video_diagnostics.access_denied",
        "target_type": "video_session",
        "target_id": target[:128],
        "metadata": {"reason": reason},
        "created_at": datetime.now(UTC),
    })


def _sanitized_session_event(event: dict[str, Any]) -> dict[str, Any]:
    metadata = event.get("metadata_json") or {}
    return {
        "id": event.get("id"),
        "event_type": event.get("event_type"),
        "actor_role": event.get("actor_role") or metadata.get("role"),
        "source": event.get("source") or "signaling_server",
        "recorded_at": event.get("created_at"),
        "details": {
            key: metadata[key]
            for key in ("state", "request_outcome", "camera", "microphone", "audio_only")
            if key in metadata
        },
    }


def _record_field(value: Any, source: str, recorded_at: Any = None) -> dict[str, Any]:
    parsed = video_diag.parse_timestamp(recorded_at)  # MongoDB returns naive UTC datetimes
    recorded_at = parsed.isoformat() if parsed else None
    return {"value": value, "source": source if value is not None else None, "recorded_at": recorded_at}


@router.get("/video-diagnostics")
async def video_diagnostics(
    query: str = Query(..., min_length=2, max_length=128),
    principal: MongoPrincipal = Depends(support_module("video")),
) -> dict[str, Any]:
    db = mongo_database.database()
    search_term = query.strip()
    session, appointment = await _find_scoped_video_session(db, principal, search_term)
    if session is None and appointment is None:
        await _record_video_access_denied(db, principal, search_term, "not_found_in_scope")
        raise HTTPException(404, "Video consultation session not found for diagnostics")

    now = datetime.now(UTC)
    session_id = str(session["id"]) if session else None
    appointment_id = str((session or {}).get("appointment_id") or (appointment or {}).get("id") or "")
    events: list[dict[str, Any]] = []
    telemetry_samples: list[dict[str, Any]] = []
    if session_id:
        events = [
            x async for x in db["video_session_events"].find({
                "tenant_id": principal.tenant_id,
                "session_id": session_id,
            })
        ]
        events.sort(key=lambda e: video_diag.parse_timestamp(e.get("created_at")) or datetime.min.replace(tzinfo=UTC), reverse=True)

        telemetry_samples = [
            x async for x in db["video_telemetry_samples"].find({
                "tenant_id": principal.tenant_id,
                "session_id": session_id,
            }).sort("created_at", -1).limit(50)
        ]

    diagnostics = video_diag.build_diagnostics(session, events, telemetry_samples, now)
    error = video_diag.recorded_error_category(events, telemetry_samples)
    support_actions = [
        {
            "id": x.get("id"),
            "action": x.get("action"),
            "actor_id": x.get("actor_id"),
            "recorded_at": x["created_at"].isoformat() if hasattr(x.get("created_at"), "isoformat") else x.get("created_at"),
            "source": "support_action",
        }
        async for x in db["audit_logs"].find({
            "tenant_id": principal.tenant_id,
            "target_id": {"$in": [t for t in (session_id, appointment_id) if t]},
            "action": {"$regex": r"^support\.video"},
        }).sort("created_at", -1).limit(25)
    ]
    disconnect_event = next(
        (e for e in events if e.get("event_type") in {
            video_diag.SIGNALING_LEFT, video_diag.SIGNALING_DISCONNECTED,
            video_diag.CONSULTATION_ENDED, video_diag.SUPPORT_ENDED,
        }),
        None,
    )
    session_status = (session or {}).get("status")

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "actor_role": principal.role,
        "action": "support.video_diagnostics.viewed",
        "target_type": "video_session",
        "target_id": session_id or appointment_id,
        "metadata": {"appointment_id": appointment_id, "has_session_record": session is not None},
        "created_at": now,
    })

    patient_telemetry = [t for t in telemetry_samples if t.get("actor_role") == "patient"]
    doctor_telemetry = [t for t in telemetry_samples if t.get("actor_role") == "doctor"]

    patient_diag = video_diag.analyze_telemetry_samples(patient_telemetry, now)
    doctor_diag = video_diag.analyze_telemetry_samples(doctor_telemetry, now)

    # Privacy (PRD 9.3): support never joins consultations or accesses media.
    return {
        "consultation_id": session_id,
        "appointment_id": appointment_id,
        "generated_at": now.isoformat(),
        "participant": {
            "patient_name": (appointment or {}).get("patient_name") or "Unknown",
            "doctor_name": (appointment or {}).get("doctor_name") or "Unknown",
        },
        "appointment_status": _record_field(
            (appointment or {}).get("status"), "appointments",
            (appointment or {}).get("updated_at") or (appointment or {}).get("created_at"),
        ),
        "payment_status": _record_field((appointment or {}).get("payment_status"), "appointments"),
        "session_record": {
            "exists": session is not None,
            "status": _record_field(session_status, "video_sessions", (session or {}).get("created_at")),
            "ended_at": (session or {}).get("ended_at"),
            "note": (
                "Session record status reflects the consultation workflow; it is not evidence of media connectivity."
                if session else "No video session has been recorded for this appointment."
            ),
        },
        "diagnostics": diagnostics,
        "patient_diagnostics": patient_diag,
        "doctor_diagnostics": doctor_diag,
        "telemetry_history": [
            {
                "timestamp": t.get("created_at") or t.get("timestamp"),
                "actor_role": t.get("actor_role", "patient"),
                "rtt_ms": t.get("rtt_ms", 0),
                "packet_loss_pct": t.get("packet_loss_pct", 0),
                "bitrate_kbps": t.get("bitrate_kbps", 0),
                "frame_rate": t.get("frame_rate", 0),
                "jitter_ms": t.get("jitter_ms", 0),
                "ice_candidate_pair_type": t.get("ice_candidate_pair_type", "host"),
                "network_type": t.get("network_type", "wifi"),
            }
            for t in telemetry_samples[:30]
        ],
        "error": error,
        "disconnect": (
            {"recorded_at": disconnect_event.get("created_at"), "event_type": disconnect_event.get("event_type"),
             "actor_role": disconnect_event.get("actor_role") or (disconnect_event.get("metadata_json") or {}).get("role"),
             "source": disconnect_event.get("source") or "signaling_server"}
            if disconnect_event else None
        ),
        "session_events": [_sanitized_session_event(e) for e in events[:50]],
        "support_actions": support_actions,
        # Flat summary fields (labels only, never assumed values).
        "session_status": session_status or "no_session_record",
        "signaling_status": diagnostics["signaling"]["overall"]["label"],
        "connection_status": diagnostics["connection"]["overall"]["label"],
        "network_quality": diagnostics["network_quality"]["label"],
        "error_category": error.get("category"),
        "possible_cause": error.get("possible_cause"),
        "disconnect_time": disconnect_event.get("created_at") if disconnect_event else None,
    }


@router.post("/video-action")
async def video_support_action(
    payload: VideoActionRequest,
    principal: MongoPrincipal = Depends(support_module("video")),
) -> dict[str, str]:
    db = mongo_database.database()
    now = datetime.now(UTC)
    action_type = payload.action

    session, appointment = await _find_scoped_video_session(db, principal, payload.session_id.strip())
    if session is None and appointment is None:
        await _record_video_access_denied(db, principal, payload.session_id, "not_found_in_scope")
        raise HTTPException(404, "Video consultation session not found")
    target_id = str(session["id"]) if session else str(appointment["id"])
    result_status = "success"

    if action_type in {"send_permission_guide", "send_connectivity_guide"}:
        recipient_id = (appointment or {}).get("patient_id")
        if not recipient_id:
            raise HTTPException(409, "No patient is linked to this consultation")
        guide = {
            "send_permission_guide": (
                "video_permission_guide",
                "Camera & Microphone Permission Guide",
                "Click the lock icon near your browser address bar → ensure Camera & Microphone are set to 'Allow' → refresh your video page.",
            ),
            "send_connectivity_guide": (
                "video_connectivity_guide",
                "WebRTC Network & Device Checklist",
                "Check your internet connection, switch to Chrome or Safari, disable VPN/adblockers, and ensure no other application is using your camera.",
            ),
        }[action_type]
        await db["notifications"].insert_one({
            "id": str(uuid4()),
            "tenant_id": principal.tenant_id,
            "recipient_id": recipient_id,
            "type": guide[0],
            "title": guide[1],
            "message": guide[2],
            "read_at": None,
            "created_at": now,
        })

    elif action_type == "end_stalled_session":
        if not session:
            raise HTTPException(409, "No video session has been recorded for this appointment")
        if session.get("status") not in VIDEO_SESSION_OPEN_STATUSES:
            raise HTTPException(409, "Video session is not open")
        await _end_video_session_record(db, principal, session, now)
        result_status = "ended"

    elif action_type == "escalate_technical_ops":
        if not payload.ticket_id:
            raise HTTPException(422, "A support ticket is required to escalate")
        update = await db["support_tickets"].update_one(
            _ticket_attachment_query(payload.ticket_id, principal),
            {"$set": {"status": "escalated", "escalated_to": "Engineering", "priority": "urgent", "updated_at": now}},
        )
        if update.matched_count != 1:
            raise HTTPException(404, "Support ticket not found")

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "action": f"support.video.{action_type}",
        "target_id": target_id,
        "metadata": {"ticket_id": payload.ticket_id, "note": payload.note},
        "created_at": now,
    })

    return {"status": result_status, "action": action_type}


@router.get("/patients")
async def support_patients(
    search: str = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    principal: MongoPrincipal = Depends(support_module("patients")),
) -> dict[str, Any]:
    db = mongo_database.database()
    tenant_q = _build_tenant_query(principal)
    query: dict[str, Any] = {**tenant_q}
    if search:
        query["$or"] = [
            {"full_name": {"$regex": search, "$options": "i"}},
            {"email": {"$regex": search, "$options": "i"}},
            {"phone": {"$regex": search, "$options": "i"}},
        ]
    items = [_clean(x) async for x in db["patients"].find(query).sort("created_at", -1).skip(offset).limit(limit)]
    if not rbac.is_staff_admin(principal):
        items = [rbac.redact_clinical_fields(item) for item in items]
    total = await db["patients"].count_documents(query)
    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.get("/patients/{patient_id}")
async def support_patient_detail(
    patient_id: str,
    principal: MongoPrincipal = Depends(support_module("patients")),
) -> dict[str, Any]:
    db = mongo_database.database()
    tenant_q = _build_tenant_query(principal)

    patient = await db["patients"].find_one({**tenant_q, "$or": [{"id": patient_id}, {"user_id": patient_id}]})
    if not patient:
        raise HTTPException(404, "Patient record not found")

    patient_id_val = patient.get("id") or patient.get("user_id") or patient_id
    user_id_val = patient.get("user_id") or patient.get("id") or patient_id

    appointments = [_clean(x) async for x in db["appointments"].find({
        **tenant_q,
        "$or": [{"patient_id": patient_id_val}, {"patient_id": user_id_val}],
    }).sort("starts_at", -1).limit(20)]

    consents = [_clean(x) async for x in db["consents"].find({
        **tenant_q,
        "$or": [{"patient_id": patient_id_val}, {"patient_id": user_id_val}],
    })]

    tickets = [_clean(x) async for x in db["support_tickets"].find({
        **tenant_q,
        "$or": [{"patient_id": patient_id_val}, {"patient_id": user_id_val}, {"requester_id": patient_id_val}, {"requester_id": user_id_val}],
    }).sort("created_at", -1)]

    user = await db["users"].find_one({"tenant_id": principal.tenant_id, "$or": [{"id": user_id_val}, {"id": patient_id_val}]})

    profile = _clean(patient)
    if not rbac.is_staff_admin(principal):
        profile = rbac.redact_clinical_fields(profile)
    ticket_scope = await rbac.ticket_scope_clause(db, principal)
    if ticket_scope is not None:
        visible = set(await db["support_tickets"].distinct(
            "id", rbac.merge_scope({"tenant_id": principal.tenant_id}, ticket_scope),
        ))
        tickets = [ticket for ticket in tickets if ticket.get("id") in visible]
    return {
        "profile": profile,
        "id": patient_id_val,
        "full_name": patient.get("full_name") or (user.get("full_name") if user else "Patient"),
        "email": patient.get("email") or (user.get("email") if user else "—"),
        "phone": patient.get("phone") or (user.get("phone") if user else "—"),
        "created_at": patient.get("created_at") or (user.get("created_at") if user else None),
        "appointments": appointments,
        "consents": consents,
        "tickets": tickets,
    }


# ============================================================================
# Screen 3: Doctor Assistance & Roster
# ============================================================================

@router.get("/doctors")
async def support_doctors(
    search: str = "",
    status: str = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    principal: MongoPrincipal = Depends(support_module("doctors")),
) -> dict[str, Any]:
    db = mongo_database.database()
    query: dict[str, Any] = {"tenant_id": principal.tenant_id}
    if status:
        query["approval_status"] = status
    if search:
        query["$or"] = [
            {"full_name": {"$regex": search, "$options": "i"}},
            {"specialty": {"$regex": search, "$options": "i"}},
        ]
    items = [_clean(x) async for x in db["doctors"].find(query).sort("created_at", -1).skip(offset).limit(limit)]
    total = await db["doctors"].count_documents(query)
    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.get("/doctors/{doctor_id}")
async def support_doctor_detail(
    doctor_id: str,
    principal: MongoPrincipal = Depends(support_module("doctors")),
) -> dict[str, Any]:
    db = mongo_database.database()
    doctor = await db["doctors"].find_one({"tenant_id": principal.tenant_id, "id": doctor_id})
    if not doctor:
        raise HTTPException(404, "Doctor record not found")
    appointments = [_clean(x) async for x in db["appointments"].find({"tenant_id": principal.tenant_id, "doctor_id": doctor_id}).sort("starts_at", -1).limit(20)]
    return {
        "profile": _clean(doctor),
        "appointments": appointments,
    }


# ============================================================================
# Screen 4: Appointment Operations & Rescheduling
# ============================================================================

@router.get("/appointments")
async def support_appointments(
    search: str = "",
    status: str = "",
    date: str = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    principal: MongoPrincipal = Depends(support_module("appointments")),
) -> dict[str, Any]:
    db = mongo_database.database()
    tenant_q = _build_tenant_query(principal)
    query: dict[str, Any] = {**tenant_q}
    if status:
        query["status"] = {"$regex": f"^{status}$", "$options": "i"}
    if date:
        query["starts_at"] = {"$regex": f"^{date}"}
    if search:
        query["$or"] = [
            {"patient_name": {"$regex": search, "$options": "i"}},
            {"doctor_name": {"$regex": search, "$options": "i"}},
            {"id": {"$regex": search, "$options": "i"}},
        ]
    async def _load_items() -> list[dict[str, Any]]:
        return [_clean(x) async for x in db["appointments"].find(query).sort("starts_at", -1).skip(offset).limit(limit)]

    items, clinic_settings, total = await asyncio.gather(
        _load_items(),
        db["clinic_settings"].find_one({"tenant_id": principal.tenant_id}, {"_id": 0, "timezone": 1}),
        db["appointments"].count_documents(query),
    )

    clinic_timezone = (clinic_settings or {}).get("timezone") or DEFAULT_CLINIC_TIMEZONE

    def _needs_name_resolution(val: Any) -> bool:
        return not val or val.startswith(("0000", "usr-", "pat-", "doc-")) or len(val) > 28 or "-" in val

    missing_pids = sorted({
        str(item["patient_id"])
        for item in items
        if item.get("patient_id") and _needs_name_resolution(item.get("patient_name"))
        and not (len(str(item["patient_id"])) < 20 and not str(item["patient_id"]).startswith(("0000", "usr-", "pat-")) and "-" not in str(item["patient_id"]))
    })
    missing_dids = sorted({
        str(item["doctor_id"])
        for item in items
        if item.get("doctor_id") and _needs_name_resolution(item.get("doctor_name"))
        and not (len(str(item["doctor_id"])) < 20 and not str(item["doctor_id"]).startswith(("0000", "usr-", "doc-")) and "-" not in str(item["doctor_id"]))
    })

    all_missing_ids = sorted(set(missing_pids) | set(missing_dids))
    name_proj = {"_id": 0, "id": 1, "user_id": 1, "full_name": 1, "email": 1}

    async def _load_patients() -> list[dict[str, Any]]:
        if not missing_pids:
            return []
        return [x async for x in db["patients"].find({"$or": [{"id": {"$in": missing_pids}}, {"user_id": {"$in": missing_pids}}]}, name_proj)]

    async def _load_doctors() -> list[dict[str, Any]]:
        if not missing_dids:
            return []
        return [x async for x in db["doctors"].find({"$or": [{"id": {"$in": missing_dids}}, {"user_id": {"$in": missing_dids}}]}, name_proj)]

    async def _load_users() -> list[dict[str, Any]]:
        if not all_missing_ids:
            return []
        return [x async for x in db["users"].find({"$or": [{"id": {"$in": all_missing_ids}}, {"user_id": {"$in": all_missing_ids}}]}, name_proj)]

    patient_docs, doctor_docs, user_docs = await asyncio.gather(_load_patients(), _load_doctors(), _load_users())
    patient_map: dict[str, dict[str, Any]] = {}
    for p in patient_docs:
        for k in (p.get("id"), p.get("user_id")):
            if k:
                patient_map[str(k)] = p
    doctor_map: dict[str, dict[str, Any]] = {}
    for d in doctor_docs:
        for k in (d.get("id"), d.get("user_id")):
            if k:
                doctor_map[str(k)] = d
    user_map: dict[str, dict[str, Any]] = {}
    for u in user_docs:
        for k in (u.get("id"), u.get("user_id")):
            if k:
                user_map[str(k)] = u

    for item in items:
        item.setdefault("timezone", clinic_timezone)
        pid = item.get("patient_id")
        did = item.get("doctor_id")
        pname = item.get("patient_name")
        dname = item.get("doctor_name")

        if _needs_name_resolution(pname):
            if not pid:
                item["patient_name"] = "Patient"
            elif len(str(pid)) < 20 and not str(pid).startswith(("0000", "usr-", "pat-")) and "-" not in str(pid):
                item["patient_name"] = str(pid)
            else:
                pdoc = patient_map.get(str(pid))
                udoc = user_map.get(str(pid))
                if pdoc and pdoc.get("full_name"):
                    item["patient_name"] = pdoc["full_name"]
                elif udoc and udoc.get("full_name"):
                    item["patient_name"] = udoc["full_name"]
                elif udoc and udoc.get("email"):
                    item["patient_name"] = udoc["email"]
                else:
                    item["patient_name"] = f"Patient ({str(pid)[:8]})"

        if _needs_name_resolution(dname):
            if not did:
                item["doctor_name"] = "Doctor"
            elif len(str(did)) < 20 and not str(did).startswith(("0000", "usr-", "doc-")) and "-" not in str(did):
                item["doctor_name"] = str(did)
            else:
                ddoc = doctor_map.get(str(did))
                udoc = user_map.get(str(did))
                if ddoc and ddoc.get("full_name"):
                    nm = ddoc["full_name"]
                    item["doctor_name"] = nm if nm.startswith("Dr.") else f"Dr. {nm}"
                elif udoc and udoc.get("full_name"):
                    nm = udoc["full_name"]
                    item["doctor_name"] = nm if nm.startswith("Dr.") else f"Dr. {nm}"
                elif udoc and udoc.get("email"):
                    item["doctor_name"] = udoc["email"]
                else:
                    item["doctor_name"] = f"Doctor ({str(did)[:8]})"

    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.post("/appointments/{appointment_id}/action")
async def support_appointment_action(
    appointment_id: str,
    payload: AppointmentSupportAction,
    principal: MongoPrincipal = Depends(support_module("appointments")),
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    return await _apply_support_appointment_lifecycle(
        appointment_id=appointment_id,
        action=payload.action,
        starts_at=payload.starts_at,
        slot_id=payload.slot_id,
        reason=payload.reason,
        ticket_id=payload.ticket_id,
        idempotency_key=payload.idempotency_key or idempotency_header,
        override_policy=payload.override_policy,
        principal=principal,
    )


# ============================================================================
# Screen 5: Payment & Refund Triage
# ============================================================================

@router.get("/payments")
async def support_payments(
    search: str = "",
    status: str = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    principal: MongoPrincipal = Depends(support_module("payments")),
) -> dict[str, Any]:
    db = mongo_database.database()
    query: dict[str, Any] = {"tenant_id": principal.tenant_id}
    if status:
        query["status"] = status
    if search:
        query["$or"] = [
            {"id": {"$regex": search, "$options": "i"}},
            {"appointment_id": {"$regex": search, "$options": "i"}},
            {"patient_id": {"$regex": search, "$options": "i"}},
        ]
    items = [_clean(x) async for x in db["payments"].find(query).sort("created_at", -1).skip(offset).limit(limit)]
    total = await db["payments"].count_documents(query)
    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.post("/payments/{payment_id}/refund", status_code=202)
async def support_payment_refund(
    payment_id: str,
    payload: PaymentRefundRequest,
    principal: MongoPrincipal = Depends(support_module("payments")),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    db = mongo_database.database()
    if not idempotency_key:
        raise HTTPException(422, "Idempotency-Key header is required")
    refund = await create_refund_request(
        db,
        mongo_database.client,
        tenant_id=str(principal.tenant_id),
        payment_id=payment_id,
        requester_id=str(principal.user_id),
        requester_role=str(principal.role),
        reason=payload.reason,
        idempotency_key=idempotency_key,
        amount_paise=payload.amount_paise,
        clinic_id=principal.clinic_id,
    )
    return {
        "status": refund["status"],
        "refund_id": refund["id"],
        "payment_id": refund["payment_id"],
        "amount_paise": refund["amount_paise"],
        "currency": refund["currency"],
    }


@router.get("/refunds")
async def support_refund_requests(
    status_filter: str = "",
    principal: Principal = Depends(refund_viewer),
) -> dict[str, Any]:
    db = mongo_database.database()
    query: dict[str, Any] = {"tenant_id": str(principal.tenant_id)}
    if status_filter:
        query["status"] = status_filter
    items = [
        _clean(item)
        async for item in db["refunds"].find(query).sort("created_at", -1).limit(100)
    ]
    return {"items": items}


class RefundDecisionRequest(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    reason: str = Field(min_length=3, max_length=500)


@router.post("/refunds/{refund_id}/decision")
async def decide_support_refund(
    refund_id: str,
    payload: RefundDecisionRequest,
    principal: Principal = Depends(refund_approver),
) -> dict[str, Any]:
    db = mongo_database.database()
    role = next(iter(principal.roles))
    refund = await decide_refund_request(
        db,
        mongo_database.client,
        tenant_id=str(principal.tenant_id),
        refund_id=refund_id,
        approver_id=str(principal.user_id),
        approver_role=role,
        decision=payload.decision,
        reason=payload.reason,
    )
    return {
        "status": refund["status"],
        "refund_id": refund["id"],
        "payment_id": refund["payment_id"],
        "amount_paise": refund["amount_paise"],
        "provider_refund_id": refund.get("provider_refund_id"),
    }


# ============================================================================
# Screen 6: Video Consultation & WebRTC Diagnostics — session list
# ============================================================================

async def _end_video_session_record(
    db: Any,
    principal: MongoPrincipal,
    session: dict[str, Any],
    now: datetime,
) -> None:
    """End an open video session record. Appointment status is not changed."""
    result = await db["video_sessions"].update_one(
        {
            "tenant_id": principal.tenant_id,
            "id": session["id"],
            "status": {"$in": sorted(VIDEO_SESSION_OPEN_STATUSES)},
        },
        {"$set": {"status": "ended", "ended_by_support": True, "ended_at": now.isoformat()}},
    )
    if result.matched_count != 1:
        raise HTTPException(409, "Video session is not open")
    await db["video_session_events"].insert_one({
        "id": f"event-{uuid4().hex[:12]}",
        "tenant_id": principal.tenant_id,
        "session_id": session["id"],
        "appointment_id": session.get("appointment_id"),
        "actor_id": principal.user_id,
        "actor_role": "support",
        "event_type": video_diag.SUPPORT_ENDED,
        "source": "support_action",
        "metadata_json": {"role": "support"},
        "created_at": now.isoformat(),
    })


@router.get("/video-sessions")
async def support_video_sessions(
    status: str = "",
    principal: MongoPrincipal = Depends(support_module("video")),
) -> list[dict[str, Any]]:
    db = mongo_database.database()
    query: dict[str, Any] = {"tenant_id": principal.tenant_id}
    if status:
        query["status"] = status
    now = datetime.now(UTC)
    items: list[dict[str, Any]] = []
    async for session in db["video_sessions"].find(query).sort("created_at", -1).limit(100):
        appointment = await _scoped_appointment(db, principal, str(session.get("appointment_id") or ""))
        if principal.clinic_id and appointment is None:
            continue
        latest = [
            x async for x in db["video_session_events"].find({
                "tenant_id": principal.tenant_id,
                "session_id": session["id"],
            }).sort("created_at", -1).limit(1)
        ]
        last_event_at = video_diag.parse_timestamp(latest[0].get("created_at")) if latest else None
        items.append({
            "id": session["id"],
            "appointment_id": session.get("appointment_id"),
            "status": session.get("status"),
            "status_source": "video_sessions",
            "appointment_status": (appointment or {}).get("status"),
            "created_at": session.get("created_at"),
            "ended_at": session.get("ended_at"),
            "last_event_at": last_event_at.isoformat() if last_event_at else None,
            "last_event_type": latest[0].get("event_type") if latest else None,
            "last_event_stale": (
                (now - last_event_at).total_seconds() > video_diag.DIAGNOSTIC_STALE_AFTER_SECONDS
                if last_event_at else None
            ),
            "can_end": session.get("status") in VIDEO_SESSION_OPEN_STATUSES,
        })
        if len(items) >= 50:
            break
    return items


@router.post("/video-sessions/{session_id}/end")
async def support_end_video_session(
    session_id: str,
    principal: MongoPrincipal = Depends(support_module("video")),
) -> dict[str, str]:
    db = mongo_database.database()
    now = datetime.now(UTC)
    session, _appointment = await _find_scoped_video_session(db, principal, session_id)
    if session is None or str(session.get("id")) != session_id:
        await _record_video_access_denied(db, principal, session_id, "not_found_in_scope")
        raise HTTPException(404, "Video session not found")
    await _end_video_session_record(db, principal, session, now)
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "action": "support.video_session.ended",
        "target_id": session_id,
        "created_at": now,
    })
    return {"status": "ended"}


# ============================================================================
# Screen 7: Support Ticket & Escalation Desk
# ============================================================================

class AvailabilityUpdateRequest(BaseModel):
    availability_status: str = Field(min_length=3, max_length=20)
    reason: str | None = Field(default=None, max_length=300)


@router.patch("/availability")
async def update_my_availability(
    payload: AvailabilityUpdateRequest,
    principal: MongoPrincipal = Depends(support_agent),
) -> dict[str, Any]:
    """Allow support staff to update their own manual availability without altering connection presence."""
    db = mongo_database.database()
    next_status = workload.normalize_availability_status(payload.availability_status)
    now = datetime.now(UTC)
    user = await db["users"].find_one({"tenant_id": principal.tenant_id, "id": principal.user_id})
    if not user:
        raise HTTPException(404, "User account not found")
    previous_status = workload.normalize_availability_status(user.get("availability_status"))
    await db["users"].update_one(
        {"tenant_id": principal.tenant_id, "id": principal.user_id},
        {"$set": {
            "availability_status": next_status,
            "availability_updated_at": now,
            "last_activity_at": now,
            "updated_at": now,
        }},
    )
    refreshed = await db["users"].find_one({"tenant_id": principal.tenant_id, "id": principal.user_id}) or user
    departments_by_id = {d["id"]: d for d in await rbac.list_departments(db, principal.tenant_id, principal.clinic_id)}
    snapshot = (await workload.build_agent_snapshots(
        db,
        principal.tenant_id,
        [refreshed],
        departments_by_id=departments_by_id,
        now=now,
    ))[0]
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "actor_role": principal.role,
        "action": "support_staff.availability_changed",
        "target_id": principal.user_id,
        "metadata": {
            "from": previous_status,
            "to": next_status,
            "reason": (payload.reason or "").strip() or None,
            "is_online": snapshot["is_online"],
            "presence_status": snapshot["presence_status"],
        },
        "created_at": now,
    })
    return {
        "user_id": principal.user_id,
        "availability_status": snapshot["availability_status"],
        "availability_label": snapshot["availability_label"],
        "availability_updated_at": snapshot["availability_updated_at"],
        "is_online": snapshot["is_online"],
        "presence_status": snapshot["presence_status"],
        "presence_reason": snapshot["presence_reason"],
        "active_session_count": snapshot["active_session_count"],
        "active_ticket_count": snapshot["active_ticket_count"],
        "configured_capacity": snapshot["configured_capacity"],
        "remaining_capacity": snapshot["remaining_capacity"],
        "last_activity_at": snapshot["last_activity_at"],
    }


@router.post("/presence/heartbeat")
async def support_presence_heartbeat(
    request: Request,
    principal: MongoPrincipal = Depends(support_agent),
) -> dict[str, Any]:
    """Refresh session connection presence without altering manual availability."""
    db = mongo_database.database()
    now = datetime.now(UTC)
    raw = request.cookies.get("teleconsult_session")
    if not raw:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            raw = auth_header[7:].strip() or None
    if raw:
        await db["user_sessions"].update_one(
            {"token_hash": token_hash(raw), "revoked_at": {"$exists": False}},
            {"$set": {"last_seen_at": now}, "$unset": {"disconnected_at": ""}},
        )
    await db["users"].update_one(
        {"tenant_id": principal.tenant_id, "id": principal.user_id},
        {"$set": {"last_activity_at": now}},
    )
    user = await db["users"].find_one({"tenant_id": principal.tenant_id, "id": principal.user_id}) or {"id": principal.user_id, "tenant_id": principal.tenant_id}
    snap = (await workload.build_agent_snapshots(db, principal.tenant_id, [user], now=now))[0]
    return {
        "user_id": principal.user_id,
        "availability_status": snap["availability_status"],
        "availability_label": snap["availability_label"],
        "is_online": snap["is_online"],
        "presence_status": snap["presence_status"],
        "presence_reason": snap["presence_reason"],
        "active_session_count": snap["active_session_count"],
        "last_activity_at": snap["last_activity_at"],
    }


@router.post("/presence/disconnect")
async def support_presence_disconnect(
    request: Request,
    principal: MongoPrincipal = Depends(support_agent),
) -> dict[str, Any]:
    """Mark the current session disconnected while keeping manual availability unchanged."""
    db = mongo_database.database()
    now = datetime.now(UTC)
    raw = request.cookies.get("teleconsult_session")
    if not raw:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            raw = auth_header[7:].strip() or None
    if raw:
        await db["user_sessions"].update_one(
            {"token_hash": token_hash(raw), "revoked_at": {"$exists": False}},
            {"$set": {"disconnected_at": now}},
        )
    user = await db["users"].find_one({"tenant_id": principal.tenant_id, "id": principal.user_id}) or {"id": principal.user_id, "tenant_id": principal.tenant_id}
    snap = (await workload.build_agent_snapshots(db, principal.tenant_id, [user], now=now))[0]
    return {
        "user_id": principal.user_id,
        "availability_status": snap["availability_status"],
        "availability_label": snap["availability_label"],
        "is_online": snap["is_online"],
        "presence_status": snap["presence_status"],
        "presence_reason": snap["presence_reason"],
        "active_session_count": snap["active_session_count"],
        "last_activity_at": snap["last_activity_at"],
    }


@router.get("/access")
async def support_access_profile(
    principal: MongoPrincipal = Depends(support_agent),
) -> dict[str, Any]:
    """Effective role, departments, modules, capabilities, availability and workload (from MongoDB)."""
    db = mongo_database.database()
    user = await db["users"].find_one({"tenant_id": principal.tenant_id, "id": principal.user_id}) or {}
    departments = (
        await rbac.list_departments(db, principal.tenant_id, principal.clinic_id, active_only=True)
        if rbac.is_staff_admin(principal)
        else await rbac.active_departments_for_ids(db, principal.tenant_id, principal.department_ids)
    )
    modules = (
        list(rbac.SUPPORT_MODULES)
        if rbac.is_staff_admin(principal)
        else [m for m in rbac.SUPPORT_MODULES if rbac.has_module(principal, m)]
    )
    snap_list = (
        await workload.build_agent_snapshots(db, principal.tenant_id, [user])
        if user.get("id")
        else []
    )
    snap = snap_list[0] if snap_list else {}
    return {
        "user_id": principal.user_id,
        "role": principal.role,
        "clinic_id": principal.clinic_id,
        "departments": [{"id": d["id"], "key": d.get("key"), "name": d.get("name")} for d in departments],
        # Active departments a supervisor/admin may transfer tickets into.
        "transfer_departments": [
            {"id": d["id"], "key": d.get("key"), "name": d.get("name")}
            for d in await rbac.list_departments(db, principal.tenant_id, principal.clinic_id, active_only=True)
        ] if rbac.capabilities(principal)["can_transfer_department"] else [],
        "modules": modules,
        "capabilities": rbac.capabilities(principal),
        "permissions_version": int(user.get("permissions_version") or 0),
        "permissions_updated_at": (
            user["permissions_updated_at"].isoformat()
            if hasattr(user.get("permissions_updated_at"), "isoformat") else user.get("permissions_updated_at")
        ),
        "availability_status": snap.get("availability_status", "available"),
        "availability_label": snap.get("availability_label", "Available"),
        "availability_updated_at": snap.get("availability_updated_at"),
        "is_online": snap.get("is_online", False),
        "presence_status": snap.get("presence_status", "offline"),
        "presence_reason": snap.get("presence_reason", "no_active_session"),
        "active_session_count": snap.get("active_session_count", 0),
        "active_ticket_count": snap.get("active_ticket_count", 0),
        "configured_capacity": snap.get("configured_capacity"),
        "remaining_capacity": snap.get("remaining_capacity"),
        "last_activity_at": snap.get("last_activity_at"),
    }


@router.get("/agents")
async def active_support_agents(
    department_id: str = "",
    principal: MongoPrincipal = Depends(support_agent),
) -> dict[str, Any]:
    """Support staff visible to caller with live availability, presence, capacity, and workload."""
    db = mongo_database.database()
    query: dict[str, Any] = {
        "tenant_id": principal.tenant_id,
        "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)},
        "active": {"$ne": False},
    }
    if principal.clinic_id:
        query["clinic_id"] = {"$in": [principal.clinic_id, None]}
    if rbac.is_supervisor(principal):
        allowed_depts = list(principal.department_ids)
        if department_id:
            if department_id not in allowed_depts:
                raise HTTPException(403, "You are not authorized for this department")
            query["department_ids"] = department_id
        else:
            query["department_ids"] = {"$in": allowed_depts}
    elif rbac.is_agent(principal):
        query["id"] = principal.user_id
    elif department_id:
        query["department_ids"] = department_id

    departments_by_id = {d["id"]: d for d in await rbac.list_departments(db, principal.tenant_id, principal.clinic_id)}
    raw_users = [dict(user) async for user in db["users"].find(query).sort("full_name", 1)]
    snapshots = await workload.build_agent_snapshots(
        db,
        principal.tenant_id,
        raw_users,
        departments_by_id=departments_by_id,
    )
    if department_id:
        ranked = workload.rank_and_recommend_agents(
            snapshots,
            allowed_roles=rbac.SUPPORT_DESK_ROLES,
            clinic_id=principal.clinic_id,
            required_department_id=department_id,
        )
        return {
            "items": ranked["items"],
            "total": len(ranked["items"]),
            "eligible_count": ranked["eligible_count"],
            "recommended_agent_id": ranked["recommended_agent_id"],
            "queue_fallback": ranked["queue_fallback"],
            "message": ranked["message"],
        }

    for snap in snapshots:
        snap["eligible_for_assignment"] = (
            snap["active"]
            and snap["availability_status"] == "available"
            and snap["is_online"]
            and not snap["is_overloaded"]
        )
    return {"items": snapshots, "total": len(snapshots)}


@router.get("/tickets/{ticket_id}/recommended-agents")
async def recommended_agents_for_ticket(
    ticket_id: str,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    """Recommend eligible agents for a ticket based on availability, online presence, and workload."""
    db = mongo_database.database()
    caps = rbac.capabilities(principal)
    if not caps["can_assign"]:
        await rbac.record_access_denied(
            db,
            principal,
            action="support_ticket.recommendations_denied",
            target_id=ticket_id,
            reason="role_cannot_assign",
        )
        raise HTTPException(403, "Only supervisors and administrators can view assignment recommendations")

    ticket = await _get_scoped_ticket(db, principal, ticket_id)
    department = await rbac.effective_ticket_department(db, ticket)
    if not department:
        return {
            "ticket_id": ticket_id,
            "department_id": None,
            "department_name": None,
            "eligible_count": 0,
            "recommended_agent_id": None,
            "recommended_agent": None,
            "queue_fallback": "unassigned",
            "message": "Ticket has no active department; retain in unassigned queue.",
            "items": [],
        }

    dept_id = department["id"]
    query: dict[str, Any] = {
        "tenant_id": principal.tenant_id,
        "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)},
        "department_ids": dept_id,
    }
    ticket_clinic = principal.clinic_id or ticket.get("clinic_id")
    if ticket_clinic:
        query["clinic_id"] = {"$in": [ticket_clinic, None]}

    departments_by_id = {d["id"]: d for d in await rbac.list_departments(db, principal.tenant_id, principal.clinic_id)}
    raw_users = [dict(u) async for u in db["users"].find(query).sort("full_name", 1)]
    snapshots = await workload.build_agent_snapshots(
        db,
        principal.tenant_id,
        raw_users,
        departments_by_id=departments_by_id,
        exclude_ticket_id=ticket_id,
    )
    ranked = workload.rank_and_recommend_agents(
        snapshots,
        allowed_roles=rbac.SUPPORT_DESK_ROLES,
        clinic_id=ticket_clinic,
        required_department_id=dept_id,
    )
    return {
        "ticket_id": ticket_id,
        "department_id": dept_id,
        "department_name": department.get("name"),
        "eligible_count": ranked["eligible_count"],
        "total_candidates": ranked["total_candidates"],
        "recommended_agent_id": ranked["recommended_agent_id"],
        "recommended_agent": ranked["recommended_agent"],
        "queue_fallback": ranked["queue_fallback"],
        "message": ranked["message"],
        "items": ranked["items"],
    }


@router.get("/agents/recommendations")
async def department_agent_recommendations(
    department_id: str = "",
    principal: MongoPrincipal = Depends(support_module("team")),
) -> dict[str, Any]:
    """Recommend eligible agents for an authorized department."""
    db = mongo_database.database()
    departments = (
        await rbac.list_departments(db, principal.tenant_id, principal.clinic_id, active_only=True)
        if rbac.is_staff_admin(principal)
        else await rbac.active_departments_for_ids(db, principal.tenant_id, principal.department_ids)
    )
    allowed_dept_ids = [d["id"] for d in departments]
    target_dept_id = department_id or (allowed_dept_ids[0] if allowed_dept_ids else "")
    if not target_dept_id:
        return {"department_id": None, "eligible_count": 0, "recommended_agent_id": None, "queue_fallback": "unassigned", "items": []}
    if not rbac.is_staff_admin(principal) and target_dept_id not in allowed_dept_ids:
        await rbac.record_access_denied(
            db,
            principal,
            action="support_team.recommendations_denied",
            target_id=target_dept_id,
            reason="department_not_authorized",
        )
        raise HTTPException(403, "You are not authorized for this department")

    query: dict[str, Any] = {
        "tenant_id": principal.tenant_id,
        "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)},
        "department_ids": target_dept_id,
    }
    if principal.clinic_id:
        query["clinic_id"] = {"$in": [principal.clinic_id, None]}
    departments_by_id = {d["id"]: d for d in departments}
    raw_users = [dict(u) async for u in db["users"].find(query).sort("full_name", 1)]
    snapshots = await workload.build_agent_snapshots(
        db,
        principal.tenant_id,
        raw_users,
        departments_by_id=departments_by_id,
    )
    ranked = workload.rank_and_recommend_agents(
        snapshots,
        allowed_roles=rbac.SUPPORT_DESK_ROLES,
        clinic_id=principal.clinic_id,
        required_department_id=target_dept_id,
    )
    return {
        "department_id": target_dept_id,
        "department_name": (departments_by_id.get(target_dept_id) or {}).get("name"),
        **ranked,
    }


@router.get("/team")
async def support_team_overview(
    principal: MongoPrincipal = Depends(support_module("team")),
) -> dict[str, Any]:
    """Team monitoring for supervisors/admins: availability, presence, workload, capacity, activity."""
    db = mongo_database.database()
    departments, scope, policy = await asyncio.gather(
        (
            rbac.list_departments(db, principal.tenant_id, principal.clinic_id, active_only=True)
            if rbac.is_staff_admin(principal)
            else rbac.active_departments_for_ids(db, principal.tenant_id, principal.department_ids)
        ),
        rbac.ticket_scope_clause(db, principal),
        workload.get_workload_policy(db, principal.tenant_id),
    )
    department_ids = [d["id"] for d in departments]
    departments_by_id = {d["id"]: d for d in departments}
    member_query: dict[str, Any] = {
        "tenant_id": principal.tenant_id,
        "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)},
        "department_ids": {"$in": department_ids},
    }
    if principal.clinic_id:
        member_query["clinic_id"] = {"$in": [principal.clinic_id, None]}
    open_statuses = ["open", "new", "in_progress", "waiting_for_user", "waiting_for_internal_team", "escalated", "reopened"]
    open_status_patterns = [{"status": {"$regex": f"^{s}$", "$options": "i"}} for s in open_statuses]

    async def _load_members() -> list[dict[str, Any]]:
        return [dict(u) async for u in db["users"].find(member_query).sort("full_name", 1)]

    async def _count_unassigned(dept_id: str) -> tuple[str, int]:
        cnt = await db["support_tickets"].count_documents(rbac.merge_scope(
            {"tenant_id": principal.tenant_id, "department_id": dept_id,
             "assigned_to": None, "$or": open_status_patterns},
            scope,
        ))
        return dept_id, cnt

    raw_members, *unassigned_pairs = await asyncio.gather(
        _load_members(),
        *(_count_unassigned(d["id"]) for d in departments),
    )
    snapshots = await workload.build_agent_snapshots(
        db,
        principal.tenant_id,
        raw_members,
        departments_by_id=departments_by_id,
        policy=policy,
    )
    members = []
    for snap in snapshots:
        authorized_depts = [d for d in snap["department_ids"] if d in department_ids]
        eligible_now = (
            snap["active"]
            and snap["availability_status"] == "available"
            and snap["is_online"]
            and not snap["is_overloaded"]
        )
        members.append({
            **snap,
            "department_ids": authorized_depts,
            "departments": [d for d in snap["departments"] if d["id"] in department_ids],
            "eligible_for_assignment": eligible_now,
        })

    unassigned_by_department = dict(unassigned_pairs)
    return {
        "departments": [
            {
                "id": d["id"],
                "name": d.get("name"),
                "key": d.get("key"),
                "unassigned_open_tickets": unassigned_by_department.get(d["id"], 0),
                "total_members": sum(1 for m in members if d["id"] in m["department_ids"]),
                "eligible_agents": sum(
                    1 for m in members
                    if d["id"] in m["department_ids"] and m["eligible_for_assignment"]
                ),
            }
            for d in departments
        ],
        "members": members,
        "total_members": len(members),
        "workload_policy": policy,
    }


@router.get("/tickets")
async def support_tickets(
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
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    sort_by: str = Query("created_at", pattern="^(created_at|updated_at|priority|sla_due_at)$"),
    sort_order: str = Query("desc", pattern="^(asc|desc|ASC|DESC)$"),
    offset: int | None = None,
    limit: int | None = None,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    db = mongo_database.database()

    # Backward compatibility for offset/limit
    if offset is not None and limit is not None:
        valid_limit = max(1, min(100, limit))
        page = (offset // valid_limit) + 1
        page_size = valid_limit

    base_query = ticket_search.build_ticket_search_query(
        tenant_id=principal.tenant_id,
        q=q,
        status=status,
        priority=priority,
        category=category,
        department_id=department_id,
        assigned_agent=assigned_agent,
        unassigned_only=unassigned_only,
        sla_status=sla_status,
        created_from=created_from,
        created_to=created_to,
        updated_from=updated_from,
        updated_to=updated_to,
        resolved_from=resolved_from,
        resolved_to=resolved_to,
        escalation_status=escalation_status,
        requester_role=requester_role,
    )

    tenant_query = _build_tenant_query(principal)
    scope_clause = await rbac.ticket_scope_clause(db, principal)
    final_query = rbac.merge_scope(base_query, rbac.merge_scope(tenant_query, scope_clause))

    res = await ticket_search.execute_ticket_search(
        db=db,
        tenant_id=principal.tenant_id,
        base_query=final_query,
        page=page,
        page_size=page_size,
        sort_by=sort_by,
        sort_order=sort_order,
    )

    # Enrich items with principal authorization scope
    for item in res.get("items", []):
        _enrich_ticket_response(item, principal)

    return res


@router.get("/tickets/check-related")
async def check_related_support_tickets(
    requester_id: str = "",
    category: str = "",
    appointment_id: str = "",
    payment_id: str = "",
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    db = mongo_database.database()
    target_req_id = requester_id or principal.user_id
    related = await ticket_search.find_related_unresolved_tickets(
        db,
        tenant_id=principal.tenant_id,
        requester_id=target_req_id,
        category=category,
        appointment_id=appointment_id,
        payment_id=payment_id,
    )
    return {"has_related": bool(related), "related_tickets": related}


async def dispatch_support_notification(
    db: Any,
    tenant_id: str,
    recipient_id: str | None,
    notif_type: str,
    title: str,
    message: str,
) -> None:
    if not recipient_id:
        return
    now = datetime.now(UTC)
    clean_message = message.replace("password_hash", "***").replace("mfa_secret", "***")
    await db["notifications"].insert_one({
        "id": str(uuid4()),
        "tenant_id": tenant_id,
        "recipient_id": recipient_id,
        "type": notif_type,
        "title": title,
        "message": clean_message,
        "read_at": None,
        "created_at": now,
    })


@router.post("/tickets")
async def create_support_ticket(
    payload: TicketCreate,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    db = mongo_database.database()
    ticket_id = f"SUP-{secrets_ticket_id()}"
    now = datetime.now(UTC)

    cat, prio = auto_triage_ticket(payload.category, payload.subject, payload.description, payload.priority)
    department = await rbac.resolve_ticket_department(db, principal.tenant_id, cat)
    if department is None:
        raise HTTPException(503, "No active support department is configured")
    if not rbac.is_staff_admin(principal) and department["id"] not in principal.department_ids:
        await rbac.record_access_denied(
            db, principal, action="support_ticket.create_denied", target_id=None,
            reason="department_not_authorized",
            metadata={"category": cat, "department_id": department["id"]},
        )
        raise HTTPException(403, f"You are not authorized for the {department['name']} department")
    # The creator owns the ticket they open (department membership verified above).
    initial_assignee = principal.user_id
    req_id = payload.requester_id or payload.patient_id or payload.doctor_id or principal.user_id
    req_name = payload.requester_name or payload.reporter_name or "Anonymous Requester"
    req_email = payload.requester_email or payload.reporter_email or ""
    req_role = (payload.requester_role or payload.user_type or "PATIENT").upper()

    raw_idem_key = getattr(payload, "idempotency_key", None)
    scoped_key = ticket_search.scope_idempotency_key(principal.tenant_id, req_id, raw_idem_key)
    payload_hash = ticket_search.compute_payload_hash(payload.model_dump())

    if scoped_key:
        existing = await ticket_search.check_idempotent_ticket(db, principal.tenant_id, scoped_key, payload_hash)
        if existing:
            _enrich_ticket_response(existing, principal)
            return existing

    history_entry = {
        "id": str(uuid4()),
        "action": "ticket_created",
        "actor_id": principal.user_id,
        "details": f"Support ticket created and triaged as {cat.upper()} ({prio.upper()} Priority) for {req_name} ({req_role})",
        "created_at": now.isoformat(),
    }

    ticket_doc = {
        "id": ticket_id,
        "ticket_id": ticket_id,
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "requester_id": req_id,
        "requester_name": req_name,
        "requester_email": req_email,
        "requester_role": req_role,
        "patient_id": payload.patient_id or (req_id if req_role == "PATIENT" else None),
        "doctor_id": payload.doctor_id or (req_id if req_role == "DOCTOR" else None),
        "appointment_id": payload.appointment_id or payload.related_record_id,
        "reporter_name": req_name,
        "reporter_email": req_email,
        "user_type": req_role.lower(),
        "subject": payload.subject,
        "description": payload.description,
        "category": cat.upper(),
        "department_id": department["id"],
        "priority": prio.upper(),
        "sla_priority": prio.lower(),
        "sla_due_at": calculate_sla_due_at(now, prio),
        "status": "open",
        "created_by": principal.user_id,          # Logged-in support agent ID
        "created_by_agent_id": principal.user_id, # Explicit support agent reference
        "assigned_to": initial_assignee,
        "escalated_to": None,
        "related_resources": {
            "appointment_id": payload.appointment_id or payload.related_record_id,
            "doctor_id": payload.doctor_id,
            "related_record_id": payload.related_record_id,
        },
        "idempotency_key": scoped_key,
        "payload_hash": payload_hash,
        "version": 1,
        "reopened_count": 0,
        "resolutions": [],
        "notes": [],
        "history": [history_entry],
        "created_at": now,
        "updated_at": now,
        "resolved_at": None,
    }

    sla_cfg = await support_sla.get_tenant_sla_config(db, principal.tenant_id)
    sla_init = support_sla.init_ticket_sla_snapshot(
        {"priority": prio, "department_id": department["id"]},
        sla_cfg,
        created_at=now,
    )
    ticket_doc.update(sla_init)

    try:
        insert_result = await db["support_tickets"].insert_one(ticket_doc)
        if not insert_result.acknowledged:
            raise HTTPException(503, "Support ticket could not be persisted")
    except PyMongoError:
        if scoped_key:
            existing = await db["support_tickets"].find_one({"tenant_id": principal.tenant_id, "idempotency_key": scoped_key})
            if existing:
                _enrich_ticket_response(existing, principal)
                return existing
        raise
    await db["support_ticket_events"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "ticket_id": ticket_id,
        "action": "ticket_created",
        "actor_id": principal.user_id,
        "details": f"Ticket created with category {cat.upper()} and priority {prio.upper()}",
        "created_at": now.isoformat(),
    })

    # Trigger 1: Ticket Created Confirmation to Requester (PRD Section 16)
    await dispatch_support_notification(
        db, principal.tenant_id, req_id,
        "support_ticket_created",
        f"Support Ticket #{ticket_id} Received",
        f"Your support request '{payload.subject}' has been received and assigned reference #{ticket_id}."
    )

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "support_ticket.created",
        "target_id": ticket_id,
        "metadata": {"category": cat, "priority": prio, "department_id": department["id"]},
        "created_at": now,
    })
    persisted_ticket = await db["support_tickets"].find_one({
        "tenant_id": principal.tenant_id,
        "id": ticket_id,
    })
    if not persisted_ticket:
        raise HTTPException(503, "Support ticket persistence could not be confirmed")

    res = _clean(persisted_ticket)
    _enrich_ticket_response(res, principal)
    res["persistence_confirmed"] = True
    return res


@router.patch("/tickets/{ticket_id}")
async def update_support_ticket(
    ticket_id: str,
    payload: TicketUpdate,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    db = mongo_database.database()
    ticket = await _get_scoped_ticket(db, principal, ticket_id)
    caps = rbac.capabilities(principal)

    now = datetime.now(UTC)
    updates: dict[str, Any] = {"updated_at": now}
    if not ticket.get("sla_due_at"):
        original_priority = str(ticket.get("sla_priority") or ticket.get("priority") or "medium").lower()
        original_created_at = _as_utc_datetime(ticket.get("created_at"), fallback=now)
        updates["sla_priority"] = original_priority
        updates["sla_due_at"] = calculate_sla_due_at(original_created_at, original_priority)
    actor_name = await resolve_actor_name(db, principal.tenant_id, principal.user_id)
    history_logs: list[dict[str, Any]] = []
    assignment_changed = False
    assignment_result: dict[str, Any] | None = None
    lifecycle_result: dict[str, Any] | None = None

    if payload.priority:
        updates["priority"] = payload.priority
        history_logs.append({
            "id": str(uuid4()),
            "action": "priority_changed",
            "actor_id": principal.user_id,
            "actor_name": actor_name,
            "actor_role": principal.role,
            "details": f"Priority updated to {payload.priority.title()}",
            "created_at": now.isoformat(),
        })

    # Department transfer (supervisor/admin only).
    current_department = await rbac.effective_ticket_department(db, ticket)
    target_department: dict[str, Any] | None = None
    if payload.department_id and payload.department_id != (current_department or {}).get("id"):
        if not caps["can_transfer_department"]:
            await rbac.record_access_denied(
                db, principal, action="support_ticket.transfer_denied", target_id=ticket_id,
                reason="role_cannot_transfer", metadata={"requested_department_id": payload.department_id},
            )
            raise HTTPException(403, "Only supervisors and administrators can transfer tickets between departments")
        department_query: dict[str, Any] = {
            "tenant_id": principal.tenant_id, "id": payload.department_id, "active": True,
        }
        target_department = await db["support_departments"].find_one(department_query, {"_id": 0})
        if not target_department or (
            principal.clinic_id and target_department.get("clinic_id") not in (None, principal.clinic_id)
        ):
            raise HTTPException(422, "Target department is not an active department in your organisation")
        updates["department_id"] = target_department["id"]
        history_logs.append({
            "id": str(uuid4()),
            "action": "department_transferred",
            "actor_id": principal.user_id,
            "actor_name": actor_name,
            "actor_role": principal.role,
            "details": f"Transferred from {(current_department or {}).get('name', 'Unrouted')} to {target_department['name']}",
            "created_at": now.isoformat(),
        })
        current_assignee = ticket.get("assigned_to")
        if current_assignee and "assigned_to" not in payload.model_fields_set:
            assignee_doc = await db["users"].find_one({"tenant_id": principal.tenant_id, "id": current_assignee})
            if not assignee_doc or target_department["id"] not in (assignee_doc.get("department_ids") or []):
                updates["assigned_to"] = None
                updates["assigned_to_name"] = None
                assignment_changed = True
                history_logs.append({
                    "id": str(uuid4()),
                    "action": "unassigned",
                    "actor_id": principal.user_id,
                    "actor_name": actor_name,
                    "actor_role": principal.role,
                    "details": "Unassigned on transfer: previous assignee is not in the target department",
                    "created_at": now.isoformat(),
                })
    routing_department = target_department or current_department

    if payload.escalated_to:
        # Req 9: Separate ticket status from escalation; never force status to "escalated".
        updates["escalated_to"] = payload.escalated_to
        history_logs.append({
            "id": str(uuid4()),
            "action": "escalated",
            "actor_id": principal.user_id,
            "actor_name": actor_name,
            "actor_role": principal.role,
            "details": f"Escalated to specialist team: {payload.escalated_to}",
            "created_at": now.isoformat(),
        })

    note_entry = None
    if payload.note:
        note_entry = {
            "id": str(uuid4()),
            "author_id": principal.user_id,
            "author_name": actor_name,
            "text": payload.note,
            "created_at": now.isoformat(),
            "internal_only": True,
        }

    new_assignee_id: str | None = None
    previous_assignee_id = ticket.get("assigned_to") or None
    if "assigned_to" in payload.model_fields_set:
        new_assignee_id = (payload.assigned_to or "").strip() or None
        if not caps["can_assign"] and new_assignee_id != previous_assignee_id:
            await rbac.record_access_denied(
                db, principal, action="support_ticket.assignment_denied", target_id=ticket_id,
                reason="role_cannot_assign", metadata={"requested_assignee": new_assignee_id},
            )
            raise HTTPException(403, "Only supervisors and administrators can assign or reassign tickets")

    if payload.status:
        extra_notes: list[dict[str, Any]] | None = None
        if note_entry is not None and not new_assignee_id:
            history_logs.append({
                "id": note_entry["id"],
                "action": "note_added",
                "actor_id": principal.user_id,
                "actor_name": actor_name,
                "actor_role": principal.role,
                "details": "Internal support note added",
                "created_at": now.isoformat(),
                "internal_only": True,
            })
            extra_notes = [note_entry]

        if "assigned_to" in payload.model_fields_set and not new_assignee_id:
            assignment_changed = previous_assignee_id is not None
            updates["assigned_to"] = None
            updates["assigned_to_name"] = None
            if assignment_changed:
                previous_name = ticket.get("assigned_to_name") or previous_assignee_id or "Unassigned"
                history_logs.append({
                    "id": str(uuid4()),
                    "action": "unassigned",
                    "actor_id": principal.user_id,
                    "actor_name": actor_name,
                    "actor_role": principal.role,
                    "details": f"Assignment changed from {previous_name} to Unassigned",
                    "created_at": now.isoformat(),
                })

        lifecycle_result = await lifecycle.transition_ticket_status(
            db,
            client=mongo_database.client,
            tenant_id=principal.tenant_id,
            ticket_id=ticket_id,
            target_status=payload.status,
            actor_id=principal.user_id,
            actor_name=actor_name,
            actor_role=principal.role,
            actor_category=lifecycle.actor_category_for_principal(principal),
            resolution_summary=payload.resolution_summary or payload.note,
            reason=payload.reason or payload.note,
            expected_version=payload.expected_version,
            extra_updates=updates,
            extra_history=history_logs,
            extra_notes=extra_notes,
            now=now,
            principal_for_audit=principal,
        )
        # Events and audit logs for lifecycle_result were already persisted atomically.
        history_logs = []
        updates = dict(lifecycle_result["ticket"])

        if new_assignee_id:
            eligible_roles = set(rbac.SUPPORT_DESK_ROLES)
            if rbac.is_staff_admin(principal):
                eligible_roles |= rbac.STAFF_ADMIN_ROLES
            assignment_result = await workload.assign_ticket_with_capacity_guard(
                db,
                client=mongo_database.client,
                principal=principal,
                ticket_id=ticket_id,
                new_assignee_id=new_assignee_id,
                allowed_roles=eligible_roles,
                clinic_id=principal.clinic_id or ticket.get("clinic_id"),
                routing_department_id=(routing_department or {}).get("id"),
                base_updates={"updated_at": now},
                history_logs=[],
                note_entry=note_entry,
                now=now,
            )
            assignment_changed = assignment_result["assignment_changed"]
            updates["assigned_to"] = assignment_result["assigned_to"]
            updates["assigned_to_name"] = assignment_result["assigned_to_name"]
            history_logs = assignment_result["history_logs"]
    elif new_assignee_id:
        eligible_roles = set(rbac.SUPPORT_DESK_ROLES)
        if rbac.is_staff_admin(principal):
            eligible_roles |= rbac.STAFF_ADMIN_ROLES
        assignment_result = await workload.assign_ticket_with_capacity_guard(
            db,
            client=mongo_database.client,
            principal=principal,
            ticket_id=ticket_id,
            new_assignee_id=new_assignee_id,
            allowed_roles=eligible_roles,
            clinic_id=principal.clinic_id or ticket.get("clinic_id"),
            routing_department_id=(routing_department or {}).get("id"),
            base_updates=updates,
            history_logs=history_logs,
            note_entry=note_entry,
            now=now,
        )
        assignment_changed = assignment_result["assignment_changed"]
        updates["assigned_to"] = assignment_result["assigned_to"]
        updates["assigned_to_name"] = assignment_result["assigned_to_name"]
        history_logs = assignment_result["history_logs"]
    else:
        if "assigned_to" in payload.model_fields_set:
            assignment_changed = previous_assignee_id is not None
            updates["assigned_to"] = None
            updates["assigned_to_name"] = None
            previous_name = ticket.get("assigned_to_name") or previous_assignee_id or "Unassigned"
            if assignment_changed:
                history_logs.append({
                    "id": str(uuid4()),
                    "action": "unassigned",
                    "actor_id": principal.user_id,
                    "details": f"Assignment changed from {previous_name} to Unassigned",
                    "created_at": now.isoformat(),
                })
        if note_entry is not None:
            history_logs.append({
                "id": str(uuid4()),
                "action": "note_added",
                "actor_id": principal.user_id,
                "details": "Internal support note added",
                "created_at": now.isoformat(),
                "internal_only": True,
            })
            await db["support_tickets"].update_one(
                {"tenant_id": principal.tenant_id, "id": ticket_id},
                {"$push": {"notes": note_entry, "history": {"$each": history_logs}}, "$set": updates},
            )
        elif history_logs:
            await db["support_tickets"].update_one(
                {"tenant_id": principal.tenant_id, "id": ticket_id},
                {"$push": {"history": {"$each": history_logs}}, "$set": updates},
            )
        else:
            await db["support_tickets"].update_one(
                {"tenant_id": principal.tenant_id, "id": ticket_id},
                {"$set": updates},
            )

    for log_item in history_logs:
        details_val = payload.note if log_item.get("action") == "note_added" and payload.note else log_item["details"]
        evt_id = note_entry["id"] if (note_entry and log_item.get("action") == "note_added") else log_item["id"]
        await db["support_ticket_events"].insert_one({
            "id": evt_id,
            "tenant_id": principal.tenant_id,
            "ticket_id": ticket_id,
            "action": log_item["action"],
            "actor_id": principal.user_id,
            "details": details_val,
            "created_at": log_item["created_at"],
        })

    if payload.escalated_to:
        await ensure_ticket_escalation(
            db,
            {**ticket, **updates, "escalated_to": payload.escalated_to},
            actor_id=principal.user_id,
            clinic_id=principal.clinic_id,
            now=now,
        )

    # PRD Section 16 Specific Notification Dispatch Triggers
    req_id = ticket.get("requester_id") or ticket.get("patient_id") or ticket.get("created_by")
    notification_assignee = updates.get("assigned_to") or ticket.get("assigned_to")

    if assignment_changed and updates.get("assigned_to"):
        # Trigger 2: Ticket assigned -> Alert to support agent
        await dispatch_support_notification(
            db, principal.tenant_id, updates["assigned_to"],
            "support_ticket_assigned",
            f"Ticket #{ticket_id} Assigned to You",
            f"Support ticket #{ticket_id} ('{ticket.get('subject')}') has been assigned to you."
        )

    if payload.status:
        st_upper = (lifecycle_result["new_status"] if lifecycle_result else payload.status).upper()
        if st_upper == "WAITING_FOR_USER":
            # Trigger 3: Agent requests info -> Message to requester
            await dispatch_support_notification(
                db, principal.tenant_id, req_id,
                "support_ticket_info_requested",
                f"Action Required: Ticket #{ticket_id}",
                f"Support agent requested additional information regarding ticket '{ticket.get('subject')}'. Please reply in your Help & Support portal."
            )
        elif st_upper == "WAITING_FOR_INTERNAL_TEAM":
            await dispatch_support_notification(
                db, principal.tenant_id, req_id,
                "support_ticket_waiting_internal",
                f"Internal Review: Ticket #{ticket_id}",
                f"Support ticket #{ticket_id} ('{ticket.get('subject')}') is awaiting an internal team update."
            )
        elif st_upper == "RESOLVED":
            # Trigger 6: Ticket resolved -> Resolution notification to requester
            await dispatch_support_notification(
                db, principal.tenant_id, req_id,
                "support_ticket_resolved",
                f"Support Ticket #{ticket_id} Resolved",
                f"Your support ticket #{ticket_id} ('{ticket.get('subject')}') has been resolved. Please confirm resolution or reopen if the issue persists."
            )
        elif st_upper == "REOPENED":
            # Trigger 7: Ticket reopened -> Alert to assigned agent or department supervisors
            if lifecycle_result and lifecycle_result.get("reopened_to_unassigned_queue"):
                dept_id_val = (routing_department or {}).get("id") or ticket.get("department_id")
                if dept_id_val:
                    sups = await db["users"].find({
                        "tenant_id": principal.tenant_id,
                        "role": rbac.SUPPORT_SUPERVISOR_ROLE,
                        "department_ids": dept_id_val,
                        "active": True,
                    }).to_list(20)
                    for sup_doc in sups:
                        await dispatch_support_notification(
                            db, principal.tenant_id, sup_doc["id"],
                            "support_ticket_reopened_unassigned",
                            f"Reopened Ticket #{ticket_id} Returned to Unassigned Queue",
                            f"Ticket #{ticket_id} was reopened and returned to the unassigned queue ({lifecycle_result.get('reopen_capacity_reason')}).",
                        )
            else:
                await dispatch_support_notification(
                    db, principal.tenant_id, notification_assignee,
                    "support_ticket_reopened",
                    f"Support Ticket #{ticket_id} Reopened",
                    f"Ticket #{ticket_id} ('{ticket.get('subject')}') was reopened."
                )
        elif st_upper == "CLOSED":
            # Trigger 8: Ticket closed -> Closure confirmation to requester
            await dispatch_support_notification(
                db, principal.tenant_id, req_id,
                "support_ticket_closed",
                f"Support Ticket #{ticket_id} Closed",
                f"Support ticket #{ticket_id} has been closed."
            )

    if payload.escalated_to:
        # Trigger 4: Ticket escalated -> Notification to destination team
        await dispatch_support_notification(
            db, principal.tenant_id, payload.escalated_to,
            "support_ticket_escalated",
            f"Support Ticket #{ticket_id} Escalated",
            f"Ticket #{ticket_id} ('{ticket.get('subject')}') has been escalated to {payload.escalated_to}."
        )

    audit_metadata = {
        "status": payload.status,
        "priority": payload.priority,
        "escalated_to": payload.escalated_to,
    }
    audit_action = "support_ticket.updated"
    if assignment_changed:
        audit_action = "support_ticket.assignment_changed"
        audit_metadata.update({
            "assignment_type": "unassigned" if not updates.get("assigned_to") else ("reassigned" if previous_assignee_id else "assigned"),
            "previous_assigned_to": ticket.get("assigned_to"),
            "assigned_to": updates.get("assigned_to"),
            "assigned_to_name": updates.get("assigned_to_name"),
            "department_id": (routing_department or {}).get("id"),
            **({
                "agent_active_ticket_count": assignment_result["agent_active_ticket_count"],
                "agent_configured_capacity": assignment_result["agent_configured_capacity"],
            } if assignment_result else {}),
        })
    if target_department:
        await db["audit_logs"].insert_one({
            "id": str(uuid4()),
            "tenant_id": principal.tenant_id,
            "clinic_id": principal.clinic_id,
            "actor_id": principal.user_id,
            "actor_role": principal.role,
            "action": "support_ticket.department_transferred",
            "target_id": ticket_id,
            "metadata": {
                "from_department_id": (current_department or {}).get("id"),
                "to_department_id": target_department["id"],
                "previous_assigned_to": ticket.get("assigned_to"),
                "assigned_to": updates.get("assigned_to", ticket.get("assigned_to")),
            },
            "created_at": now,
        })

    if not lifecycle_result or assignment_changed or payload.priority or payload.escalated_to or payload.note:
        await db["audit_logs"].insert_one({
            "id": str(uuid4()),
            "tenant_id": principal.tenant_id,
            "actor_id": principal.user_id,
            "action": audit_action,
            "target_id": ticket_id,
            "metadata": audit_metadata,
            "created_at": now,
        })

    updated_ticket = await db["support_tickets"].find_one({"tenant_id": principal.tenant_id, "id": ticket_id})
    res = _clean(updated_ticket or {})
    if lifecycle_result and lifecycle_result.get("reopened_to_unassigned_queue"):
        res["reopened_to_unassigned_queue"] = True
        res["reopen_capacity_reason"] = lifecycle_result.get("reopen_capacity_reason")
    _enrich_ticket_response(res, principal)
    return res


def secrets_ticket_id() -> str:
    import secrets
    return f"{secrets.randbelow(899999) + 100000}"


class EscalationCreate(BaseModel):
    original_ticket_id: str = Field(min_length=3, max_length=100)
    escalation_category: str = Field(min_length=3, max_length=50) # account_security, video_infrastructure, refund_approval, doctor_approval, platform_outage, privacy_concern, application_defect
    destination_team: str = Field(min_length=3, max_length=100)  # Security & Operations, Technical Operations, Authorized Finance, Clinic Administrator, Operations, Security / Privacy Officer, Engineering
    priority: str = Field(default="high", max_length=20)          # low, medium, high, urgent
    reason: str = Field(min_length=3, max_length=1000)
    impact_description: str = Field(min_length=3, max_length=1000)
    supporting_references: dict[str, Any] | None = None
    expected_follow_up: str | None = Field(default="4 hours", max_length=50)
    incident_id: str | None = None                                # e.g. INC-8821


class EscalationUpdate(BaseModel):
    status: str | None = Field(default=None, pattern="^(PENDING|ACCEPTED|IN_PROGRESS|REASSIGNED|REJECTED|RESOLVED|CLOSED)$")
    assigned_owner: str | None = None
    destination_team: str | None = None
    rejection_reason: str | None = Field(default=None, max_length=1000)
    incident_id: str | None = None
    resolution_summary: str | None = Field(default=None, max_length=1000)
    note: str | None = Field(default=None, max_length=1000)


ESCALATION_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "PENDING": {"ACCEPTED", "IN_PROGRESS", "REASSIGNED", "RESOLVED", "REJECTED"},
    "ACCEPTED": {"IN_PROGRESS", "REASSIGNED", "RESOLVED", "REJECTED"},
    "IN_PROGRESS": {"REASSIGNED", "RESOLVED", "REJECTED"},
    "REASSIGNED": {"ACCEPTED", "IN_PROGRESS", "RESOLVED", "REJECTED"},
    "RESOLVED": {"CLOSED"},
    "REJECTED": set(),
    "CLOSED": set(),
}


ESCALATION_TEAM_MAP = {
    "account_security": "Security & Operations",
    "video_infrastructure": "Technical Operations",
    "refund_approval": "Authorized Finance",
    "doctor_approval": "Clinic Administrator",
    "platform_outage": "Operations",
    "privacy_concern": "Security / Privacy Officer",
    "application_defect": "Engineering",
}


async def ensure_ticket_escalation(
    db: Any,
    ticket: dict[str, Any],
    *,
    actor_id: str,
    clinic_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Persist one escalation record for an escalated support ticket."""
    ticket_id = str(ticket.get("id") or ticket.get("ticket_id") or "")
    tenant_id = str(ticket.get("tenant_id") or "")
    destination_team = str(ticket.get("escalated_to") or "").strip()
    if not ticket_id or not tenant_id or not destination_team:
        return None

    existing = await db["support_escalations"].find_one({
        "tenant_id": tenant_id,
        "original_ticket_id": ticket_id,
    })
    if existing:
        return existing

    timestamp = now or datetime.now(UTC)
    escalation_id = f"ESC-{secrets_ticket_id()}"
    priority = str(ticket.get("priority") or "high").lower()
    category = str(ticket.get("category") or "general").lower()
    issue = str(ticket.get("description") or ticket.get("subject") or "Escalated support issue")
    history_entry = {
        "id": str(uuid4()),
        "action": "escalation_created",
        "actor_id": actor_id,
        "details": f"Escalated to {destination_team} (Status: PENDING)",
        "created_at": timestamp.isoformat(),
    }
    doc = {
        "id": escalation_id,
        "tenant_id": tenant_id,
        "clinic_id": ticket.get("clinic_id") or clinic_id,
        "original_ticket_id": ticket_id,
        "ticket_subject": ticket.get("subject", ""),
        "issue": issue,
        "escalation_category": category,
        "destination_team": destination_team,
        "priority": priority,
        "reason": issue,
        "impact_description": issue,
        "status": "PENDING",
        "assigned_owner": None,
        "rejection_reason": None,
        "incident_id": None,
        "supporting_references": {
            "patient_id": ticket.get("patient_id"),
            "doctor_id": ticket.get("doctor_id"),
            "appointment_id": ticket.get("appointment_id"),
        },
        "expected_follow_up": "4 hours",
        "notes": [],
        "history": [history_entry],
        "created_by": actor_id,
        "created_at": timestamp,
        "escalation_timestamp": timestamp,
        "updated_at": timestamp,
        "source": "ticket_escalation",
    }
    try:
        result = await db["support_escalations"].insert_one(doc)
        if not result.acknowledged:
            raise HTTPException(503, "Escalation record could not be persisted")
    except Exception as exc:
        if "DuplicateKeyError" in type(exc).__name__ or "E11000" in str(exc):
            existing_dup = await db["support_escalations"].find_one({
                "tenant_id": tenant_id,
                "original_ticket_id": ticket_id,
            })
            if existing_dup:
                return existing_dup
        raise

    await db["support_tickets"].update_one(
        {"tenant_id": tenant_id, "id": ticket_id},
        {"$set": {"escalation_id": escalation_id, "updated_at": timestamp}},
    )
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": tenant_id,
        "actor_id": actor_id,
        "action": "escalation.created",
        "target_id": escalation_id,
        "metadata": {
            "ticket_id": ticket_id,
            "team": destination_team,
            "priority": priority,
            "source": "ticket_escalation",
        },
        "created_at": timestamp,
    })
    return doc


# ============================================================================
# Screen 6: Inter-Team Escalations Management (PRD Section 10)
# ============================================================================

@router.get("/escalations")
async def list_escalations(
    status: str = "",
    destination_team: str = "",
    priority: str = "",
    ticket_id: str = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    principal: MongoPrincipal = Depends(support_module("escalations")),
) -> dict[str, Any]:
    db = mongo_database.database()
    ticket_scope = await rbac.ticket_scope_clause(db, principal)
    escalated_tickets = db["support_tickets"].find(rbac.merge_scope(_scoped_query(
        principal,
        {"escalated_to": {"$nin": [None, ""]}},
    ), ticket_scope))
    async for ticket in escalated_tickets:
        await ensure_ticket_escalation(
            db,
            ticket,
            actor_id=principal.user_id,
            clinic_id=principal.clinic_id,
        )

    extra: dict[str, Any] = {}
    if status:
        extra["status"] = status
    if destination_team:
        extra["destination_team"] = destination_team
    if priority:
        extra["priority"] = priority
    if ticket_id:
        extra["original_ticket_id"] = ticket_id
    query = _scoped_query(principal, extra or None)
    if ticket_scope is not None:
        visible_ticket_ids = await db["support_tickets"].distinct(
            "id", rbac.merge_scope({"tenant_id": principal.tenant_id}, ticket_scope),
        )
        query = {"$and": [query, {"original_ticket_id": {"$in": visible_ticket_ids}}]}

    items = [_clean(x) async for x in db["support_escalations"].find(query).sort("created_at", -1).skip(offset).limit(limit)]
    total = await db["support_escalations"].count_documents(query)
    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.post("/escalations")
async def create_escalation(
    payload: EscalationCreate,
    principal: MongoPrincipal = Depends(support_module("escalations")),
) -> dict[str, Any]:
    db = mongo_database.database()
    try:
        ticket = await _get_scoped_ticket(db, principal, payload.original_ticket_id)
    except HTTPException as exc:
        raise HTTPException(404, "Original support ticket not found") from exc

    if payload.incident_id:
        inc = await db["secops_incidents"].find_one({"tenant_id": principal.tenant_id, "id": payload.incident_id})
        if not _clinic_accessible(inc, principal):
            raise HTTPException(404, "Linked incident record not found")

    existing = await db["support_escalations"].find_one({
        "tenant_id": principal.tenant_id,
        "original_ticket_id": payload.original_ticket_id,
    })
    if existing:
        if not _clinic_accessible(existing, principal):
            raise HTTPException(404, "Escalation record not found")
        return _clean(existing)

    now = datetime.now(UTC)
    escalation_id = f"ESC-{secrets_ticket_id()}"
    team = payload.destination_team or ESCALATION_TEAM_MAP.get(payload.escalation_category, "Engineering")

    history_entry = {
        "id": str(uuid4()),
        "action": "escalation_created",
        "actor_id": principal.user_id,
        "details": f"Escalated to {team} (Status: PENDING)",
        "created_at": now.isoformat(),
    }

    doc = {
        "id": escalation_id,
        "tenant_id": principal.tenant_id,
        "clinic_id": ticket.get("clinic_id") or principal.clinic_id,
        "original_ticket_id": payload.original_ticket_id,
        "ticket_subject": ticket.get("subject", ""),
        "issue": ticket.get("description") or payload.reason,
        "escalation_category": payload.escalation_category,
        "destination_team": team,
        "priority": payload.priority,
        "reason": payload.reason,
        "impact_description": payload.impact_description,
        "status": "PENDING",
        "assigned_owner": None,
        "rejection_reason": None,
        "incident_id": payload.incident_id,
        "supporting_references": payload.supporting_references or {
            "patient_id": ticket.get("patient_id"),
            "doctor_id": ticket.get("doctor_id"),
            "appointment_id": ticket.get("appointment_id"),
        },
        "expected_follow_up": payload.expected_follow_up or "4 hours",
        "notes": [],
        "history": [history_entry],
        "created_by": principal.user_id,
        "created_at": now,
        "escalation_timestamp": now,
        "updated_at": now,
    }

    try:
        await db["support_escalations"].insert_one(doc)
    except Exception as exc:
        if "DuplicateKeyError" in type(exc).__name__ or "E11000" in str(exc):
            existing_dup = await db["support_escalations"].find_one({
                "tenant_id": principal.tenant_id,
                "original_ticket_id": payload.original_ticket_id,
            })
            if existing_dup:
                return _clean(existing_dup)
        raise

    ticket_history_entry = {
        "id": str(uuid4()),
        "action": "escalated",
        "actor_id": principal.user_id,
        "details": f"Escalated via {escalation_id} to {team} ({payload.priority.upper()})",
        "created_at": now.isoformat(),
    }
    await db["support_tickets"].update_one(
        {"tenant_id": principal.tenant_id, "id": payload.original_ticket_id},
        {"$set": {"escalated_to": team, "escalation_id": escalation_id, "priority": payload.priority, "updated_at": now},
         "$push": {"history": ticket_history_entry}},
    )

    if payload.incident_id:
        inc_event = {
            "id": str(uuid4()),
            "action": "support_escalation_linked",
            "actor_id": principal.user_id,
            "details": f"Linked support escalation {escalation_id} for ticket #{payload.original_ticket_id}",
            "created_at": now.isoformat(),
        }
        await db["secops_incidents"].update_one(
            {"tenant_id": principal.tenant_id, "id": payload.incident_id},
            {
                "$addToSet": {
                    "linked_support_tickets": payload.original_ticket_id,
                    "linked_ticket_ids": payload.original_ticket_id,
                },
                "$push": {"history": inc_event},
                "$set": {"updated_at": now},
            },
        )
        await db["secops_incident_events"].insert_one({
            "id": inc_event["id"],
            "tenant_id": principal.tenant_id,
            "incident_id": payload.incident_id,
            "action": inc_event["action"],
            "actor_id": principal.user_id,
            "details": inc_event["details"],
            "created_at": inc_event["created_at"],
        })

    # Trigger 4: Ticket escalated -> Notification to destination team (PRD Section 16)
    await dispatch_support_notification(
        db, principal.tenant_id, team,
        "support_ticket_escalated",
        f"Escalation {escalation_id} to {team}",
        f"Ticket #{payload.original_ticket_id} ('{ticket.get('subject')}') escalated to {team}."
    )

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "escalation.created",
        "target_id": escalation_id,
        "metadata": {"ticket_id": payload.original_ticket_id, "team": team, "priority": payload.priority},
        "created_at": now,
    })

    return _clean(doc)


@router.patch("/escalations/{escalation_id}")
async def update_escalation(
    escalation_id: str,
    payload: EscalationUpdate,
    principal: MongoPrincipal = Depends(support_module("escalations")),
) -> dict[str, Any]:
    db = mongo_database.database()
    esc = await db["support_escalations"].find_one({"tenant_id": principal.tenant_id, "id": escalation_id})
    if not _clinic_accessible(esc, principal) or not await rbac.ticket_in_scope(
        db, principal, str(esc.get("original_ticket_id") or "")
    ):
        raise HTTPException(404, "Escalation record not found")
    if not rbac.capabilities(principal)["can_manage_escalations"]:
        await rbac.record_access_denied(
            db, principal, action="escalation.manage_denied", target_id=escalation_id,
            reason="role_cannot_manage_escalations",
        )
        raise HTTPException(403, "Only supervisors and administrators can manage escalations")

    if payload.incident_id:
        inc = await db["secops_incidents"].find_one({"tenant_id": principal.tenant_id, "id": payload.incident_id})
        if not _clinic_accessible(inc, principal):
            raise HTTPException(404, "Linked incident record not found")

    now = datetime.now(UTC)
    updates: dict[str, Any] = {"updated_at": now}
    history_logs = []
    current_status = str(esc.get("status") or "PENDING").upper()
    requested_status = payload.status
    if payload.destination_team:
        requested_status = "REASSIGNED"
    elif payload.assigned_owner and (not requested_status or requested_status == "PENDING"):
        requested_status = "ACCEPTED"

    if requested_status == current_status:
        raise HTTPException(409, f"Escalation is already {current_status}")
    if requested_status:
        allowed_statuses = ESCALATION_STATUS_TRANSITIONS.get(current_status, set())
        if requested_status not in allowed_statuses:
            raise HTTPException(
                409,
                f"Escalation cannot transition from {current_status} to {requested_status}",
            )

    if payload.status:
        if payload.status == "REJECTED" and not payload.rejection_reason:
            raise HTTPException(422, "A rejection_reason is required when status is REJECTED")
        if payload.status == "RESOLVED" and not (payload.resolution_summary or "").strip():
            raise HTTPException(422, "A resolution_summary is required when status is RESOLVED")
        updates["status"] = payload.status
        status_details = f"Escalation status changed to {payload.status}"
        if payload.status == "RESOLVED":
            status_details = f"Escalation resolved: {payload.resolution_summary.strip()}"
        history_logs.append({
            "id": str(uuid4()),
            "action": f"status_{payload.status.lower()}",
            "actor_id": principal.user_id,
            "details": status_details,
            "created_at": now.isoformat(),
        })
        if payload.status == "RESOLVED":
            updates["resolved_at"] = now
            updates["resolved_by"] = principal.user_id

    if payload.assigned_owner:
        updates["assigned_owner"] = payload.assigned_owner
        if not payload.status or payload.status == "PENDING":
            updates["status"] = "ACCEPTED"

    if payload.destination_team:
        updates["destination_team"] = payload.destination_team
        updates["status"] = "REASSIGNED"

    if payload.rejection_reason:
        updates["rejection_reason"] = payload.rejection_reason

    if payload.incident_id:
        updates["incident_id"] = payload.incident_id

    if payload.resolution_summary:
        updates["resolution_summary"] = payload.resolution_summary.strip()

    if payload.note:
        note_entry = {
            "id": str(uuid4()),
            "author_id": principal.user_id,
            "text": payload.note,
            "created_at": now.isoformat(),
        }
        await db["support_escalations"].update_one(
            {"tenant_id": principal.tenant_id, "id": escalation_id},
            {"$push": {"notes": note_entry, "history": {"$each": history_logs}}, "$set": updates},
        )
    elif history_logs:
        await db["support_escalations"].update_one(
            {"tenant_id": principal.tenant_id, "id": escalation_id},
            {"$push": {"history": {"$each": history_logs}}, "$set": updates},
        )
    else:
        await db["support_escalations"].update_one(
            {"tenant_id": principal.tenant_id, "id": escalation_id},
            {"$set": updates},
        )

    if requested_status == "ACCEPTED":
        team_name = esc.get("destination_team") or "Specialist Team"
        acc_details = f"{team_name} Escalation Accepted"
        ticket_accepted_entry = {
            "id": str(uuid4()),
            "action": "escalation_accepted",
            "actor_id": principal.user_id,
            "details": acc_details,
            "created_at": now.isoformat(),
        }
        await db["support_tickets"].update_one(
            {"tenant_id": principal.tenant_id, "id": esc["original_ticket_id"]},
            {"$push": {"history": ticket_accepted_entry}},
        )
        await db["support_ticket_events"].insert_one({
            "id": ticket_accepted_entry["id"],
            "tenant_id": principal.tenant_id,
            "ticket_id": esc["original_ticket_id"],
            "action": "escalation_accepted",
            "actor_id": principal.user_id,
            "details": acc_details,
            "created_at": now.isoformat(),
        })

    if payload.status == "RESOLVED":
        team_name = esc.get("destination_team") or "Specialist Team"
        res_summary = (payload.resolution_summary or "").strip()
        esc_resolved_details = f"{team_name} Escalation Resolved: {res_summary}" if res_summary else f"{team_name} Escalation Resolved"

        ticket_resolved_entry = {
            "id": str(uuid4()),
            "action": "escalation_resolved",
            "actor_id": principal.user_id,
            "details": esc_resolved_details,
            "created_at": now.isoformat(),
        }
        ticket_status_entry = {
            "id": str(uuid4()),
            "action": "status_changed",
            "actor_id": principal.user_id,
            "details": "Support ticket returned to IN_PROGRESS for agent verification",
            "created_at": (now + timedelta(milliseconds=10)).isoformat(),
        }

        orig_ticket = await db["support_tickets"].find_one({
            "tenant_id": principal.tenant_id,
            "id": esc["original_ticket_id"],
        })
        orig_status = str(orig_ticket.get("status") or "open").lower() if orig_ticket else "open"

        ticket_set_dict: dict[str, Any] = {
            "updated_at": now,
            "escalation_resolved": True,
            "escalation_resolution_summary": res_summary,
        }
        history_push = [ticket_resolved_entry]

        if orig_status in {"escalated", "open", "new"}:
            ticket_set_dict["status"] = "in_progress"
            history_push.append(ticket_status_entry)

        await db["support_tickets"].update_one(
            {"tenant_id": principal.tenant_id, "id": esc["original_ticket_id"]},
            {
                "$set": ticket_set_dict,
                "$push": {"history": {"$each": history_push}},
            },
        )

        await db["support_ticket_events"].insert_one({
            "id": ticket_resolved_entry["id"],
            "tenant_id": principal.tenant_id,
            "ticket_id": esc["original_ticket_id"],
            "action": "escalation_resolved",
            "actor_id": principal.user_id,
            "details": esc_resolved_details,
            "created_at": now.isoformat(),
        })

        if orig_status in {"escalated", "open", "new"}:
            await db["support_ticket_events"].insert_one({
                "id": ticket_status_entry["id"],
                "tenant_id": principal.tenant_id,
                "ticket_id": esc["original_ticket_id"],
                "action": "status_changed",
                "actor_id": principal.user_id,
                "details": "Support ticket returned to IN_PROGRESS for agent verification",
                "created_at": (now + timedelta(milliseconds=10)).isoformat(),
            })

    # Bidirectional sync to linked SecOps incident (if any)
    effective_incident_id = payload.incident_id or esc.get("incident_id")
    if effective_incident_id and (payload.incident_id or payload.status or payload.assigned_owner or payload.resolution_summary):
        inc_event = {
            "id": str(uuid4()),
            "action": "support_escalation_synced",
            "actor_id": principal.user_id,
            "details": f"Escalation {escalation_id} synced ({updates.get('status') or current_status})",
            "created_at": now.isoformat(),
        }
        await db["secops_incidents"].update_one(
            {"tenant_id": principal.tenant_id, "id": effective_incident_id},
            {
                "$addToSet": {
                    "linked_support_tickets": esc["original_ticket_id"],
                    "linked_ticket_ids": esc["original_ticket_id"],
                },
                "$push": {"history": inc_event},
                "$set": {"updated_at": now},
            },
        )
        await db["secops_incident_events"].insert_one({
            "id": inc_event["id"],
            "tenant_id": principal.tenant_id,
            "incident_id": effective_incident_id,
            "action": inc_event["action"],
            "actor_id": principal.user_id,
            "details": inc_event["details"],
            "created_at": inc_event["created_at"],
        })

    # Trigger 5: Escalation updated -> Update to relevant support owner (PRD Section 16)
    owner_id = esc.get("created_by") or esc.get("assigned_owner") or principal.user_id
    if payload.status or payload.assigned_owner or payload.resolution_summary:
        await dispatch_support_notification(
            db, principal.tenant_id, owner_id,
            "escalation_updated",
            f"Escalation {escalation_id} Updated",
            f"Escalation {escalation_id} status updated to {payload.status or 'In Progress'}."
        )

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "escalation.updated",
        "target_id": escalation_id,
        "metadata": {
            "status": payload.status,
            "owner": payload.assigned_owner,
            "resolution_summary": updates.get("resolution_summary"),
        },
        "created_at": now,
    })

    updated_esc = await db["support_escalations"].find_one({"tenant_id": principal.tenant_id, "id": escalation_id})
    return _clean(updated_esc or {})


# ============================================================================
# Screen 7: Support Audit History & Export (PRD Section 11)
# ============================================================================

@router.get("/audit-history")
async def support_audit_history(
    start_date: str = "",
    end_date: str = "",
    actor_id: str = "",
    ticket_id: str = "",
    action: str = "",
    resource: str = "",
    result_filter: str = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    principal: MongoPrincipal = Depends(support_module("audit")),
) -> dict[str, Any]:
    try:
        db = mongo_database.database()
        tenant_q = _build_tenant_query(principal)
        clauses: list[dict[str, Any]] = [tenant_q]
        # Agents see their own activity; supervisors their departments' team; admins all.
        visible_actors = await rbac.team_member_ids(db, principal)
        if visible_actors is not None:
            clauses.append({"actor_id": {"$in": visible_actors}})

        if start_date or end_date:
            date_range: dict[str, datetime] = {}
            if start_date:
                date_range["$gte"] = _as_utc_datetime(f"{start_date}T00:00:00+00:00")
            if end_date:
                date_range["$lte"] = _as_utc_datetime(f"{end_date}T23:59:59.999999+00:00")
            clauses.append({"$or": [
                {"created_at": date_range},
                {"occurred_at": date_range},
            ]})

        if actor_id:
            clauses.append({"$or": [
                {"actor_id": {"$regex": actor_id, "$options": "i"}},
                {"actor_name": {"$regex": actor_id, "$options": "i"}},
            ]})

        if ticket_id:
            clauses.append({"$or": [
                {"target_id": ticket_id},
                {"ticket_id": ticket_id},
                {"metadata.ticket_id": ticket_id},
                {"metadata.original_ticket_id": ticket_id},
            ]})

        if action:
            clauses.append({"action": {"$regex": action, "$options": "i"}})

        query: dict[str, Any] = clauses[0] if len(clauses) == 1 else {"$and": clauses}

        ticket_events_query: dict[str, Any] = {**tenant_q}
        if ticket_id:
            ticket_events_query["ticket_id"] = ticket_id
        if actor_id:
            ticket_events_query["actor_id"] = {"$regex": actor_id, "$options": "i"}
        final_events_query = (
            ticket_events_query
            if visible_actors is None
            else {"$and": [ticket_events_query, {"actor_id": {"$in": visible_actors}}]}
        )

        audit_raw, ticket_events_raw = await asyncio.gather(
            cursor_to_list(
                find_with_projection(
                    db["audit_logs"],
                    query,
                    projection={
                        "_id": 0,
                        "id": 1,
                        "tenant_id": 1,
                        "actor_id": 1,
                        "actor_name": 1,
                        "action": 1,
                        "target_id": 1,
                        "metadata": 1,
                        "result": 1,
                        "status": 1,
                        "created_at": 1,
                        "occurred_at": 1,
                    },
                ).sort("created_at", -1),
                300,
            ),
            cursor_to_list(
                find_with_projection(
                    db["support_ticket_events"],
                    final_events_query,
                    projection={
                        "_id": 0,
                        "id": 1,
                        "tenant_id": 1,
                        "actor_id": 1,
                        "actor_name": 1,
                        "action": 1,
                        "ticket_id": 1,
                        "details": 1,
                        "created_at": 1,
                    },
                ).sort("created_at", -1),
                300,
            ),
        )
        audit_raw = [_clean(x) for x in audit_raw]
        ticket_events_raw = [_clean(x) for x in ticket_events_raw]

        merged_map: dict[str, dict[str, Any]] = {}

        for log in audit_raw:
            eid = log.get("id") or str(uuid4())
            merged_map[eid] = log

        for evt in ticket_events_raw:
            eid = evt.get("id") or str(uuid4())
            if eid not in merged_map:
                merged_map[eid] = {
                    "id": eid,
                    "tenant_id": evt.get("tenant_id"),
                    "actor_id": evt.get("actor_id"),
                    "actor_name": evt.get("actor_name"),
                    "action": f"support_ticket.{evt.get('action')}",
                    "target_id": evt.get("ticket_id"),
                    "metadata": {"ticket_id": evt.get("ticket_id"), "details": evt.get("details")},
                    "created_at": evt.get("created_at"),
                }

        all_events = sorted(
            list(merged_map.values()),
            key=lambda x: _as_utc_datetime(x.get("created_at") or x.get("occurred_at")),
            reverse=True,
        )

        if resource:
            target_res = str(resource).strip().lower()
            if target_res == "video":
                target_res = "video_session"
            all_events = [x for x in all_events if compute_resource_category(x.get("action", "")) == target_res]

        if result_filter:
            target_res_filter = str(result_filter).strip().upper()
            if target_res_filter in {"FAILED", "FAIL", "DENIED"}:
                all_events = [x for x in all_events if compute_event_result(x).upper() in {"FAILED", "DENIED", "FAIL"}]
            elif target_res_filter in {"SUCCESS", "OK", "PASSED"}:
                all_events = [x for x in all_events if compute_event_result(x).upper() in {"SUCCESS", "OK", "PASSED"}]
            else:
                all_events = [x for x in all_events if compute_event_result(x).upper() == target_res_filter]

        paginated_events = all_events[offset : offset + limit]
        total = len(all_events)

        actor_ids_to_lookup = sorted({
            str(log.get("actor_id"))
            for log in paginated_events
            if not log.get("actor_name")
            and log.get("actor_id")
            and log.get("actor_id") not in {"system", "Unassigned", "—"}
            and not (len(str(log.get("actor_id"))) < 20 and not str(log.get("actor_id")).startswith("0000") and "-" not in str(log.get("actor_id")))
        })
        actor_name_map: dict[str, str] = {}
        if actor_ids_to_lookup:
            try:
                actor_docs = await cursor_to_list(
                    find_with_projection(
                        db["users"],
                        {"$or": [{"id": {"$in": actor_ids_to_lookup}}, {"user_id": {"$in": actor_ids_to_lookup}}]},
                        projection={"_id": 0, "id": 1, "user_id": 1, "full_name": 1, "name": 1, "email": 1},
                    ),
                    len(actor_ids_to_lookup) * 2,
                )
                for u_doc in actor_docs:
                    resolved = u_doc.get("full_name") or u_doc.get("name") or u_doc.get("email")
                    if resolved:
                        if u_doc.get("id"):
                            actor_name_map[str(u_doc["id"])] = resolved
                        if u_doc.get("user_id"):
                            actor_name_map[str(u_doc["user_id"])] = resolved
            except Exception:
                pass

        formatted_items = []
        for log in paginated_events:
            act = log.get("action", "")
            res_cat = compute_resource_category(act)

            meta = log.get("metadata")
            meta_dict = meta if isinstance(meta, dict) else {}
            target_id = str(log.get("target_id") or "")
            t_id = meta_dict.get("ticket_id") or (
                target_id if target_id.startswith(("TICK-", "SUP-")) else "—"
            )

            actor_id_val = log.get("actor_id", "system")
            actor_name = log.get("actor_name") or actor_name_map.get(str(actor_id_val)) or (actor_id_val or "System")

            formatted_items.append({
                "event_id": log.get("id", str(uuid4())),
                "timestamp": log.get("created_at") or log.get("occurred_at"),
                "agent": {
                    "id": actor_id_val,
                    "name": actor_name,
                },
                "action": act,
                "ticket_id": t_id,
                "resource": res_cat,
                "result": compute_event_result(log),
                "details": meta_dict if meta_dict else {"target_id": target_id},
            })

        return {"items": formatted_items, "total": total, "offset": offset, "limit": limit}
    except Exception as e:
        import logging
        logging.getLogger("uvicorn").error(f"Error in support_audit_history: {e}")
        return {"items": [], "total": 0, "offset": offset, "limit": limit, "error": str(e)}


class AuditExportRequest(BaseModel):
    start_date: str = ""
    end_date: str = ""
    actor_id: str = ""
    ticket_id: str = ""
    action: str = ""
    resource: str = ""
    result_filter: str = ""


@router.post("/audit-export")
@router.get("/audit-export")
async def export_support_audit(
    start_date: str = "",
    end_date: str = "",
    actor_id: str = "",
    ticket_id: str = "",
    action: str = "",
    resource: str = "",
    result_filter: str = "",
    payload: AuditExportRequest | None = None,
    principal: MongoPrincipal = Depends(support_module("audit")),
) -> dict[str, Any]:
    try:
        db = mongo_database.database()
        now = datetime.now(UTC)

        s_date = (payload.start_date if payload else "") or start_date
        e_date = (payload.end_date if payload else "") or end_date
        a_id = (payload.actor_id if payload else "") or actor_id
        t_id = (payload.ticket_id if payload else "") or ticket_id
        act_filter = (payload.action if payload else "") or action
        res_filter = (payload.resource if payload else "") or resource
        res_result = (payload.result_filter if payload else "") or result_filter

        tenant_q = _build_tenant_query(principal)
        clauses: list[dict[str, Any]] = [tenant_q]
        # Agents see their own activity; supervisors their departments' team; admins all.
        visible_actors = await rbac.team_member_ids(db, principal)
        if visible_actors is not None:
            clauses.append({"actor_id": {"$in": visible_actors}})

        if s_date or e_date:
            date_range: dict[str, datetime] = {}
            if s_date:
                date_range["$gte"] = _as_utc_datetime(f"{s_date}T00:00:00+00:00")
            if e_date:
                date_range["$lte"] = _as_utc_datetime(f"{e_date}T23:59:59.999999+00:00")
            clauses.append({"$or": [
                {"created_at": date_range},
                {"occurred_at": date_range},
            ]})

        if a_id:
            clauses.append({"$or": [
                {"actor_id": {"$regex": a_id, "$options": "i"}},
                {"actor_name": {"$regex": a_id, "$options": "i"}},
            ]})

        if t_id:
            clauses.append({"$or": [
                {"target_id": t_id},
                {"ticket_id": t_id},
                {"metadata.ticket_id": t_id},
                {"metadata.original_ticket_id": t_id},
            ]})

        if act_filter:
            clauses.append({"action": {"$regex": act_filter, "$options": "i"}})

        query: dict[str, Any] = clauses[0] if len(clauses) == 1 else {"$and": clauses}

        audit_raw = [_clean(x) async for x in db["audit_logs"].find(query).sort("created_at", -1).limit(500)]

        ticket_events_query: dict[str, Any] = {**tenant_q}
        if t_id:
            ticket_events_query["ticket_id"] = t_id
        if a_id:
            ticket_events_query["actor_id"] = {"$regex": a_id, "$options": "i"}

        ticket_events_raw = [_clean(x) async for x in db["support_ticket_events"].find(ticket_events_query if visible_actors is None else {"$and": [ticket_events_query, {"actor_id": {"$in": visible_actors}}]}).sort("created_at", -1).limit(500)]

        merged_map: dict[str, dict[str, Any]] = {}

        for log in audit_raw:
            eid = log.get("id") or str(uuid4())
            merged_map[eid] = log

        for evt in ticket_events_raw:
            eid = evt.get("id") or str(uuid4())
            if eid not in merged_map:
                merged_map[eid] = {
                    "id": eid,
                    "tenant_id": evt.get("tenant_id"),
                    "actor_id": evt.get("actor_id"),
                    "actor_name": evt.get("actor_name"),
                    "action": f"support_ticket.{evt.get('action')}",
                    "target_id": evt.get("ticket_id"),
                    "metadata": {"ticket_id": evt.get("ticket_id"), "details": evt.get("details")},
                    "created_at": evt.get("created_at"),
                }

        all_events = sorted(
            list(merged_map.values()),
            key=lambda x: _as_utc_datetime(x.get("created_at") or x.get("occurred_at")),
            reverse=True,
        )

        if res_filter:
            target_res = str(res_filter).strip().lower()
            if target_res == "video":
                target_res = "video_session"
            all_events = [x for x in all_events if compute_resource_category(x.get("action", "")) == target_res]

        if res_result:
            target_res_filter = str(res_result).strip().upper()
            if target_res_filter in {"FAILED", "FAIL", "DENIED"}:
                all_events = [x for x in all_events if compute_event_result(x).upper() in {"FAILED", "DENIED", "FAIL"}]
            elif target_res_filter in {"SUCCESS", "OK", "PASSED"}:
                all_events = [x for x in all_events if compute_event_result(x).upper() in {"SUCCESS", "OK", "PASSED"}]
            else:
                all_events = [x for x in all_events if compute_event_result(x).upper() == target_res_filter]

        await db["audit_logs"].insert_one({
            "id": str(uuid4()),
            "tenant_id": principal.tenant_id,
            "actor_id": principal.user_id,
            "action": "support.audit.exported",
            "target_id": t_id or "audit_logs",
            "metadata": {"ticket_id": t_id, "filters": {"start_date": s_date, "end_date": e_date, "actor_id": a_id, "action": act_filter, "resource": res_filter, "result": res_result}},
            "created_at": now,
        })

        csv_lines = ["Event ID,Timestamp,Actor ID,Action,Target ID,Result"]
        for x in all_events:
            eid = x.get("id") or str(uuid4())
            ts = x.get("created_at") or x.get("occurred_at") or now.isoformat()
            act_id = x.get("actor_id") or "system"
            act_name = x.get("action") or "event"
            meta_dict = x.get("metadata") if isinstance(x.get("metadata"), dict) else {}
            target = meta_dict.get("ticket_id") or x.get("target_id") or "—"
            result_val = compute_event_result(x)
            csv_lines.append(f'"{eid}","{ts}","{act_id}","{act_name}","{target}","{result_val}"')

        return {"csv_data": "\n".join(csv_lines), "filename": f"support_audit_export_{now.strftime('%Y%m%d_%H%M%S')}.csv"}
    except Exception as e:
        import logging
        logging.getLogger("uvicorn").error(f"Error in export_support_audit: {e}")
        return {"csv_data": "Event ID,Timestamp,Actor ID,Action,Target ID,Result\n", "filename": "support_audit_export_error.csv"}


# ============================================================================
# Section 14: PRD Explicit Route Contracts & Helper Action Aliases
# ============================================================================

class TicketAssignRequest(BaseModel):
    assigned_to: str = Field(min_length=1, max_length=100)

class TicketNoteRequest(BaseModel):
    note: str = Field(min_length=1, max_length=1000)

class TicketReplyRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    request_user_info: bool = False

class TicketResolveRequest(BaseModel):
    resolution_summary: str = Field(min_length=1, max_length=2000)
    expected_version: int | None = Field(default=None, ge=1)


class TicketReopenRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)
    expected_version: int | None = Field(default=None, ge=1)


class TicketStatusTransitionRequest(BaseModel):
    status: str = Field(min_length=2, max_length=40)
    resolution_summary: str | None = Field(default=None, max_length=2000)
    reason: str | None = Field(default=None, max_length=1000)
    expected_version: int | None = Field(default=None, ge=1)


class TicketCloseRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)
    expected_version: int | None = Field(default=None, ge=1)


@router.get("/tickets/{ticket_id}")
async def get_ticket_details(
    ticket_id: str,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    db = mongo_database.database()
    ticket = await _get_scoped_ticket(db, principal, ticket_id)
    res = _clean(ticket)
    department = await rbac.effective_ticket_department(db, ticket)
    res["department_id"] = res.get("department_id") or (department or {}).get("id")
    res["department_name"] = (department or {}).get("name")

    esc = await db["support_escalations"].find_one({"tenant_id": principal.tenant_id, "original_ticket_id": ticket_id})
    if esc:
        res["escalation_id"] = esc.get("id")
        res["escalation_status"] = esc.get("status")
        if esc.get("status") == "RESOLVED":
            res["escalation_resolved"] = True
            res["escalation_resolved_team"] = esc.get("destination_team") or "Engineering"
            res["escalation_resolution_summary"] = esc.get("resolution_summary")

    history_logs = res.get("history") or []
    for h in history_logs:
        if h.get("actor_id") and not h.get("actor_name"):
            h["actor_name"] = await resolve_actor_name(db, principal.tenant_id, h["actor_id"])

    _enrich_ticket_response(res, principal)
    return res


@router.post("/tickets/{ticket_id}/assign")
async def assign_ticket_action(
    ticket_id: str,
    payload: TicketAssignRequest,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    return await update_support_ticket(ticket_id, TicketUpdate(assigned_to=payload.assigned_to), principal)


@router.post("/tickets/{ticket_id}/notes")
async def add_ticket_note_action(
    ticket_id: str,
    payload: TicketNoteRequest,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    return await update_support_ticket(ticket_id, TicketUpdate(note=payload.note), principal)


@router.post("/tickets/{ticket_id}/replies")
async def add_ticket_reply_action(
    ticket_id: str,
    payload: TicketReplyRequest,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    db = mongo_database.database()
    ticket = await _get_scoped_ticket(db, principal, ticket_id)

    clean_msg = payload.message.strip()
    if not clean_msg:
        raise HTTPException(422, "Reply message cannot be empty")

    eff_status = lifecycle.effective_status(ticket.get("status"))
    if eff_status == "closed":
        raise HTTPException(409, "Closed tickets cannot receive replies; reopen the ticket first")

    now = datetime.now(UTC)
    actor_name = await resolve_actor_name(db, principal.tenant_id, principal.user_id)
    reply_entry = {
        "id": str(uuid4()),
        "author_id": principal.user_id,
        "author_name": actor_name,
        "author_role": "support",
        "message": clean_msg,
        "created_at": now.isoformat(),
    }
    reply_history = {
        "id": str(uuid4()),
        "action": "support_reply",
        "actor_id": principal.user_id,
        "actor_name": actor_name,
        "actor_role": principal.role,
        "details": f"Support reply sent by {actor_name}",
        "created_at": now.isoformat(),
    }

    if payload.request_user_info and eff_status != "waiting_for_user":
        await lifecycle.transition_ticket_status(
            db,
            client=mongo_database.client,
            tenant_id=principal.tenant_id,
            ticket_id=ticket_id,
            target_status="waiting_for_user",
            actor_id=principal.user_id,
            actor_name=actor_name,
            actor_role=principal.role,
            actor_category=lifecycle.actor_category_for_principal(principal),
            reason=clean_msg,
            extra_history=[reply_history],
            extra_replies=[reply_entry],
            now=now,
            principal_for_audit=principal,
        )
    elif eff_status in {"open", "reopened"}:
        await lifecycle.transition_ticket_status(
            db,
            client=mongo_database.client,
            tenant_id=principal.tenant_id,
            ticket_id=ticket_id,
            target_status="in_progress",
            actor_id=principal.user_id,
            actor_name=actor_name,
            actor_role=principal.role,
            actor_category=lifecycle.actor_category_for_principal(principal),
            reason="Support agent replied",
            extra_history=[reply_history],
            extra_replies=[reply_entry],
            now=now,
            principal_for_audit=principal,
        )
    else:
        await db["support_tickets"].update_one(
            {"tenant_id": principal.tenant_id, "id": ticket_id},
            {
                "$set": {"updated_at": now},
                "$push": {
                    "replies": reply_entry,
                    "history": reply_history,
                },
            },
        )
    await db["support_ticket_events"].insert_one({
        "id": reply_entry["id"],
        "tenant_id": principal.tenant_id,
        "ticket_id": ticket_id,
        "action": "support_reply",
        "actor_id": principal.user_id,
        "actor_name": actor_name,
        "details": clean_msg,
        "created_at": now.isoformat(),
    })

    req_id = ticket.get("requester_id") or ticket.get("patient_id") or ticket.get("created_by")
    await dispatch_support_notification(
        db,
        principal.tenant_id,
        req_id,
        "support_ticket_reply",
        f"New Support Reply on Ticket #{ticket_id}",
        f"{actor_name} replied to your support ticket '{ticket.get('subject')}'.",
    )

    fr_updates = support_sla.record_qualifying_first_response(ticket, reply_entry, now)
    if fr_updates:
        await db["support_tickets"].update_one(
            {"tenant_id": principal.tenant_id, "id": ticket_id},
            {"$set": fr_updates},
        )
        await db["support_ticket_events"].insert_one({
            "id": str(uuid4()),
            "tenant_id": principal.tenant_id,
            "ticket_id": ticket_id,
            "action": "first_response_recorded",
            "actor_id": principal.user_id,
            "actor_name": actor_name,
            "details": f"First response SLA recorded ({fr_updates.get('first_response_status')})",
            "created_at": now.isoformat(),
        })

    updated = await db["support_tickets"].find_one({"tenant_id": principal.tenant_id, "id": ticket_id})
    res = _clean(updated or {})
    _enrich_ticket_response(res, principal)
    return res


@router.post("/tickets/{ticket_id}/status")
async def transition_ticket_status_action(
    ticket_id: str,
    payload: TicketStatusTransitionRequest,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    return await update_support_ticket(
        ticket_id,
        TicketUpdate(
            status=payload.status.upper(),
            resolution_summary=payload.resolution_summary,
            reason=payload.reason,
            expected_version=payload.expected_version,
        ),
        principal,
    )


@router.post("/tickets/{ticket_id}/resolve")
async def resolve_ticket_action(
    ticket_id: str,
    payload: TicketResolveRequest,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    return await update_support_ticket(
        ticket_id,
        TicketUpdate(
            status="RESOLVED",
            resolution_summary=payload.resolution_summary,
            expected_version=payload.expected_version,
        ),
        principal,
    )


@router.post("/tickets/{ticket_id}/close")
async def close_ticket_action(
    ticket_id: str,
    payload: TicketCloseRequest,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    return await update_support_ticket(
        ticket_id,
        TicketUpdate(
            status="CLOSED",
            reason=payload.reason,
            expected_version=payload.expected_version,
        ),
        principal,
    )


@router.post("/tickets/{ticket_id}/reopen")
async def reopen_ticket_action(
    ticket_id: str,
    payload: TicketReopenRequest,
    principal: MongoPrincipal = Depends(support_module("tickets")),
) -> dict[str, Any]:
    return await update_support_ticket(
        ticket_id,
        TicketUpdate(
            status="REOPENED",
            reason=payload.reason,
            expected_version=payload.expected_version,
        ),
        principal,
    )


@router.get("/accounts/{user_id}/diagnostics")
async def account_diagnostics_by_id(
    user_id: str,
    principal: MongoPrincipal = Depends(support_module("accounts")),
) -> dict[str, Any]:
    return await account_diagnostics(query=user_id, principal=principal)


@router.get("/appointments/{appointment_id}/diagnostics")
async def appointment_diagnostics_by_id(
    appointment_id: str,
    principal: MongoPrincipal = Depends(support_module("bookings")),
) -> dict[str, Any]:
    return await booking_diagnostics(query=appointment_id, principal=principal)


@router.get("/payments/{payment_id}/diagnostics")
async def payment_diagnostics_by_id(
    payment_id: str,
    principal: MongoPrincipal = Depends(support_module("payments")),
) -> dict[str, Any]:
    db = mongo_database.database()
    payment = await db["payments"].find_one({"tenant_id": principal.tenant_id, "$or": [{"id": payment_id}, {"appointment_id": payment_id}, {"invoice_id": payment_id}]})
    if not payment:
        raise HTTPException(404, "Payment record not found for diagnostics")

    payment_clean = _clean(payment)
    apt_id = payment.get("appointment_id")
    p_id = payment.get("id") or payment.get("_id")

    # Fetch associated refund request
    refund = await db["refund_requests"].find_one({"tenant_id": principal.tenant_id, "$or": [{"payment_id": str(p_id)}, {"appointment_id": str(apt_id)}]})
    if refund:
        refund_st = str(refund.get("status")).lower()
        payment_clean["refund_request_status"] = refund_st
        payment_clean["refund_amount_paise"] = refund.get("amount_paise")
        payment_clean["refund_reason"] = refund.get("reason")
        payment_clean["refund_decision"] = refund.get("decision")

        # Distinguish approved vs processed/settled refunds
        refunded_paise = max(0, int(refund.get("amount_paise") or 0)) if refund_st in {"processed", "settled"} else 0
        payment_clean["refunded_paise"] = refunded_paise
        payment_clean["eligible_self_paid_paise"] = max(0, int(payment.get("amount_paise") or 0) - refunded_paise)
    else:
        payment_clean["refund_request_status"] = "none"
        payment_clean["eligible_self_paid_paise"] = int(payment.get("amount_paise") or 0)

    # Verify actual invoice document in invoices collection or explicit invoice URL
    inv_doc = await db["invoices"].find_one({"tenant_id": principal.tenant_id, "$or": [{"payment_id": str(p_id)}, {"appointment_id": str(apt_id)}, {"id": payment.get("invoice_id")}]})
    payment_clean["has_invoice"] = bool(inv_doc or payment.get("invoice_id") or payment.get("invoice_url"))
    payment_clean["invoice_id"] = (inv_doc or {}).get("id") or payment.get("invoice_id")

    # Record immutable audit event
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "actor_role": principal.role,
        "action": "support.financial.viewed",
        "target_type": "payment",
        "target_id": str(p_id),
        "created_at": datetime.now(UTC),
    })

    return payment_clean


@router.get("/financial/doctors/{doctor_id}/payouts")
async def doctor_financial_payout_support(
    doctor_id: str,
    time_range: str = Query("all", pattern="^(all|7d|30d|90d|ytd)$"),
    principal: MongoPrincipal = Depends(support_module("payments")),
) -> dict[str, Any]:
    """Authorized read-only lookup for doctor consultation earnings, platform fee deductions, TDS, and payout ledger."""
    db = mongo_database.database()
    doctor = await db["doctors"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": doctor_id}, {"user_id": doctor_id}, {"user_account_id": doctor_id}],
    })
    if not doctor:
        raise HTTPException(404, "Doctor profile not found")

    from teleconsult.services.payout_ledger import compute_verified_payout_ledger, mask_pan
    ledger_data = await compute_verified_payout_ledger(
        db,
        tenant_id=principal.tenant_id,
        doctor_id=str(doctor["id"]),
        time_range=time_range,
    )

    doc_clean = _clean(doctor)
    bank_info = doc_clean.get("bank_account") or doc_clean.get("bank_details") or {}
    acc_num = bank_info.get("account_number") or bank_info.get("account_num")
    masked_acc = f"XXXX-XXXX-{str(acc_num)[-4:]}" if acc_num and len(str(acc_num)) >= 4 else "XXXX-XXXX-1234"

    # Record audit log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "actor_role": principal.role,
        "action": "support.payouts.viewed",
        "target_type": "doctor_payout_ledger",
        "target_id": str(doctor["id"]),
        "created_at": datetime.now(UTC),
    })

    return {
        "doctor_id": str(doctor["id"]),
        "doctor_name": doctor.get("full_name") or doctor.get("name") or "Doctor Partner",
        "pan_masked": mask_pan(doctor.get("pan_number")),
        "bank_account_masked": masked_acc,
        "bank_ifsc": bank_info.get("ifsc_code") or bank_info.get("ifsc"),
        "ledger_summary": ledger_data,
    }


@router.get("/financial/insurance-claims/{claim_id}")
async def insurance_claim_financial_support(
    claim_id: str,
    principal: MongoPrincipal = Depends(support_module("payments")),
) -> dict[str, Any]:
    """Authorized read-only lookup for patient reimbursement claims and document verification status."""
    db = mongo_database.database()
    claim = await db["insurance_claims"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"appointment_id": claim_id}, {"claim_number": claim_id}],
    })
    if not claim:
        raise HTTPException(404, "Insurance claim record not found")

    claim_clean = _clean(claim)
    apt_id = claim.get("appointment_id")

    # Verify self-payment status & net self-paid amount after refunds
    payment = await db["payments"].find_one({
        "tenant_id": principal.tenant_id,
        "appointment_id": str(apt_id),
    })
    p_status = str((payment or {}).get("status")).lower()
    is_captured = payment is not None and p_status in {"captured", "paid", "settled"}

    # Check refunds
    p_id = (payment or {}).get("id") or (payment or {}).get("_id")
    refund = await db["refund_requests"].find_one({"tenant_id": principal.tenant_id, "$or": [{"payment_id": str(p_id)}, {"appointment_id": str(apt_id)}]}) if p_id or apt_id else None
    refund_st = str((refund or {}).get("status")).lower()
    refunded_paise = max(0, int((refund or {}).get("amount_paise") or 0)) if refund_st in {"processed", "settled"} else 0

    net_self_paid_paise = max(0, int((payment or {}).get("amount_paise") or 0) - refunded_paise)

    claim_clean["verified_self_payment"] = is_captured and net_self_paid_paise > 0
    claim_clean["net_self_paid_inr"] = net_self_paid_paise / 100.0
    claim_clean["payment_reference"] = (payment or {}).get("transaction_reference") or (payment or {}).get("id")

    # Check medical document availability without exposing sensitive clinical note content to unauthorized staff
    inv_doc = await db["invoices"].find_one({"tenant_id": principal.tenant_id, "appointment_id": str(apt_id)})
    presc_doc = await db["prescriptions"].find_one({"tenant_id": principal.tenant_id, "appointment_id": str(apt_id)})
    summary_doc = await db["clinical_notes"].find_one({"tenant_id": principal.tenant_id, "appointment_id": str(apt_id)})

    claim_clean["document_availability"] = {
        "invoice_available": bool(inv_doc or (payment and payment.get("invoice_id"))),
        "prescription_available": bool(presc_doc),
        "consultation_summary_available": bool(summary_doc),
    }

    # Record audit log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "actor_role": principal.role,
        "action": "support.insurance_claim.viewed",
        "target_type": "insurance_claim",
        "target_id": str(claim["id"]),
        "created_at": datetime.now(UTC),
    })

    return claim_clean


@router.get("/consultations/{session_id}/diagnostics")
async def consultation_diagnostics_by_id(
    session_id: str,
    principal: MongoPrincipal = Depends(support_module("video")),
) -> dict[str, Any]:
    return await video_diagnostics(query=session_id, principal=principal)


@router.get("/audit")
async def audit_search_alias(
    start_date: str = "",
    end_date: str = "",
    actor_id: str = "",
    ticket_id: str = "",
    action: str = "",
    resource: str = "",
    result_filter: str = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    principal: MongoPrincipal = Depends(support_module("audit")),
) -> dict[str, Any]:
    return await support_audit_history(start_date, end_date, actor_id, ticket_id, action, resource, result_filter, offset, limit, principal)


class ArticleCreateUpdateRequest(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    short_description: str = Field(min_length=5, max_length=300)
    content: str = Field(min_length=10, max_length=10000)
    category: str = Field(default="general", max_length=50)
    tags: list[str] = Field(default_factory=list)
    language: str = Field(default="en", max_length=10)
    target_audience: str = Field(default="all", max_length=50)
    is_internal: bool = False
    translation_group_id: str | None = Field(default=None, max_length=100)


@router.get("/knowledge-base/articles")
async def support_admin_list_articles(
    status_filter: str = "",
    category_filter: str = "",
    language: str = "en",
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    db = mongo_database.database()
    await kb.seed_default_knowledge_base_articles(db, principal.tenant_id)

    query: dict[str, Any] = {"tenant_id": principal.tenant_id}
    if status_filter:
        query["status"] = status_filter
    if category_filter:
        query["category"] = category_filter
    if language:
        query["language"] = language

    items = [_clean(x) async for x in db["knowledge_base_articles"].find(query).sort("updated_at", -1).skip(offset).limit(limit)]
    total = await db["knowledge_base_articles"].count_documents(query)
    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.post("/knowledge-base/articles", status_code=201)
async def create_knowledge_base_article(
    payload: ArticleCreateUpdateRequest,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    db = mongo_database.database()
    now = datetime.now(UTC)
    now_iso = now.isoformat()

    group_id = payload.translation_group_id or f"kb-group-{uuid4().hex[:8]}"
    art_id = f"art-{group_id}-{payload.language}"
    dept = await rbac.resolve_ticket_department(db, principal.tenant_id, payload.category)

    article_doc = {
        "id": art_id,
        "tenant_id": principal.tenant_id,
        "translation_group_id": group_id,
        "title": kb.sanitize_html_content(payload.title),
        "short_description": kb.sanitize_html_content(payload.short_description),
        "content": kb.sanitize_html_content(payload.content),
        "category": payload.category.strip().lower(),
        "department_id": (dept or {}).get("id"),
        "tags": [t.strip().lower() for t in payload.tags if t.strip()],
        "language": payload.language.strip().lower(),
        "target_audience": payload.target_audience,
        "is_internal": payload.is_internal,
        "status": "draft",
        "version": 1,
        "author_id": str(principal.user_id),
        "author_name": principal.role,
        "reviewer_id": None,
        "reviewer_name": None,
        "views_count": 0,
        "helpful_count": 0,
        "not_helpful_count": 0,
        "created_at": now_iso,
        "updated_at": now_iso,
        "published_at": None,
    }

    await db["knowledge_base_articles"].insert_one(article_doc)

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "knowledge_base.article_created",
        "target_id": art_id,
        "metadata": {"title": payload.title, "language": payload.language},
        "created_at": now,
    })

    return _clean(article_doc)


@router.post("/knowledge-base/articles/{article_id}/publish")
async def publish_knowledge_base_article(
    article_id: str,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Publish / approve article (Supervisors and Staff Admins only!)."""
    db = mongo_database.database()
    is_authorized = rbac.is_staff_admin(principal) or rbac.is_supervisor(principal)
    if not is_authorized:
        raise HTTPException(403, "Publication of knowledge base articles requires Support Supervisor or Admin role")

    article = await db["knowledge_base_articles"].find_one({"tenant_id": principal.tenant_id, "id": article_id})
    if not article:
        raise HTTPException(404, "Knowledge base article not found")

    now = datetime.now(UTC)
    now_iso = now.isoformat()

    await db["knowledge_base_articles"].update_one(
        {"tenant_id": principal.tenant_id, "id": article_id},
        {"$set": {
            "status": "published",
            "reviewer_id": str(principal.user_id),
            "reviewer_name": principal.role,
            "published_at": now_iso,
            "updated_at": now_iso,
        }},
    )

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "knowledge_base.article_published",
        "target_id": article_id,
        "metadata": {"title": article.get("title")},
        "created_at": now,
    })

    updated = await db["knowledge_base_articles"].find_one({"tenant_id": principal.tenant_id, "id": article_id})
    if updated:
        await kb.record_article_revision(db, principal.tenant_id, updated)
    return _clean(updated)


class ArticleRejectRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


@router.post("/knowledge-base/articles/{article_id}/reject")
async def reject_knowledge_base_article(
    article_id: str,
    payload: ArticleRejectRequest,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Reject a draft or review article with a recorded review reason."""
    db = mongo_database.database()
    is_authorized = rbac.is_staff_admin(principal) or rbac.is_supervisor(principal)
    if not is_authorized:
        raise HTTPException(403, "Rejection of knowledge base articles requires Support Supervisor or Admin role")

    article = await db["knowledge_base_articles"].find_one({"tenant_id": principal.tenant_id, "id": article_id})
    if not article:
        raise HTTPException(404, "Knowledge base article not found")

    now = datetime.now(UTC)
    now_iso = now.isoformat()

    await db["knowledge_base_articles"].update_one(
        {"tenant_id": principal.tenant_id, "id": article_id},
        {"$set": {
            "status": "rejected",
            "review_reason": payload.reason.strip(),
            "reviewer_id": str(principal.user_id),
            "reviewer_name": principal.role,
            "updated_at": now_iso,
        }},
    )

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "knowledge_base.article_rejected",
        "target_id": article_id,
        "metadata": {"reason": payload.reason},
        "created_at": now,
    })

    updated = await db["knowledge_base_articles"].find_one({"tenant_id": principal.tenant_id, "id": article_id})
    return _clean(updated)


@router.post("/knowledge-base/articles/{article_id}/unpublish")
async def unpublish_knowledge_base_article(
    article_id: str,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    db = mongo_database.database()
    is_authorized = rbac.is_staff_admin(principal) or rbac.is_supervisor(principal)
    if not is_authorized:
        raise HTTPException(403, "Archiving knowledge base articles requires Support Supervisor or Admin role")

    now = datetime.now(UTC)
    now_iso = now.isoformat()

    await db["knowledge_base_articles"].update_one(
        {"tenant_id": principal.tenant_id, "id": article_id},
        {"$set": {"status": "archived", "updated_at": now_iso}},
    )

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "knowledge_base.article_archived",
        "target_id": article_id,
        "created_at": now,
    })

    updated = await db["knowledge_base_articles"].find_one({"tenant_id": principal.tenant_id, "id": article_id})
    return _clean(updated)


@router.get("/knowledge-base/analytics")
async def get_knowledge_base_analytics(
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Compute real knowledge base article views, feedback helpfulness, and search analytics."""
    db = mongo_database.database()
    tenant_id = principal.tenant_id

    articles = [_clean(x) async for x in db["knowledge_base_articles"].find({"tenant_id": tenant_id})]
    total_articles = len(articles)
    published_count = len([a for a in articles if a.get("status") == "published"])
    total_views = sum(a.get("views_count", 0) for a in articles)
    total_helpful = sum(a.get("helpful_count", 0) for a in articles)
    total_not_helpful = sum(a.get("not_helpful_count", 0) for a in articles)

    total_votes = total_helpful + total_not_helpful
    overall_helpfulness_pct = round(total_helpful / total_votes * 100, 1) if total_votes > 0 else 100.0

    top_searched = [
        {"query": s["query"], "count": s.get("count", 1)}
        async for s in db["knowledge_base_search_analytics"].find({"tenant_id": tenant_id}).sort("created_at", -1).limit(10)
    ]

    return {
        "total_articles": total_articles,
        "published_articles": published_count,
        "total_views": total_views,
        "total_helpful": total_helpful,
        "total_not_helpful": total_not_helpful,
        "overall_helpfulness_pct": overall_helpfulness_pct,
        "top_searched_topics": top_searched,
    }


class OutageRulesUpdateRequest(BaseModel):
    observation_window_minutes: int | None = Field(default=None, ge=1, le=120)
    min_sample_size: int | None = Field(default=None, ge=1, le=50)
    error_rate_degraded_pct: float | None = Field(default=None, ge=1.0, le=100.0)
    error_rate_outage_pct: float | None = Field(default=None, ge=1.0, le=100.0)
    auth_failure_threshold: int | None = Field(default=None, ge=1, le=100)
    webrtc_failure_rate_pct: float | None = Field(default=None, ge=1.0, le=100.0)
    outbox_backlog_threshold: int | None = Field(default=None, ge=1, le=500)
    ticket_surge_threshold: int | None = Field(default=None, ge=1, le=100)


@router.get("/service-health")
async def get_realtime_service_health(
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Retrieve real-time health telemetry across all 9 core services (Checkpoint 18)."""
    db = mongo_database.database()
    return await outage_detector.measure_service_health(db, str(principal.tenant_id))


@router.get("/outage-rules")
async def get_outage_detection_rules(
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Retrieve configurable outage detection thresholds."""
    db = mongo_database.database()
    return await outage_detector.get_detection_thresholds(db, str(principal.tenant_id))


@router.put("/outage-rules")
async def update_outage_detection_rules(
    payload: OutageRulesUpdateRequest,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Update configurable outage detection thresholds for tenant."""
    db = mongo_database.database()
    is_authorized = rbac.is_staff_admin(principal) or rbac.is_supervisor(principal)
    if not is_authorized:
        raise HTTPException(403, "Configuration of outage detection rules requires Supervisor or Admin role")

    update_doc = {k: v for k, v in payload.model_dump().items() if v is not None}
    update_doc["tenant_id"] = str(principal.tenant_id)
    update_doc["updated_at"] = datetime.now(UTC).isoformat()

    await db["outage_detection_config"].update_one(
        {"tenant_id": str(principal.tenant_id)},
        {"$set": update_doc},
        upsert=True,
    )
    return await outage_detector.get_detection_thresholds(db, str(principal.tenant_id))


class AIConfigUpdateRequest(BaseModel):
    enabled: bool | None = None
    provider: str | None = Field(default=None, max_length=50)
    model: str | None = Field(default=None, max_length=50)
    timeout_seconds: int | None = Field(default=None, ge=1, le=60)
    max_daily_requests: int | None = Field(default=None, ge=10, le=10000)
    api_key: str | None = Field(default=None, max_length=200)


class AISuggestedReplyPayload(BaseModel):
    intent: str = Field(default="acknowledgement", max_length=50)


class AISuggestionReviewPayload(BaseModel):
    action: str = Field(pattern="^(ACCEPT|EDIT|REJECT)$")
    edited_content: str | None = Field(default=None, max_length=2000)
    rejection_reason: str | None = Field(default=None, max_length=500)


@router.get("/ai-config")
async def get_ai_assistance_configuration(
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Retrieve AI assistance configuration and provider status for tenant."""
    db = mongo_database.database()
    return await ai_assistance.get_ai_config(db, str(principal.tenant_id))


@router.put("/ai-config")
async def update_ai_assistance_configuration(
    payload: AIConfigUpdateRequest,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Update tenant AI assistance configuration (Supervisor / Admin only)."""
    db = mongo_database.database()
    is_authorized = rbac.is_staff_admin(principal) or rbac.is_supervisor(principal)
    if not is_authorized:
        raise HTTPException(403, "Configuration of AI assistance rules requires Supervisor or Admin role")

    update_doc = {k: v for k, v in payload.model_dump().items() if v is not None}
    update_doc["tenant_id"] = str(principal.tenant_id)
    update_doc["updated_at"] = datetime.now(UTC).isoformat()

    await db["ai_assistance_config"].update_one(
        {"tenant_id": str(principal.tenant_id)},
        {"$set": update_doc},
        upsert=True,
    )
    return await ai_assistance.get_ai_config(db, str(principal.tenant_id))


@router.post("/tickets/{ticket_id}/ai-triage")
async def get_ai_ticket_triage_suggestions(
    ticket_id: str,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Generate intelligent triage, department, and priority suggestions for a support ticket."""
    db = mongo_database.database()
    ticket = await db["support_tickets"].find_one({"tenant_id": principal.tenant_id, "id": ticket_id})
    if not ticket:
        raise HTTPException(404, "Support ticket not found")

    res = await ai_assistance.suggest_ticket_triage(
        db, str(principal.tenant_id), ticket.get("subject", ""), ticket.get("description", "")
    )
    sug = await ai_assistance.create_ai_suggestion_record(
        db, str(principal.tenant_id), ticket_id, "classification", res
    )
    return sug


@router.post("/tickets/{ticket_id}/ai-summary")
async def get_ai_ticket_summary(
    ticket_id: str,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Generate structured ticket summary for support agents."""
    db = mongo_database.database()
    res = await ai_assistance.summarize_ticket(db, str(principal.tenant_id), ticket_id, is_staff=True)
    sug = await ai_assistance.create_ai_suggestion_record(
        db, str(principal.tenant_id), ticket_id, "summary", res
    )
    return sug


@router.post("/tickets/{ticket_id}/ai-suggested-reply")
async def get_ai_suggested_reply_draft(
    ticket_id: str,
    payload: AISuggestedReplyPayload,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Draft a suggested support response grounded in published KB articles."""
    db = mongo_database.database()
    res = await ai_assistance.generate_suggested_reply(
        db, str(principal.tenant_id), ticket_id, intent=payload.intent
    )
    sug = await ai_assistance.create_ai_suggestion_record(
        db, str(principal.tenant_id), ticket_id, "suggested_reply", res
    )
    return sug


@router.post("/ai-suggestions/{suggestion_id}/review")
async def review_ai_suggestion_decision(
    suggestion_id: str,
    payload: AISuggestionReviewPayload,
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Process human review (ACCEPT, EDIT, REJECT) on an AI suggestion with reviewer attribution."""
    db = mongo_database.database()
    return await ai_assistance.review_ai_suggestion(
        db,
        tenant_id=str(principal.tenant_id),
        suggestion_id=suggestion_id,
        reviewer_id=str(principal.user_id),
        action=payload.action,
        edited_content=payload.edited_content,
        rejection_reason=payload.rejection_reason,
    )


@router.get("/ai-analytics")
async def get_ai_assistance_analytics(
    principal: MongoPrincipal = Depends(support_module("overview")),
) -> dict[str, Any]:
    """Retrieve actual AI suggestion usage and human acceptance rate analytics."""
    db = mongo_database.database()
    tenant_id = str(principal.tenant_id)
    summary = await db["ai_analytics_summary"].find_one({"tenant_id": tenant_id}) or {}

    total = summary.get("total_suggestions", 0)
    accepted = summary.get("accepted_count", 0)
    edited = summary.get("edited_count", 0)
    rejected = summary.get("rejected_count", 0)

    acc_rate = round(((accepted + edited) / total * 100.0), 1) if total > 0 else 0.0

    return {
        "tenant_id": tenant_id,
        "total_suggestions": total,
        "accepted_count": accepted,
        "edited_count": edited,
        "rejected_count": rejected,
        "acceptance_rate_pct": acc_rate,
        "provider": "rules_engine",
        "fallback_usage_pct": 100.0,
    }

"""Portal-scoped Help & Support routes for Patient, Doctor, and Clinic Admin portals."""
from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from teleconsult.kernel.authz.policy import Principal, require
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import ai_assistance, outage_detector, support_sla, ticket_search
from teleconsult.services import knowledge_base as kb
from teleconsult.services import support_rbac as rbac
from teleconsult.services import ticket_lifecycle as lifecycle
from teleconsult.services.support_rbac import resolve_ticket_department

router = APIRouter(prefix="/support-access", tags=["support_access"])

PORTAL_SUPPORT_ROLES = frozenset({"patient", "doctor", "clinic_admin", "admin"})
ALLOWED_CATEGORIES = {
    "video_connection",
    "technical",
    "appointments",
    "appointment",
    "billing",
    "records",
    "clinical",
    "account_access",
    "insurance",
    "schedule",
    "general",
    "other",
}
ALLOWED_PRIORITIES = {"low", "medium", "high", "urgent"}
PRIORITY_SLA_HOURS = {"urgent": 2, "high": 4, "medium": 12, "low": 24}
INTERNAL_ONLY_HISTORY_ACTIONS = frozenset({"note_added"})


class PortalTicketCreate(BaseModel):
    category: str = Field(default="general", min_length=2, max_length=50)
    priority: str = Field(default="medium", max_length=20)
    subject: str = Field(min_length=3, max_length=150)
    description: str = Field(min_length=5, max_length=5000)
    appointment_id: str | None = Field(default=None, max_length=100)
    payment_id: str | None = Field(default=None, max_length=100)
    idempotency_key: str | None = Field(default=None, max_length=120)
    context_metadata: dict[str, Any] | None = Field(default_factory=dict)


class PortalTicketReplyCreate(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class PortalTicketReopenCreate(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)
    expected_version: int | None = Field(default=None, ge=1)


class PortalAcceptResolutionRequest(BaseModel):
    note: str | None = Field(default=None, max_length=500)
    expected_version: int | None = Field(default=None, ge=1)


class ArticleFeedbackRequest(BaseModel):
    vote: str = Field(min_length=3, max_length=20)


class ArticleRecommendationRequest(BaseModel):
    category: str = Field(default="general", max_length=50)
    source_module: str | None = Field(default=None, max_length=50)
    language: str = Field(default="en", max_length=10)


def _ensure_portal_role(principal: Principal) -> str:
    matched = [r for r in principal.roles if r in PORTAL_SUPPORT_ROLES]
    if not matched:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Portal Help & Support access is restricted to Patient, Doctor, and Clinic Admin accounts",
        )
    if "clinic_admin" in principal.roles:
        return "clinic_admin"
    if "doctor" in principal.roles:
        return "doctor"
    if "admin" in principal.roles:
        return "clinic_admin"
    return "patient"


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


def _iso_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _as_utc(value).isoformat()
    if isinstance(value, str):
        return value
    return str(value)


def _compute_sla(doc: dict[str, Any]) -> dict[str, Any]:
    return support_sla.calculate_ticket_sla_info(doc)


async def _resolve_requester_profile(db: Any, principal: Principal, portal_role: str) -> dict[str, Any]:
    tenant_id = str(principal.tenant_id)
    user_id = str(principal.user_id)
    user_doc = await db["users"].find_one({
        "tenant_id": tenant_id,
        "$or": [{"id": user_id}, {"user_id": user_id}],
    })
    full_name = (user_doc or {}).get("full_name") or ""
    email = (user_doc or {}).get("email") or ""
    clinic_id = (user_doc or {}).get("clinic_id")

    identity_ids = {user_id}
    doctor_id: str | None = None
    patient_id: str | None = None

    if portal_role == "patient":
        patient_id = user_id
        patient_docs = await db["patients"].find({
            "tenant_id": tenant_id,
            "$or": [{"id": user_id}, {"user_id": user_id}, {"user_account_id": user_id}],
        }).to_list(20)
        for pdoc in patient_docs:
            for key in ("id", "user_id", "user_account_id"):
                if pdoc.get(key):
                    identity_ids.add(str(pdoc[key]))
            if not full_name and pdoc.get("full_name"):
                full_name = str(pdoc["full_name"])
            if not email and pdoc.get("email"):
                email = str(pdoc["email"])
    elif portal_role == "doctor":
        doctor_docs = await db["doctors"].find({
            "tenant_id": tenant_id,
            "$or": [{"id": user_id}, {"user_id": user_id}, {"user_account_id": user_id}],
        }).to_list(20)
        for ddoc in doctor_docs:
            if ddoc.get("id"):
                doctor_id = str(ddoc["id"])
            for key in ("id", "user_id", "user_account_id"):
                if ddoc.get(key):
                    identity_ids.add(str(ddoc[key]))
            if not full_name and ddoc.get("full_name"):
                full_name = str(ddoc["full_name"])
            if not email and ddoc.get("email"):
                email = str(ddoc["email"])
            if not clinic_id and ddoc.get("clinic_id"):
                clinic_id = ddoc.get("clinic_id")
        if not doctor_id:
            doctor_id = user_id

    if not full_name:
        full_name = email or (
            "Clinic Administrator"
            if portal_role == "clinic_admin"
            else "Doctor"
            if portal_role == "doctor"
            else "Patient"
        )

    return {
        "user_id": user_id,
        "identity_ids": sorted(identity_ids),
        "full_name": full_name,
        "email": email,
        "clinic_id": clinic_id,
        "doctor_id": doctor_id,
        "patient_id": patient_id,
    }


def _ownership_query(principal: Principal, portal_role: str, profile: dict[str, Any]) -> dict[str, Any]:
    ids = profile["identity_ids"]
    clauses: list[dict[str, Any]] = [
        {"requester_id": {"$in": ids}},
        {"created_by": {"$in": ids}},
    ]
    if portal_role == "patient":
        clauses.append({"patient_id": {"$in": ids}})
    elif portal_role == "doctor":
        clauses.append({"doctor_id": {"$in": ids}, "user_type": "doctor"})
    return {
        "tenant_id": str(principal.tenant_id),
        "$or": clauses,
    }


async def _serialize_portal_ticket(
    db: Any,
    tenant_id: str,
    doc: dict[str, Any],
    *,
    escalations_by_ticket: dict[str, dict[str, Any]] | None = None,
    users_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    ticket_id = str(doc.get("id") or doc.get("ticket_id") or doc.get("_id"))
    if escalations_by_ticket is not None:
        esc = escalations_by_ticket.get(ticket_id)
    else:
        esc = await db["support_escalations"].find_one({
            "tenant_id": tenant_id,
            "original_ticket_id": ticket_id,
        })

    assigned_to_name = doc.get("assigned_to_name")
    if doc.get("assigned_to") and not assigned_to_name:
        if users_by_id is not None:
            agent = users_by_id.get(str(doc["assigned_to"]))
        else:
            agent = await db["users"].find_one({
                "tenant_id": tenant_id,
                "$or": [{"id": doc["assigned_to"]}, {"user_id": doc["assigned_to"]}],
            })
        if agent:
            assigned_to_name = agent.get("full_name") or agent.get("email")

    resolved_by_name = doc.get("resolved_by_name")
    if doc.get("resolved_by") and not resolved_by_name:
        if users_by_id is not None:
            resolver = users_by_id.get(str(doc["resolved_by"]))
        else:
            resolver = await db["users"].find_one({
                "tenant_id": tenant_id,
                "$or": [{"id": doc["resolved_by"]}, {"user_id": doc["resolved_by"]}],
            })
        if resolver:
            resolved_by_name = resolver.get("full_name") or resolver.get("email")

    raw_replies = doc.get("replies") if isinstance(doc.get("replies"), list) else []
    replies = [
        {
            "id": str(r.get("id") or uuid4()),
            "author_id": str(r.get("author_id") or ""),
            "author_name": str(r.get("author_name") or "Support Team"),
            "author_role": str(r.get("author_role") or "support").lower(),
            "message": str(r.get("message") or ""),
            "created_at": _iso_or_none(r.get("created_at")) or datetime.now(UTC).isoformat(),
        }
        for r in raw_replies
        if r.get("message")
    ]

    raw_history = doc.get("history") if isinstance(doc.get("history"), list) else []
    resolution_history = []
    for entry in raw_history:
        action = str(entry.get("action") or "").lower()
        if action in INTERNAL_ONLY_HISTORY_ACTIONS or entry.get("internal_only") is True:
            continue
        resolution_history.append({
            "id": str(entry.get("id") or uuid4()),
            "action": action or "event",
            "previous_status": entry.get("previous_status"),
            "new_status": entry.get("new_status"),
            "actor_name": str(entry.get("actor_name") or entry.get("actor_id") or "Support Team"),
            "actor_role": entry.get("actor_role"),
            "reason": entry.get("reason"),
            "details": str(entry.get("details") or ""),
            "created_at": _iso_or_none(entry.get("created_at")) or datetime.now(UTC).isoformat(),
        })

    escalation_status = (esc or {}).get("status") or doc.get("escalation_status")
    escalation_resolved = bool(
        doc.get("escalation_resolved")
        or (escalation_status and str(escalation_status).upper() == "RESOLVED")
    )
    escalation_team = (esc or {}).get("destination_team") or doc.get("escalated_to")
    escalation_summary = (esc or {}).get("resolution_summary") or doc.get("escalation_resolution_summary")
    lifecycle_meta = lifecycle.serialize_lifecycle_fields(doc, actor_category="requester")

    return {
        "id": ticket_id,
        "ticket_id": ticket_id,
        "tenant_id": str(doc.get("tenant_id") or tenant_id),
        "requester_id": str(doc.get("requester_id") or doc.get("patient_id") or ""),
        "requester_name": doc.get("requester_name") or doc.get("reporter_name") or "",
        "requester_email": doc.get("requester_email") or doc.get("reporter_email") or "",
        "requester_role": str(doc.get("requester_role") or doc.get("user_type") or "patient").lower(),
        "category": str(doc.get("category") or "general").lower(),
        "priority": str(doc.get("priority") or "medium").lower(),
        "status": str(doc.get("status") or "open").lower(),
        "effective_status": lifecycle_meta["effective_status"],
        "is_legacy_status": lifecycle_meta["is_legacy_status"],
        "version": lifecycle_meta["version"],
        "allowed_requester_actions": lifecycle_meta["allowed_transitions"],
        "subject": str(doc.get("subject") or "Support Request"),
        "description": str(doc.get("description") or ""),
        "appointment_id": doc.get("appointment_id"),
        "assigned_to": doc.get("assigned_to"),
        "assigned_to_name": assigned_to_name,
        "escalated_to": escalation_team,
        "escalation_id": (esc or {}).get("id") or doc.get("escalation_id"),
        "escalation_status": escalation_status,
        "escalation_resolved": escalation_resolved,
        "escalation_resolved_team": escalation_team if escalation_resolved else None,
        "escalation_resolution_summary": escalation_summary,
        "resolution_summary": doc.get("resolution_summary"),
        "resolved_at": _iso_or_none(doc.get("resolved_at")),
        "resolved_by_name": resolved_by_name,
        "resolutions": lifecycle_meta["resolutions"],
        "reopened_count": lifecycle_meta["reopened_count"],
        "last_reopen_reason": lifecycle_meta["last_reopen_reason"],
        "closed_at": lifecycle_meta["closed_at"],
        "closed_by_name": lifecycle_meta["closed_by_name"],
        "closed_by_role": lifecycle_meta["closed_by_role"],
        "closure_reason": lifecycle_meta["closure_reason"],
        "resolution_accepted": lifecycle_meta["resolution_accepted"],
        "resolution_accepted_at": lifecycle_meta["resolution_accepted_at"],
        "sla": _compute_sla(doc),
        "replies": replies,
        "resolution_history": resolution_history,
        "created_at": _iso_or_none(doc.get("created_at")) or datetime.now(UTC).isoformat(),
        "updated_at": _iso_or_none(doc.get("updated_at")) or _iso_or_none(doc.get("created_at")) or datetime.now(UTC).isoformat(),
    }


async def _notify_support_assignee(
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
    await db["notifications"].insert_one({
        "id": str(uuid4()),
        "tenant_id": tenant_id,
        "recipient_id": str(recipient_id),
        "type": notif_type,
        "title": title,
        "message": message,
        "read_at": None,
        "created_at": now,
    })


@router.get("/tickets")
async def list_my_support_tickets(
    status_filter: str = Query(default="", alias="status"),
    priority: str = Query(default=""),
    q: str = Query(default=""),
    principal: Principal = Depends(require("support:read")),
) -> list[dict[str, Any]]:
    portal_role = _ensure_portal_role(principal)
    if not mongo_database.enabled:
        return []
    db = mongo_database.database()
    profile = await _resolve_requester_profile(db, principal, portal_role)
    query = _ownership_query(principal, portal_role, profile)

    docs = await db["support_tickets"].find(query).sort("created_at", -1).to_list(200)
    tenant_id = str(principal.tenant_id)
    ticket_ids = [str(d.get("id") or d.get("ticket_id") or d.get("_id")) for d in docs]
    user_ids = sorted({
        str(uid)
        for d in docs
        for uid in (d.get("assigned_to"), d.get("resolved_by"))
        if uid
    })

    async def _load_escalations() -> list[dict[str, Any]]:
        if not ticket_ids:
            return []
        return await db["support_escalations"].find(
            {"tenant_id": tenant_id, "original_ticket_id": {"$in": ticket_ids}},
            {"_id": 0, "id": 1, "original_ticket_id": 1, "status": 1, "destination_team": 1, "resolution_summary": 1},
        ).to_list(max(len(ticket_ids), 1))

    async def _load_users() -> list[dict[str, Any]]:
        if not user_ids:
            return []
        return await db["users"].find(
            {"tenant_id": tenant_id, "$or": [{"id": {"$in": user_ids}}, {"user_id": {"$in": user_ids}}]},
            {"_id": 0, "id": 1, "user_id": 1, "full_name": 1, "email": 1},
        ).to_list(max(len(user_ids) * 2, 1))

    esc_docs, user_docs = await asyncio.gather(_load_escalations(), _load_users())
    escalations_by_ticket = {
        str(e["original_ticket_id"]): e for e in esc_docs if e.get("original_ticket_id")
    }
    users_by_id: dict[str, dict[str, Any]] = {}
    for u in user_docs:
        if u.get("id"):
            users_by_id[str(u["id"])] = u
        if u.get("user_id"):
            users_by_id[str(u["user_id"])] = u

    results = []
    status_norm = status_filter.strip().lower()
    prio_norm = priority.strip().lower()
    search_norm = q.strip().lower()

    for doc in docs:
        serialized = await _serialize_portal_ticket(
            db,
            tenant_id,
            doc,
            escalations_by_ticket=escalations_by_ticket,
            users_by_id=users_by_id,
        )
        if status_norm and serialized["status"] != status_norm:
            continue
        if prio_norm and serialized["priority"] != prio_norm:
            continue
        if search_norm:
            haystack = " ".join([
                serialized["id"],
                serialized["subject"],
                serialized["description"],
                serialized["category"],
            ]).lower()
            if search_norm not in haystack:
                continue
        results.append(serialized)
    return results


@router.get("/tickets/check-related")
async def check_portal_related_tickets(
    category: str = Query(default=""),
    appointment_id: str = Query(default=""),
    payment_id: str = Query(default=""),
    principal: Principal = Depends(require("support:read")),
) -> dict[str, Any]:
    portal_role = _ensure_portal_role(principal)
    if not mongo_database.enabled:
        return {"has_related": False, "related_tickets": []}
    db = mongo_database.database()
    profile = await _resolve_requester_profile(db, principal, portal_role)
    related = await ticket_search.find_related_unresolved_tickets(
        db,
        tenant_id=str(principal.tenant_id),
        requester_id=profile["user_id"],
        category=category,
        appointment_id=appointment_id,
        payment_id=payment_id,
    )
    return {"has_related": bool(related), "related_tickets": related}


@router.post("/tickets", status_code=status.HTTP_201_CREATED)
async def create_portal_support_ticket(
    payload: PortalTicketCreate,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(require("support:create")),
) -> dict[str, Any]:
    portal_role = _ensure_portal_role(principal)
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    profile = await _resolve_requester_profile(db, principal, portal_role)

    raw_key = getattr(payload, "idempotency_key", None) or idempotency_key
    scoped_key = ticket_search.scope_idempotency_key(str(principal.tenant_id), profile["user_id"], raw_key)
    payload_hash = ticket_search.compute_payload_hash(payload.model_dump())

    if scoped_key:
        existing = await ticket_search.check_idempotent_ticket(db, str(principal.tenant_id), scoped_key, payload_hash)
        if existing:
            return await _serialize_portal_ticket(db, str(principal.tenant_id), existing)

    category = payload.category.strip().lower().replace(" ", "_")
    if category not in ALLOWED_CATEGORIES:
        category = "general"
    priority = payload.priority.strip().lower()
    if priority not in ALLOWED_PRIORITIES:
        priority = "medium"

    now = datetime.now(UTC)
    ticket_id = f"SUP-{secrets.randbelow(899999) + 100000}"
    sla_due_at = now + timedelta(hours=PRIORITY_SLA_HOURS[priority])
    role_label = {
        "patient": "Patient Portal",
        "doctor": "Doctor Portal",
        "clinic_admin": "Clinic Admin Portal",
    }.get(portal_role, "Portal")

    history_entry = {
        "id": str(uuid4()),
        "action": "ticket_created",
        "actor_id": profile["user_id"],
        "actor_name": profile["full_name"],
        "actor_role": portal_role,
        "details": f"Ticket submitted via {role_label} ({category.replace('_', ' ')}, {priority} priority)",
        "created_at": now.isoformat(),
    }

    # Server-Side Resource Ownership & Context Validation (Checkpoint 14)
    ctx_meta = payload.context_metadata or {}
    target_apt_id = payload.appointment_id or ctx_meta.get("appointment_id")
    target_pay_id = getattr(payload, "payment_id", None) or ctx_meta.get("payment_id")
    target_claim_id = ctx_meta.get("insurance_claim_id")
    target_payout_ref = ctx_meta.get("payout_reference")
    target_session_id = ctx_meta.get("session_id")

    if target_apt_id and target_apt_id.strip():
        apt = await db["appointments"].find_one({"tenant_id": str(principal.tenant_id), "id": target_apt_id.strip()})
        if not apt:
            apt = await db["video_sessions"].find_one({"tenant_id": str(principal.tenant_id), "$or": [{"id": target_apt_id.strip()}, {"appointment_id": target_apt_id.strip()}]})
        if apt:
            if portal_role == "patient" and apt.get("patient_id") and str(apt.get("patient_id")) != str(profile["patient_id"]):
                raise HTTPException(403, "Unauthorized access to referenced appointment")
            if portal_role == "doctor" and apt.get("doctor_id") and str(apt.get("doctor_id")) != str(profile["doctor_id"]):
                raise HTTPException(403, "Unauthorized access to referenced appointment")

    if target_pay_id and target_pay_id.strip():
        pay = await db["payments"].find_one({"tenant_id": str(principal.tenant_id), "$or": [{"id": target_pay_id.strip()}, {"appointment_id": target_pay_id.strip()}]})
        if not pay:
            raise HTTPException(404, "Referenced payment record not found")
        if portal_role == "patient" and str(pay.get("patient_id")) != str(profile["patient_id"]):
            raise HTTPException(403, "Unauthorized access to referenced payment")

    if target_claim_id and target_claim_id.strip():
        claim = await db["insurance_claims"].find_one({"tenant_id": str(principal.tenant_id), "$or": [{"id": target_claim_id.strip()}, {"claim_number": target_claim_id.strip()}]})
        if not claim:
            raise HTTPException(404, "Referenced insurance claim not found")
        if portal_role == "patient" and str(claim.get("patient_id")) != str(profile["patient_id"]):
            raise HTTPException(403, "Unauthorized access to referenced insurance claim")

    if target_payout_ref and target_payout_ref.strip():
        payout = await db["doctor_payout_ledger"].find_one({"tenant_id": str(principal.tenant_id), "$or": [{"id": target_payout_ref.strip()}, {"payout_reference": target_payout_ref.strip()}]})
        if not payout:
            raise HTTPException(404, "Referenced doctor payout ledger record not found")
        if portal_role == "doctor" and str(payout.get("doctor_id")) != str(profile["doctor_id"]):
            raise HTTPException(403, "Unauthorized access to referenced doctor payout")

    if target_session_id and target_session_id.strip():
        session_rec = await db["video_sessions"].find_one({"tenant_id": str(principal.tenant_id), "id": target_session_id.strip()})
        if not session_rec:
            raise HTTPException(404, "Referenced video consultation session not found")

    department = await resolve_ticket_department(db, str(principal.tenant_id), category)
    ticket_doc = {
        "id": ticket_id,
        "ticket_id": ticket_id,
        "tenant_id": str(principal.tenant_id),
        "department_id": (department or {}).get("id"),
        "clinic_id": profile.get("clinic_id"),
        "requester_id": profile["user_id"],
        "requester_name": profile["full_name"],
        "requester_email": profile["email"],
        "requester_role": portal_role.upper(),
        "patient_id": profile["patient_id"],
        "doctor_id": profile["doctor_id"],
        "appointment_id": (payload.appointment_id.strip() if payload.appointment_id and payload.appointment_id.strip() else None) or (payload.context_metadata or {}).get("appointment_id"),
        "payment_id": getattr(payload, "payment_id", None) or (payload.context_metadata or {}).get("payment_id"),
        "reporter_name": profile["full_name"],
        "reporter_email": profile["email"],
        "user_type": portal_role,
        "subject": payload.subject.strip(),
        "description": payload.description.strip(),
        "category": category,
        "priority": priority,
        "sla_priority": priority,
        "sla_due_at": sla_due_at,
        "status": "open",
        "created_by": profile["user_id"],
        "assigned_to": None,
        "assigned_to_name": None,
        "escalated_to": None,
        "related_resources": {
            "appointment_id": (payload.appointment_id.strip() if payload.appointment_id and payload.appointment_id.strip() else None) or (payload.context_metadata or {}).get("appointment_id"),
            "doctor_id": profile["doctor_id"],
        },
        "context_metadata": dict(payload.context_metadata or {}),
        "idempotency_key": scoped_key,
        "payload_hash": payload_hash,
        "version": 1,
        "reopened_count": 0,
        "resolutions": [],
        "notes": [],
        "replies": [],
        "history": [history_entry],
        "created_at": now,
        "updated_at": now,
        "resolved_at": None,
        "resolved_by": None,
        "resolved_by_name": None,
        "resolution_summary": None,
    }

    sla_cfg = await support_sla.get_tenant_sla_config(db, str(principal.tenant_id))
    sla_init = support_sla.init_ticket_sla_snapshot(
        {"priority": priority, "department_id": (department or {}).get("id")},
        sla_cfg,
        created_at=now,
    )
    ticket_doc.update(sla_init)

    # Attach WebRTC technical diagnostics if requested for video consultation issues
    ctx_meta = ticket_doc.get("context_metadata") or {}
    if ctx_meta.get("include_diagnostics") and ticket_doc.get("appointment_id"):
        search_target = str(ticket_doc["appointment_id"])
        session_rec = await db["video_sessions"].find_one({"tenant_id": str(principal.tenant_id), "$or": [{"id": search_target}, {"appointment_id": search_target}]})
        if session_rec:
            telem_sample = await db["video_telemetry_samples"].find_one({"tenant_id": str(principal.tenant_id), "session_id": session_rec["id"]})
            if telem_sample:
                ticket_doc["context_metadata"]["technical_diagnostics"] = {
                    "sample_id": telem_sample.get("id"),
                    "rtt_ms": telem_sample.get("rtt_ms"),
                    "packet_loss_pct": telem_sample.get("packet_loss_pct"),
                    "frame_rate": telem_sample.get("frame_rate"),
                    "bitrate_kbps": telem_sample.get("bitrate_kbps"),
                    "recorded_at": telem_sample.get("created_at") or telem_sample.get("timestamp"),
                }

    try:
        insert_res = await db["support_tickets"].insert_one(ticket_doc)
        if not insert_res.acknowledged:
            raise HTTPException(status_code=503, detail="Support ticket could not be persisted")
    except PyMongoError:
        if scoped_key:
            existing = await db["support_tickets"].find_one({"tenant_id": str(principal.tenant_id), "idempotency_key": scoped_key})
            if existing:
                return await _serialize_portal_ticket(db, str(principal.tenant_id), existing)
        raise

    await db["support_ticket_events"].insert_one({
        "id": str(uuid4()),
        "tenant_id": str(principal.tenant_id),
        "ticket_id": ticket_id,
        "action": "ticket_created",
        "actor_id": profile["user_id"],
        "actor_name": profile["full_name"],
        "details": history_entry["details"],
        "created_at": now.isoformat(),
    })

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": str(principal.tenant_id),
        "actor_id": profile["user_id"],
        "action": "support_ticket.created",
        "target_id": ticket_id,
        "metadata": {"category": category, "priority": priority, "portal_role": portal_role},
        "created_at": now,
    })

    await _notify_support_assignee(
        db,
        str(principal.tenant_id),
        profile["user_id"],
        "support_ticket_created",
        f"Support Ticket #{ticket_id} Received",
        f"Your support request '{ticket_doc['subject']}' has been logged and queued for our Support Desk.",
    )

    persisted = await db["support_tickets"].find_one({
        "tenant_id": str(principal.tenant_id),
        "id": ticket_id,
    })
    return await _serialize_portal_ticket(db, str(principal.tenant_id), persisted or ticket_doc)


@router.get("/knowledge-base/articles")
async def list_public_knowledge_base_articles(
    q: str = "",
    category: str = "",
    language: str = "en",
    target_audience: str = "all",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    principal: Principal = Depends(require("support:read")),
) -> dict[str, Any]:
    db = mongo_database.database()
    is_staff = any(r in {"support", "support_supervisor", "admin", "clinic_admin"} for r in (principal.roles or []))
    aud = "patient" if "patient" in principal.roles else "doctor" if "doctor" in principal.roles else target_audience
    return await kb.search_knowledge_base_articles(
        db,
        tenant_id=str(principal.tenant_id),
        q=q,
        category=category,
        language=language,
        target_audience=aud,
        is_staff=is_staff,
        page=page,
        page_size=page_size,
    )


@router.get("/knowledge-base/articles/{article_id}")
async def get_public_knowledge_base_article(
    article_id: str,
    principal: Principal = Depends(require("support:read")),
) -> dict[str, Any]:
    db = mongo_database.database()
    tenant_id = str(principal.tenant_id)
    await kb.seed_default_knowledge_base_articles(db, tenant_id)

    article = await db["knowledge_base_articles"].find_one({
        "tenant_id": tenant_id,
        "id": article_id,
        "status": "published",
    })
    if not article:
        orig_art = await db["knowledge_base_articles"].find_one({"tenant_id": tenant_id, "id": article_id})
        if orig_art and orig_art.get("translation_group_id"):
            fallback = await db["knowledge_base_articles"].find_one({
                "tenant_id": tenant_id,
                "translation_group_id": orig_art["translation_group_id"],
                "language": "en",
                "status": "published",
            })
            if fallback:
                article = fallback

    if not article:
        raise HTTPException(404, "Knowledge base article not found")

    await db["knowledge_base_articles"].update_one({"_id": article["_id"]}, {"$inc": {"views_count": 1}})
    cleaned = dict(article)
    cleaned.pop("_id", None)
    return cleaned


@router.post("/knowledge-base/articles/{article_id}/feedback")
async def post_knowledge_base_feedback(
    article_id: str,
    payload: ArticleFeedbackRequest,
    principal: Principal = Depends(require("support:create")),
) -> dict[str, Any]:
    db = mongo_database.database()
    return await kb.record_article_feedback(
        db,
        tenant_id=str(principal.tenant_id),
        article_id=article_id,
        user_id=str(principal.user_id),
        vote=payload.vote,
    )


@router.post("/knowledge-base/recommendations")
async def get_contextual_article_recommendations(
    payload: ArticleRecommendationRequest,
    principal: Principal = Depends(require("support:create")),
) -> list[dict[str, Any]]:
    db = mongo_database.database()
    is_staff = any(r in {"support", "support_supervisor", "admin", "clinic_admin"} for r in (principal.roles or []))
    return await kb.recommend_contextual_articles(
        db,
        tenant_id=str(principal.tenant_id),
        category=payload.category,
        source_module=payload.source_module or "",
        language=payload.language,
        is_staff=is_staff,
    )


@router.get("/tickets/{ticket_id}")
async def get_my_support_ticket(
    ticket_id: str,
    principal: Principal = Depends(require("support:read")),
) -> dict[str, Any]:
    portal_role = _ensure_portal_role(principal)
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    profile = await _resolve_requester_profile(db, principal, portal_role)
    owner_query = _ownership_query(principal, portal_role, profile)
    ticket = await db["support_tickets"].find_one({
        "$and": [
            owner_query,
            {"$or": [{"id": ticket_id}, {"ticket_id": ticket_id}]},
        ]
    })
    if not ticket:
        raise HTTPException(status_code=404, detail="Support ticket not found")
    return await _serialize_portal_ticket(db, str(principal.tenant_id), ticket)


@router.post("/tickets/{ticket_id}/replies")
async def reply_to_my_support_ticket(
    ticket_id: str,
    payload: PortalTicketReplyCreate,
    principal: Principal = Depends(require("support:create")),
) -> dict[str, Any]:
    portal_role = _ensure_portal_role(principal)
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    profile = await _resolve_requester_profile(db, principal, portal_role)
    owner_query = _ownership_query(principal, portal_role, profile)
    ticket = await db["support_tickets"].find_one({
        "$and": [
            owner_query,
            {"$or": [{"id": ticket_id}, {"ticket_id": ticket_id}]},
        ]
    })
    if not ticket:
        raise HTTPException(status_code=404, detail="Support ticket not found")

    current_status = str(ticket.get("status") or "open").lower()
    eff_status = lifecycle.effective_status(current_status)
    if eff_status == "closed":
        raise HTTPException(status_code=409, detail="Closed tickets cannot receive replies; reopen the ticket first")

    now = datetime.now(UTC)
    clean_msg = payload.message.strip()
    if not clean_msg:
        raise HTTPException(status_code=422, detail="Reply message cannot be empty")

    reply_entry = {
        "id": str(uuid4()),
        "author_id": profile["user_id"],
        "author_name": profile["full_name"],
        "author_role": portal_role,
        "message": clean_msg,
        "created_at": now.isoformat(),
    }
    user_reply_history = {
        "id": str(uuid4()),
        "action": "user_reply",
        "actor_id": profile["user_id"],
        "actor_name": profile["full_name"],
        "actor_role": portal_role,
        "details": f"Reply posted by {profile['full_name']} ({portal_role.replace('_', ' ').title()})",
        "created_at": now.isoformat(),
    }

    canon_id = str(ticket.get("id") or ticket_id)
    if eff_status == "waiting_for_user":
        await lifecycle.transition_ticket_status(
            db,
            client=mongo_database.client,
            tenant_id=str(principal.tenant_id),
            ticket_id=canon_id,
            target_status="in_progress",
            actor_id=profile["user_id"],
            actor_name=profile["full_name"],
            actor_role=portal_role,
            actor_category="requester",
            reason=f"Requester replied: {clean_msg[:120]}",
            extra_history=[user_reply_history],
            extra_replies=[reply_entry],
            now=now,
        )
    else:
        await db["support_tickets"].update_one(
            {"tenant_id": str(principal.tenant_id), "id": canon_id},
            {
                "$set": {"updated_at": now},
                "$push": {
                    "replies": reply_entry,
                    "history": user_reply_history,
                },
            },
        )

    await db["support_ticket_events"].insert_one({
        "id": reply_entry["id"],
        "tenant_id": str(principal.tenant_id),
        "ticket_id": canon_id,
        "action": "user_reply",
        "actor_id": profile["user_id"],
        "actor_name": profile["full_name"],
        "details": clean_msg,
        "created_at": now.isoformat(),
    })

    from teleconsult.services import support_events as events
    await events.publish_support_event(
        db,
        tenant_id=str(principal.tenant_id),
        event_type="support.ticket.reply",
        ticket_id=canon_id,
        actor_id=profile["user_id"],
        department_id=ticket.get("department_id"),
        recipient_id=ticket.get("assigned_to"),
        payload={"message": clean_msg, "author_name": profile["full_name"], "author_role": portal_role},
    )

    if ticket.get("assigned_to"):
        await _notify_support_assignee(
            db,
            str(principal.tenant_id),
            ticket.get("assigned_to"),
            "support_ticket_user_reply",
            f"New Reply on Ticket #{canon_id}",
            f"{profile['full_name']} replied to ticket '{ticket.get('subject')}'.",
        )

    updated = await db["support_tickets"].find_one({"tenant_id": str(principal.tenant_id), "id": canon_id})
    return await _serialize_portal_ticket(db, str(principal.tenant_id), updated or ticket)


@router.post("/tickets/{ticket_id}/accept-resolution")
async def accept_my_support_ticket_resolution(
    ticket_id: str,
    payload: PortalAcceptResolutionRequest | None = None,
    principal: Principal = Depends(require("support:create")),
) -> dict[str, Any]:
    portal_role = _ensure_portal_role(principal)
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    profile = await _resolve_requester_profile(db, principal, portal_role)
    owner_query = _ownership_query(principal, portal_role, profile)
    ticket = await db["support_tickets"].find_one({
        "$and": [
            owner_query,
            {"$or": [{"id": ticket_id}, {"ticket_id": ticket_id}]},
        ]
    })
    if not ticket:
        raise HTTPException(status_code=404, detail="Support ticket not found")

    now = datetime.now(UTC)
    canon_id = str(ticket.get("id") or ticket_id)
    reason = ((payload.note if payload else None) or "").strip() or "Resolution accepted by ticket requester"
    expected_version = payload.expected_version if payload else None

    result = await lifecycle.transition_ticket_status(
        db,
        client=mongo_database.client,
        tenant_id=str(principal.tenant_id),
        ticket_id=canon_id,
        target_status="closed",
        actor_id=profile["user_id"],
        actor_name=profile["full_name"],
        actor_role=portal_role,
        actor_category="requester",
        reason=reason,
        expected_version=expected_version,
        now=now,
    )

    if ticket.get("assigned_to"):
        await _notify_support_assignee(
            db,
            str(principal.tenant_id),
            ticket.get("assigned_to"),
            "support_ticket_resolution_accepted",
            f"Ticket #{canon_id} Resolution Accepted",
            f"{profile['full_name']} confirmed the resolution and closed ticket '{ticket.get('subject')}'.",
        )

    return await _serialize_portal_ticket(db, str(principal.tenant_id), result["ticket"])


@router.post("/tickets/{ticket_id}/reopen")
async def reopen_my_support_ticket(
    ticket_id: str,
    payload: PortalTicketReopenCreate,
    principal: Principal = Depends(require("support:create")),
) -> dict[str, Any]:
    portal_role = _ensure_portal_role(principal)
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    profile = await _resolve_requester_profile(db, principal, portal_role)
    owner_query = _ownership_query(principal, portal_role, profile)
    ticket = await db["support_tickets"].find_one({
        "$and": [
            owner_query,
            {"$or": [{"id": ticket_id}, {"ticket_id": ticket_id}]},
        ]
    })
    if not ticket:
        raise HTTPException(status_code=404, detail="Support ticket not found")

    now = datetime.now(UTC)
    reason = payload.reason.strip()
    canon_id = str(ticket.get("id") or ticket_id)
    reply_entry = {
        "id": str(uuid4()),
        "author_id": profile["user_id"],
        "author_name": profile["full_name"],
        "author_role": portal_role,
        "message": f"[Reopened] {reason}",
        "created_at": now.isoformat(),
    }

    result = await lifecycle.transition_ticket_status(
        db,
        client=mongo_database.client,
        tenant_id=str(principal.tenant_id),
        ticket_id=canon_id,
        target_status="reopened",
        actor_id=profile["user_id"],
        actor_name=profile["full_name"],
        actor_role=portal_role,
        actor_category="requester",
        reason=reason,
        expected_version=payload.expected_version,
        extra_replies=[reply_entry],
        now=now,
    )

    if result.get("reopened_to_unassigned_queue"):
        dept = await rbac.effective_ticket_department(db, result["ticket"])
        dept_id = (dept or {}).get("id") or ticket.get("department_id")
        if dept_id:
            sups = await db["users"].find({
                "tenant_id": str(principal.tenant_id),
                "role": rbac.SUPPORT_SUPERVISOR_ROLE,
                "department_ids": dept_id,
                "active": True,
            }).to_list(20)
            for sup_doc in sups:
                await _notify_support_assignee(
                    db,
                    str(principal.tenant_id),
                    sup_doc["id"],
                    "support_ticket_reopened_unassigned",
                    f"Reopened Ticket #{canon_id} Returned to Unassigned Queue",
                    f"{profile['full_name']} reopened ticket '{ticket.get('subject')}' and it returned to the unassigned queue due to agent capacity limits.",
                )
    elif ticket.get("assigned_to"):
        await _notify_support_assignee(
            db,
            str(principal.tenant_id),
            ticket.get("assigned_to"),
            "support_ticket_reopened",
            f"Ticket #{canon_id} Reopened",
            f"{profile['full_name']} reopened ticket '{ticket.get('subject')}': {reason}",
        )

    serialized = await _serialize_portal_ticket(db, str(principal.tenant_id), result["ticket"])
    if result.get("reopened_to_unassigned_queue"):
        serialized["reopened_to_unassigned_queue"] = True
    return serialized


@router.get("/public-disruptions")
async def get_public_service_disruptions(
    category: str | None = Query(None),
    principal: Principal = Depends(require("support:read")),
) -> list[dict[str, Any]]:
    """Fetch public active service disruption notices for contextual Report Issue and Help Centre (Checkpoint 18)."""
    db = mongo_database.database()
    return await outage_detector.get_active_public_disruptions(
        db,
        tenant_id=str(principal.tenant_id),
        category=category,
    )


@router.post("/tickets/{ticket_id}/ai-summary")
async def get_portal_ai_ticket_summary(
    ticket_id: str,
    principal: Principal = Depends(require("support:read")),
) -> dict[str, Any]:
    """Generate structured ticket summary for requesters (internal notes strictly omitted!)."""
    portal_role = _ensure_portal_role(principal)
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    profile = await _resolve_requester_profile(db, principal, portal_role)
    owner_query = _ownership_query(principal, portal_role, profile)

    ticket = await db["support_tickets"].find_one({
        "$and": [
            owner_query,
            {"$or": [{"id": ticket_id}, {"ticket_id": ticket_id}]},
        ]
    })
    if not ticket:
        raise HTTPException(status_code=404, detail="Support ticket not found")

    return await ai_assistance.summarize_ticket(db, str(principal.tenant_id), ticket["id"], is_staff=False)

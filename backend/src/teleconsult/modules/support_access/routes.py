"""Portal-scoped Help & Support routes for Patient, Doctor, and Clinic Admin portals."""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from teleconsult.kernel.authz.policy import Principal, require
from teleconsult.kernel.mongodb.client import mongo_database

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


class PortalTicketReplyCreate(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class PortalTicketReopenCreate(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)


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
    created_dt = _as_utc(doc.get("created_at"))
    prio = str(doc.get("sla_priority") or doc.get("priority") or "medium").lower()
    if prio not in PRIORITY_SLA_HOURS:
        prio = "medium"
    hours = PRIORITY_SLA_HOURS[prio]
    due_dt = _as_utc(doc.get("sla_due_at"), fallback=created_dt + timedelta(hours=hours)) if doc.get("sla_due_at") else (created_dt + timedelta(hours=hours))
    status_val = str(doc.get("status") or "open").lower()
    now = datetime.now(UTC)
    if status_val in {"resolved", "closed"}:
        resolved_dt = _as_utc(doc.get("resolved_at"), fallback=now)
        sla_state = "met" if resolved_dt <= due_dt else "breached"
    elif now > due_dt:
        sla_state = "breached"
    elif (due_dt - now).total_seconds() <= 3600:
        sla_state = "near_breach"
    else:
        sla_state = "on_track"
    return {
        "due_at": due_dt.isoformat(),
        "status": sla_state,
        "hours_target": hours,
    }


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


async def _serialize_portal_ticket(db: Any, tenant_id: str, doc: dict[str, Any]) -> dict[str, Any]:
    ticket_id = str(doc.get("id") or doc.get("ticket_id") or doc.get("_id"))
    esc = await db["escalations"].find_one({
        "tenant_id": tenant_id,
        "original_ticket_id": ticket_id,
    })

    assigned_to_name = doc.get("assigned_to_name")
    if doc.get("assigned_to") and not assigned_to_name:
        agent = await db["users"].find_one({
            "tenant_id": tenant_id,
            "$or": [{"id": doc["assigned_to"]}, {"user_id": doc["assigned_to"]}],
        })
        if agent:
            assigned_to_name = agent.get("full_name") or agent.get("email")

    resolved_by_name = doc.get("resolved_by_name")
    if doc.get("resolved_by") and not resolved_by_name:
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
        if action in INTERNAL_ONLY_HISTORY_ACTIONS:
            continue
        resolution_history.append({
            "id": str(entry.get("id") or uuid4()),
            "action": action or "event",
            "actor_name": str(entry.get("actor_name") or entry.get("actor_id") or "Support Team"),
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
    results = []
    status_norm = status_filter.strip().lower()
    prio_norm = priority.strip().lower()
    search_norm = q.strip().lower()

    for doc in docs:
        serialized = await _serialize_portal_ticket(db, str(principal.tenant_id), doc)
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


@router.post("/tickets", status_code=status.HTTP_201_CREATED)
async def create_portal_support_ticket(
    payload: PortalTicketCreate,
    principal: Principal = Depends(require("support:create")),
) -> dict[str, Any]:
    portal_role = _ensure_portal_role(principal)
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    profile = await _resolve_requester_profile(db, principal, portal_role)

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

    ticket_doc = {
        "id": ticket_id,
        "ticket_id": ticket_id,
        "tenant_id": str(principal.tenant_id),
        "clinic_id": profile.get("clinic_id"),
        "requester_id": profile["user_id"],
        "requester_name": profile["full_name"],
        "requester_email": profile["email"],
        "requester_role": portal_role.upper(),
        "patient_id": profile["patient_id"],
        "doctor_id": profile["doctor_id"],
        "appointment_id": payload.appointment_id.strip() if payload.appointment_id and payload.appointment_id.strip() else None,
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
            "appointment_id": payload.appointment_id.strip() if payload.appointment_id and payload.appointment_id.strip() else None,
            "doctor_id": profile["doctor_id"],
        },
        "version": 1,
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

    insert_res = await db["support_tickets"].insert_one(ticket_doc)
    if not insert_res.acknowledged:
        raise HTTPException(status_code=503, detail="Support ticket could not be persisted")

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
    if current_status == "closed":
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

    history_entries = [
        {
            "id": str(uuid4()),
            "action": "user_reply",
            "actor_id": profile["user_id"],
            "actor_name": profile["full_name"],
            "details": f"Reply posted by {profile['full_name']} ({portal_role.replace('_', ' ').title()})",
            "created_at": now.isoformat(),
        }
    ]
    updates: dict[str, Any] = {"updated_at": now}
    if current_status == "waiting_for_user":
        updates["status"] = "in_progress"
        history_entries.append({
            "id": str(uuid4()),
            "action": "status_changed",
            "actor_id": profile["user_id"],
            "actor_name": profile["full_name"],
            "details": "Status updated to In Progress after requester reply",
            "created_at": (now + timedelta(milliseconds=10)).isoformat(),
        })

    canon_id = str(ticket.get("id") or ticket_id)
    await db["support_tickets"].update_one(
        {"tenant_id": str(principal.tenant_id), "id": canon_id},
        {
            "$set": updates,
            "$push": {
                "replies": reply_entry,
                "history": {"$each": history_entries},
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

    current_status = str(ticket.get("status") or "open").lower()
    if current_status not in {"resolved", "closed"}:
        raise HTTPException(status_code=409, detail="Only resolved or closed tickets can be reopened")

    now = datetime.now(UTC)
    reason = payload.reason.strip()
    canon_id = str(ticket.get("id") or ticket_id)
    history_entry = {
        "id": str(uuid4()),
        "action": "ticket_reopened",
        "actor_id": profile["user_id"],
        "actor_name": profile["full_name"],
        "details": f"Ticket reopened by requester: {reason}",
        "created_at": now.isoformat(),
    }
    reply_entry = {
        "id": str(uuid4()),
        "author_id": profile["user_id"],
        "author_name": profile["full_name"],
        "author_role": portal_role,
        "message": f"[Reopened] {reason}",
        "created_at": now.isoformat(),
    }

    await db["support_tickets"].update_one(
        {"tenant_id": str(principal.tenant_id), "id": canon_id},
        {
            "$set": {
                "status": "reopened",
                "updated_at": now,
            },
            "$push": {
                "replies": reply_entry,
                "history": history_entry,
            },
        },
    )

    await db["support_ticket_events"].insert_one({
        "id": history_entry["id"],
        "tenant_id": str(principal.tenant_id),
        "ticket_id": canon_id,
        "action": "ticket_reopened",
        "actor_id": profile["user_id"],
        "actor_name": profile["full_name"],
        "details": history_entry["details"],
        "created_at": now.isoformat(),
    })

    if ticket.get("assigned_to"):
        await _notify_support_assignee(
            db,
            str(principal.tenant_id),
            ticket.get("assigned_to"),
            "support_ticket_reopened",
            f"Ticket #{canon_id} Reopened",
            f"{profile['full_name']} reopened ticket '{ticket.get('subject')}': {reason}",
        )

    updated = await db["support_tickets"].find_one({"tenant_id": str(principal.tenant_id), "id": canon_id})
    return await _serialize_portal_ticket(db, str(principal.tenant_id), updated or ticket)

import hashlib
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from teleconsult.kernel.authz.policy import Principal, require
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.modules.notifications.service import queue_patient_notification
from teleconsult.services import support_sla
from teleconsult.services.support_rbac import resolve_ticket_department

router = APIRouter(prefix="/patient", tags=["follow-up-support"])


def _to_uuid(val: object) -> UUID:
    if isinstance(val, UUID):
        return val
    val_str = str(val or "")
    if len(val_str) == 36:
        try:
            return UUID(val_str)
        except ValueError:
            pass
    return UUID(bytes=hashlib.md5(val_str.encode(), usedforsecurity=False).digest())


class SupportTicketCreate(BaseModel):
    category: str = Field(min_length=2, max_length=40)
    subject: str = Field(default="Support Request", max_length=120)
    description: str = Field(min_length=2, max_length=2000)


class SupportTicketResponse(SupportTicketCreate):
    id: UUID | str
    status: str
    created_at: datetime


class FollowUpResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID | str
    appointment_id: UUID | str
    advice: str
    status: str
    next_appointment_id: UUID | str | None = None
    completed_at: datetime | None = None
    updated_at: datetime | None = None
    created_at: datetime


class FollowUpStatusUpdate(BaseModel):
    status: Literal["pending", "completed"] | None = None
    completed: bool | None = None


class BloodPressureReadingCreate(BaseModel):
    systolic: int = Field(ge=40, le=260)
    diastolic: int = Field(ge=20, le=180)
    pulse: int | None = Field(default=None, ge=30, le=220)
    reading_at: datetime | str | None = None
    notes: str | None = Field(default=None, max_length=500)


class BloodPressureReadingResponse(BaseModel):
    id: str
    systolic: int
    diastolic: int
    pulse: int | None = None
    reading_at: datetime
    notes: str | None = None


@router.get("/vitals/blood-pressure", response_model=list[BloodPressureReadingResponse])
async def list_bp_readings(
    principal: Principal = Depends(require("followup:read")),
):
    db = mongo_database.database()
    patient_ids = [str(principal.user_id)]
    patient_doc = await db["patients"].find_one({
        "tenant_id": str(principal.tenant_id),
        "$or": [
            {"id": str(principal.user_id)},
            {"user_id": str(principal.user_id)},
            {"user_account_id": str(principal.user_id)},
        ],
    })
    if patient_doc:
        for k in ("id", "user_id", "user_account_id"):
            val = patient_doc.get(k)
            if val and str(val) not in patient_ids:
                patient_ids.append(str(val))

    all_ids = []
    for pid in patient_ids:
        all_ids.extend([pid, pid.lower(), pid.upper()])
    all_ids = list(set(all_ids))

    cursor = db["vitals_blood_pressure"].find({
        "tenant_id": str(principal.tenant_id),
        "patient_id": {"$in": all_ids},
    }).sort("reading_at", 1)

    documents = await cursor.to_list(500)
    results = []
    for doc in documents:
        dt_val = doc.get("reading_at")
        if isinstance(dt_val, str):
            try:
                dt = datetime.fromisoformat(dt_val.replace("Z", "+00:00"))
            except ValueError:
                dt = datetime.now(UTC)
        elif isinstance(dt_val, datetime):
            dt = dt_val
        else:
            dt = datetime.now(UTC)

        results.append(BloodPressureReadingResponse(
            id=str(doc.get("id") or doc.get("_id") or uuid4()),
            systolic=int(doc.get("systolic", 120)),
            diastolic=int(doc.get("diastolic", 80)),
            pulse=int(doc["pulse"]) if doc.get("pulse") is not None else None,
            reading_at=dt,
            notes=doc.get("notes"),
        ))
    return results


@router.post("/vitals/blood-pressure", response_model=BloodPressureReadingResponse, status_code=201)
async def create_bp_reading(
    payload: BloodPressureReadingCreate,
    principal: Principal = Depends(require("followup:read")),
):
    reading_id = str(uuid4())
    if isinstance(payload.reading_at, datetime):
        reading_dt = payload.reading_at.astimezone(UTC) if payload.reading_at.tzinfo else payload.reading_at.replace(tzinfo=UTC)
    elif isinstance(payload.reading_at, str) and payload.reading_at:
        try:
            parsed_dt = datetime.fromisoformat(payload.reading_at.replace("Z", "+00:00"))
            reading_dt = parsed_dt.astimezone(UTC) if parsed_dt.tzinfo else parsed_dt.replace(tzinfo=UTC)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid reading_at timestamp") from exc
    else:
        reading_dt = datetime.now(UTC)

    db = mongo_database.database()
    iso_reading = reading_dt.isoformat()
    recent = await db["vitals_blood_pressure"].find_one({
        "tenant_id": str(principal.tenant_id),
        "patient_id": str(principal.user_id),
        "systolic": payload.systolic,
        "diastolic": payload.diastolic,
        "reading_at": iso_reading,
    })
    if recent:
        return BloodPressureReadingResponse(
            id=str(recent.get("id") or recent.get("_id")),
            systolic=int(recent["systolic"]),
            diastolic=int(recent["diastolic"]),
            pulse=int(recent["pulse"]) if recent.get("pulse") is not None else None,
            reading_at=reading_dt,
            notes=recent.get("notes"),
        )

    doc = {
        "id": reading_id,
        "tenant_id": str(principal.tenant_id),
        "patient_id": str(principal.user_id),
        "systolic": payload.systolic,
        "diastolic": payload.diastolic,
        "pulse": payload.pulse,
        "reading_at": iso_reading,
        "notes": payload.notes or "",
        "created_at": datetime.now(UTC).isoformat(),
    }
    await db["vitals_blood_pressure"].insert_one(dict(doc))
    return BloodPressureReadingResponse(
        id=reading_id,
        systolic=payload.systolic,
        diastolic=payload.diastolic,
        pulse=payload.pulse,
        reading_at=reading_dt,
        notes=payload.notes,
    )


def _parse_optional_dt(val: object) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.astimezone(UTC) if val.tzinfo else val.replace(tzinfo=UTC)
    if isinstance(val, str) and val.strip():
        try:
            parsed = datetime.fromisoformat(val.replace("Z", "+00:00"))
            return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


@router.get("/follow-up", response_model=list[FollowUpResponse])
async def follow_up(principal: Principal = Depends(require("followup:read"))):
    db = mongo_database.database()
    documents = db["follow_up_plans"].find({
        "tenant_id": str(principal.tenant_id),
        "$or": [{"patient_id": str(principal.user_id)}, {"patient_id": principal.user_id}],
    }).sort("created_at", -1)
    results = []
    async for document in documents:
        dt = _parse_optional_dt(document.get("created_at")) or datetime.now(UTC)
        results.append(FollowUpResponse(
            id=str(document.get("id") or document.get("_id") or ""),
            appointment_id=str(document.get("appointment_id") or ""),
            advice=str(document.get("advice") or ""),
            status=str(document.get("status") or "pending"),
            next_appointment_id=document.get("next_appointment_id"),
            completed_at=_parse_optional_dt(document.get("completed_at")),
            updated_at=_parse_optional_dt(document.get("updated_at")),
            created_at=dt,
        ))
    return results


@router.patch("/follow-up/{plan_id}", response_model=FollowUpResponse)
async def update_follow_up_status(
    plan_id: str,
    payload: FollowUpStatusUpdate,
    principal: Principal = Depends(require("followup:read")),
):
    """Persist patient follow-up checklist completion state with strict tenant & ownership checks."""
    if payload.status is not None:
        next_status = payload.status
    elif payload.completed is not None:
        next_status = "completed" if payload.completed else "pending"
    else:
        raise HTTPException(status_code=422, detail="Provide status ('pending' or 'completed') or completed boolean")

    db = mongo_database.database()
    tenant_id = str(principal.tenant_id)
    user_id = str(principal.user_id)
    patient_ids = {user_id}
    patient_doc = await db["patients"].find_one({
        "tenant_id": tenant_id,
        "$or": [{"id": user_id}, {"user_id": user_id}, {"user_account_id": user_id}],
    })
    if patient_doc:
        for key in ("id", "user_id", "user_account_id"):
            val = patient_doc.get(key)
            if val:
                patient_ids.add(str(val))

    now = datetime.now(UTC)
    now_iso = now.isoformat()
    completed_at_iso = now_iso if next_status == "completed" else None
    filt = {
        "tenant_id": tenant_id,
        "id": str(plan_id),
        "patient_id": {"$in": list(patient_ids)},
    }
    update = {
        "$set": {
            "status": next_status,
            "completed_at": completed_at_iso,
            "updated_at": now_iso,
        }
    }
    if hasattr(db["follow_up_plans"], "find_one_and_update"):
        updated = await db["follow_up_plans"].find_one_and_update(
            filt,
            update,
            return_document=True,
        )
    else:
        res = await db["follow_up_plans"].update_one(filt, update)
        updated = await db["follow_up_plans"].find_one(filt) if getattr(res, "matched_count", 0) else None

    if not updated:
        raise HTTPException(status_code=404, detail="Follow-up plan item not found")

    return FollowUpResponse(
        id=str(updated.get("id") or plan_id),
        appointment_id=str(updated.get("appointment_id") or ""),
        advice=str(updated.get("advice") or ""),
        status=str(updated.get("status") or next_status),
        next_appointment_id=updated.get("next_appointment_id"),
        completed_at=_parse_optional_dt(updated.get("completed_at")),
        updated_at=_parse_optional_dt(updated.get("updated_at")),
        created_at=_parse_optional_dt(updated.get("created_at")) or now,
    )


@router.post("/support/tickets", response_model=SupportTicketResponse, status_code=201)
async def create_ticket(
    payload: SupportTicketCreate,
    principal: Principal = Depends(require("support:create")),
):
    db = mongo_database.database()
    ticket_id = str(uuid4())
    now = datetime.now(UTC)
    tenant_id = str(principal.tenant_id)
    user_id = str(principal.user_id)
    user_doc = await db["users"].find_one({"tenant_id": tenant_id, "$or": [{"id": user_id}, {"user_id": user_id}]})
    patient_doc = await db["patients"].find_one({"tenant_id": tenant_id, "$or": [{"id": user_id}, {"user_id": user_id}, {"user_account_id": user_id}]})
    req_name = (user_doc or {}).get("full_name") or (patient_doc or {}).get("full_name") or (user_doc or {}).get("email") or "Patient"
    req_email = (user_doc or {}).get("email") or (patient_doc or {}).get("email") or ""

    history_entry = {
        "id": str(uuid4()),
        "action": "ticket_created",
        "actor_id": user_id,
        "actor_name": req_name,
        "actor_role": "patient",
        "details": f"Ticket submitted via Patient Portal ({payload.category})",
        "created_at": now.isoformat(),
    }

    department = await resolve_ticket_department(db, tenant_id, payload.category)
    doc = {
        "id": ticket_id,
        "ticket_id": ticket_id,
        "tenant_id": tenant_id,
        "department_id": (department or {}).get("id"),
        "requester_id": user_id,
        "requester_name": req_name,
        "requester_email": req_email,
        "requester_role": "PATIENT",
        "patient_id": user_id,
        "reporter_name": req_name,
        "reporter_email": req_email,
        "user_type": "patient",
        "category": payload.category,
        "subject": payload.subject,
        "description": payload.description,
        "status": "open",
        "priority": "medium",
        "assigned_to": None,
        "assigned_to_name": None,
        "escalated_to": None,
        "created_by": user_id,
        "notes": [],
        "replies": [],
        "history": [history_entry],
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }

    sla_cfg = await support_sla.get_tenant_sla_config(db, tenant_id)
    sla_init = support_sla.init_ticket_sla_snapshot(
        {"priority": "medium", "department_id": (department or {}).get("id")},
        sla_cfg,
        created_at=now,
    )
    doc.update(sla_init)

    await db["support_tickets"].insert_one(dict(doc))
    await queue_patient_notification(
        tenant_id=principal.tenant_id,
        patient_id=principal.user_id,
        event_type="support_ticket_created",
        subject="Support request received",
        body=f"Your support request {ticket_id} was received and is open.",
    )
    return SupportTicketResponse(
        id=UUID(ticket_id),
        category=payload.category,
        subject=payload.subject,
        description=payload.description,
        status="open",
        created_at=now,
    )


@router.get("/support/tickets", response_model=list[SupportTicketResponse])
async def list_tickets(
    principal: Principal = Depends(require("support:read")),
):
    db = mongo_database.database()
    documents = db["support_tickets"].find({
        "tenant_id": str(principal.tenant_id),
        "$or": [
            {"patient_id": str(principal.user_id)},
            {"patient_id": principal.user_id},
            {"requester_id": str(principal.user_id)},
        ],
    }).sort("created_at", -1)
    return [SupportTicketResponse(
        id=_to_uuid(doc.get("id") or doc.get("_id") or ""),
        category=doc.get("category", "general"),
        subject=doc.get("subject", ""),
        description=doc.get("description", ""),
        status=doc.get("status", "open"),
        created_at=_parse_optional_dt(doc.get("created_at")) or datetime.now(UTC),
    ) async for doc in documents]

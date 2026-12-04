"""MongoDB-backed clinic administrator operations.

These routes deliberately do not use the legacy SQL session. Every query carries
the authenticated tenant (and, where present, clinic) scope explicitly.
"""
from datetime import UTC, datetime, timedelta
import re
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal, require_permission
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.kernel.timezone import DEFAULT_CLINIC_TIMEZONE, get_safe_timezone, to_utc_datetime
from teleconsult.modules.identity.auth_routes import token_hash

router = APIRouter(prefix="/clinic-admin", tags=["clinic-administration"])


async def clinic_admin(request: Request) -> MongoPrincipal:
    settings = get_settings()
    if not settings.mongodb_enabled or not mongo_database.enabled:
        raise HTTPException(503, "MongoDB clinic administration is not enabled")
    raw = request.cookies.get("teleconsult_session")
    if not raw:
        raise HTTPException(401, "Authentication required")
    db = mongo_database.database()
    session = await db["user_sessions"].find_one({
        "tenant_id": settings.default_tenant_id,
        "token_hash": token_hash(raw),
        "revoked_at": {"$exists": False},
        "expires_at": {"$gt": datetime.now(UTC)},
    })
    user = await db["users"].find_one({"tenant_id": settings.default_tenant_id, "id": session["user_id"]}) if session else None
    if not user or user.get("role") != "clinic_admin":
        raise HTTPException(403, "Clinic administrator access required")
    return MongoPrincipal(user_id=user["id"], tenant_id=user["tenant_id"], role=user["role"], clinic_id=user.get("clinic_id"))


def _scope(principal: MongoPrincipal) -> dict[str, Any]:
    scope = {"tenant_id": principal.tenant_id}
    if principal.clinic_id:
        scope["clinic_id"] = principal.clinic_id
    return scope


def _clean(document: dict[str, Any]) -> dict[str, Any]:
    document.pop("_id", None)
    for key, value in list(document.items()):
        if hasattr(value, "isoformat"):
            document[key] = value.isoformat()
    return document


class Decision(BaseModel):
    reason: str | None = Field(default=None, max_length=1000)


class ClinicSettings(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    contact_email: str = Field(max_length=254)
    contact_phone: str = Field(max_length=40)
    timezone: str = Field(default="Asia/Calcutta", max_length=64)
    specialties: list[str] = Field(default_factory=list, max_length=30)
    operating_hours: dict[str, str] = Field(default_factory=dict)
    holidays: list[str] = Field(default_factory=list, max_length=100)


class AppointmentUpdate(BaseModel):
    starts_at: str | None = None
    reason: str | None = Field(default=None, max_length=1000)


@router.get("/dashboard")
async def dashboard(principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:doctor:read")
    db, scope = mongo_database.database(), _scope(principal)
    now = datetime.now(UTC).isoformat()
    today = now[:10]
    def count(collection: str, extra: dict[str, Any] | None = None):
        return db[collection].count_documents({**scope, **(extra or {})})
    appointments = db["appointments"]
    return {
        "doctors_total": await count("doctors"),
        "doctors_active": await count("doctors", {"active": True, "approval_status": "approved"}),
        "pending_approvals": await count("doctors", {"approval_status": "pending"}),
        "appointments_today": await appointments.count_documents({**scope, "starts_at": {"$regex": f"^{today}"}}),
        "upcoming_appointments": await appointments.count_documents({**scope, "starts_at": {"$gt": now}, "status": {"$nin": ["cancelled", "completed"]}}),
        "completed_appointments": await count("appointments", {"status": "completed"}),
        "cancelled_appointments": await count("appointments", {"status": "cancelled"}),
        "active_patients": await db["patients"].count_documents(scope),
        "recent_activity": [_clean(x) async for x in db["audit_logs"].find(scope).sort("created_at", -1).limit(8)],
    }


@router.get("/doctors")
async def doctors(search: str = "", status: str = "", offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100), principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:doctor:read")
    query: dict[str, Any] = _scope(principal)
    if status: query["approval_status"] = status
    if search: query["$or"] = [{"full_name": {"$regex": search, "$options": "i"}}, {"specialty": {"$regex": search, "$options": "i"}}]
    collection = mongo_database.database()["doctors"]
    items = [_clean(x) async for x in collection.find(query).sort("created_at", -1).skip(offset).limit(limit)]
    return {"items": items, "total": await collection.count_documents(query), "offset": offset, "limit": limit}


@router.get("/approvals")
async def approvals(principal: MongoPrincipal = Depends(clinic_admin)) -> list[dict[str, Any]]:
    require_permission(principal, "clinic:doctor:read")
    return [_clean(x) async for x in mongo_database.database()["doctors"].find({**_scope(principal), "approval_status": "pending"}).sort("created_at", -1)]


@router.get("/appointments")
async def appointments(status: str = "", doctor_id: str = "", date: str = "", search: str = "", offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100), principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:appointments:read")
    query: dict[str, Any] = _scope(principal)
    if status: query["status"] = status
    if doctor_id: query["doctor_id"] = doctor_id
    if date: query["starts_at"] = {"$regex": f"^{date}"}
    if search: query["$or"] = [{"patient_name": {"$regex": search, "$options": "i"}}, {"doctor_name": {"$regex": search, "$options": "i"}}]
    collection = mongo_database.database()["appointments"]
    items = [_clean(x) async for x in collection.find(query).sort("starts_at", 1).skip(offset).limit(limit)]
    return {"items": items, "total": await collection.count_documents(query), "offset": offset, "limit": limit}


@router.post("/appointments/{appointment_id}/cancel")
async def cancel_appointment(appointment_id: str, payload: AppointmentUpdate = AppointmentUpdate(), principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, str]:
    require_permission(principal, "clinic:appointments:write")
    db, scope = mongo_database.database(), _scope(principal)
    now = datetime.now(UTC)
    result = await db["appointments"].update_one({**scope, "id": appointment_id, "status": {"$nin": ["cancelled", "completed"]}}, {"$set": {"status": "cancelled", "cancelled_by": principal.user_id, "cancelled_at": now, "cancellation_reason": payload.reason}})
    if result.modified_count != 1: raise HTTPException(409, "Appointment cannot be cancelled")
    await _appointment_audit(db, scope, principal, appointment_id, "appointment.cancelled", payload.reason)
    return {"status": "cancelled"}


@router.post("/appointments/{appointment_id}/reschedule")
async def reschedule_appointment(appointment_id: str, payload: AppointmentUpdate, principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, str]:
    require_permission(principal, "clinic:appointments:write")
    if not payload.starts_at: raise HTTPException(422, "starts_at is required")
    db, scope = mongo_database.database(), _scope(principal)
    appointment = await db["appointments"].find_one({**scope, "id": appointment_id})
    if not appointment or appointment.get("status") in {"cancelled", "completed"}: raise HTTPException(409, "Appointment cannot be rescheduled")
    clinic_settings = await db["clinic_settings"].find_one({"tenant_id": principal.tenant_id})
    clinic_zone = get_safe_timezone((clinic_settings or {}).get("timezone") or DEFAULT_CLINIC_TIMEZONE)
    new_starts_utc = to_utc_datetime(payload.starts_at, default_tz=clinic_zone)
    duration_min = int(appointment.get("duration_minutes") or 0)
    if duration_min <= 0 and appointment.get("starts_at") and appointment.get("ends_at"):
        try:
            diff_mins = int(round((to_utc_datetime(appointment["ends_at"], default_tz=UTC) - to_utc_datetime(appointment["starts_at"], default_tz=UTC)).total_seconds() / 60))
            if diff_mins > 0:
                duration_min = diff_mins
        except (ValueError, TypeError):
            pass
    if duration_min <= 0:
        duration_min = 30
    new_ends_utc = new_starts_utc + timedelta(minutes=duration_min)
    active_apts = await db["appointments"].find({**scope, "doctor_id": appointment["doctor_id"], "status": {"$nin": ["cancelled", "completed"]}, "id": {"$ne": appointment_id}}).to_list(500)
    for existing in active_apts:
        if not existing.get("starts_at"):
            continue
        try:
            ex_start = to_utc_datetime(existing["starts_at"], default_tz=UTC)
            ex_end = to_utc_datetime(existing["ends_at"], default_tz=UTC) if existing.get("ends_at") else ex_start + timedelta(minutes=int(existing.get("duration_minutes") or 30))
        except (ValueError, TypeError):
            continue
        if ex_start < new_ends_utc and ex_end > new_starts_utc:
            raise HTTPException(409, "Doctor is already booked for that time")
    result = await db["appointments"].update_one(
        {**scope, "id": appointment_id, "status": appointment["status"]},
        {"$set": {
            "starts_at": new_starts_utc.isoformat(),
            "ends_at": new_ends_utc.isoformat(),
            "duration_minutes": duration_min,
            "status": "rescheduled",
            "rescheduled_by": principal.user_id,
            "rescheduled_at": datetime.now(UTC),
            "reschedule_reason": payload.reason,
        }},
    )
    if result.modified_count != 1: raise HTTPException(409, "Appointment changed before rescheduling")
    await _appointment_audit(db, scope, principal, appointment_id, "appointment.rescheduled", payload.reason)
    return {"status": "rescheduled"}


async def _appointment_audit(db, scope, principal, appointment_id: str, action: str, reason: str | None) -> None:
    await db["audit_logs"].insert_one({"id": str(uuid4()), **scope, "actor_id": principal.user_id, "action": action, "target_id": appointment_id, "metadata": {"reason": reason}, "created_at": datetime.now(UTC)})


@router.get("/patients")
async def patients(search: str = "", offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100), principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:patients:read")
    query: dict[str, Any] = _scope(principal)
    if search: query["$or"] = [{"full_name": {"$regex": search, "$options": "i"}}, {"email": {"$regex": search, "$options": "i"}}]
    collection = mongo_database.database()["patients"]
    projection = {"_id": 0, "id": 1, "full_name": 1, "email": 1, "phone": 1, "preferred_language": 1, "created_at": 1}
    items = [_clean(x) async for x in collection.find(query, projection).sort("full_name", 1).skip(offset).limit(limit)]
    return {"items": items, "total": await collection.count_documents(query), "offset": offset, "limit": limit}


@router.get("/reports")
async def reports(start: str = "", end: str = "", doctor_id: str = "", principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:reports:read")
    match: dict[str, Any] = _scope(principal)
    if doctor_id: match["doctor_id"] = doctor_id
    if start or end: match["starts_at"] = {**({"$gte": start} if start else {}), **({"$lte": end} if end else {})}
    collection = mongo_database.database()["appointments"]
    grouped = [{"$group": {"_id": "$status", "count": {"$sum": 1}}}]
    counts = {row["_id"]: row["count"] async for row in collection.aggregate([{"$match": match}, *grouped])}
    doctor_utilization = [row async for row in collection.aggregate([{"$match": match}, {"$group": {"_id": "$doctor_id", "appointments": {"$sum": 1}, "completed": {"$sum": {"$cond": [{"$eq": ["$status", "completed"]}, 1, 0]}}}}, {"$sort": {"appointments": -1}}, {"$limit": 50}])]
    return {"total": sum(counts.values()), "by_status": counts, "doctor_utilization": [_clean(x) for x in doctor_utilization]}


@router.get("/audit")
async def audit(action: str = "", actor_id: str = "", offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100), principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:audit:read")
    query: dict[str, Any] = _scope(principal)
    if action: query["action"] = action
    if actor_id: query["actor_id"] = actor_id
    collection = mongo_database.database()["audit_logs"]
    items = [_clean(x) async for x in collection.find(query).sort("created_at", -1).skip(offset).limit(limit)]
    return {"items": items, "total": await collection.count_documents(query), "offset": offset, "limit": limit}


async def decide(doctor_id: str, decision: str, payload: Decision, principal: MongoPrincipal) -> dict[str, str]:
    require_permission(principal, "clinic:doctor:approve")
    if decision == "rejected" and not payload.reason:
        raise HTTPException(422, "A rejection reason is required")
    now = datetime.now(UTC)
    update = {"approval_status": decision, "active": decision == "approved", "approved_for_consultation": decision == "approved", "decision_by": principal.user_id, "decision_at": now, "decision_reason": payload.reason}
    result = await mongo_database.database()["doctors"].update_one({**_scope(principal), "id": doctor_id, "approval_status": "pending"}, {"$set": update})
    if result.modified_count != 1: raise HTTPException(409, "Doctor approval is no longer pending")
    await mongo_database.database()["notifications"].insert_one({"id": str(uuid4()), **_scope(principal), "recipient_id": doctor_id, "type": "doctor_approval", "title": f"Doctor application {decision}", "message": payload.reason, "read_at": None, "created_at": now})
    await mongo_database.database()["audit_logs"].insert_one({"id": str(uuid4()), **_scope(principal), "actor_id": principal.user_id, "action": f"doctor.{decision}", "target_id": doctor_id, "metadata": {"reason": payload.reason}, "created_at": now})
    return {"status": decision}


@router.post("/doctors/{doctor_id}/approve")
async def approve(doctor_id: str, payload: Decision = Decision(), principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, str]:
    return await decide(doctor_id, "approved", payload, principal)


@router.post("/doctors/{doctor_id}/reject")
async def reject(doctor_id: str, payload: Decision, principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, str]:
    return await decide(doctor_id, "rejected", payload, principal)


@router.get("/settings")
async def get_clinic_settings(principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:doctor:read")
    return _clean(await mongo_database.database()["clinics"].find_one(_scope(principal)) or {**_scope(principal), "name": "", "specialties": [], "operating_hours": {}, "holidays": []})


@router.patch("/settings")
async def update_clinic_settings(payload: ClinicSettings, principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, str]:
    require_permission(principal, "clinic:settings:write")
    now = datetime.now(UTC)
    await mongo_database.database()["clinics"].update_one(_scope(principal), {"$set": {**payload.model_dump(), "updated_at": now}, "$setOnInsert": {"id": str(uuid4()), **_scope(principal)}}, upsert=True)
    await mongo_database.database()["audit_logs"].insert_one({"id": str(uuid4()), **_scope(principal), "actor_id": principal.user_id, "action": "clinic.settings.updated", "metadata": {"fields": list(payload.model_dump())}, "created_at": now})
    return {"status": "updated"}


class SupportStaffCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: str = Field(min_length=5, max_length=254)
    mobile_number: str = Field(default="", max_length=32)
    password: str = Field(min_length=8, max_length=128)


class SupportStaffStatusUpdate(BaseModel):
    active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)


EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@router.get("/support-staff")
async def list_support_staff(principal: MongoPrincipal = Depends(clinic_admin)) -> list[dict[str, Any]]:
    db, scope = mongo_database.database(), _scope(principal)
    query = {**scope, "role": "support"}
    items = [_clean(x) async for x in db["users"].find(query).sort("created_at", -1)]
    for item in items:
        item.pop("password_hash", None)
    return items


@router.post("/support-staff", status_code=201)
async def create_support_staff(payload: SupportStaffCreate, principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    from teleconsult.modules.identity.auth_routes import (
        password_hash,
        password_matches,
        validate_password_strength,
    )

    db, scope = mongo_database.database(), _scope(principal)
    full_name = payload.full_name.strip()
    if len(full_name) < 2:
        raise HTTPException(422, "Full name must be at least 2 characters.")
    email = payload.email.strip().lower()
    if not EMAIL_PATTERN.match(email):
        raise HTTPException(422, "Enter a valid email address.")

    admin_user = await db["users"].find_one({"tenant_id": principal.tenant_id, "id": principal.user_id})
    admin_email = (admin_user or {}).get("email", "").strip().lower()
    if admin_email and email == admin_email:
        raise HTTPException(409, "Support agent cannot reuse the administrator's email address.")

    existing = await db["users"].find_one({
        "tenant_id": principal.tenant_id,
        "email": {"$regex": f"^{re.escape(email)}$", "$options": "i"},
    })
    if existing:
        raise HTTPException(409, "An account with this email already exists.")

    if admin_user and password_matches(payload.password, admin_user.get("password_hash", "")):
        raise HTTPException(422, "Support agent initial password cannot reuse the administrator's password.")

    strength_error = validate_password_strength(payload.password, email=email, full_name=full_name)
    if strength_error:
        raise HTTPException(422, strength_error)

    user_id = str(uuid4())
    now = datetime.now(UTC)
    user_doc = {
        "id": user_id,
        **scope,
        "full_name": full_name,
        "email": email,
        "mobile_number": payload.mobile_number.strip(),
        "password_hash": password_hash(payload.password),
        "terms_version": "v1.0",
        "terms_accepted_at": now,
        "verified_at": now,
        "role": "support",
        "active": True,
        "mfa_enabled": False,
        "must_change_password": True,
        "created_by": principal.user_id,
        "created_at": now,
    }
    try:
        await db["users"].insert_one(user_doc)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "An account with this email already exists.") from exc

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        **scope,
        "actor_id": principal.user_id,
        "action": "support_staff.created",
        "target_id": user_id,
        "metadata": {"email": email, "full_name": full_name, "must_change_password": True},
        "created_at": now,
    })
    cleaned = _clean(dict(user_doc))
    cleaned.pop("password_hash", None)
    return cleaned


@router.patch("/support-staff/{user_id}")
async def update_support_staff(user_id: str, payload: SupportStaffStatusUpdate, principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, str]:
    from teleconsult.modules.identity.auth_routes import (
        password_hash,
        password_matches,
        validate_password_strength,
    )

    db, scope = mongo_database.database(), _scope(principal)
    user = await db["users"].find_one({**scope, "id": user_id, "role": "support"})
    if not user:
        raise HTTPException(404, "Support staff member not found")
    now = datetime.now(UTC)
    updates: dict[str, Any] = {"updated_at": now}
    if payload.active is not None:
        updates["active"] = payload.active
    if payload.password:
        admin_user = await db["users"].find_one({"tenant_id": principal.tenant_id, "id": principal.user_id})
        if admin_user and password_matches(payload.password, admin_user.get("password_hash", "")):
            raise HTTPException(422, "Support agent password cannot reuse the administrator's password.")
        strength_error = validate_password_strength(
            payload.password,
            email=user.get("email", ""),
            full_name=user.get("full_name", ""),
        )
        if strength_error:
            raise HTTPException(422, strength_error)
        updates["password_hash"] = password_hash(payload.password)
        updates["must_change_password"] = True
    await db["users"].update_one({**scope, "id": user_id}, {"$set": updates})
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        **scope,
        "actor_id": principal.user_id,
        "action": "support_staff.updated",
        "target_id": user_id,
        "created_at": now,
    })
    return {"status": "updated"}


@router.delete("/support-staff/{user_id}")
async def delete_support_staff(user_id: str, principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, str]:
    db, scope = mongo_database.database(), _scope(principal)
    result = await db["users"].delete_one({**scope, "id": user_id, "role": "support"})
    if result.deleted_count != 1:
        raise HTTPException(404, "Support staff member not found")
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        **scope,
        "actor_id": principal.user_id,
        "action": "support_staff.deleted",
        "target_id": user_id,
        "created_at": datetime.now(UTC),
    })
    return {"status": "deleted"}


"""MongoDB-backed clinic administrator operations.

These routes deliberately do not use the legacy SQL session. Every query carries
the authenticated tenant (and, where present, clinic) scope explicitly.
"""
import asyncio
import inspect
import re
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal, require_permission
from teleconsult.kernel.mongodb.client import (
    cursor_to_list,
    find_one_with_projection,
    find_with_projection,
    mongo_database,
)
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.services import support_rbac as rbac
from teleconsult.services import support_workload as workload
from teleconsult.services.appointment_lifecycle import (
    cancel_appointment_core,
    reschedule_appointment_core,
)

router = APIRouter(prefix="/clinic-admin", tags=["clinic-administration"])


async def clinic_admin(request: Request) -> MongoPrincipal:
    cached = getattr(request.state, "_teleconsult_clinic_admin", None)
    if cached is not None:
        return cached
    settings = get_settings()
    if not settings.mongodb_enabled or not mongo_database.enabled:
        raise HTTPException(503, "MongoDB clinic administration is not enabled")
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
    session = await find_one_with_projection(
        db["user_sessions"],
        {
            "token_hash": token_hash(raw),
            "revoked_at": {"$exists": False},
            "$or": [
                {"expires_at": {"$gt": now_dt}},
                {"expires_at": {"$gt": now_iso}},
            ],
        },
        projection={"_id": 0, "user_id": 1, "tenant_id": 1},
    )
    if not session:
        raise HTTPException(401, "Session expired or invalid")
    user = await find_one_with_projection(
        db["users"],
        {"tenant_id": session.get("tenant_id", settings.default_tenant_id), "id": session["user_id"]},
        projection={
            "_id": 0,
            "id": 1,
            "tenant_id": 1,
            "role": 1,
            "clinic_id": 1,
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
        raise HTTPException(403, "Password change required before accessing workspace")
    if user.get("role") != "clinic_admin":
        raise HTTPException(403, "Clinic administrator access required")
    principal = MongoPrincipal(
        user_id=user["id"],
        tenant_id=user["tenant_id"],
        role=user["role"],
        clinic_id=user.get("clinic_id"),
    )
    request.state._teleconsult_clinic_admin = principal
    return principal


async def _revoke_user_sessions_and_tokens(db: Any, tenant_id: str, user_id: str, now: datetime) -> None:
    """Revoke all active sessions, refresh tokens, recovery tokens, and WS rooms for a user."""
    await db["user_sessions"].update_many(
        {"tenant_id": tenant_id, "user_id": user_id, "revoked_at": {"$exists": False}},
        {"$set": {"revoked_at": now}},
    )
    await db["refresh_tokens"].update_many(
        {"tenant_id": tenant_id, "user_id": user_id, "revoked_at": {"$exists": False}},
        {"$set": {"revoked_at": now}},
    )
    await db["recovery_tokens"].update_many(
        {"user_id": user_id, "used_at": None},
        {"$set": {"used_at": now}},
    )
    from teleconsult.modules.consultation.signaling import disconnect_user_sessions
    await disconnect_user_sessions(user_id)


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
    slot_id: str | None = None
    reason: str | None = Field(default=None, max_length=1000)
    idempotency_key: str | None = Field(default=None, max_length=200)
    override_policy: bool = False


@router.get("/dashboard")
async def dashboard(principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:doctor:read")
    db, scope = mongo_database.database(), _scope(principal)
    now = datetime.now(UTC).isoformat()
    today = now[:10]

    def count(collection: str, extra: dict[str, Any] | None = None):
        return db[collection].count_documents({**scope, **(extra or {})})

    appointments = db["appointments"]

    async def _load_recent_activity() -> list[dict[str, Any]]:
        return [_clean(x) async for x in db["audit_logs"].find(scope).sort("created_at", -1).limit(8)]

    (
        doctors_total,
        doctors_active,
        pending_approvals,
        appointments_today,
        upcoming_appointments,
        completed_appointments,
        cancelled_appointments,
        active_patients,
        recent_activity,
    ) = await asyncio.gather(
        count("doctors"),
        count("doctors", {"active": True, "approval_status": "approved"}),
        count("doctors", {"approval_status": "pending"}),
        appointments.count_documents({**scope, "starts_at": {"$regex": f"^{today}"}}),
        appointments.count_documents({**scope, "starts_at": {"$gt": now}, "status": {"$nin": ["cancelled", "completed"]}}),
        count("appointments", {"status": "completed"}),
        count("appointments", {"status": "cancelled"}),
        db["patients"].count_documents(scope),
        _load_recent_activity(),
    )
    return {
        "doctors_total": doctors_total,
        "doctors_active": doctors_active,
        "pending_approvals": pending_approvals,
        "appointments_today": appointments_today,
        "upcoming_appointments": upcoming_appointments,
        "completed_appointments": completed_appointments,
        "cancelled_appointments": cancelled_appointments,
        "active_patients": active_patients,
        "recent_activity": recent_activity,
    }


@router.get("/doctors")
async def doctors(search: str = "", status: str = "", offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100), principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:doctor:read")
    query: dict[str, Any] = _scope(principal)
    if status: query["approval_status"] = status
    if search: query["$or"] = [{"full_name": {"$regex": search, "$options": "i"}}, {"specialty": {"$regex": search, "$options": "i"}}]
    collection = mongo_database.database()["doctors"]

    async def _load_items() -> list[dict[str, Any]]:
        return [_clean(x) async for x in collection.find(query).sort("created_at", -1).skip(offset).limit(limit)]

    items, total = await asyncio.gather(_load_items(), collection.count_documents(query))
    return {"items": items, "total": total, "offset": offset, "limit": limit}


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
    db = mongo_database.database()
    collection = db["appointments"]

    async def _load_items() -> list[dict[str, Any]]:
        return [_clean(x) async for x in collection.find(query).sort("starts_at", 1).skip(offset).limit(limit)]

    clinic_settings, items, total = await asyncio.gather(
        db["clinic_settings"].find_one({"tenant_id": principal.tenant_id}, {"_id": 0, "timezone": 1}),
        _load_items(),
        collection.count_documents(query),
    )
    clinic_timezone = (clinic_settings or {}).get("timezone") or "Asia/Kolkata"
    for item in items:
        item.setdefault("timezone", clinic_timezone)
    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.post("/appointments/{appointment_id}/cancel")
async def cancel_appointment(
    appointment_id: str,
    payload: AppointmentUpdate = AppointmentUpdate(),
    principal: MongoPrincipal = Depends(clinic_admin),
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, str]:
    require_permission(principal, "clinic:appointments:write")
    await cancel_appointment_core(
        mongo_database.database(),
        client=mongo_database.client,
        tenant_id=str(principal.tenant_id),
        clinic_id=principal.clinic_id,
        appointment_id=appointment_id,
        actor_id=str(principal.user_id),
        actor_role=principal.role,
        reason=payload.reason,
        idempotency_key=payload.idempotency_key or idempotency_header,
        override_policy=payload.override_policy,
        audit_action="clinic_admin.appointment.cancelled",
    )
    return {"status": "cancelled"}


@router.post("/appointments/{appointment_id}/reschedule")
async def reschedule_appointment(
    appointment_id: str,
    payload: AppointmentUpdate,
    principal: MongoPrincipal = Depends(clinic_admin),
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, str]:
    require_permission(principal, "clinic:appointments:write")
    await reschedule_appointment_core(
        mongo_database.database(),
        client=mongo_database.client,
        tenant_id=str(principal.tenant_id),
        clinic_id=principal.clinic_id,
        appointment_id=appointment_id,
        actor_id=str(principal.user_id),
        actor_role=principal.role,
        starts_at=payload.starts_at,
        slot_id=payload.slot_id,
        reason=payload.reason,
        idempotency_key=payload.idempotency_key or idempotency_header,
        override_policy=payload.override_policy,
        audit_action="clinic_admin.appointment.rescheduled",
        require_available_slot_when_configured=True,
    )
    return {"status": "rescheduled"}


@router.get("/patients")
async def patients(search: str = "", offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100), principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:patients:read")
    query: dict[str, Any] = _scope(principal)
    if search: query["$or"] = [{"full_name": {"$regex": search, "$options": "i"}}, {"email": {"$regex": search, "$options": "i"}}]
    collection = mongo_database.database()["patients"]
    projection = {"_id": 0, "id": 1, "full_name": 1, "email": 1, "phone": 1, "preferred_language": 1, "created_at": 1}

    async def _load_items() -> list[dict[str, Any]]:
        return [_clean(x) async for x in collection.find(query, projection).sort("full_name", 1).skip(offset).limit(limit)]

    items, total = await asyncio.gather(_load_items(), collection.count_documents(query))
    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.get("/reports")
async def reports(start: str = "", end: str = "", doctor_id: str = "", principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:reports:read")
    match: dict[str, Any] = _scope(principal)
    if doctor_id: match["doctor_id"] = doctor_id
    if start or end: match["starts_at"] = {**({"$gte": start} if start else {}), **({"$lte": end} if end else {})}
    collection = mongo_database.database()["appointments"]
    grouped = [{"$group": {"_id": "$status", "count": {"$sum": 1}}}]

    async def _load_counts() -> dict[Any, int]:
        counts_cursor = collection.aggregate([{"$match": match}, *grouped])
        if inspect.isawaitable(counts_cursor):
            counts_cursor = await counts_cursor
        return {row["_id"]: row["count"] async for row in counts_cursor}

    async def _load_utilization() -> list[dict[str, Any]]:
        utilization_cursor = collection.aggregate([{"$match": match}, {"$group": {"_id": "$doctor_id", "appointments": {"$sum": 1}, "completed": {"$sum": {"$cond": [{"$eq": ["$status", "completed"]}, 1, 0]}}}}, {"$sort": {"appointments": -1}}, {"$limit": 50}])
        if inspect.isawaitable(utilization_cursor):
            utilization_cursor = await utilization_cursor
        return [_clean(row) async for row in utilization_cursor]

    counts, doctor_utilization = await asyncio.gather(_load_counts(), _load_utilization())
    return {"total": sum(counts.values()), "by_status": counts, "doctor_utilization": doctor_utilization}


@router.get("/audit")
async def audit(action: str = "", actor_id: str = "", offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100), principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    require_permission(principal, "clinic:audit:read")
    query: dict[str, Any] = _scope(principal)
    if action: query["action"] = action
    if actor_id: query["actor_id"] = actor_id
    collection = mongo_database.database()["audit_logs"]

    async def _load_items() -> list[dict[str, Any]]:
        return [_clean(x) async for x in collection.find(query).sort("created_at", -1).skip(offset).limit(limit)]

    items, total = await asyncio.gather(_load_items(), collection.count_documents(query))
    return {"items": items, "total": total, "offset": offset, "limit": limit}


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


SupportDeskRole = Literal["support", "support_supervisor"]


class SupportStaffCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: str = Field(min_length=5, max_length=254)
    mobile_number: str = Field(default="", max_length=32)
    password: str = Field(min_length=8, max_length=128)
    role: SupportDeskRole = "support"
    department_ids: list[str] = Field(min_length=1, max_length=20)
    max_active_tickets: int | None = Field(default=None, ge=0, le=500)


class SupportStaffAccessUpdate(BaseModel):
    role: SupportDeskRole | None = None
    department_ids: list[str] | None = Field(default=None, min_length=1, max_length=20)
    max_active_tickets: int | None = Field(default=None, ge=0, le=500)


class SupportWorkloadSettingsUpdate(BaseModel):
    default_agent_max_active_tickets: int | None = Field(default=None, ge=0, le=500)
    agent_presence_stale_seconds: int | None = Field(default=None, ge=30, le=3600)


class SupportDepartmentCreate(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    key: str | None = Field(default=None, max_length=40)
    description: str = Field(default="", max_length=300)
    ticket_categories: list[str] = Field(default_factory=list, max_length=30)
    modules: list[str] = Field(min_length=1, max_length=len(rbac.SUPPORT_MODULES))


class SupportDepartmentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    ticket_categories: list[str] | None = Field(default=None, max_length=30)
    modules: list[str] | None = Field(default=None, min_length=1, max_length=len(rbac.SUPPORT_MODULES))
    active: bool | None = None


def _normalize_slugs(values: list[str], label: str) -> list[str]:
    cleaned = sorted({v.strip().lower().replace(" ", "_") for v in values if v and v.strip()})
    for value in cleaned:
        if not rbac.KEY_PATTERN.match(value):
            raise HTTPException(422, f"Invalid {label}: {value}")
    return cleaned


def _validate_modules(modules: list[str]) -> list[str]:
    cleaned = _normalize_slugs(modules, "module")
    unknown = [m for m in cleaned if m not in rbac.SUPPORT_MODULES]
    if unknown:
        raise HTTPException(422, f"Unknown support modules: {', '.join(unknown)}")
    return cleaned


async def _visible_department(db: Any, principal: MongoPrincipal, department_id: str) -> dict[str, Any] | None:
    query: dict[str, Any] = {"tenant_id": principal.tenant_id, "id": department_id}
    department = await db["support_departments"].find_one(query)
    if department and principal.clinic_id and department.get("clinic_id") not in (None, principal.clinic_id):
        return None
    return department


async def _validated_department_ids(db: Any, principal: MongoPrincipal, department_ids: list[str]) -> list[str]:
    unique_ids = sorted(set(department_ids))
    for department_id in unique_ids:
        department = await _visible_department(db, principal, department_id)
        if not department or department.get("active") is False:
            raise HTTPException(422, "Every department must be an active department in your organisation")
    return unique_ids


async def _check_category_conflicts(
    db: Any, principal: MongoPrincipal, categories: list[str], exclude_id: str | None = None,
) -> None:
    if not categories:
        return
    query: dict[str, Any] = {"tenant_id": principal.tenant_id, "ticket_categories": {"$in": categories}}
    if exclude_id:
        query["id"] = {"$ne": exclude_id}
    clash = await db["support_departments"].find_one(query)
    if clash:
        overlap = sorted(set(categories) & set(clash.get("ticket_categories") or []))
        raise HTTPException(409, f"Ticket categories already routed to {clash.get('name')}: {', '.join(overlap)}")


async def _staff_audit(db: Any, principal: MongoPrincipal, action: str, target_id: str, metadata: dict[str, Any], now: datetime) -> None:
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        **_scope(principal),
        "actor_id": principal.user_id,
        "actor_role": principal.role,
        "action": action,
        "target_id": target_id,
        "metadata": metadata,
        "created_at": now,
    })


@router.get("/support-departments")
async def list_support_departments(principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    db = mongo_database.database()
    await rbac.ensure_default_departments(db, principal.tenant_id, principal.user_id)

    async def _load_staff_members() -> list[dict[str, Any]]:
        cursor = find_with_projection(
            db["users"],
            {**_scope(principal), "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)}},
            projection={"_id": 0, "role": 1, "department_ids": 1},
        )
        return await cursor_to_list(cursor, 5000)

    async def _load_open_ticket_counts() -> dict[str, int]:
        tickets_col = db["support_tickets"]
        unresolved_match = {
            "tenant_id": principal.tenant_id,
            "status": {"$nin": ["resolved", "closed", "RESOLVED", "CLOSED"]},
            "department_id": {"$exists": True, "$ne": None},
        }
        if hasattr(tickets_col, "aggregate"):
            agg_cursor = tickets_col.aggregate([
                {"$match": unresolved_match},
                {"$group": {"_id": "$department_id", "count": {"$sum": 1}}},
            ])
            if inspect.isawaitable(agg_cursor):
                agg_cursor = await agg_cursor
            return {
                str(row["_id"]): int(row["count"])
                async for row in agg_cursor
                if row.get("_id")
            }
        cursor = find_with_projection(
            tickets_col,
            unresolved_match,
            projection={"_id": 0, "department_id": 1},
        )
        counts: dict[str, int] = {}
        for row in await cursor_to_list(cursor, 10000):
            did = row.get("department_id")
            if did:
                key = str(did)
                counts[key] = counts.get(key, 0) + 1
        return counts

    departments, staff_members, ticket_counts_by_dept = await asyncio.gather(
        rbac.list_departments(db, principal.tenant_id, principal.clinic_id),
        _load_staff_members(),
        _load_open_ticket_counts(),
    )

    member_counts: dict[str, int] = {}
    supervisor_counts: dict[str, int] = {}
    for member in staff_members:
        is_sup = member.get("role") == rbac.SUPPORT_SUPERVISOR_ROLE
        for did in set(member.get("department_ids") or []):
            member_counts[did] = member_counts.get(did, 0) + 1
            if is_sup:
                supervisor_counts[did] = supervisor_counts.get(did, 0) + 1

    items = [
        {
            **_clean(dict(dept)),
            "member_count": member_counts.get(dept["id"], 0),
            "supervisor_count": supervisor_counts.get(dept["id"], 0),
            "open_ticket_count": ticket_counts_by_dept.get(dept["id"], 0),
        }
        for dept in departments
    ]
    return {"items": items, "available_modules": list(rbac.SUPPORT_MODULES)}


@router.post("/support-departments", status_code=201)
async def create_support_department(
    payload: SupportDepartmentCreate,
    principal: MongoPrincipal = Depends(clinic_admin),
) -> dict[str, Any]:
    db = mongo_database.database()
    await rbac.ensure_default_departments(db, principal.tenant_id, principal.user_id)
    name = payload.name.strip()
    key = (payload.key or name).strip().lower().replace(" ", "_").replace("-", "_")
    if not rbac.KEY_PATTERN.match(key):
        raise HTTPException(422, "Department key must start with a letter and use lowercase letters, digits or underscores")
    if await db["support_departments"].find_one({"tenant_id": principal.tenant_id, "key": key}):
        raise HTTPException(409, "A department with this key already exists")
    categories = _normalize_slugs(payload.ticket_categories, "ticket category")
    await _check_category_conflicts(db, principal, categories)
    now = datetime.now(UTC)
    doc = {
        "id": f"dept-{uuid4().hex[:12]}",
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "key": key,
        "name": name,
        "description": payload.description.strip(),
        "ticket_categories": categories,
        "modules": _validate_modules(payload.modules),
        "active": True,
        "is_default": False,
        "created_by": principal.user_id,
        "created_at": now,
        "updated_at": now,
    }
    try:
        await db["support_departments"].insert_one(dict(doc))
    except DuplicateKeyError as exc:
        raise HTTPException(409, "A department with this key already exists") from exc
    await _staff_audit(db, principal, "support_department.created", doc["id"],
                       {"key": key, "name": name, "ticket_categories": categories, "modules": doc["modules"]}, now)
    return _clean(doc)


@router.patch("/support-departments/{department_id}")
async def update_support_department(
    department_id: str,
    payload: SupportDepartmentUpdate,
    principal: MongoPrincipal = Depends(clinic_admin),
) -> dict[str, Any]:
    db = mongo_database.database()
    department = await _visible_department(db, principal, department_id)
    if not department:
        raise HTTPException(404, "Department not found")
    updates: dict[str, Any] = {}
    if payload.name is not None:
        updates["name"] = payload.name.strip()
    if payload.description is not None:
        updates["description"] = payload.description.strip()
    if payload.ticket_categories is not None:
        categories = _normalize_slugs(payload.ticket_categories, "ticket category")
        await _check_category_conflicts(db, principal, categories, exclude_id=department_id)
        updates["ticket_categories"] = categories
    if payload.modules is not None:
        updates["modules"] = _validate_modules(payload.modules)
    if payload.active is not None:
        if payload.active is False and department.get("key") == "general":
            raise HTTPException(409, "The General department is the routing fallback and cannot be deactivated")
        updates["active"] = payload.active
    if not updates:
        raise HTTPException(422, "No changes supplied")
    now = datetime.now(UTC)
    updates["updated_at"] = now
    await db["support_departments"].update_one({"tenant_id": principal.tenant_id, "id": department_id}, {"$set": updates})
    changes = {k: {"from": department.get(k), "to": v} for k, v in updates.items() if k != "updated_at"}
    await _staff_audit(db, principal, "support_department.updated", department_id, {"changes": changes}, now)
    if {"modules", "active", "ticket_categories"} & set(updates):
        members = await db["users"].distinct("id", {"tenant_id": principal.tenant_id, "department_ids": department_id})
        if members:
            await db["users"].update_many(
                {"tenant_id": principal.tenant_id, "id": {"$in": members}},
                {"$inc": {"permissions_version": 1}, "$set": {"permissions_updated_at": now}},
            )
        await _staff_audit(db, principal, "support_permissions.changed", department_id, {
            "reason": "department_permissions_updated", "affected_user_ids": members,
            "fields": sorted({"modules", "active", "ticket_categories"} & set(updates)),
        }, now)
    updated = await db["support_departments"].find_one({"tenant_id": principal.tenant_id, "id": department_id})
    return _clean(dict(updated or {}))


class SupportStaffStatusUpdate(BaseModel):
    active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)
    max_active_tickets: int | None = Field(default=None, ge=0, le=500)


EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@router.get("/support-workload-settings")
async def get_support_workload_settings(principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, Any]:
    db = mongo_database.database()
    policy = await workload.get_workload_policy(db, principal.tenant_id)
    return {
        "tenant_id": principal.tenant_id,
        **policy,
    }


@router.patch("/support-workload-settings")
async def update_support_workload_settings(
    payload: SupportWorkloadSettingsUpdate,
    principal: MongoPrincipal = Depends(clinic_admin),
) -> dict[str, Any]:
    db = mongo_database.database()
    now = datetime.now(UTC)
    before = await workload.get_workload_policy(db, principal.tenant_id)
    updates: dict[str, Any] = {"updated_at": now, "updated_by": principal.user_id}
    if "default_agent_max_active_tickets" in payload.model_fields_set:
        updates["default_agent_max_active_tickets"] = payload.default_agent_max_active_tickets
    if "agent_presence_stale_seconds" in payload.model_fields_set:
        updates["agent_presence_stale_seconds"] = (
            payload.agent_presence_stale_seconds
            if payload.agent_presence_stale_seconds is not None
            else get_settings().support_presence_stale_seconds
        )
    await db["clinic_settings"].update_one(
        {"tenant_id": principal.tenant_id},
        {"$set": updates, "$setOnInsert": {"tenant_id": principal.tenant_id}},
        upsert=True,
    )
    after = await workload.get_workload_policy(db, principal.tenant_id)
    await _staff_audit(
        db,
        principal,
        "support_workload_settings.updated",
        principal.tenant_id,
        {"before": before, "after": after},
        now,
    )
    return {"tenant_id": principal.tenant_id, **after}


@router.get("/support-staff")
async def list_support_staff(principal: MongoPrincipal = Depends(clinic_admin)) -> list[dict[str, Any]]:
    db, scope = mongo_database.database(), _scope(principal)
    query = {**scope, "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)}}

    async def _load_users() -> list[dict[str, Any]]:
        cursor = find_with_projection(
            db["users"],
            query,
            projection={
                "password_hash": 0,
                "mfa_secret": 0,
                "mfa_recovery_codes": 0,
                "mfa_recovery_code_hashes": 0,
            },
        ).sort("created_at", -1)
        return [dict(x) for x in await cursor_to_list(cursor, 2000)]

    dept_list, raw_users, policy = await asyncio.gather(
        rbac.list_departments(db, principal.tenant_id, principal.clinic_id),
        _load_users(),
        workload.get_workload_policy(db, principal.tenant_id),
    )
    departments = {d["id"]: d for d in dept_list}
    snapshots = {
        s["id"]: s
        for s in await workload.build_agent_snapshots(
            db,
            principal.tenant_id,
            raw_users,
            departments_by_id=departments,
            policy=policy,
        )
    }
    items = []
    for raw in raw_users:
        item = _clean(dict(raw))
        for secret in ("password_hash", "mfa_secret", "mfa_recovery_codes", "mfa_recovery_code_hashes"):
            item.pop(secret, None)
        item["departments"] = [
            {"id": d_id, "name": departments[d_id]["name"], "active": departments[d_id].get("active", True)}
            for d_id in item.get("department_ids") or [] if d_id in departments
        ]
        snap = snapshots.get(item["id"], {})
        item.update({
            "availability_status": snap.get("availability_status", "available"),
            "availability_label": snap.get("availability_label", "Available"),
            "availability_updated_at": snap.get("availability_updated_at"),
            "is_online": snap.get("is_online", False),
            "presence_status": snap.get("presence_status", "offline"),
            "presence_reason": snap.get("presence_reason", "no_active_session"),
            "active_session_count": snap.get("active_session_count", 0),
            "active_ticket_count": snap.get("active_ticket_count", 0),
            "configured_capacity": snap.get("configured_capacity"),
            "max_active_tickets": snap.get("max_active_tickets"),
            "remaining_capacity": snap.get("remaining_capacity"),
            "is_overloaded": snap.get("is_overloaded", False),
            "last_activity_at": snap.get("last_activity_at"),
        })
        items.append(item)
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
    department_ids = await _validated_department_ids(db, principal, payload.department_ids)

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
        "role": payload.role,
        "department_ids": department_ids,
        "availability_status": "available",
        "max_active_tickets": payload.max_active_tickets,
        "permissions_version": 1,
        "permissions_updated_at": now,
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
        "metadata": {"email": email, "full_name": full_name, "must_change_password": True,
                     "role": payload.role, "department_ids": department_ids,
                     "max_active_tickets": payload.max_active_tickets},
        "created_at": now,
    })
    if payload.max_active_tickets is not None:
        await _staff_audit(
            db,
            principal,
            "support_staff.capacity_changed",
            user_id,
            {"from": None, "to": payload.max_active_tickets},
            now,
        )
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
    user = await db["users"].find_one({**scope, "id": user_id, "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)}})
    if not user:
        raise HTTPException(404, "Support staff member not found")
    now = datetime.now(UTC)
    updates: dict[str, Any] = {"updated_at": now}
    if payload.active is not None:
        updates["active"] = payload.active
        if payload.active is False:
            # Revoke all active sessions, refresh tokens, and WebSocket rooms for this user
            user_tenant = user.get("tenant_id") or principal.tenant_id
            await _revoke_user_sessions_and_tokens(db, user_tenant, user_id, now)
            await db["audit_logs"].insert_one({
                "id": str(uuid4()),
                **scope,
                "actor_id": principal.user_id,
                "action": "session.revoked_on_deactivation",
                "target_id": user_id,
                "created_at": now,
            })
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
        user_tenant = user.get("tenant_id") or principal.tenant_id
        await _revoke_user_sessions_and_tokens(db, user_tenant, user_id, now)
    capacity_changed = False
    previous_capacity = user.get("max_active_tickets")
    if "max_active_tickets" in payload.model_fields_set and payload.max_active_tickets != previous_capacity:
        updates["max_active_tickets"] = payload.max_active_tickets
        capacity_changed = True
    await db["users"].update_one({**scope, "id": user_id}, {"$set": updates})
    if capacity_changed:
        await _staff_audit(
            db,
            principal,
            "support_staff.capacity_changed",
            user_id,
            {"from": previous_capacity, "to": payload.max_active_tickets},
            now,
        )
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        **scope,
        "actor_id": principal.user_id,
        "action": "support_staff.updated",
        "target_id": user_id,
        "created_at": now,
    })
    return {"status": "updated"}


@router.patch("/support-staff/{user_id}/access")
async def update_support_staff_access(
    user_id: str,
    payload: SupportStaffAccessUpdate,
    principal: MongoPrincipal = Depends(clinic_admin),
) -> dict[str, Any]:
    """Change a support staff member's role, departments and/or capacity (administrators only)."""
    db, scope = mongo_database.database(), _scope(principal)
    user = await db["users"].find_one({**scope, "id": user_id, "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)}})
    if not user:
        raise HTTPException(404, "Support staff member not found")
    now = datetime.now(UTC)
    updates: dict[str, Any] = {}
    previous_role = user.get("role")
    previous_departments = sorted(user.get("department_ids") or [])
    previous_capacity = user.get("max_active_tickets")
    new_departments = previous_departments
    if payload.role is not None and payload.role != previous_role:
        updates["role"] = payload.role
    if payload.department_ids is not None:
        new_departments = await _validated_department_ids(db, principal, payload.department_ids)
        if new_departments != previous_departments:
            updates["department_ids"] = new_departments
    if "max_active_tickets" in payload.model_fields_set and payload.max_active_tickets != previous_capacity:
        updates["max_active_tickets"] = payload.max_active_tickets
    if not updates:
        return {
            "status": "unchanged",
            "role": previous_role,
            "department_ids": previous_departments,
            "max_active_tickets": previous_capacity,
        }

    rbac_changed = "role" in updates or "department_ids" in updates
    updates["updated_at"] = now
    update_ops: dict[str, Any] = {"$set": updates}
    if rbac_changed:
        updates["permissions_updated_at"] = now
        update_ops["$inc"] = {"permissions_version": 1}
    await db["users"].update_one({**scope, "id": user_id}, update_ops)

    if "role" in updates:
        await _staff_audit(db, principal, "support_staff.role_changed", user_id,
                           {"from": previous_role, "to": updates["role"]}, now)
        # A different role means a different workspace: end existing sessions and sockets.
        await _revoke_user_sessions_and_tokens(db, user.get("tenant_id") or principal.tenant_id, user_id, now)
        await _staff_audit(db, principal, "session.revoked_on_role_change", user_id,
                           {"from": previous_role, "to": updates["role"]}, now)
    removed = sorted(set(previous_departments) - set(new_departments))
    if "department_ids" in updates:
        await _staff_audit(db, principal, "support_staff.departments_changed", user_id, {
            "from": previous_departments, "to": new_departments,
            "added": sorted(set(new_departments) - set(previous_departments)), "removed": removed,
        }, now)
    if "max_active_tickets" in updates:
        await _staff_audit(db, principal, "support_staff.capacity_changed", user_id, {
            "from": previous_capacity, "to": updates["max_active_tickets"],
        }, now)
    if rbac_changed:
        await _staff_audit(db, principal, "support_permissions.changed", user_id, {
            "reason": "staff_access_updated", "fields": sorted(k for k in ("role", "department_ids") if k in updates),
        }, now)

    unassigned: list[str] = []
    if removed:
        # Open tickets in departments the member no longer belongs to return to the queue.
        open_query = {
            "tenant_id": principal.tenant_id, "assigned_to": user_id, "department_id": {"$in": removed},
            "status": {"$nin": ["resolved", "closed", "RESOLVED", "CLOSED"]},
        }
        unassigned = await db["support_tickets"].distinct("id", open_query)
        for ticket_id in unassigned:
            await db["support_tickets"].update_one(
                {"tenant_id": principal.tenant_id, "id": ticket_id, "assigned_to": user_id},
                {"$set": {"assigned_to": None, "assigned_to_name": None, "updated_at": now},
                 "$push": {"history": {
                     "id": str(uuid4()), "action": "unassigned", "actor_id": principal.user_id,
                     "details": "Unassigned: assignee no longer belongs to this department",
                     "created_at": now.isoformat(),
                 }}},
            )
            await _staff_audit(db, principal, "support_ticket.unassigned_on_access_change", ticket_id,
                               {"previous_assigned_to": user_id, "removed_department_ids": removed}, now)
    if rbac_changed and "role" not in updates:
        # Sessions stay valid; permissions are re-evaluated from MongoDB on each request.
        from teleconsult.modules.consultation.signaling import disconnect_user_sessions
        await disconnect_user_sessions(user_id)
    refreshed = await db["users"].find_one({**scope, "id": user_id}) or {}
    return {
        "status": "updated",
        "role": refreshed.get("role"),
        "department_ids": refreshed.get("department_ids") or [],
        "max_active_tickets": refreshed.get("max_active_tickets"),
        "permissions_version": refreshed.get("permissions_version"),
        "sessions_revoked": "role" in updates,
        "unassigned_ticket_ids": unassigned,
    }


@router.delete("/support-staff/{user_id}")
async def delete_support_staff(user_id: str, principal: MongoPrincipal = Depends(clinic_admin)) -> dict[str, str]:
    db, scope = mongo_database.database(), _scope(principal)
    existing = await db["users"].find_one({**scope, "id": user_id, "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)}})
    if not existing:
        raise HTTPException(404, "Support staff member not found")
    now = datetime.now(UTC)
    user_tenant = existing.get("tenant_id") or principal.tenant_id
    await _revoke_user_sessions_and_tokens(db, user_tenant, user_id, now)
    result = await db["users"].delete_one({**scope, "id": user_id, "role": {"$in": sorted(rbac.SUPPORT_DESK_ROLES)}})
    if result.deleted_count != 1:
        raise HTTPException(404, "Support staff member not found")
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        **scope,
        "actor_id": principal.user_id,
        "action": "session.revoked_on_deletion",
        "target_id": user_id,
        "created_at": now,
    })
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        **scope,
        "actor_id": principal.user_id,
        "action": "support_staff.deleted",
        "target_id": user_id,
        "created_at": now,
    })
    return {"status": "deleted"}


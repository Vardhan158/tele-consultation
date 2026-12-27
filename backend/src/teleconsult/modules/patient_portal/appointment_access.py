"""Shared, read-only appointment ownership and joining rules."""
from datetime import UTC, datetime, timedelta
from typing import Any

from pymongo import ReturnDocument

from teleconsult.kernel.authz.policy import Principal
from teleconsult.kernel.mongodb.client import find_with_projection

JOINABLE_STATUSES = {"confirmed", "checked_in", "in_progress"}
SETTLED_STATUSES = {"captured", "success", "not_required", "no_payment_required", "not_needed"}


def utc_datetime(value: Any) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def appointment_times(appointment: dict[str, Any]) -> tuple[datetime, datetime]:
    start = utc_datetime(appointment["starts_at"])
    end = utc_datetime(appointment["ends_at"]) if appointment.get("ends_at") else start + timedelta(minutes=int(appointment.get("duration_minutes") or 30))
    return start, end


def join_eligible(appointment: dict[str, Any], payment_status: str, now: datetime, window_minutes: int) -> bool:
    if str(appointment.get("status", "")).lower() not in JOINABLE_STATUSES:
        return False
    if str(payment_status).lower() not in SETTLED_STATUSES:
        return False
    try:
        start, end = appointment_times(appointment)
    except (ValueError, TypeError, KeyError):
        return False
    return start - timedelta(minutes=window_minutes) <= now <= end


async def patient_identity_ids(database: Any, principal: Principal) -> list[str]:
    """Resolve only explicit account/profile links within the authenticated tenant."""
    ids = {str(principal.user_id)}
    for collection, fields in (("users", ("id", "user_id")), ("patients", ("id", "user_id", "user_account_id"))):
        proj = {"_id": 0, **{field: 1 for field in fields}}
        documents = await find_with_projection(
            database[collection],
            {
                "tenant_id": str(principal.tenant_id),
                "$or": [{field: {"$in": list(ids)}} for field in fields],
            },
            projection=proj,
        ).to_list(None)
        for document in documents:
            ids.update(str(document[field]) for field in fields if document.get(field))
    return sorted(ids)


async def latest_payment(database: Any, tenant_id: str, appointment_id: str) -> dict[str, Any] | None:
    return await database["payments"].find_one(
        {"tenant_id": str(tenant_id), "appointment_id": str(appointment_id)},
        sort=[("created_at", -1)],
    )


async def expire_pending_payment(database: Any, *, tenant_id: str, appointment_id: str | None = None, now: datetime | None = None) -> bool:
    """Expire an unpaid booking atomically and release only its reserved slot."""
    now = now or datetime.now(UTC)
    query: dict[str, Any] = {
        "tenant_id": str(tenant_id),
        "status": {"$in": ["pending_payment", "payment_failed"]},
        "payment_status": {"$in": ["pending", "pending_payment", "failed"]},
        "$or": [
            {"payment_deadline_at": {"$lte": now.isoformat()}},
            # Legacy bookings did not persist a deadline or end time; once their
            # scheduled start has passed they are no longer payable.
            {"payment_deadline_at": {"$exists": False}, "starts_at": {"$lte": now.isoformat()}},
        ],
    }
    if appointment_id is not None:
        query["id"] = str(appointment_id)
    appointment = await database["appointments"].find_one_and_update(
        query,
        {"$set": {"status": "expired", "payment_status": "expired", "expired_at": now.isoformat(), "expiry_reason": "payment_deadline"}},
        return_document=ReturnDocument.AFTER,
    )
    if not appointment:
        return False
    await database["doctor_availability"].update_one(
        {"tenant_id": str(tenant_id), "doctor_id": str(appointment.get("doctor_id")), "starts_at": appointment.get("starts_at"), "status": "reserved"},
        {"$set": {"status": "available", "booked": False}, "$unset": {"reservation_id": ""}},
    )
    return True

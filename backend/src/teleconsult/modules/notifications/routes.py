"""Notifications routes for listing, marking as read, and unread count (Checkpoint 16)."""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from teleconsult.kernel.authz.policy import Principal, require
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import support_events as events

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("")
async def list_notifications(
    unread_only: bool = False,
    limit: int = Query(50, ge=1, le=100),
    principal: Principal = Depends(require("support:read")),
) -> list[dict[str, Any]]:
    db = mongo_database.database()
    query: dict[str, Any] = {
        "tenant_id": str(principal.tenant_id),
        "recipient_id": str(principal.user_id),
    }
    if unread_only:
        query["read"] = False

    cursor = db["notifications"].find(query).sort("created_at", -1).limit(limit)
    items = [dict(x) async for x in cursor]
    cleaned = []
    for item in items:
        item.pop("_id", None)
        cleaned.append(item)
    return cleaned


@router.post("/{notification_id}/read", status_code=status.HTTP_200_OK)
async def mark_notification_read(
    notification_id: str,
    principal: Principal = Depends(require("support:create")),
) -> dict[str, Any]:
    db = mongo_database.database()
    tenant_id = str(principal.tenant_id)
    user_id = str(principal.user_id)
    now_iso = datetime.now(UTC).isoformat()

    res = await db["notifications"].update_one(
        {"$or": [{"id": notification_id}, {"_id": notification_id}]},
        {"$set": {"read": True, "read_at": now_iso}},
    )

    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Notification not found")

    # Broadcast read update to user socket room for multi-session synchronization
    await events.publish_support_event(
        db,
        tenant_id=tenant_id,
        event_type="notification.read_update",
        recipient_id=user_id,
        payload={"notification_id": notification_id, "read": True},
    )

    return {"status": "read", "notification_id": notification_id}


@router.post("/read-all", status_code=status.HTTP_200_OK)
async def mark_all_notifications_read(
    principal: Principal = Depends(require("support:create")),
) -> dict[str, Any]:
    db = mongo_database.database()
    tenant_id = str(principal.tenant_id)
    user_id = str(principal.user_id)
    now_iso = datetime.now(UTC).isoformat()

    res = await db["notifications"].update_many(
        {"tenant_id": tenant_id, "recipient_id": user_id, "read": False},
        {"$set": {"read": True, "read_at": now_iso}},
    )

    await events.publish_support_event(
        db,
        tenant_id=tenant_id,
        event_type="notification.read_update",
        recipient_id=user_id,
        payload={"read_all": True},
    )

    return {"status": "all_read", "modified_count": res.modified_count}

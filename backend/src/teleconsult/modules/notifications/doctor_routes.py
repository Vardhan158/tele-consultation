from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from teleconsult.kernel.authz.policy import Principal, require
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.modules.notifications.schemas import NotificationResponse
from teleconsult.modules.notifications.service import format_appointment_message

router = APIRouter(prefix="/doctor/notifications", tags=["notifications"])


@router.get("", response_model=list[NotificationResponse])
async def list_doctor_notifications(
    principal: Principal = Depends(require("notification:read")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    cursor = mongo_database.database()["notifications"].find(
        {"tenant_id": principal.tenant_id, "recipient_id": principal.user_id}
    ).sort("created_at", -1).limit(100)
    results = []
    async for document in cursor:
        doc = dict(document)
        doc.pop("_id", None)
        doc["id"] = str(doc.get("id") or document.get("_id") or "")
        doc["event_type"] = str(doc.get("event_type") or doc.get("type") or "general")
        doc["channel"] = str(doc.get("channel") or "in_app")
        doc["subject"] = str(doc.get("subject") or doc.get("title") or "Notification")
        doc["body"] = str(doc.get("body") or doc.get("message") or "")
        doc["status"] = str(doc.get("status") or "delivered")
        if doc.get("created_at") is None:
            doc["created_at"] = datetime.now(UTC)
        if doc.get("notification_type") == "APPOINTMENT_CONFIRMED" and doc.get("appointment_starts_at"):
            doc["body"] = format_appointment_message(
                doc.get("body", ""), doc.get("patient_display_name") or "Patient", doc["appointment_starts_at"]
            )
        results.append(NotificationResponse.model_validate(doc))
    return results


@router.post("/read-all")
async def mark_all_doctor_notifications_read(
    principal: Principal = Depends(require("notification:read")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    result = await mongo_database.database()["notifications"].update_many(
        {"tenant_id": principal.tenant_id, "recipient_id": principal.user_id, "read_at": None},
        {"$set": {"read_at": datetime.now(UTC)}},
    )
    return {"status": "read", "updated": result.modified_count}


@router.post("/{notification_id}/read")
async def mark_doctor_notification_read(
    notification_id: UUID | str,
    principal: Principal = Depends(require("notification:read")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    result = await mongo_database.database()["notifications"].update_one(
        {"id": str(notification_id), "tenant_id": principal.tenant_id, "recipient_id": principal.user_id},
        {"$set": {"read_at": datetime.now(UTC)}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"status": "read"}

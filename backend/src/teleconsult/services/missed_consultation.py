"""Authoritative server-side attendance tracking & missed-consultation reconciliation.

Guarantees:
1. Patient and doctor attendance are tracked independently with server timestamps.
2. Ending a video call or passing scheduled end time NEVER marks an appointment Completed.
3. Reconciliation is idempotent and preserves historical completed/cancelled/rescheduled rows.
4. Notifications are deduplicated with no sensitive clinical data.
"""
from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from teleconsult.modules.patient_portal.appointment_access import appointment_times
from teleconsult.services.refund_policy import get_policy_for_appointment

logger = logging.getLogger("teleconsult.missed_consultation")

# Canonical Appointment Lifecycle States
APPOINTMENT_STATUS_VALUES = frozenset({
    "pending_payment",
    "confirmed",
    "checked_in",
    "in_progress",
    "completed",
    "patient_no_show",
    "doctor_no_show",
    "technical_failure",
    "not_conducted",
    "cancelled",
    "rescheduled",
    "expired",
    "payment_failed",
    "requested",
})

MISSED_CONSULTATION_STATUSES = frozenset({
    "patient_no_show",
    "doctor_no_show",
    "technical_failure",
    "not_conducted",
    "no_show",
})

# Canonical Resolution States
RESOLUTION_STATUS_VALUES = frozenset({
    "none",
    "review_required",
    "resolution_available",
    "reschedule_requested",
    "refund_requested",
    "under_review",
    "resolved",
    "rejected",
})

NON_RECONCILABLE_STATUSES = frozenset({
    "completed",
    "cancelled",
    "rescheduled",
    "expired",
    "payment_failed",
    "pending_payment",
    "patient_no_show",
    "doctor_no_show",
    "technical_failure",
    "not_conducted",
    "no_show",
})

TECHNICAL_FAILURE_EVENTS = frozenset({
    "technical_failure_reported",
    "signaling_outage",
    "media_setup_failed",
})


def _utc_now(now: datetime | None = None) -> datetime:
    dt = now or datetime.now(UTC)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


async def _find_list(collection: Any, query: dict[str, Any], limit: int = 1000) -> list[dict[str, Any]]:
    cursor = collection.find(query)
    if hasattr(cursor, "to_list"):
        return await cursor.to_list(limit)
    return [doc async for doc in cursor]


async def _insert_dedup_notification(
    db: Any,
    *,
    tenant_id: str,
    recipient_id: str,
    dedup_key: str,
    event_type: str,
    subject: str,
    body: str,
    role_field: str = "patient_id",
    appointment_id: str | None = None,
    now_iso: str,
) -> bool:
    if isinstance(db, dict) and "notifications" not in db:
        return False
    existing = await db["notifications"].find_one({"tenant_id": tenant_id, "dedup_key": dedup_key})
    if existing:
        return False
    doc = {
        "id": str(uuid4()),
        "tenant_id": tenant_id,
        "recipient_id": str(recipient_id),
        role_field: str(recipient_id),
        "dedup_key": dedup_key,
        "event_type": event_type,
        "subject": subject,
        "body": body,
        "appointment_id": appointment_id,
        "channel": "in_app",
        "status": "queued",
        "read_at": None,
        "created_at": now_iso,
    }
    try:
        await db["notifications"].insert_one(doc)
        return True
    except DuplicateKeyError:
        return False


async def record_attendance_event(
    db: Any,
    *,
    tenant_id: str,
    appointment_id: str,
    role: str,
    actor_id: str,
    event_type: str,
    session_id: str | None = None,
    source: str = "server",
    metadata: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> None:
    """Persist independent patient/doctor attendance timestamps from authoritative server events."""
    role_norm = str(role or "").strip().lower()
    if role_norm not in {"patient", "doctor"}:
        return
    now_dt = _utc_now(now)
    now_iso = now_dt.isoformat()
    prefix = f"{role_norm}_attendance"

    updates: dict[str, Any] = {"updated_at": now_iso}
    inc_updates: dict[str, int] = {}

    if event_type == "checked_in":
        updates[f"{prefix}.checked_in_at"] = now_iso
        updates[f"{prefix}.attended"] = True
    elif event_type in {"room_joined", "joined"}:
        updates[f"{prefix}.joined_at"] = now_iso
        updates[f"{prefix}.attended"] = True
        if role_norm == "patient":
            updates["patient_joined_at"] = now_iso
        else:
            updates["doctor_joined_at"] = now_iso
    elif event_type in {"room_left", "left"}:
        updates[f"{prefix}.left_at"] = now_iso
    elif event_type in {"signaling_disconnected", "disconnected"}:
        updates[f"{prefix}.disconnected_at"] = now_iso
        inc_updates[f"{prefix}.disconnect_count"] = 1
    elif event_type == "session_started":
        updates["session_started_at"] = now_iso
    elif event_type == "session_ended":
        updates["session_ended_at"] = now_iso

    update_doc: dict[str, Any] = {"$set": updates}
    if inc_updates:
        update_doc["$inc"] = inc_updates

    if not isinstance(db, dict) or "appointments" in db:
        await db["appointments"].update_one(
            {"tenant_id": str(tenant_id), "id": str(appointment_id)},
            update_doc,
        )

    if session_id and (not isinstance(db, dict) or "video_session_events" in db):
        await db["video_session_events"].insert_one({
            "id": f"att-{secrets.token_hex(6)}",
            "tenant_id": str(tenant_id),
            "session_id": str(session_id),
            "appointment_id": str(appointment_id),
            "actor_id": str(actor_id),
            "actor_role": role_norm,
            "event_type": f"attendance_{event_type}",
            "source": source,
            "metadata_json": metadata or {},
            "created_at": now_iso,
            "event_at": now_dt,
        })


def classify_missed_appointment(
    appointment: dict[str, Any],
    events: list[dict[str, Any]] | None = None,
) -> tuple[str | None, str, str]:
    """Classify an ended, non-finalized appointment from server-side evidence.

    Returns (new_appointment_status_or_None, resolution_status, explanation).
    Returning None for status preserves existing checked_in/in_progress evidence
    when both participants joined but clinical finalization has not occurred yet.
    """
    events = events or []
    pat_att = appointment.get("patient_attendance") or {}
    doc_att = appointment.get("doctor_attendance") or {}

    patient_joined = bool(
        pat_att.get("attended")
        or pat_att.get("joined_at")
        or pat_att.get("checked_in_at")
        or appointment.get("patient_joined_at")
        or appointment.get("checked_in_at")
    )
    doctor_joined = bool(
        doc_att.get("attended")
        or doc_att.get("joined_at")
        or appointment.get("doctor_joined_at")
    )

    for ev in events:
        etype = str(ev.get("event_type") or "").lower()
        erole = str(ev.get("actor_role") or "").lower()
        if etype in {"room_joined", "attendance_room_joined", "attendance_checked_in", "patient_admitted"}:
            if erole == "patient":
                patient_joined = True
            elif erole == "doctor":
                doctor_joined = True

    has_tech_failure = bool(
        appointment.get("technical_failure_reported")
        or appointment.get("technical_failure_evidence")
        or any(str(ev.get("event_type") or "").lower() in TECHNICAL_FAILURE_EVENTS for ev in events)
        or (
            int(pat_att.get("disconnect_count") or 0) + int(doc_att.get("disconnect_count") or 0) >= 2
            and not appointment.get("completed_at")
        )
    )
    if has_tech_failure:
        return (
            "technical_failure",
            "resolution_available",
            "Technical failure prevented the consultation from being completed.",
        )

    if patient_joined and not doctor_joined:
        return (
            "doctor_no_show",
            "resolution_available",
            "Patient checked in, but the doctor did not join the consultation.",
        )

    if doctor_joined and not patient_joined:
        return (
            "patient_no_show",
            "resolution_available",
            "Doctor joined the consultation, but the patient did not attend.",
        )

    if not patient_joined and not doctor_joined:
        return (
            "not_conducted",
            "review_required",
            "Neither participant joined the consultation during the scheduled slot.",
        )

    # Both joined, no clinical finalization recorded: preserve status & mark review required
    return (
        None,
        "review_required",
        "Both participants joined, but clinical encounter finalization is pending.",
    )


async def reconcile_missed_appointments(
    db: Any,
    *,
    tenant_id: str | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Idempotently detect & classify ended appointments that were never finalized."""
    now_dt = _utc_now(now)
    now_iso = now_dt.isoformat()

    query: dict[str, Any] = {
        "status": {"$in": ["confirmed", "checked_in", "in_progress"]},
        "payment_status": {"$in": ["captured", "success", "paid", "transferred"]},
    }
    if tenant_id is not None:
        query["tenant_id"] = str(tenant_id)

    candidates = await _find_list(db["appointments"], query, limit=1000)
    processed: list[dict[str, Any]] = []
    skipped = 0

    for apt in candidates:
        apt_id = str(apt.get("id") or apt.get("_id") or "")
        apt_tenant = str(apt.get("tenant_id") or "")
        apt_status = str(apt.get("status") or "").lower()
        if apt_status in NON_RECONCILABLE_STATUSES:
            skipped += 1
            continue
        if apt.get("resolution_status") in {"resolved", "under_review", "refund_requested", "reschedule_requested"}:
            skipped += 1
            continue

        try:
            _, ends_at = appointment_times(apt)
        except (ValueError, TypeError, KeyError):
            skipped += 1
            continue

        policy = await get_policy_for_appointment(db, apt_tenant, apt)
        grace_minutes = int((policy.get("rules") or {}).get("post_end_reconciliation_grace_minutes", 15))
        if now_dt < ends_at + timedelta(minutes=grace_minutes):
            skipped += 1
            continue

        events: list[dict[str, Any]] = []
        if not isinstance(db, dict) or "video_session_events" in db:
            events = await _find_list(
                db["video_session_events"],
                {"tenant_id": apt_tenant, "appointment_id": apt_id},
                limit=500,
            )

        new_status, resolution_status, reason = classify_missed_appointment(apt, events)

        # Already classified identically? Skip to keep strictly idempotent
        if (
            (new_status is None or apt_status == new_status)
            and apt.get("resolution_status") == resolution_status
            and apt.get("reconciled_at")
        ):
            skipped += 1
            continue

        if dry_run:
            processed.append({
                "appointment_id": apt_id,
                "from_status": apt_status,
                "to_status": new_status or apt_status,
                "resolution_status": resolution_status,
                "reason": reason,
            })
            continue

        update_fields: dict[str, Any] = {
            "resolution_status": resolution_status,
            "resolution_reason": reason,
            "reconciled_at": now_iso,
            "updated_at": now_iso,
        }
        if new_status:
            update_fields["status"] = new_status
        else:
            update_fields["clinical_finalization_pending"] = True

        guard: dict[str, Any] = {
            "tenant_id": apt_tenant,
            "id": apt_id,
            "status": apt_status,
        }
        res = await db["appointments"].update_one(guard, {"$set": update_fields})
        if getattr(res, "matched_count", 0) == 0:
            skipped += 1
            continue

        target_status = new_status or apt_status

        if not isinstance(db, dict) or "appointment_events" in db:
            await db["appointment_events"].insert_one({
                "id": f"evt-{secrets.token_hex(8)}",
                "tenant_id": apt_tenant,
                "appointment_id": apt_id,
                "actor_id": "system_reconciler",
                "actor_role": "system",
                "from_status": apt_status,
                "to_status": target_status,
                "resolution_status": resolution_status,
                "reason": reason,
                "created_at": now_iso,
            })

        if not isinstance(db, dict) or "audit_logs" in db:
            await db["audit_logs"].insert_one({
                "id": str(uuid4()),
                "tenant_id": apt_tenant,
                "actor_id": "system_reconciler",
                "actor_role": "system",
                "action": "appointment.missed_reconciled",
                "resource_type": "appointment",
                "resource_id": apt_id,
                "target_id": apt_id,
                "metadata": {
                    "from_status": apt_status,
                    "to_status": target_status,
                    "resolution_status": resolution_status,
                    "grace_minutes": grace_minutes,
                },
                "created_at": now_iso,
            })

        # Deduplicated, non-sensitive notifications
        if apt.get("patient_id"):
            await _insert_dedup_notification(
                db,
                tenant_id=apt_tenant,
                recipient_id=str(apt["patient_id"]),
                dedup_key=f"missed:{apt_id}:{target_status}:{resolution_status}:patient",
                event_type=f"appointment_{target_status}" if new_status else "appointment_review_required",
                subject="Consultation Update — Action May Be Available",
                body=f"Your appointment #{apt_id} status is now updated. Visit My Appointments to view available options.",
                role_field="patient_id",
                appointment_id=apt_id,
                now_iso=now_iso,
            )
        if apt.get("doctor_id"):
            await _insert_dedup_notification(
                db,
                tenant_id=apt_tenant,
                recipient_id=str(apt["doctor_id"]),
                dedup_key=f"missed:{apt_id}:{target_status}:{resolution_status}:doctor",
                event_type=f"appointment_{target_status}" if new_status else "appointment_finalization_pending",
                subject="Consultation Resolution Update",
                body=f"Appointment #{apt_id} requires attention in your Appointments queue.",
                role_field="doctor_id",
                appointment_id=apt_id,
                now_iso=now_iso,
            )

        processed.append({
            "appointment_id": apt_id,
            "from_status": apt_status,
            "to_status": target_status,
            "resolution_status": resolution_status,
            "reason": reason,
        })

    return {"checked": len(candidates), "updated": len(processed), "skipped": skipped, "items": processed}


async def report_consultation_issue(
    db: Any,
    *,
    tenant_id: str,
    appointment_id: str,
    actor_id: str,
    actor_role: str,
    issue_type: str,
    description: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Allow assigned doctor or patient to report a technical failure or missed consultation."""
    allowed_issues = {"technical_failure", "patient_no_show", "doctor_no_show"}
    itype = str(issue_type or "").strip().lower()
    if itype not in allowed_issues:
        raise HTTPException(422, f"Issue type must be one of: {', '.join(sorted(allowed_issues))}")
    desc = str(description or "").strip()
    if len(desc) < 5:
        raise HTTPException(422, "Please provide a brief description (at least 5 characters)")

    tenant_str = str(tenant_id)
    now_dt = _utc_now(now)
    now_iso = now_dt.isoformat()

    apt = await db["appointments"].find_one({"tenant_id": tenant_str, "id": str(appointment_id)})
    if not apt:
        raise HTTPException(404, "Appointment not found")

    apt_status = str(apt.get("status") or "").lower()
    if apt_status == "completed":
        raise HTTPException(409, "Cannot report a missed consultation for a clinically completed appointment")
    if apt_status in {"cancelled", "expired"}:
        raise HTTPException(409, f"Cannot report an issue on a {apt_status} appointment")

    # Never directly flip status to final refund or completed; open a resolution case for review/action
    updates: dict[str, Any] = {
        "updated_at": now_iso,
        "resolution_status": "under_review" if itype != "technical_failure" else "resolution_available",
        "reported_issue_type": itype,
        "reported_issue_by": str(actor_id),
        "reported_issue_role": str(actor_role),
        "reported_issue_at": now_iso,
        "reported_issue_description": desc[:1000],
    }
    if itype == "technical_failure":
        updates["technical_failure_reported"] = True
        updates["technical_failure_evidence"] = desc[:500]
        if apt_status in {"confirmed", "checked_in", "in_progress"}:
            updates["status"] = "technical_failure"
    elif itype == "patient_no_show" and actor_role == "doctor" and apt_status in {"confirmed", "checked_in", "in_progress"}:
        updates["status"] = "patient_no_show"
        updates["resolution_status"] = "resolution_available"
    elif itype == "doctor_no_show" and actor_role == "patient":
        updates["resolution_status"] = "under_review"

    await db["appointments"].update_one(
        {"tenant_id": tenant_str, "id": str(appointment_id)},
        {"$set": updates},
    )

    res_id = f"res-{uuid4().hex[:12]}"
    resolution_doc = {
        "id": res_id,
        "tenant_id": tenant_str,
        "appointment_id": str(appointment_id),
        "patient_id": str(apt.get("patient_id") or ""),
        "doctor_id": str(apt.get("doctor_id") or ""),
        "clinic_id": str(apt.get("clinic_id") or ""),
        "issue_type": itype,
        "reported_by": str(actor_id),
        "reported_by_role": str(actor_role),
        "description": desc[:1000],
        "status": updates["resolution_status"],
        "recommendation": None,
        "ticket_id": None,
        "history": [{
            "actor_id": str(actor_id),
            "actor_role": str(actor_role),
            "action": "issue_reported",
            "note": desc[:500],
            "created_at": now_iso,
        }],
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    if not isinstance(db, dict) or "appointment_resolutions" in db:
        await db["appointment_resolutions"].insert_one(resolution_doc)

    if not isinstance(db, dict) or "audit_logs" in db:
        await db["audit_logs"].insert_one({
            "id": str(uuid4()),
            "tenant_id": tenant_str,
            "actor_id": str(actor_id),
            "actor_role": str(actor_role),
            "action": f"appointment.issue_reported.{itype}",
            "resource_type": "appointment",
            "resource_id": str(appointment_id),
            "target_id": res_id,
            "metadata": {"issue_type": itype, "from_status": apt_status},
            "created_at": now_iso,
        })

    out = dict(resolution_doc)
    out.pop("_id", None)
    return out

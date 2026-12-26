"""Centralized, atomic appointment rescheduling and cancellation service.

Shared across Patient Portal, Doctor/Clinic Admin, Admin, and Support Dashboard
so all portals enforce identical authorization, policy, slot atomicity,
UTC/IST normalization, audit trail, and cross-portal synchronization.
"""
from __future__ import annotations

import secrets
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from teleconsult.config.settings import get_settings
from teleconsult.kernel.timezone import (
    DEFAULT_CLINIC_TIMEZONE,
    format_clinic_datetime,
    get_safe_timezone,
    to_utc_datetime,
)
from teleconsult.modules.patient_portal.appointment_access import appointment_times
from teleconsult.services.payout_ledger import sync_payout_ledger_reversal

ACTIVE_BOOKING_STATUSES = frozenset({
    "requested",
    "pending_payment",
    "confirmed",
    "checked_in",
    "in_progress",
    "rescheduled",
})
FINAL_OR_BLOCKED_STATUSES = frozenset({"completed", "cancelled", "expired", "in_progress"})
SUPPORT_ROLES = frozenset({"support", "support_supervisor"})
ADMIN_ROLES = frozenset({"clinic_admin", "admin", "super_admin"})


def _to_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (ValueError, TypeError):
        return None


def _can_use_collection(db: Any, name: str) -> bool:
    if isinstance(db, dict):
        return name in db
    return True


async def _find_one(col: Any, query: dict[str, Any], *, session: Any = None, **kwargs: Any) -> dict[str, Any] | None:
    if session is not None:
        kwargs["session"] = session
    return await col.find_one(query, **kwargs)


async def _find_list(col: Any, query: dict[str, Any], *, session: Any = None, limit: int = 1000) -> list[dict[str, Any]]:
    kwargs: dict[str, Any] = {"session": session} if session is not None else {}
    cursor = col.find(query, **kwargs) if kwargs else col.find(query)
    if hasattr(cursor, "to_list"):
        return await cursor.to_list(limit)
    return [doc async for doc in cursor][:limit]


async def _update_one(col: Any, query: dict[str, Any], update: dict[str, Any], *, session: Any = None, upsert: bool = False) -> Any:
    kwargs: dict[str, Any] = {}
    if session is not None:
        kwargs["session"] = session
    if upsert:
        kwargs["upsert"] = True
    return await col.update_one(query, update, **kwargs)


async def _insert_one(col: Any, doc: dict[str, Any], *, session: Any = None) -> Any:
    if session is not None:
        return await col.insert_one(doc, session=session)
    return await col.insert_one(doc)


async def _find_one_and_update(
    col: Any,
    query: dict[str, Any],
    update: dict[str, Any],
    *,
    session: Any = None,
    return_document: Any = ReturnDocument.AFTER,
) -> dict[str, Any] | None:
    kwargs: dict[str, Any] = {"return_document": return_document}
    if session is not None:
        kwargs["session"] = session
    return await col.find_one_and_update(query, update, **kwargs)


def _clinic_accessible(record: dict[str, Any] | None, tenant_id: str, clinic_id: str | None) -> bool:
    if not record:
        return False
    if str(record.get("tenant_id") or "") != str(tenant_id):
        return False
    rec_clinic = record.get("clinic_id")
    if clinic_id and rec_clinic and str(rec_clinic) != str(clinic_id):
        return False
    return True


async def _restore_document(collection: Any, original: dict[str, Any]) -> None:
    identity = {"_id": original["_id"]} if "_id" in original else {"id": original.get("id")}
    if "tenant_id" in original:
        identity["tenant_id"] = original["tenant_id"]
    current = await collection.find_one(identity)
    if not current:
        return
    original_fields = {key: value for key, value in original.items() if key != "_id"}
    fields_to_remove = [key for key in current if key not in original and key != "_id"]
    update: dict[str, Any] = {"$set": original_fields}
    if fields_to_remove:
        update["$unset"] = {key: "" for key in fields_to_remove}
    await collection.update_one(identity, update)


async def _delete_inserted(collection: Any, document: dict[str, Any]) -> None:
    identity = {"id": document["id"]}
    if "tenant_id" in document:
        identity["tenant_id"] = document["tenant_id"]
    await collection.delete_one(identity)


async def _validate_actor_and_patient(
    db: Any,
    *,
    tenant_id: str,
    clinic_id: str | None,
    actor_id: str,
    actor_role: str,
    appointment: dict[str, Any],
    patient_identity_ids: list[str] | None = None,
    expected_patient_id: str | None = None,
    ticket_id: str | None = None,
    session: Any = None,
) -> dict[str, Any] | None:
    role_norm = str(actor_role or "").lower()
    apt_patient_id = str(appointment.get("patient_id") or "")

    if role_norm == "patient":
        allowed_ids = set(patient_identity_ids or [actor_id])
        if apt_patient_id not in allowed_ids:
            raise HTTPException(403, "Forbidden: You cannot modify another patient's appointment")
    elif role_norm in SUPPORT_ROLES | ADMIN_ROLES:
        if _can_use_collection(db, "users"):
            actor_doc = await _find_one(
                db["users"],
                {"tenant_id": tenant_id, "$or": [{"id": actor_id}, {"user_id": actor_id}]},
                session=session,
            )
            if actor_doc is None:
                raise HTTPException(403, "Appointment actor is not authorized")
            if actor_doc.get("active") is False:
                raise HTTPException(401, "Actor account is deactivated")
            actor_doc_role = str(actor_doc.get("role") or "").lower()
            if role_norm in ADMIN_ROLES:
                if actor_doc_role not in ADMIN_ROLES:
                    raise HTTPException(403, "Insufficient permissions to modify appointment")
            elif actor_doc_role != role_norm:
                raise HTTPException(403, "Insufficient permissions to modify appointment")
    else:
        raise HTTPException(403, "Insufficient permissions to modify appointment")

    if expected_patient_id and str(expected_patient_id) != apt_patient_id:
        raise HTTPException(403, "Patient authorization mismatch for appointment")

    if not apt_patient_id:
        raise HTTPException(409, "Appointment has no associated patient")

    # Verify patient account is not deactivated when present in users
    if _can_use_collection(db, "users") and role_norm in SUPPORT_ROLES | ADMIN_ROLES:
        patient_user = await _find_one(
            db["users"],
            {"tenant_id": tenant_id, "$or": [{"id": apt_patient_id}, {"user_id": apt_patient_id}]},
            session=session,
        )
        if patient_user is not None and patient_user.get("active") is False:
            raise HTTPException(403, "Patient account is deactivated or unauthorized")

    linked_ticket: dict[str, Any] | None = None
    if ticket_id:
        if _can_use_collection(db, "support_tickets"):
            linked_ticket = await _find_one(
                db["support_tickets"],
                {"tenant_id": tenant_id, "$or": [{"id": ticket_id}, {"ticket_id": ticket_id}]},
                session=session,
            )
            if not _clinic_accessible(linked_ticket, tenant_id, clinic_id):
                raise HTTPException(404, "Linked support ticket not found")
            req_role = str(linked_ticket.get("requester_role") or linked_ticket.get("user_type") or "").lower()
            ticket_pat = linked_ticket.get("patient_id") or (
                linked_ticket.get("requester_id") if req_role == "patient" else None
            )
            if req_role == "patient" and not ticket_pat:
                raise HTTPException(403, "Support ticket has no verified patient identity")
            if ticket_pat and str(ticket_pat) != apt_patient_id:
                raise HTTPException(403, "Support ticket requester is not authorized for this appointment")
            ticket_appointment_id = (
                linked_ticket.get("appointment_id")
                or (linked_ticket.get("related_resources") or {}).get("appointment_id")
                or linked_ticket.get("related_record_id")
            )
            valid_apt_ids = {
                str(val) for val in (appointment.get("id"), appointment.get("_id")) if val is not None
            }
            if str(ticket_appointment_id or "") not in valid_apt_ids:
                raise HTTPException(403, "Support ticket is not linked to this appointment")

    return linked_ticket


async def _find_matching_slots_for_time(
    db: Any,
    *,
    tenant_id: str,
    doctor_id: str,
    target_utc: datetime,
    clinic_zone: Any,
    exclude_slot_id: str | None = None,
    session: Any = None,
) -> list[dict[str, Any]]:
    if not _can_use_collection(db, "doctor_availability"):
        return []
    slots = await _find_list(
        db["doctor_availability"],
        {"tenant_id": tenant_id, "doctor_id": doctor_id},
        session=session,
        limit=1000,
    )
    matched: list[dict[str, Any]] = []
    for s in slots:
        s_id = str(s.get("id") or s.get("_id") or "")
        if exclude_slot_id and s_id == exclude_slot_id:
            continue
        if not s.get("starts_at"):
            continue
        try:
            s_utc = to_utc_datetime(s["starts_at"], default_tz=clinic_zone)
        except (ValueError, TypeError):
            continue
        if abs((s_utc - target_utc).total_seconds()) < 1:
            matched.append(s)
    return matched


async def _check_duplicate_idempotency(
    db: Any,
    *,
    tenant_id: str,
    appointment_id: str,
    action: str,
    idempotency_key: str | None,
    session: Any = None,
) -> None:
    if not idempotency_key:
        return
    if _can_use_collection(db, "appointment_events"):
        dup_evt = await _find_one(
            db["appointment_events"],
            {
                "tenant_id": tenant_id,
                "appointment_id": appointment_id,
                "idempotency_key": idempotency_key,
                "to_status": action,
            },
            session=session,
        )
        if dup_evt:
            raise HTTPException(409, f"Duplicate {action} request already processed")
    if _can_use_collection(db, "audit_logs"):
        dup_log = await _find_one(
            db["audit_logs"],
            {
                "tenant_id": tenant_id,
                "target_id": appointment_id,
                "metadata.idempotency_key": idempotency_key,
            },
            session=session,
        )
        if dup_log:
            raise HTTPException(409, f"Duplicate {action} request already processed")


async def _sync_ticket_after_action(
    db: Any,
    *,
    tenant_id: str,
    ticket_id: str | None,
    actor_id: str,
    action: str,
    details: str,
    now: datetime,
    rollback_state: dict[str, list[dict[str, Any]]] | None = None,
    session: Any = None,
) -> None:
    if not ticket_id or not _can_use_collection(db, "support_tickets"):
        return
    event_entry = {
        "id": str(uuid4()),
        "action": action,
        "actor_id": actor_id,
        "details": details,
        "created_at": now.isoformat(),
    }
    ticket_query = {"tenant_id": tenant_id, "$or": [{"id": ticket_id}, {"ticket_id": ticket_id}]}
    ticket = await _find_one(db["support_tickets"], ticket_query, session=session)
    if ticket and rollback_state is not None:
        rollback_state.setdefault("support_tickets", []).append(ticket)
    await _update_one(
        db["support_tickets"],
        ticket_query,
        {"$push": {"history": event_entry}, "$set": {"updated_at": now}},
        session=session,
    )
    if _can_use_collection(db, "support_ticket_events"):
        event_doc = {
            "id": event_entry["id"],
            "tenant_id": tenant_id,
            "ticket_id": ticket_id,
            "action": action,
            "actor_id": actor_id,
            "details": details,
            "created_at": event_entry["created_at"],
        }
        await _insert_one(
            db["support_ticket_events"],
            event_doc,
            session=session,
        )
        if rollback_state is not None:
            rollback_state.setdefault("support_ticket_events", []).append(event_doc)


def _supports_transactions(db: Any, client: Any) -> bool:
    return (
        client is not None
        and not isinstance(db, dict)
        and type(db).__name__ != "InMemoryDatabase"
        and hasattr(client, "start_session")
    )


async def _run_with_rollback(
    db: Any,
    client: Any,
    fn,
) -> Any:
    """Execute `fn(session)` inside a MongoDB transaction when supported, else direct with compensating rollback."""
    async def execute_without_transaction() -> Any:
        try:
            return await fn(None)
        except DuplicateKeyError as exc:
            raise HTTPException(409, "Appointment or availability slot conflicts with another booking") from exc
        except PyMongoError as exc:
            if exc.code == 112 or exc.has_error_label("TransientTransactionError"):
                raise HTTPException(409, "Appointment changed concurrently; retry the request") from exc
            raise

    if _supports_transactions(db, client):
        try:
            async with client.start_session() as session:
                async with await session.start_transaction():
                    return await fn(session)
        except HTTPException:
            raise
        except DuplicateKeyError as exc:
            raise HTTPException(409, "Appointment or availability slot conflicts with another booking") from exc
        except PyMongoError as exc:
            err_str = str(exc)
            if "Transaction numbers are only allowed" in err_str or "not supported" in err_str.lower():
                return await execute_without_transaction()
            if exc.code == 112 or exc.has_error_label("TransientTransactionError"):
                raise HTTPException(409, "Appointment changed concurrently; retry the request") from exc
            raise
        except Exception as exc:
            err_str = str(exc)
            # Fall back to compensating-rollback path only if server rejects transactions
            if "Transaction numbers are only allowed" in err_str or "not supported" in err_str.lower():
                return await execute_without_transaction()
            raise
    return await execute_without_transaction()


async def reschedule_appointment_core(
    db: Any,
    *,
    client: Any = None,
    tenant_id: str,
    clinic_id: str | None = None,
    appointment_id: str,
    actor_id: str,
    actor_role: str,
    starts_at: Any = None,
    slot_id: str | None = None,
    reason: str | None = None,
    ticket_id: str | None = None,
    expected_patient_id: str | None = None,
    patient_identity_ids: list[str] | None = None,
    idempotency_key: str | None = None,
    override_policy: bool = False,
    audit_action: str = "appointment.rescheduled",
    require_available_slot_when_configured: bool = True,
) -> dict[str, Any]:
    """Atomically reschedule an appointment across slots, appointment record, events, notifications, and audit."""
    settings = get_settings()
    tenant_str = str(tenant_id)
    now = datetime.now(UTC)
    now_iso = now.isoformat()

    async def _execute(session: Any) -> dict[str, Any]:
        appointment = await _find_one(
            db["appointments"],
            {"tenant_id": tenant_str, "$or": [{"id": str(appointment_id)}, {"_id": str(appointment_id)}]},
            session=session,
        )
        if not appointment:
            raise HTTPException(404, "Appointment not found")
        if not _clinic_accessible(appointment, tenant_str, clinic_id):
            raise HTTPException(404, "Appointment not found")

        canonical_apt_id = str(appointment.get("id") or appointment.get("_id") or appointment_id)

        await _check_duplicate_idempotency(
            db,
            tenant_id=tenant_str,
            appointment_id=canonical_apt_id,
            action="rescheduled",
            idempotency_key=idempotency_key,
            session=session,
        )

        await _validate_actor_and_patient(
            db,
            tenant_id=tenant_str,
            clinic_id=clinic_id,
            actor_id=actor_id,
            actor_role=actor_role,
            appointment=appointment,
            patient_identity_ids=patient_identity_ids,
            expected_patient_id=expected_patient_id,
            ticket_id=ticket_id,
            session=session,
        )

        current_status = str(appointment.get("status") or "").lower()
        if current_status in FINAL_OR_BLOCKED_STATUSES:
            raise HTTPException(409, f"Appointment cannot be rescheduled (current status: {current_status})")

        # Block rescheduling when a refund is active, reserved, processing, or already refunded
        if _can_use_collection(db, "payments"):
            linked_payment = await _find_one(
                db["payments"],
                {"tenant_id": tenant_str, "appointment_id": canonical_apt_id},
                session=session,
            )
            if linked_payment:
                pay_ref_status = str(linked_payment.get("refund_status") or "").lower()
                if (
                    int(linked_payment.get("refund_reserved_paise") or 0) > 0
                    or str(linked_payment.get("status") or "").lower() == "refunded"
                    or pay_ref_status in {"requested", "under review", "pending approval", "approved", "processing", "processed", "refunded"}
                ):
                    raise HTTPException(
                        409,
                        "Appointment cannot be rescheduled while a refund request is active or completed",
                    )
                if _can_use_collection(db, "payment_entitlements"):
                    active_lock = await _find_one(
                        db["payment_entitlements"],
                        {"tenant_id": tenant_str, "payment_id": str(linked_payment.get("id") or ""), "active_lock": True},
                        session=session,
                    )
                    if active_lock and str(active_lock.get("lock_type") or "") == "refund":
                        raise HTTPException(
                            409,
                            "Payment is currently locked for refund processing; rescheduling is blocked",
                        )

        clinic_settings = None
        if _can_use_collection(db, "clinic_settings"):
            clinic_settings = await _find_one(db["clinic_settings"], {"tenant_id": tenant_str}, session=session)
        clinic_timezone = (clinic_settings or {}).get("timezone") or DEFAULT_CLINIC_TIMEZONE
        clinic_zone = get_safe_timezone(clinic_timezone)

        # Policy check: max_reschedules (versioned policy if available, fallback clinic_settings)
        from teleconsult.services.refund_policy import get_policy_for_appointment
        pol = await get_policy_for_appointment(db, tenant_str, appointment, session=session)
        pol_limit = (pol.get("rules") or {}).get("free_reschedule_limit_per_chain")
        raw_max_reschedules = (clinic_settings or {}).get("max_reschedules")
        if raw_max_reschedules is None:
            raw_max_reschedules = pol_limit if pol_limit is not None else settings.max_reschedules
        max_reschedules = int(1 if raw_max_reschedules is None else raw_max_reschedules)
        reschedule_count = max(
            int(appointment.get("reschedule_count") or 0),
            int(appointment.get("free_reschedule_used_count") or 0),
        )
        actor_role_norm = str(actor_role).lower()
        can_override = override_policy and actor_role_norm in (SUPPORT_ROLES | ADMIN_ROLES) and (
            actor_role_norm in ADMIN_ROLES or bool(ticket_id)
        )
        if reschedule_count >= max_reschedules and not can_override:
            raise HTTPException(409, f"Maximum reschedule limit ({max_reschedules}) reached for this appointment")

        doctor_id = str(appointment.get("doctor_id") or "")
        matching_slot: dict[str, Any] | None = None
        new_starts_utc: datetime | None = None

        if slot_id:
            if not _can_use_collection(db, "doctor_availability"):
                raise HTTPException(404, "Selected slot not found")
            matching_slot = await _find_one(
                db["doctor_availability"],
                {"tenant_id": tenant_str, "$or": [{"id": str(slot_id)}, {"_id": str(slot_id)}]},
                session=session,
            )
            if not matching_slot or str(matching_slot.get("status") or "").lower() == "deleted":
                raise HTTPException(404, "Selected slot not found")
            if str(matching_slot.get("doctor_id") or "") != doctor_id:
                raise HTTPException(409, "Selected slot does not belong to this doctor")
            new_starts_utc = to_utc_datetime(matching_slot["starts_at"], default_tz=clinic_zone)
            if starts_at is not None:
                payload_starts_utc = to_utc_datetime(starts_at, default_tz=clinic_zone)
                if abs((payload_starts_utc - new_starts_utc).total_seconds()) > 60:
                    raise HTTPException(422, "Selected slot time does not match slot_id")
        elif starts_at is not None:
            new_starts_utc = to_utc_datetime(starts_at, default_tz=clinic_zone)
            doctor_slots = await _find_list(
                db["doctor_availability"],
                {"tenant_id": tenant_str, "doctor_id": doctor_id},
                session=session,
                limit=1000,
            ) if _can_use_collection(db, "doctor_availability") else []
            matched_candidates: list[dict[str, Any]] = []
            for candidate in doctor_slots:
                if not candidate.get("starts_at"):
                    continue
                if str(candidate.get("status") or "").lower() == "deleted":
                    continue
                try:
                    cand_start_utc = to_utc_datetime(candidate["starts_at"], default_tz=clinic_zone)
                except (ValueError, TypeError):
                    continue
                if abs((cand_start_utc - new_starts_utc).total_seconds()) < 1:
                    matched_candidates.append(candidate)
            for candidate in matched_candidates:
                if (
                    str(candidate.get("status") or "").lower() == "available"
                    and candidate.get("blocked") is not True
                    and candidate.get("booked") is not True
                    and candidate.get("is_booked") is not True
                ):
                    matching_slot = candidate
                    break
            if not matching_slot and matched_candidates:
                matching_slot = matched_candidates[0]
        else:
            raise HTTPException(422, "starts_at or slot_id is required for rescheduling")

        if new_starts_utc <= now:
            raise HTTPException(400, "Cannot reschedule to a past date or time")

        old_starts_utc: datetime | None = None
        old_ends_utc: datetime | None = None
        if appointment.get("starts_at"):
            try:
                old_starts_utc, old_ends_utc = appointment_times(appointment)
            except (ValueError, TypeError, KeyError):
                old_starts_utc = to_utc_datetime(appointment["starts_at"], default_tz=UTC)
        old_slot_id = appointment.get("slot_id")

        # Duplicate target slot check
        new_slot_id = str(matching_slot.get("id")) if matching_slot and matching_slot.get("id") else None
        if old_starts_utc and abs((old_starts_utc - new_starts_utc).total_seconds()) < 1 and (
            not new_slot_id or not old_slot_id or str(new_slot_id) == str(old_slot_id)
        ):
            raise HTTPException(409, "Appointment is already scheduled for that time slot")

        if matching_slot:
            slot_status_norm = str(matching_slot.get("status") or "").lower()
            is_occupied = (
                matching_slot.get("booked") is True
                or matching_slot.get("is_booked") is True
                or slot_status_norm in {"booked", "occupied", "reserved"}
            )
            if is_occupied:
                raise HTTPException(409, "Selected slot is no longer available")
            if slot_status_norm != "available" or matching_slot.get("blocked") is True:
                raise HTTPException(409, "Selected slot is blocked")

        if _can_use_collection(db, "blocked_dates"):
            local_date_str = new_starts_utc.astimezone(clinic_zone).date().isoformat()
            blocked = await _find_one(
                db["blocked_dates"],
                {"tenant_id": tenant_str, "date": local_date_str},
                session=session,
            )
            if blocked:
                raise HTTPException(409, "Appointments are unavailable on this blocked clinic date")

        # Preserve original appointment duration
        duration_min = 30
        existing_duration = _to_int(appointment.get("duration_minutes"))
        if existing_duration is not None and existing_duration > 0:
            duration_min = existing_duration
        elif old_starts_utc and old_ends_utc:
            diff_mins = int(round((old_ends_utc - old_starts_utc).total_seconds() / 60))
            if diff_mins > 0:
                duration_min = diff_mins
        elif matching_slot and _to_int(matching_slot.get("duration_minutes")):
            duration_min = int(_to_int(matching_slot.get("duration_minutes")) or 30)
        elif matching_slot and matching_slot.get("starts_at") and matching_slot.get("ends_at"):
            try:
                slot_mins = int(round((
                    to_utc_datetime(matching_slot["ends_at"], default_tz=clinic_zone)
                    - to_utc_datetime(matching_slot["starts_at"], default_tz=clinic_zone)
                ).total_seconds() / 60))
                if slot_mins > 0:
                    duration_min = slot_mins
            except (ValueError, TypeError):
                pass

        new_ends_utc = new_starts_utc + timedelta(minutes=duration_min)

        # Check active appointment overlaps for the doctor
        active_appointments = await _find_list(
            db["appointments"],
            {
                "tenant_id": tenant_str,
                "doctor_id": doctor_id,
                "status": {"$in": list(ACTIVE_BOOKING_STATUSES)},
            },
            session=session,
            limit=500,
        )
        for existing_apt in active_appointments:
            existing_id = str(existing_apt.get("id") or existing_apt.get("_id") or "")
            if existing_id == canonical_apt_id or (
                appointment.get("_id") is not None and existing_apt.get("_id") == appointment.get("_id")
            ):
                continue
            try:
                existing_start, existing_end = appointment_times(existing_apt)
            except (ValueError, TypeError, KeyError):
                continue
            if existing_start < new_ends_utc and existing_end > new_starts_utc:
                raise HTTPException(409, "Doctor is not available for this time")

        if not matching_slot and require_available_slot_when_configured and slot_id is None:
            raise HTTPException(404, "Requested time does not match an available doctor slot")

        # Snapshots for compensating rollback when not in an active MongoDB transaction
        orig_apt_snapshot = deepcopy(appointment)
        new_slot_snapshot = deepcopy(matching_slot) if matching_slot else None
        released_slot_snapshots: list[tuple[dict[str, Any], dict[str, Any]]] = []
        reserved_new_slot_filter: dict[str, Any] | None = None
        rollback_state: dict[str, list[dict[str, Any]]] = {}

        async def insert_tracked(collection_name: str, document: dict[str, Any]) -> None:
            await _insert_one(db[collection_name], document, session=session)
            rollback_state.setdefault(collection_name, []).append(document)

        try:
            # 1. Atomically reserve the new slot (if present in doctor_availability)
            if matching_slot:
                slot_filter = (
                    {"_id": matching_slot["_id"]}
                    if "_id" in matching_slot
                    else {"tenant_id": tenant_str, "id": new_slot_id}
                )
                atomic_reserve_filter = {
                    **slot_filter,
                    "status": {"$nin": ["booked", "occupied", "reserved", "blocked", "expired"]},
                    "booked": {"$ne": True},
                    "is_booked": {"$ne": True},
                }
                reserved = await _find_one_and_update(
                    db["doctor_availability"],
                    atomic_reserve_filter,
                    {"$set": {
                        "status": "booked",
                        "booked": True,
                        "is_booked": True,
                        "reservation_id": canonical_apt_id,
                    }},
                    session=session,
                    return_document=ReturnDocument.AFTER,
                )
                if not reserved:
                    raise HTTPException(409, "Selected slot is no longer available")
                reserved_new_slot_filter = slot_filter

            # 2. Release original availability slot(s)
            if _can_use_collection(db, "doctor_availability"):
                slots_to_release: list[dict[str, Any]] = []
                if old_slot_id:
                    old_by_id = await _find_one(
                        db["doctor_availability"],
                        {
                            "tenant_id": tenant_str,
                            "doctor_id": doctor_id,
                            "$or": [{"id": str(old_slot_id)}, {"_id": str(old_slot_id)}],
                        },
                        session=session,
                    )
                    if old_by_id:
                        slots_to_release.append(old_by_id)
                if old_starts_utc:
                    for s_time in await _find_matching_slots_for_time(
                        db,
                        tenant_id=tenant_str,
                        doctor_id=doctor_id,
                        target_utc=old_starts_utc,
                        clinic_zone=clinic_zone,
                        exclude_slot_id=new_slot_id,
                        session=session,
                    ):
                        if not any(
                            (s_time.get("_id") is not None and s_time.get("_id") == ex.get("_id"))
                            or (s_time.get("id") and s_time.get("id") == ex.get("id"))
                            for ex in slots_to_release
                        ):
                            slots_to_release.append(s_time)

                for slot_doc in slots_to_release:
                    reservation_id = slot_doc.get("reservation_id")
                    if reservation_id and str(reservation_id) != canonical_apt_id:
                        raise HTTPException(409, "Appointment availability slot is reserved by another booking")
                    slot_doc_id = str(slot_doc.get("id") or "")
                    if new_slot_id and slot_doc_id == new_slot_id:
                        continue
                    if matching_slot and "_id" in matching_slot and "_id" in slot_doc and slot_doc["_id"] == matching_slot["_id"]:
                        continue
                    rel_filter = {"_id": slot_doc["_id"]} if "_id" in slot_doc else {"tenant_id": tenant_str, "id": slot_doc_id}
                    released_slot_snapshots.append((rel_filter, deepcopy(slot_doc)))
                    await _update_one(
                        db["doctor_availability"],
                        rel_filter,
                        {"$set": {"status": "available", "booked": False, "is_booked": False}, "$unset": {"reservation_id": ""}},
                        session=session,
                    )

            # 3. Conditionally update appointment (preserving payment fields)
            new_starts_str = new_starts_utc.isoformat()
            new_ends_str = new_ends_utc.isoformat()
            apt_guard: dict[str, Any] = (
                {"_id": appointment["_id"], "status": appointment["status"]}
                if "_id" in appointment
                else {"tenant_id": tenant_str, "id": canonical_apt_id, "status": appointment["status"]}
            )
            if appointment.get("starts_at") is not None:
                apt_guard["starts_at"] = appointment["starts_at"]

            apt_update: dict[str, Any] = {
                "starts_at": new_starts_str,
                "ends_at": new_ends_str,
                "duration_minutes": duration_min,
                "status": "rescheduled",
                "rescheduled_by": actor_id,
                "rescheduled_at": now_iso,
                "reschedule_count": reschedule_count + 1,
                "updated_at": now_iso,
            }
            if reason:
                apt_update["reschedule_reason"] = reason
            if ticket_id:
                apt_update["reschedule_ticket_id"] = ticket_id
            if new_slot_id:
                apt_update["slot_id"] = new_slot_id

            apt_res = await _update_one(db["appointments"], apt_guard, {"$set": apt_update}, session=session)
            if getattr(apt_res, "modified_count", 0) != 1:
                raise HTTPException(409, "Appointment changed concurrently before rescheduling")

            # 4. Record appointment event
            if _can_use_collection(db, "appointment_events"):
                evt_doc: dict[str, Any] = {
                    "id": f"evt-{secrets.token_hex(8)}",
                    "tenant_id": tenant_str,
                    "appointment_id": canonical_apt_id,
                    "actor_id": actor_id,
                    "actor_role": actor_role,
                    "from_status": current_status,
                    "to_status": "rescheduled",
                    "original_slot_id": old_slot_id,
                    "replacement_slot_id": new_slot_id,
                    "original_starts_at": old_starts_utc.isoformat() if old_starts_utc else appointment.get("starts_at"),
                    "replacement_starts_at": new_starts_str,
                    "ticket_id": ticket_id,
                    "reason": reason,
                    "created_at": now_iso,
                }
                if idempotency_key:
                    evt_doc["idempotency_key"] = idempotency_key
                await insert_tracked("appointment_events", evt_doc)

            # 5. Cross-portal notifications (doctor first, then patient last with local IST string)
            if _can_use_collection(db, "notifications"):
                local_display = format_clinic_datetime(new_starts_utc, tz_name=clinic_timezone)
                if doctor_id:
                    await insert_tracked(
                        "notifications",
                        {
                            "id": str(uuid4()),
                            "tenant_id": tenant_str,
                            "doctor_id": doctor_id,
                            "recipient_id": doctor_id,
                            "event_type": "appointment_rescheduled",
                            "subject": "Appointment Rescheduled",
                            "body": f"Consultation #{canonical_apt_id} has been rescheduled to {local_display}.",
                            "channel": "in_app",
                            "status": "queued",
                            "created_at": now_iso,
                        },
                    )
                await insert_tracked(
                    "notifications",
                    {
                        "id": str(uuid4()),
                        "tenant_id": tenant_str,
                        "patient_id": str(appointment.get("patient_id")),
                        "recipient_id": str(appointment.get("patient_id")),
                        "event_type": "appointment_rescheduled",
                        "subject": "Appointment Rescheduled",
                        "body": f"Your appointment has been updated to {local_display}.",
                        "channel": "in_app",
                        "status": "queued",
                        "created_at": now_iso,
                    },
                )

            # 6. Sync linked support ticket if provided
            if ticket_id:
                local_display = format_clinic_datetime(new_starts_utc, tz_name=clinic_timezone)
                await _sync_ticket_after_action(
                    db,
                    tenant_id=tenant_str,
                    ticket_id=ticket_id,
                    actor_id=actor_id,
                    action="appointment_rescheduled",
                    details=f"Appointment {canonical_apt_id} rescheduled to {local_display} (Reason: {reason or 'Support adjustment'})",
                    now=now,
                    rollback_state=rollback_state,
                    session=session,
                )

            # 7. Comprehensive Audit Trail (agent ID, ticket ID, original slot, replacement slot, reason, timestamp)
            if _can_use_collection(db, "audit_logs"):
                await insert_tracked(
                    "audit_logs",
                    {
                        "id": str(uuid4()),
                        "tenant_id": tenant_str,
                        "actor_id": actor_id,
                        "actor_role": actor_role,
                        "action": audit_action,
                        "target_id": canonical_apt_id,
                        "metadata": {
                            "support_agent_id": actor_id if actor_role_norm in SUPPORT_ROLES else None,
                            "ticket_id": ticket_id,
                            "original_slot": {
                                "slot_id": old_slot_id,
                                "starts_at": old_starts_utc.isoformat() if old_starts_utc else appointment.get("starts_at"),
                                "ends_at": old_ends_utc.isoformat() if old_ends_utc else appointment.get("ends_at"),
                            },
                            "replacement_slot": {
                                "slot_id": new_slot_id,
                                "starts_at": new_starts_str,
                                "ends_at": new_ends_str,
                            },
                            "reason": reason,
                            "policy_override": can_override,
                            "idempotency_key": idempotency_key,
                            "timestamp": now_iso,
                        },
                        "created_at": now,
                    },
                )

        except Exception:
            if session is None:
                # Compensating rollback for non-transactional databases (FakeDb / InMemoryDatabase / standalone)
                if reserved_new_slot_filter and new_slot_snapshot is not None:
                    await _restore_document(db["doctor_availability"], new_slot_snapshot)
                for _, rel_snap in released_slot_snapshots:
                    await _restore_document(db["doctor_availability"], rel_snap)
                await _restore_document(db["appointments"], orig_apt_snapshot)
                for collection_name, documents in rollback_state.items():
                    if collection_name in {"support_tickets", "doctor_payout_ledger"}:
                        for document in documents:
                            await _restore_document(db[collection_name], document)
                    else:
                        for document in documents:
                            await _delete_inserted(db[collection_name], document)
            raise

        return {
            "appointment_id": canonical_apt_id,
            "doctor_id": doctor_id,
            "patient_id": str(appointment.get("patient_id") or ""),
            "starts_at": new_starts_utc,
            "ends_at": new_ends_utc,
            "duration_minutes": duration_min,
            "status": "rescheduled",
            "original_slot_id": old_slot_id,
            "replacement_slot_id": new_slot_id,
            "clinic_timezone": clinic_timezone,
            "appointment": appointment,
        }

    return await _run_with_rollback(db, client, _execute)


async def cancel_appointment_core(
    db: Any,
    *,
    client: Any = None,
    tenant_id: str,
    clinic_id: str | None = None,
    appointment_id: str,
    actor_id: str,
    actor_role: str,
    reason: str | None = None,
    ticket_id: str | None = None,
    expected_patient_id: str | None = None,
    patient_identity_ids: list[str] | None = None,
    idempotency_key: str | None = None,
    override_policy: bool = False,
    enforce_cancellation_deadline: bool = True,
    new_payment_status: str | None = None,
    audit_action: str = "appointment.cancelled",
) -> dict[str, Any]:
    """Atomically cancel an appointment, release its doctor slot, preserve payments, and write audit/events."""
    settings = get_settings()
    tenant_str = str(tenant_id)
    now = datetime.now(UTC)
    now_iso = now.isoformat()

    async def _execute(session: Any) -> dict[str, Any]:
        appointment = await _find_one(
            db["appointments"],
            {"tenant_id": tenant_str, "$or": [{"id": str(appointment_id)}, {"_id": str(appointment_id)}]},
            session=session,
        )
        if not appointment:
            raise HTTPException(404, "Appointment not found")
        if not _clinic_accessible(appointment, tenant_str, clinic_id):
            raise HTTPException(404, "Appointment not found")

        canonical_apt_id = str(appointment.get("id") or appointment.get("_id") or appointment_id)

        await _check_duplicate_idempotency(
            db,
            tenant_id=tenant_str,
            appointment_id=canonical_apt_id,
            action="cancelled",
            idempotency_key=idempotency_key,
            session=session,
        )

        await _validate_actor_and_patient(
            db,
            tenant_id=tenant_str,
            clinic_id=clinic_id,
            actor_id=actor_id,
            actor_role=actor_role,
            appointment=appointment,
            patient_identity_ids=patient_identity_ids,
            expected_patient_id=expected_patient_id,
            ticket_id=ticket_id,
            session=session,
        )

        current_status = str(appointment.get("status") or "").lower()
        if current_status in FINAL_OR_BLOCKED_STATUSES:
            raise HTTPException(409, f"Appointment cannot be cancelled (current status: {current_status})")

        starts_at_dt, ends_at_dt = appointment_times(appointment)
        if starts_at_dt <= now:
            raise HTTPException(409, "Past or ongoing appointments cannot be cancelled")

        clinic_settings = None
        if _can_use_collection(db, "clinic_settings"):
            clinic_settings = await _find_one(db["clinic_settings"], {"tenant_id": tenant_str}, session=session)
        clinic_timezone = (clinic_settings or {}).get("timezone") or DEFAULT_CLINIC_TIMEZONE
        clinic_zone = get_safe_timezone(clinic_timezone)

        raw_deadline = (clinic_settings or {}).get("cancellation_deadline_hours")
        if raw_deadline is None:
            raw_deadline = settings.cancellation_deadline_hours
        deadline_hours = int(24 if raw_deadline is None else raw_deadline)
        actor_role_norm = str(actor_role).lower()
        can_override = override_policy and actor_role_norm in (SUPPORT_ROLES | ADMIN_ROLES) and (
            actor_role_norm in ADMIN_ROLES or bool(ticket_id)
        )
        if enforce_cancellation_deadline and (starts_at_dt - now) < timedelta(hours=deadline_hours) and not can_override:
            raise HTTPException(
                409,
                f"Cancellation deadline of {deadline_hours} hours before appointment has passed",
            )

        doctor_id = str(appointment.get("doctor_id") or "")
        old_slot_id = appointment.get("slot_id")
        reason_text = (reason or "Appointment cancelled").strip()
        preserved_payment_status = new_payment_status or str(appointment.get("payment_status") or "pending").lower()

        orig_apt_snapshot = deepcopy(appointment)
        released_slot_snapshots: list[tuple[dict[str, Any], dict[str, Any]]] = []
        rollback_state: dict[str, list[dict[str, Any]]] = {}
        inserted_records: dict[str, list[dict[str, Any]]] = {}

        async def insert_tracked(collection_name: str, document: dict[str, Any]) -> None:
            await _insert_one(db[collection_name], document, session=session)
            inserted_records.setdefault(collection_name, []).append(document)

        payout_snapshots: list[dict[str, Any]] = []
        if _can_use_collection(db, "doctor_payout_ledger"):
            payout_snapshots = await _find_list(
                db["doctor_payout_ledger"],
                {
                    "tenant_id": tenant_str,
                    "$or": [{"appointment_id": canonical_apt_id}],
                },
                session=session,
            )

        try:
            # 1. Release associated doctor availability slot(s)
            if _can_use_collection(db, "doctor_availability"):
                slots_to_release: list[dict[str, Any]] = []
                if old_slot_id:
                    old_by_id = await _find_one(
                        db["doctor_availability"],
                        {
                            "tenant_id": tenant_str,
                            "doctor_id": doctor_id,
                            "$or": [{"id": str(old_slot_id)}, {"_id": str(old_slot_id)}],
                        },
                        session=session,
                    )
                    if old_by_id:
                        slots_to_release.append(old_by_id)
                for s_time in await _find_matching_slots_for_time(
                    db,
                    tenant_id=tenant_str,
                    doctor_id=doctor_id,
                    target_utc=starts_at_dt,
                    clinic_zone=clinic_zone,
                    session=session,
                ):
                    if not any(
                        (s_time.get("_id") is not None and s_time.get("_id") == ex.get("_id"))
                        or (s_time.get("id") and s_time.get("id") == ex.get("id"))
                        for ex in slots_to_release
                    ):
                        slots_to_release.append(s_time)

                for slot_doc in slots_to_release:
                    reservation_id = slot_doc.get("reservation_id")
                    if reservation_id and str(reservation_id) != canonical_apt_id:
                        raise HTTPException(409, "Appointment availability slot is reserved by another booking")
                    slot_doc_id = str(slot_doc.get("id") or "")
                    rel_filter = {"_id": slot_doc["_id"]} if "_id" in slot_doc else {"tenant_id": tenant_str, "id": slot_doc_id}
                    released_slot_snapshots.append((rel_filter, deepcopy(slot_doc)))
                    await _update_one(
                        db["doctor_availability"],
                        rel_filter,
                        {"$set": {"status": "available", "booked": False, "is_booked": False}, "$unset": {"reservation_id": ""}},
                        session=session,
                    )

            # 2. Conditionally update appointment to cancelled (preserving payment records)
            apt_guard: dict[str, Any] = (
                {"_id": appointment["_id"], "status": appointment["status"]}
                if "_id" in appointment
                else {"tenant_id": tenant_str, "id": canonical_apt_id, "status": appointment["status"]}
            )
            apt_update: dict[str, Any] = {
                "status": "cancelled",
                "payment_status": preserved_payment_status,
                "cancelled_by": actor_id,
                "cancelled_at": now_iso,
                "cancellation_reason": reason_text,
                "updated_at": now_iso,
            }
            if ticket_id:
                apt_update["cancellation_ticket_id"] = ticket_id

            apt_res = await _update_one(db["appointments"], apt_guard, {"$set": apt_update}, session=session)
            if getattr(apt_res, "modified_count", 0) != 1:
                raise HTTPException(409, "Appointment changed concurrently before cancellation")

            # 3. Sync payout ledger reversal cleanly without initiating financial refunds
            if _can_use_collection(db, "doctor_payout_ledger"):
                reversal_status = "refunded" if preserved_payment_status == "refunded" else "cancelled"
                await sync_payout_ledger_reversal(
                    db,
                    tenant_str,
                    appointment_id=canonical_apt_id,
                    reason=f"{actor_role.title()} cancelled appointment: {reason_text}",
                    reversal_status=reversal_status,
                    session=session,
                )

            # 4. Record appointment event
            if _can_use_collection(db, "appointment_events"):
                evt_doc: dict[str, Any] = {
                    "id": f"evt-{secrets.token_hex(8)}",
                    "tenant_id": tenant_str,
                    "appointment_id": canonical_apt_id,
                    "actor_id": actor_id,
                    "actor_role": actor_role,
                    "from_status": current_status,
                    "to_status": "cancelled",
                    "original_slot_id": old_slot_id,
                    "original_starts_at": starts_at_dt.isoformat(),
                    "ticket_id": ticket_id,
                    "reason": reason_text,
                    "created_at": now_iso,
                }
                if idempotency_key:
                    evt_doc["idempotency_key"] = idempotency_key
                await insert_tracked("appointment_events", evt_doc)

            # 5. Cross-portal notifications
            if _can_use_collection(db, "notifications"):
                local_display = format_clinic_datetime(starts_at_dt, tz_name=clinic_timezone)
                if doctor_id:
                    await insert_tracked(
                        "notifications",
                        {
                            "id": str(uuid4()),
                            "tenant_id": tenant_str,
                            "doctor_id": doctor_id,
                            "recipient_id": doctor_id,
                            "event_type": "appointment_cancelled",
                            "subject": "Appointment Cancelled",
                            "body": f"Consultation #{canonical_apt_id} scheduled for {local_display} was cancelled.",
                            "channel": "in_app",
                            "status": "queued",
                            "created_at": now_iso,
                        },
                    )
                await insert_tracked(
                    "notifications",
                    {
                        "id": str(uuid4()),
                        "tenant_id": tenant_str,
                        "patient_id": str(appointment.get("patient_id")),
                        "recipient_id": str(appointment.get("patient_id")),
                        "event_type": "appointment_cancelled",
                        "subject": "Appointment Cancelled",
                        "body": f"Your appointment on {local_display} has been cancelled. Cancellation recorded.",
                        "channel": "in_app",
                        "status": "queued",
                        "created_at": now_iso,
                    },
                )

            # 6. Sync linked support ticket if provided
            if ticket_id:
                local_display = format_clinic_datetime(starts_at_dt, tz_name=clinic_timezone)
                await _sync_ticket_after_action(
                    db,
                    tenant_id=tenant_str,
                    ticket_id=ticket_id,
                    actor_id=actor_id,
                    action="appointment_cancelled",
                    details=f"Appointment {canonical_apt_id} ({local_display}) cancelled (Reason: {reason_text})",
                    now=now,
                    rollback_state=rollback_state,
                    session=session,
                )

            # 7. Comprehensive Audit Trail
            if _can_use_collection(db, "audit_logs"):
                await insert_tracked(
                    "audit_logs",
                    {
                        "id": str(uuid4()),
                        "tenant_id": tenant_str,
                        "actor_id": actor_id,
                        "actor_role": actor_role,
                        "action": audit_action,
                        "target_id": canonical_apt_id,
                        "metadata": {
                            "support_agent_id": actor_id if actor_role_norm in SUPPORT_ROLES else None,
                            "ticket_id": ticket_id,
                            "original_slot": {
                                "slot_id": old_slot_id,
                                "starts_at": starts_at_dt.isoformat(),
                                "ends_at": ends_at_dt.isoformat(),
                            },
                            "replacement_slot": None,
                            "reason": reason_text,
                            "policy_override": can_override,
                            "idempotency_key": idempotency_key,
                            "timestamp": now_iso,
                        },
                        "created_at": now,
                    },
                )

        except Exception:
            if session is None:
                for _, rel_snap in released_slot_snapshots:
                    await _restore_document(db["doctor_availability"], rel_snap)
                await _restore_document(db["appointments"], orig_apt_snapshot)
                for document in payout_snapshots:
                    await _restore_document(db["doctor_payout_ledger"], document)
                for collection_name, documents in rollback_state.items():
                    if collection_name == "support_tickets":
                        for document in documents:
                            await _restore_document(db[collection_name], document)
                    else:
                        for document in documents:
                            await _delete_inserted(db[collection_name], document)
                for collection_name, documents in inserted_records.items():
                    for document in documents:
                        await _delete_inserted(db[collection_name], document)
            raise

        return {
            "appointment_id": canonical_apt_id,
            "doctor_id": doctor_id,
            "patient_id": str(appointment.get("patient_id") or ""),
            "starts_at": starts_at_dt,
            "ends_at": ends_at_dt,
            "status": "cancelled",
            "payment_status": preserved_payment_status,
            "released_slot_id": old_slot_id,
            "clinic_timezone": clinic_timezone,
            "appointment": appointment,
        }

    return await _run_with_rollback(db, client, _execute)


async def reschedule_with_payment_transfer(
    db: Any,
    *,
    client: Any = None,
    tenant_id: str,
    appointment_id: str,
    actor_id: str,
    actor_role: str,
    slot_id: str | None = None,
    starts_at: datetime | str | None = None,
    alternate_doctor_id: str | None = None,
    patient_consent_alternate_doctor: bool = False,
    reason: str = "Missed consultation reschedule",
    idempotency_key: str | None = None,
    patient_identity_ids: list[str] | None = None,
    override_policy: bool = False,
    ticket_id: str | None = None,
) -> dict[str, Any]:
    """Create a linked replacement appointment and transfer eligible payment atomically.

    Prevents:
    - Double charging on free reschedules
    - Simultaneous refund + reschedule via payment_entitlements unique lock
    - Bypassing chain-wide free reschedule limits across A -> B -> C
    - Unconsented alternate-doctor reassignment
    - Silently deleting or mutating the original appointment history
    """
    tenant_str = str(tenant_id)
    now = datetime.now(UTC)
    now_iso = now.isoformat()
    key = (idempotency_key or "").strip() or None

    async def _execute(session: Any) -> dict[str, Any]:
        # Idempotency check: return existing replacement if key already processed
        if key and _can_use_collection(db, "appointments"):
            existing_rep = await _find_one(
                db["appointments"],
                {"tenant_id": tenant_str, "reschedule_idempotency_key": key},
                session=session,
            )
            if existing_rep:
                return {
                    "original_appointment_id": str(existing_rep.get("rescheduled_from_appointment_id") or appointment_id),
                    "replacement_appointment_id": str(existing_rep["id"]),
                    "reschedule_chain_id": str(existing_rep.get("reschedule_chain_id") or ""),
                    "doctor_id": str(existing_rep.get("doctor_id") or ""),
                    "starts_at": existing_rep.get("starts_at"),
                    "ends_at": existing_rep.get("ends_at"),
                    "status": str(existing_rep.get("status") or "confirmed"),
                    "payment_transferred_paise": int(existing_rep.get("transferred_amount_paise") or 0),
                    "fee_difference_paise": int(existing_rep.get("fee_difference_paise") or 0),
                    "free_reschedule_used_count": int(existing_rep.get("free_reschedule_used_count") or 0),
                    "idempotent_replay": True,
                }

        appointment = await _find_one(
            db["appointments"],
            {"tenant_id": tenant_str, "$or": [{"id": str(appointment_id)}, {"_id": str(appointment_id)}]},
            session=session,
        )
        if not appointment:
            raise HTTPException(404, "Appointment not found")

        await _validate_actor_and_patient(
            db,
            tenant_id=tenant_str,
            clinic_id=None,
            actor_id=actor_id,
            actor_role=actor_role,
            appointment=appointment,
            patient_identity_ids=patient_identity_ids,
            ticket_id=ticket_id,
            session=session,
        )

        orig_id = str(appointment.get("id") or appointment.get("_id") or appointment_id)
        cur_status = str(appointment.get("status") or "").lower()
        if cur_status in {"completed", "cancelled", "expired"}:
            raise HTTPException(409, f"Cannot reschedule appointment in status '{cur_status}'")
        if appointment.get("replaced_by_appointment_id") or appointment.get("payment_transferred_to_appointment_id"):
            raise HTTPException(409, "This appointment has already been rescheduled to a replacement booking")

        # Resolve versioned policy pinned to the original appointment
        from teleconsult.services.refund_policy import (
            build_policy_snapshot,
            get_policy_for_appointment,
        )
        policy = await get_policy_for_appointment(db, tenant_str, appointment, session=session)
        rules = policy.get("rules") or {}
        free_limit = int(rules.get("free_reschedule_limit_per_chain", 1))
        used_count = max(
            int(appointment.get("free_reschedule_used_count") or 0),
            int(appointment.get("reschedule_count") or 0),
        )
        actor_role_norm = str(actor_role or "").lower()
        can_override = override_policy and actor_role_norm in (SUPPORT_ROLES | ADMIN_ROLES)

        # Enforce eligibility by status
        missed_allowed = {
            "doctor_no_show": bool(rules.get("doctor_no_show_allow_free_reschedule", True)),
            "technical_failure": bool(rules.get("technical_failure_allow_free_reschedule", True)),
            "not_conducted": bool(rules.get("not_conducted_allow_free_reschedule", True)),
            "patient_no_show": bool(rules.get("patient_no_show_allow_reschedule", False)),
        }
        is_missed_reschedule = cur_status in missed_allowed
        if is_missed_reschedule:
            if not missed_allowed[cur_status] and not can_override:
                raise HTTPException(409, f"Policy does not allow free rescheduling for '{cur_status}'")
        else:
            # Standard pre-start reschedule check
            starts_dt, _ = appointment_times(appointment)
            min_hours = int(rules.get("reschedule_min_hours_before_start", 2))
            if starts_dt - now < timedelta(hours=min_hours) and not can_override:
                raise HTTPException(409, f"Rescheduling requires at least {min_hours} hours notice before start")

        if used_count >= free_limit and not can_override:
            raise HTTPException(
                409,
                f"Chain-wide free reschedule limit ({free_limit}) has already been used for this booking",
            )

        # Alternate doctor requires explicit patient consent
        orig_doctor_id = str(appointment.get("doctor_id") or "")
        target_doctor_id = orig_doctor_id
        if alternate_doctor_id and str(alternate_doctor_id) != orig_doctor_id:
            if not bool(rules.get("allow_alternate_doctor_reschedule", True)):
                raise HTTPException(409, "Alternate doctor rescheduling is disabled by policy")
            if not patient_consent_alternate_doctor:
                raise HTTPException(422, "Explicit patient consent is required to reschedule with an alternate doctor")
            target_doctor_id = str(alternate_doctor_id)

        # Check payment & acquire durable mutual-exclusion lock against refund
        linked_payment = None
        transferred_paise = 0
        if _can_use_collection(db, "payments"):
            linked_payment = await _find_one(
                db["payments"],
                {"tenant_id": tenant_str, "appointment_id": orig_id},
                session=session,
            )
            if not linked_payment and appointment.get("transferred_payment_id"):
                linked_payment = await _find_one(
                    db["payments"],
                    {"tenant_id": tenant_str, "id": str(appointment["transferred_payment_id"])},
                    session=session,
                )
        if linked_payment:
            pay_id = str(linked_payment.get("id") or "")
            pay_status = str(linked_payment.get("status") or "").lower()
            ref_status = str(linked_payment.get("refund_status") or "").lower()
            if (
                pay_status == "refunded"
                or int(linked_payment.get("refund_reserved_paise") or 0) > 0
                or ref_status in {"requested", "under review", "pending approval", "approved", "processing", "processed", "refunded"}
            ):
                raise HTTPException(409, "Cannot reschedule: a refund is already active or completed for this payment")
            if linked_payment.get("transferred_to_appointment_id"):
                raise HTTPException(409, "This payment has already been transferred to another appointment")
            captured_paise = int(linked_payment.get("amount_paise") or linked_payment.get("amount") or 0)
            already_refunded = int(linked_payment.get("refunded_amount_paise") or 0)
            transferred_paise = max(0, captured_paise - already_refunded)

        # Resolve clinic timezone & target slot
        clinic_settings = await _find_one(db["clinic_settings"], {"tenant_id": tenant_str}, session=session) if _can_use_collection(db, "clinic_settings") else None
        clinic_tz = (clinic_settings or {}).get("timezone") or DEFAULT_CLINIC_TIMEZONE
        clinic_zone = get_safe_timezone(clinic_tz)

        matching_slot = None
        if slot_id and _can_use_collection(db, "doctor_availability"):
            matching_slot = await _find_one(
                db["doctor_availability"],
                {"tenant_id": tenant_str, "$or": [{"id": str(slot_id)}, {"_id": str(slot_id)}]},
                session=session,
            )
            if not matching_slot or str(matching_slot.get("status") or "").lower() != "available":
                raise HTTPException(409, "Selected replacement slot is not available")
            if str(matching_slot.get("doctor_id") or "") != target_doctor_id:
                raise HTTPException(409, "Selected slot does not belong to the chosen doctor")
            new_starts_utc = to_utc_datetime(matching_slot["starts_at"], default_tz=clinic_zone)
            new_ends_utc = to_utc_datetime(matching_slot["ends_at"], default_tz=clinic_zone) if matching_slot.get("ends_at") else new_starts_utc + timedelta(minutes=30)
        elif starts_at is not None:
            new_starts_utc = to_utc_datetime(starts_at, default_tz=clinic_zone)
            dur = int(appointment.get("duration_minutes") or 30)
            new_ends_utc = new_starts_utc + timedelta(minutes=dur)
        else:
            raise HTTPException(422, "A replacement slot_id or starts_at timestamp is required")

        if new_starts_utc <= now:
            raise HTTPException(422, "Replacement consultation time must be in the future")

        # Determine fee difference if switching doctor
        new_fee_paise = transferred_paise
        fee_difference_paise = 0
        if target_doctor_id != orig_doctor_id and _can_use_collection(db, "doctors"):
            alt_doc = await _find_one(
                db["doctors"],
                {"tenant_id": tenant_str, "id": target_doctor_id},
                session=session,
            )
            if not alt_doc or alt_doc.get("active") is False or str(alt_doc.get("approval_status") or "").lower() != "approved":
                raise HTTPException(409, "Selected alternate doctor is not available for consultation")
            alt_fee = int(alt_doc.get("fee_paise") or 0)
            plat_fee = int((linked_payment or {}).get("platform_fee_paise") or appointment.get("platform_fee_paise") or 0)
            new_fee_paise = alt_fee + plat_fee if alt_fee > 0 else transferred_paise
            fee_difference_paise = new_fee_paise - transferred_paise

        rep_id = f"apt-{secrets.token_hex(6)}"
        chain_id = str(appointment.get("reschedule_chain_id") or f"chain-{orig_id}")

        # Acquire durable payment entitlement lock preventing concurrent refund!
        if linked_payment and _can_use_collection(db, "payment_entitlements"):
            pay_id = str(linked_payment.get("id") or "")
            existing_lock = await _find_one(
                db["payment_entitlements"],
                {"tenant_id": tenant_str, "payment_id": pay_id, "active_lock": True},
                session=session,
            )
            if existing_lock:
                raise HTTPException(
                    409,
                    f"Payment is locked for {existing_lock.get('lock_type', 'another operation')}; reschedule blocked",
                )
            try:
                await _insert_one(
                    db["payment_entitlements"],
                    {
                        "id": f"pent-{uuid4().hex[:12]}",
                        "tenant_id": tenant_str,
                        "payment_id": pay_id,
                        "appointment_id": orig_id,
                        "lock_type": "reschedule_transfer",
                        "reference_id": rep_id,
                        "active_lock": True,
                        "created_at": now_iso,
                        "updated_at": now_iso,
                    },
                    session=session,
                )
            except DuplicateKeyError:
                raise HTTPException(409, "Concurrent refund or reschedule prevented") from None

        # Reserve replacement slot atomically if configured
        if matching_slot and _can_use_collection(db, "doctor_availability"):
            slot_filter = {"_id": matching_slot["_id"]} if "_id" in matching_slot else {"tenant_id": tenant_str, "id": str(matching_slot["id"])}
            reserved = await _find_one_and_update(
                db["doctor_availability"],
                {**slot_filter, "status": "available"},
                {"$set": {"status": "booked", "booked": True, "is_booked": True, "reservation_id": rep_id}},
                session=session,
                return_document=ReturnDocument.AFTER,
            )
            if not reserved:
                raise HTTPException(409, "Selected replacement slot is no longer available")

        # Mark original appointment preserved & linked to replacement
        rep_status = "pending_payment" if fee_difference_paise > 0 else "confirmed"
        rep_payment_status = "pending_payment" if fee_difference_paise > 0 else "captured"
        await _update_one(
            db["appointments"],
            {"tenant_id": tenant_str, "id": orig_id, "status": cur_status},
            {
                "$set": {
                    "status": "rescheduled",
                    "resolution_status": "resolved",
                    "resolved_at": now_iso,
                    "reschedule_chain_id": chain_id,
                    "replaced_by_appointment_id": rep_id,
                    "payment_transferred_to_appointment_id": rep_id,
                    "rescheduled_by": actor_id,
                    "rescheduled_at": now_iso,
                    "reschedule_reason": reason,
                    "updated_at": now_iso,
                }
            },
            session=session,
        )

        # Update payment transfer metadata (NO double charge, single entitlement)
        if linked_payment:
            await _update_one(
                db["payments"],
                {"tenant_id": tenant_str, "id": str(linked_payment["id"])},
                {
                    "$set": {
                        "transferred_to_appointment_id": rep_id,
                        "transferred_from_appointment_id": orig_id,
                        "transferred_at": now_iso,
                    }
                },
                session=session,
            )

        # Create linked replacement appointment
        dur_min = max(15, int((new_ends_utc - new_starts_utc).total_seconds() // 60))
        rep_doc = {
            "id": rep_id,
            "tenant_id": tenant_str,
            "clinic_id": appointment.get("clinic_id"),
            "patient_id": str(appointment.get("patient_id") or ""),
            "doctor_id": target_doctor_id,
            "slot_id": str(matching_slot["id"]) if matching_slot and matching_slot.get("id") else None,
            "starts_at": new_starts_utc.isoformat(),
            "ends_at": new_ends_utc.isoformat(),
            "duration_minutes": dur_min,
            "status": rep_status,
            "payment_status": rep_payment_status,
            "resolution_status": "none",
            "type": appointment.get("type") or appointment.get("appointment_type") or "Consultation",
            "visit_format": appointment.get("visit_format") or "Video consultation",
            "base_fee_paise": appointment.get("base_fee_paise"),
            "platform_fee_paise": appointment.get("platform_fee_paise"),
            "total_payable_paise": new_fee_paise,
            "fee_paise": new_fee_paise,
            "currency": str(appointment.get("currency") or "INR"),
            "reschedule_chain_id": chain_id,
            "rescheduled_from_appointment_id": orig_id,
            "payment_transferred_from_appointment_id": orig_id,
            "transferred_payment_id": str(linked_payment["id"]) if linked_payment else None,
            "transferred_amount_paise": transferred_paise,
            "fee_difference_paise": fee_difference_paise,
            "free_reschedule_used_count": used_count + 1,
            "reschedule_count": used_count + 1,
            "refund_policy_version": int(policy.get("version") or 1),
            "refund_policy_snapshot": build_policy_snapshot(policy),
            "alternate_doctor_consented": bool(patient_consent_alternate_doctor) if target_doctor_id != orig_doctor_id else None,
            "reschedule_idempotency_key": key,
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        await _insert_one(db["appointments"], rep_doc, session=session)

        # Reverse payout ledger entry on origin so revenue is recognized AT MOST ONCE on replacement completion
        if _can_use_collection(db, "doctor_payout_ledger"):
            await sync_payout_ledger_reversal(
                db,
                tenant_str,
                appointment_id=orig_id,
                reason=f"Payment transferred to replacement appointment {rep_id}",
                reversal_status="transferred",
                session=session,
            )

        if _can_use_collection(db, "audit_logs"):
            await _insert_one(
                db["audit_logs"],
                {
                    "id": str(uuid4()),
                    "tenant_id": tenant_str,
                    "actor_id": actor_id,
                    "actor_role": actor_role,
                    "action": "appointment.rescheduled_with_transfer",
                    "resource_type": "appointment",
                    "resource_id": orig_id,
                    "target_id": rep_id,
                    "metadata": {
                        "reschedule_chain_id": chain_id,
                        "original_appointment_id": orig_id,
                        "replacement_appointment_id": rep_id,
                        "transferred_amount_paise": transferred_paise,
                        "fee_difference_paise": fee_difference_paise,
                        "alternate_doctor": target_doctor_id != orig_doctor_id,
                        "free_reschedule_used_count": used_count + 1,
                        "reason": reason,
                    },
                    "created_at": now_iso,
                },
                session=session,
            )

        return {
            "original_appointment_id": orig_id,
            "replacement_appointment_id": rep_id,
            "reschedule_chain_id": chain_id,
            "doctor_id": target_doctor_id,
            "starts_at": new_starts_utc.isoformat(),
            "ends_at": new_ends_utc.isoformat(),
            "status": rep_status,
            "payment_transferred_paise": transferred_paise,
            "fee_difference_paise": fee_difference_paise,
            "free_reschedule_used_count": used_count + 1,
            "idempotent_replay": False,
        }

    return await _run_with_rollback(db, client, _execute)

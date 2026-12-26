"""Refund authorization, provider submission, and webhook reconciliation."""
from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, OperationFailure

from teleconsult.config.settings import get_settings
from teleconsult.modules.patient_portal.appointment_access import appointment_times
from teleconsult.services.payout_ledger import sync_payout_ledger_reversal
from teleconsult.services.refund_calculator import REASON_CODES, calculate_refund
from teleconsult.services.refund_policy import get_policy_for_appointment

REQUESTED = "Requested"
UNDER_REVIEW = "Under Review"
PENDING = "Pending Approval"
APPROVED = "Approved"
REJECTED = "Rejected"
PROCESSING = "Processing"
PROCESSED = "Processed"
FAILED = "Failed"

PROCESSED_STATUSES = frozenset({PROCESSED, "refunded", "confirmed", "processed", "settled"})
RESERVED_STATUSES = frozenset({
    REQUESTED,
    UNDER_REVIEW,
    PENDING,
    APPROVED,
    PROCESSING,
    "requested",
    "under_review",
    "pending_approval",
    "refund_pending",
    "processing",
})
CAPTURED_PAYMENT_STATUSES = frozenset({"captured"})


def _can_use_collection(db: Any, name: str) -> bool:
    if isinstance(db, dict):
        return name in db
    return True


async def _acquire_payment_entitlement_lock(
    db: Any,
    *,
    tenant_id: str,
    payment_id: str,
    appointment_id: str,
    lock_type: str,
    reference_id: str,
    session: Any = None,
) -> None:
    """Durable mutual-exclusion lock between refund allocation and reschedule transfer.

    Multiple partial refunds on the same payment share a single 'refund' lock
    (tracked via `reference_ids`) while optimistic balance checks enforce the
    captured ceiling. Any simultaneous 'refund' vs 'reschedule' or duplicate
    'reschedule' is strictly blocked at the database level.
    """
    if not _can_use_collection(db, "payment_entitlements"):
        return
    now_iso = datetime.now(UTC).isoformat()
    col = db["payment_entitlements"]
    existing = await col.find_one(
        {"tenant_id": tenant_id, "payment_id": payment_id, "active_lock": True},
        session=session,
    )
    if existing:
        existing_type = str(existing.get("lock_type") or "")
        if existing_type == "refund" and lock_type == "refund":
            # Share the active refund lock across valid partial refunds on this payment
            await col.update_one(
                {"tenant_id": tenant_id, "payment_id": payment_id, "active_lock": True, "lock_type": "refund"},
                {"$addToSet": {"reference_ids": str(reference_id)}, "$set": {"updated_at": now_iso}},
                session=session,
            )
            return
        if str(existing.get("reference_id") or "") == str(reference_id) and existing_type == lock_type:
            return
        raise HTTPException(
            409,
            f"Payment is currently locked for {existing_type or 'another operation'}; concurrent refund/reschedule prevented",
        )
    doc = {
        "id": f"pent-{uuid4().hex[:12]}",
        "tenant_id": tenant_id,
        "payment_id": payment_id,
        "appointment_id": appointment_id,
        "lock_type": lock_type,
        "reference_id": reference_id,
        "reference_ids": [str(reference_id)],
        "active_lock": True,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    try:
        await col.insert_one(doc, session=session)
    except DuplicateKeyError:
        if lock_type == "refund":
            existing_after = await col.find_one(
                {"tenant_id": tenant_id, "payment_id": payment_id, "active_lock": True, "lock_type": "refund"},
                session=session,
            )
            if existing_after:
                await col.update_one(
                    {"tenant_id": tenant_id, "payment_id": payment_id, "active_lock": True, "lock_type": "refund"},
                    {"$addToSet": {"reference_ids": str(reference_id)}, "$set": {"updated_at": now_iso}},
                    session=session,
                )
                return
        raise HTTPException(
            409,
            "Payment is concurrently locked by another refund or reschedule operation",
        ) from None


async def _release_payment_entitlement_lock(
    db: Any,
    *,
    tenant_id: str,
    payment_id: str,
    reference_id: str,
    session: Any = None,
) -> None:
    if not _can_use_collection(db, "payment_entitlements"):
        return
    col = db["payment_entitlements"]
    existing = await col.find_one(
        {"tenant_id": tenant_id, "payment_id": payment_id, "active_lock": True},
        session=session,
    )
    if not existing:
        return
    now_iso = datetime.now(UTC).isoformat()
    refs = {str(r) for r in (existing.get("reference_ids") or [])}
    if existing.get("reference_id"):
        refs.add(str(existing["reference_id"]))
    refs.discard(str(reference_id))
    if refs:
        await col.update_one(
            {"_id": existing["_id"]} if "_id" in existing else {"tenant_id": tenant_id, "payment_id": payment_id, "active_lock": True},
            {"$set": {"reference_ids": sorted(refs), "reference_id": sorted(refs)[0], "updated_at": now_iso}},
            session=session,
        )
    else:
        await col.update_one(
            {"_id": existing["_id"]} if "_id" in existing else {"tenant_id": tenant_id, "payment_id": payment_id, "active_lock": True},
            {"$set": {"active_lock": False, "reference_ids": [], "released_at": now_iso, "updated_at": now_iso}},
            session=session,
        )


def _provider_payment_id(payment: Mapping[str, Any]) -> str:
    provider_id = str(
        payment.get("provider_transaction_id")
        or payment.get("razorpay_payment_id")
        or ""
    ).strip()
    if not provider_id or provider_id.startswith(("tx_pending", "pay_synth_")) or provider_id == "TXN-VERIFIED":
        raise HTTPException(409, "Payment has no verified Razorpay transaction reference")
    return provider_id


def calculate_remaining_refundable_paise(
    payment: Mapping[str, Any],
    refunds: list[Mapping[str, Any]],
) -> int:
    """Return captured balance minus processed refunds and in-flight reservations."""
    captured = payment.get("amount_paise")
    if not isinstance(captured, int) or isinstance(captured, bool) or captured <= 0:
        return 0

    processed_from_requests = sum(
        int(item.get("amount_paise") or 0)
        for item in refunds
        if item.get("status") in PROCESSED_STATUSES
    )
    reserved_from_requests = sum(
        int(item.get("amount_paise") or 0)
        for item in refunds
        if item.get("status") in RESERVED_STATUSES
    )
    processed = max(int(payment.get("refunded_amount_paise") or 0), processed_from_requests)
    reserved = max(int(payment.get("refund_reserved_paise") or 0), reserved_from_requests)
    return max(0, captured - processed - reserved)


async def _to_list(collection: Any, query: dict[str, Any], session: Any) -> list[dict[str, Any]]:
    cursor = collection.find(query, session=session)
    if hasattr(cursor, "to_list"):
        return await cursor.to_list(10000)
    return [document async for document in cursor]


async def _active_refund_status(
    db: Any,
    session: Any,
    *,
    tenant_id: str,
    payment_id: str,
    fallback: str,
) -> str:
    active = await _to_list(
        db["refunds"],
        {
            "tenant_id": tenant_id,
            "payment_id": payment_id,
            "status": {"$in": list(RESERVED_STATUSES)},
        },
        session,
    )
    if not active:
        return fallback
    rank = {
        "pending approval": 1,
        "pending_approval": 1,
        "refund_pending": 1,
        "approved": 2,
        "processing": 3,
    }
    return max(
        (str(item.get("status") or "") for item in active),
        key=lambda status: rank.get(status.lower(), 0),
    )


async def _refund_transaction(
    client: Any,
    operation: Callable[[Any], Awaitable[Any]],
    *,
    max_attempts: int = 5,
) -> Any:
    if client is None or not hasattr(client, "start_session"):
        raise HTTPException(503, "Refund workflow requires MongoDB transaction support")
    last_err: OperationFailure | None = None
    for attempt in range(max_attempts):
        try:
            async with client.start_session() as session:
                async with await session.start_transaction():
                    return await operation(session)
        except OperationFailure as exc:
            is_transient = exc.has_error_label("TransientTransactionError") or exc.code == 112
            if not is_transient or attempt >= max_attempts - 1:
                raise
            last_err = exc
            await asyncio.sleep(0.05 * (attempt + 1) + random.uniform(0.0, 0.05))  # noqa: S311
    if last_err is not None:  # pragma: no cover
        raise last_err
    raise RuntimeError("Transaction retry exhausted")


def _infer_reason_code(appointment: Mapping[str, Any], explicit_reason_code: str | None = None) -> str:
    if explicit_reason_code:
        code = str(explicit_reason_code).strip().lower()
        if code in REASON_CODES:
            return code
        raise HTTPException(422, f"Unsupported refund reason code: {explicit_reason_code}")
    apt_status = str(appointment.get("status") or "").strip().lower()
    if apt_status in {"doctor_no_show", "technical_failure", "not_conducted", "patient_no_show"}:
        return apt_status
    if apt_status == "cancelled":
        return "doctor_cancelled" if str(appointment.get("cancelled_by_role") or "").lower() == "doctor" else "patient_cancelled"
    return "patient_cancelled"


async def _eligible_limit(
    db: Any,
    tenant_id: str,
    payment: dict[str, Any],
    session: Any,
    *,
    reason_code: str | None = None,
    allow_exception: bool = False,
) -> tuple[int, list[dict[str, Any]]]:
    if payment.get("status") not in CAPTURED_PAYMENT_STATUSES:
        raise HTTPException(409, "Only captured payments are eligible for refund")
    if not payment.get("verified_at"):
        raise HTTPException(409, "Payment capture has not been verified")
    if str(payment.get("currency") or "INR").upper() != "INR":
        raise HTTPException(409, "Refund requests are only supported for verified INR payments")
    _provider_payment_id(payment)

    appointment = await db["appointments"].find_one(
        {"tenant_id": tenant_id, "id": str(payment.get("appointment_id") or "")},
        session=session,
    )
    if not appointment:
        raise HTTPException(409, "Payment is not linked to an appointment in this tenant")
    if appointment.get("payment_transferred_to_appointment_id") or payment.get("transferred_to_appointment_id"):
        raise HTTPException(409, "This payment has already been transferred to a replacement appointment")

    apt_status = str(appointment.get("status") or "").lower()
    resolved_reason = _infer_reason_code(appointment, reason_code)
    if apt_status == "completed" and resolved_reason not in {"exception_refund", "duplicate_payment"}:
        raise HTTPException(409, "Completed or missed appointments are not eligible for refund")
    if apt_status == "no_show" and resolved_reason not in {"exception_refund", "doctor_no_show", "technical_failure", "patient_no_show"}:
        raise HTTPException(409, "Completed or missed appointments are not eligible for refund")

    try:
        appointment_times(appointment)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "Appointment time is invalid; refund eligibility cannot be calculated") from exc

    refunds = await _to_list(
        db["refunds"],
        {"tenant_id": tenant_id, "payment_id": str(payment.get("id"))},
        session,
    )
    remaining = calculate_remaining_refundable_paise(payment, refunds)
    if remaining <= 0:
        raise HTTPException(409, "No refundable balance remains for this payment")

    if allow_exception and resolved_reason == "exception_refund":
        return remaining, refunds

    # Enforce versioned database-backed policy calculator
    policy = await get_policy_for_appointment(db, tenant_id, appointment, session=session)
    calc = calculate_refund(
        payment=payment,
        appointment=appointment,
        policy=policy,
        reason_code=resolved_reason,
        remaining_refundable_paise=remaining,
        already_refunded_paise=int(payment.get("refunded_amount_paise") or 0),
        reserved_refund_paise=int(payment.get("refund_reserved_paise") or 0),
        free_reschedule_used_count=int(appointment.get("free_reschedule_used_count") or 0),
    )
    if not calc["eligible"] or int(calc["refundable_amount_paise"]) <= 0:
        if resolved_reason == "patient_cancelled":
            raise HTTPException(409, "The existing cancellation refund deadline has passed")
        raise HTTPException(409, calc.get("explanation") or "Payment is not eligible for refund under the active policy")
    return int(calc["refundable_amount_paise"]), refunds


async def quote_refund(
    db: Any,
    *,
    tenant_id: str,
    payment_id: str,
    reason_code: str | None = None,
    requested_amount_paise: int | None = None,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """Read-only authoritative refund quotation backed by versioned DB policy."""
    query: dict[str, Any] = {"tenant_id": str(tenant_id), "id": str(payment_id)}
    if patient_id:
        query["patient_id"] = str(patient_id)
    payment = await db["payments"].find_one(query)
    if not payment:
        raise HTTPException(404, "Payment record not found")

    apt_id = str(payment.get("appointment_id") or "")
    appointment = await db["appointments"].find_one({"tenant_id": str(tenant_id), "id": apt_id})
    if not appointment:
        raise HTTPException(404, "Linked appointment not found")

    refunds = await _to_list(
        db["refunds"],
        {"tenant_id": str(tenant_id), "payment_id": str(payment.get("id"))},
        None,
    )
    remaining = calculate_remaining_refundable_paise(payment, refunds)
    processed = max(
        int(payment.get("refunded_amount_paise") or 0),
        sum(int(item.get("amount_paise") or 0) for item in refunds if item.get("status") in PROCESSED_STATUSES),
    )
    reserved = max(
        int(payment.get("refund_reserved_paise") or 0),
        sum(int(item.get("amount_paise") or 0) for item in refunds if item.get("status") in RESERVED_STATUSES),
    )
    resolved_reason = _infer_reason_code(appointment, reason_code)
    policy = await get_policy_for_appointment(db, str(tenant_id), appointment)
    quote = calculate_refund(
        payment=payment,
        appointment=appointment,
        policy=policy,
        reason_code=resolved_reason,
        remaining_refundable_paise=remaining,
        already_refunded_paise=processed,
        reserved_refund_paise=reserved,
        requested_amount_paise=requested_amount_paise,
        free_reschedule_used_count=int(appointment.get("free_reschedule_used_count") or 0),
    )
    quote["payment_id"] = str(payment.get("id"))
    quote["appointment_id"] = apt_id
    quote["appointment_status"] = str(appointment.get("status") or "")
    quote["resolution_status"] = str(appointment.get("resolution_status") or "none")
    return quote


def _audit_document(
    *,
    tenant_id: str,
    actor_id: str,
    action: str,
    refund: Mapping[str, Any],
    reason: str,
    now: datetime,
) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "tenant_id": tenant_id,
        "actor_id": actor_id,
        "action": action,
        "resource_type": "refund",
        "resource_id": str(refund.get("id")),
        "target_id": str(refund.get("payment_id")),
        "metadata": {
            "reason": reason,
            "status": refund.get("status"),
            "amount_paise": refund.get("amount_paise"),
            "requester_id": refund.get("requester_id"),
            "approver_id": refund.get("approver_id"),
            "provider_refund_id": refund.get("provider_refund_id"),
        },
        "created_at": now.isoformat(),
    }


def _notification_document(
    *,
    tenant_id: str,
    patient_id: str,
    refund_id: str,
    status_text: str,
    amount_paise: int,
    now: datetime,
) -> dict[str, Any]:
    slug = status_text.lower().replace(" ", "_")
    return {
        "id": str(uuid4()),
        "tenant_id": tenant_id,
        "recipient_id": patient_id,
        "patient_id": patient_id,
        "dedup_key": f"refund:{refund_id}:{slug}",
        "event_type": f"refund_{slug}",
        "subject": f"Refund update: {status_text}",
        "body": f"Refund request {refund_id} for ₹{amount_paise / 100:.2f} is {status_text.lower()}.",
        "channel": "in_app",
        "status": "queued",
        "read_at": None,
        "created_at": now.isoformat(),
    }


async def create_refund_request(
    db: Any,
    client: Any,
    *,
    tenant_id: str,
    payment_id: str,
    requester_id: str,
    requester_role: str,
    reason: str,
    idempotency_key: str,
    amount_paise: int | None = None,
    clinic_id: str | None = None,
) -> dict[str, Any]:
    reason = reason.strip()
    key = idempotency_key.strip()
    if len(reason) < 3 or len(key) < 8 or len(key) > 160:
        raise HTTPException(422, "A valid reason and Idempotency-Key are required")

    async def create(session: Any) -> dict[str, Any]:
        existing = await db["refunds"].find_one(
            {"tenant_id": tenant_id, "idempotency_key": key},
            session=session,
        )
        if existing:
            if (
                str(existing.get("payment_id")) != payment_id
                or str(existing.get("requester_id")) != requester_id
                or (amount_paise is not None and int(existing.get("amount_paise") or 0) != amount_paise)
            ):
                raise HTTPException(409, "Idempotency-Key was already used for a different refund request")
            return existing

        payment = await db["payments"].find_one(
            {"tenant_id": tenant_id, "id": payment_id},
            session=session,
        )
        if not payment:
            raise HTTPException(404, "Payment record not found")
        if clinic_id and payment.get("clinic_id") and str(payment["clinic_id"]) != clinic_id:
            raise HTTPException(404, "Payment record not found")

        eligible_paise, refunds = await _eligible_limit(db, tenant_id, payment, session)
        requested_paise = eligible_paise if amount_paise is None else amount_paise
        if requested_paise <= 0 or requested_paise > eligible_paise:
            raise HTTPException(409, "Requested amount exceeds the eligible refundable balance")

        processed_from_requests = sum(
            int(item.get("amount_paise") or 0)
            for item in refunds
            if item.get("status") in PROCESSED_STATUSES
        )
        reserved_from_requests = sum(
            int(item.get("amount_paise") or 0)
            for item in refunds
            if item.get("status") in RESERVED_STATUSES
        )
        refunded = max(int(payment.get("refunded_amount_paise") or 0), processed_from_requests)
        reserved = max(int(payment.get("refund_reserved_paise") or 0), reserved_from_requests)
        now = datetime.now(UTC)
        refund = {
            "id": str(uuid4()),
            "tenant_id": tenant_id,
            "payment_id": payment_id,
            "appointment_id": str(payment["appointment_id"]),
            "patient_id": str(payment.get("patient_id") or ""),
            "clinic_id": str(payment.get("clinic_id") or clinic_id or ""),
            "amount_paise": requested_paise,
            "currency": "INR",
            "status": PENDING,
            "reason": reason,
            "requester_id": requester_id,
            "requester_role": requester_role,
            "approver_id": None,
            "approval_history": [{
                "actor_id": requester_id,
                "actor_role": requester_role,
                "action": "requested",
                "reason": reason,
                "created_at": now.isoformat(),
            }],
            "idempotency_key": key,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }

        updated_payment = await db["payments"].find_one_and_update(
            {
                "tenant_id": tenant_id,
                "id": payment_id,
                "status": "captured",
                "refund_reserved_paise": payment.get("refund_reserved_paise"),
                "refunded_amount_paise": payment.get("refunded_amount_paise"),
            },
            {
                "$set": {
                    "refund_reserved_paise": reserved + requested_paise,
                    "refunded_amount_paise": refunded,
                    "refund_status": PENDING,
                }
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        if not updated_payment:
            raise HTTPException(409, "Payment refund balance changed concurrently")

        await _acquire_payment_entitlement_lock(
            db,
            tenant_id=tenant_id,
            payment_id=payment_id,
            appointment_id=str(payment["appointment_id"]),
            lock_type="refund",
            reference_id=refund["id"],
            session=session,
        )
        await db["refunds"].insert_one(refund, session=session)
        await db["appointments"].update_one(
            {"tenant_id": tenant_id, "id": str(payment["appointment_id"])},
            {"$set": {"refund_status": PENDING, "payment_status": "refund_pending_approval", "resolution_status": "refund_requested"}},
            session=session,
        )
        await db["audit_logs"].insert_one(
            _audit_document(
                tenant_id=tenant_id,
                actor_id=requester_id,
                action="payment.refund.requested",
                refund=refund,
                reason=reason,
                now=now,
            ),
            session=session,
        )
        if refund["patient_id"]:
            await db["notifications"].insert_one(
                _notification_document(
                    tenant_id=tenant_id,
                    patient_id=refund["patient_id"],
                    refund_id=refund["id"],
                    status_text=PENDING,
                    amount_paise=requested_paise,
                    now=now,
                ),
                session=session,
            )
        return refund

    try:
        return await _refund_transaction(client, create)
    except DuplicateKeyError:
        existing = await db["refunds"].find_one(
            {"tenant_id": tenant_id, "idempotency_key": key}
        )
        if existing and str(existing.get("payment_id")) == payment_id and str(existing.get("requester_id")) == requester_id:
            return existing
        raise HTTPException(409, "Duplicate refund request prevented") from None
    except OperationFailure as exc:
        if exc.has_error_label("TransientTransactionError") or exc.code in {112, 251}:
            raise HTTPException(409, "Refund balance changed concurrently; retry the request") from exc
        raise


async def start_policy_refund(
    db: Any,
    client: Any,
    *,
    tenant_id: str,
    payment_id: str,
    patient_id: str,
    reason: str,
    idempotency_key: str,
) -> dict[str, Any]:
    """Keep the existing patient-policy refund path, awaiting verified webhook settlement."""
    was_existing = False

    async def create(session: Any) -> dict[str, Any]:
        nonlocal was_existing
        existing = await db["refunds"].find_one(
            {"tenant_id": tenant_id, "idempotency_key": idempotency_key},
            session=session,
        )
        if existing:
            was_existing = True
            if str(existing.get("payment_id")) != payment_id or str(existing.get("requester_id")) != patient_id:
                raise HTTPException(409, "Idempotency-Key was already used for a different refund")
            return existing

        payment = await db["payments"].find_one(
            {"tenant_id": tenant_id, "id": payment_id, "patient_id": patient_id},
            session=session,
        )
        if not payment:
            raise HTTPException(404, "Payment not found")
        refundable, refunds = await _eligible_limit(db, tenant_id, payment, session)

        refunded = max(
            int(payment.get("refunded_amount_paise") or 0),
            sum(int(item.get("amount_paise") or 0) for item in refunds if item.get("status") in PROCESSED_STATUSES),
        )
        reserved = max(
            int(payment.get("refund_reserved_paise") or 0),
            sum(int(item.get("amount_paise") or 0) for item in refunds if item.get("status") in RESERVED_STATUSES),
        )
        now = datetime.now(UTC)
        refund = {
            "id": str(uuid4()),
            "tenant_id": tenant_id,
            "payment_id": payment_id,
            "appointment_id": str(payment.get("appointment_id") or ""),
            "patient_id": patient_id,
            "amount_paise": refundable,
            "currency": "INR",
            "status": PROCESSING,
            "reason": reason,
            "requester_id": patient_id,
            "requester_role": "patient",
            "approval_history": [{
                "actor_id": patient_id,
                "actor_role": "patient",
                "action": "policy_authorized",
                "reason": reason,
                "created_at": now.isoformat(),
            }],
            "idempotency_key": idempotency_key,
            "provider_submission_started_at": now.isoformat(),
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
        updated_payment = await db["payments"].find_one_and_update(
            {
                "tenant_id": tenant_id,
                "id": payment_id,
                "patient_id": patient_id,
                "status": "captured",
                "refund_reserved_paise": payment.get("refund_reserved_paise"),
                "refunded_amount_paise": payment.get("refunded_amount_paise"),
            },
            {
                "$set": {
                    "refund_reserved_paise": reserved + refundable,
                    "refunded_amount_paise": refunded,
                    "refund_status": PROCESSING,
                }
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        if not updated_payment:
            raise HTTPException(409, "Payment refund balance changed concurrently")
        await _acquire_payment_entitlement_lock(
            db,
            tenant_id=tenant_id,
            payment_id=payment_id,
            appointment_id=str(payment.get("appointment_id") or ""),
            lock_type="refund",
            reference_id=refund["id"],
            session=session,
        )
        await db["refunds"].insert_one(refund, session=session)
        if refund["appointment_id"]:
            await db["appointments"].update_one(
                {"tenant_id": tenant_id, "id": refund["appointment_id"]},
                {"$set": {"refund_status": PROCESSING, "payment_status": "refund_processing", "resolution_status": "refund_requested"}},
                session=session,
            )
        await db["audit_logs"].insert_one(
            _audit_document(
                tenant_id=tenant_id,
                actor_id=patient_id,
                action="payment.refund.policy_authorized",
                refund=refund,
                reason=reason,
                now=now,
            ),
            session=session,
        )
        return refund

    try:
        refund = await _refund_transaction(client, create)
    except DuplicateKeyError:
        refund = await db["refunds"].find_one(
            {"tenant_id": tenant_id, "idempotency_key": idempotency_key}
        )
        if not refund:
            raise HTTPException(409, "Duplicate refund request prevented") from None
        was_existing = True
    if was_existing:
        return refund
    return await _submit_to_razorpay(db, client, refund, patient_id)


async def _release_reservation(db: Any, session: Any, refund: dict[str, Any]) -> None:
    payment = await db["payments"].find_one(
        {"tenant_id": refund["tenant_id"], "id": refund["payment_id"]},
        session=session,
    )
    if not payment:
        return
    reserved = max(0, int(payment.get("refund_reserved_paise") or 0) - int(refund["amount_paise"]))
    refund_status = await _active_refund_status(
        db,
        session,
        tenant_id=refund["tenant_id"],
        payment_id=refund["payment_id"],
        fallback=refund["status"],
    )
    await db["payments"].update_one(
        {"tenant_id": refund["tenant_id"], "id": refund["payment_id"]},
        {"$set": {"refund_reserved_paise": reserved, "refund_status": refund_status}},
        session=session,
    )
    await _release_payment_entitlement_lock(
        db,
        tenant_id=refund["tenant_id"],
        payment_id=refund["payment_id"],
        reference_id=refund["id"],
        session=session,
    )
    if refund.get("appointment_id"):
        await db["appointments"].update_one(
            {"tenant_id": refund["tenant_id"], "id": refund["appointment_id"]},
            {
                "$set": {
                    "refund_status": refund_status,
                    "payment_status": "captured",
                }
            },
            session=session,
        )


async def _mark_provider_failure(
    db: Any,
    client: Any,
    refund: dict[str, Any],
    approver_id: str,
    detail: str,
) -> dict[str, Any]:
    async def fail(session: Any) -> dict[str, Any]:
        now = datetime.now(UTC)
        updated = await db["refunds"].find_one_and_update(
            {"tenant_id": refund["tenant_id"], "id": refund["id"], "status": PROCESSING},
            {
                "$set": {
                    "status": FAILED,
                    "provider_error": detail,
                    "updated_at": now.isoformat(),
                },
                "$push": {
                    "approval_history": {
                        "actor_id": approver_id,
                        "actor_role": "provider",
                        "action": "failed",
                        "reason": detail,
                        "created_at": now.isoformat(),
                    }
                },
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        if updated:
            await _release_reservation(db, session, updated)
            await db["audit_logs"].insert_one(
                _audit_document(
                    tenant_id=refund["tenant_id"],
                    actor_id=approver_id,
                    action="payment.refund.failed",
                    refund=updated,
                    reason=detail,
                    now=now,
                ),
                session=session,
            )
            if updated.get("patient_id"):
                await db["notifications"].insert_one(
                    _notification_document(
                        tenant_id=refund["tenant_id"],
                        patient_id=updated["patient_id"],
                        refund_id=refund["id"],
                        status_text=FAILED,
                        amount_paise=int(updated["amount_paise"]),
                        now=now,
                    ),
                    session=session,
                )
            return updated
        current = await db["refunds"].find_one(
            {"tenant_id": refund["tenant_id"], "id": refund["id"]},
            session=session,
        )
        return current or refund

    return await _refund_transaction(client, fail)


async def _submit_to_razorpay(
    db: Any,
    client: Any,
    refund: dict[str, Any],
    actor_id: str,
) -> dict[str, Any]:
    payment = await db["payments"].find_one(
        {"tenant_id": refund["tenant_id"], "id": refund["payment_id"]}
    )
    if not payment:
        await _mark_provider_failure(db, client, refund, actor_id, "Payment record not found")
        raise HTTPException(404, "Payment record not found")
    provider_payment_id = _provider_payment_id(payment)

    from teleconsult.modules.payments.patient_routes import get_razorpay_client

    provider = get_razorpay_client()
    if provider is None:
        await _mark_provider_failure(
            db, client, refund, actor_id, "Razorpay credentials are not configured"
        )
        raise HTTPException(503, "Razorpay credentials are not configured")

    settings = get_settings()
    key_id = settings.razorpay_key_id
    if settings.environment.lower() in {"dev", "local", "test"} and not key_id.startswith("rzp_test_"):
        await _mark_provider_failure(db, client, refund, actor_id, "Razorpay Test Mode credentials are required")
        raise HTTPException(503, "Razorpay Test Mode credentials are required")

    try:
        provider_response = provider.payment.refund(
            provider_payment_id,
            {
                "amount": int(refund["amount_paise"]),
                "notes": {"refund_request_id": str(refund["id"])},
            },
        )
    except Exception as exc:
        status_code = getattr(exc, "status_code", None)
        if isinstance(status_code, int) and 400 <= status_code < 500:
            await _mark_provider_failure(db, client, refund, actor_id, "Razorpay rejected the refund request")
        else:
            await db["refunds"].update_one(
                {"tenant_id": refund["tenant_id"], "id": refund["id"], "status": PROCESSING},
                {
                    "$set": {
                        "provider_error": "Razorpay submission outcome is uncertain; manual reconciliation required",
                        "updated_at": datetime.now(UTC).isoformat(),
                    }
                },
            )
        raise HTTPException(502, "Razorpay refund submission failed or requires reconciliation") from exc

    if not isinstance(provider_response, Mapping) or not provider_response.get("id"):
        await db["refunds"].update_one(
            {"tenant_id": refund["tenant_id"], "id": refund["id"], "status": PROCESSING},
            {
                "$set": {
                    "provider_error": "Razorpay returned no refund reference; manual reconciliation required",
                    "updated_at": datetime.now(UTC).isoformat(),
                }
            },
        )
        raise HTTPException(502, "Razorpay returned no refund reference; reconciliation is required")

    response_amount = provider_response.get("amount")
    response_payment_id = provider_response.get("payment_id")
    if (
        (response_amount is not None and int(response_amount) != int(refund["amount_paise"]))
        or (response_payment_id is not None and str(response_payment_id) != provider_payment_id)
    ):
        await db["refunds"].update_one(
            {"tenant_id": refund["tenant_id"], "id": refund["id"], "status": PROCESSING},
            {
                "$set": {
                    "provider_refund_id": str(provider_response["id"]),
                    "provider_response": {
                        "id": str(provider_response["id"]),
                        "status": str(provider_response.get("status") or ""),
                        "amount": response_amount,
                        "payment_id": response_payment_id,
                    },
                    "provider_error": "Razorpay response did not match the requested payment amount",
                    "updated_at": datetime.now(UTC).isoformat(),
                }
            },
        )
        raise HTTPException(502, "Razorpay response requires manual reconciliation")

    now = datetime.now(UTC)
    await db["refunds"].update_one(
        {"tenant_id": refund["tenant_id"], "id": refund["id"], "status": PROCESSING},
        {
            "$set": {
                "provider_refund_id": str(provider_response["id"]),
                "provider_response": {
                    "id": str(provider_response["id"]),
                    "status": str(provider_response.get("status") or ""),
                    "amount": response_amount,
                    "payment_id": response_payment_id,
                },
                "provider_submitted_at": now.isoformat(),
                "updated_at": now.isoformat(),
            }
        },
    )
    await db["payments"].update_one(
        {"tenant_id": refund["tenant_id"], "id": refund["payment_id"]},
        {"$set": {"refund_status": PROCESSING}},
    )
    if refund.get("appointment_id"):
        await db["appointments"].update_one(
            {"tenant_id": refund["tenant_id"], "id": refund["appointment_id"]},
            {"$set": {"refund_status": PROCESSING, "payment_status": "refund_processing"}},
        )
    current = await db["refunds"].find_one(
        {"tenant_id": refund["tenant_id"], "id": refund["id"]}
    )
    return current or refund


async def decide_refund_request(
    db: Any,
    client: Any,
    *,
    tenant_id: str,
    refund_id: str,
    approver_id: str,
    approver_role: str,
    decision: str,
    reason: str,
) -> dict[str, Any]:
    decision = decision.strip().lower()
    reason = reason.strip()
    if decision not in {"approve", "reject"} or len(reason) < 3:
        raise HTTPException(422, "Decision and mandatory reason are required")

    async def record_decision(session: Any) -> dict[str, Any]:
        refund = await db["refunds"].find_one(
            {"tenant_id": tenant_id, "id": refund_id},
            session=session,
        )
        if not refund:
            raise HTTPException(404, "Refund request not found")
        if str(refund.get("requester_id")) == approver_id:
            raise HTTPException(403, "Requester cannot approve or reject their own refund")
        if decision == "approve" and refund.get("status") in {
            APPROVED,
            PROCESSING,
            PROCESSED,
            FAILED,
        }:
            return refund
        if refund.get("status") != PENDING:
            raise HTTPException(409, "Refund request is no longer pending approval")

        now = datetime.now(UTC)
        status_text = APPROVED if decision == "approve" else REJECTED
        updated = await db["refunds"].find_one_and_update(
            {"tenant_id": tenant_id, "id": refund_id, "status": PENDING},
            {
                "$set": {
                    "status": status_text,
                    "approver_id": approver_id,
                    "approver_role": approver_role,
                    "decision_reason": reason,
                    "decided_at": now.isoformat(),
                    "updated_at": now.isoformat(),
                },
                "$push": {
                    "approval_history": {
                        "actor_id": approver_id,
                        "actor_role": approver_role,
                        "action": decision,
                        "reason": reason,
                        "created_at": now.isoformat(),
                    }
                },
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        if not updated:
            raise HTTPException(409, "Refund request changed concurrently")
        if decision == "reject":
            await _release_reservation(db, session, updated)
        await db["audit_logs"].insert_one(
            _audit_document(
                tenant_id=tenant_id,
                actor_id=approver_id,
                action=f"payment.refund.{decision}d",
                refund=updated,
                reason=reason,
                now=now,
            ),
            session=session,
        )
        if updated.get("patient_id"):
            await db["notifications"].insert_one(
                _notification_document(
                    tenant_id=tenant_id,
                    patient_id=updated["patient_id"],
                    refund_id=refund_id,
                    status_text=status_text,
                    amount_paise=int(updated["amount_paise"]),
                    now=now,
                ),
                session=session,
            )
        return updated

    refund = await _refund_transaction(client, record_decision)
    if decision == "reject":
        return refund
    if refund.get("status") != APPROVED:
        return refund

    async def begin_processing(session: Any) -> tuple[dict[str, Any], bool]:
        current = await db["refunds"].find_one(
            {"tenant_id": tenant_id, "id": refund_id},
            session=session,
        )
        if not current:
            raise HTTPException(404, "Refund request not found")
        if current.get("status") == PROCESSING:
            return current, False
        if current.get("status") != APPROVED:
            raise HTTPException(409, "Refund request is not approved for submission")
        now = datetime.now(UTC)
        updated = await db["refunds"].find_one_and_update(
            {"tenant_id": tenant_id, "id": refund_id, "status": APPROVED},
            {
                "$set": {
                    "status": PROCESSING,
                    "provider_submission_started_at": now.isoformat(),
                    "updated_at": now.isoformat(),
                },
                "$push": {
                    "approval_history": {
                        "actor_id": approver_id,
                        "actor_role": approver_role,
                        "action": "submitted_to_provider",
                        "reason": reason,
                        "created_at": now.isoformat(),
                    }
                },
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        return updated or current, updated is not None

    processing_refund, should_submit = await _refund_transaction(client, begin_processing)
    if not should_submit:
        return processing_refund
    return await _submit_to_razorpay(db, client, processing_refund, approver_id)


async def reconcile_refund_webhook(
    db: Any,
    client: Any,
    *,
    event_id: str,
    event: dict[str, Any],
) -> dict[str, Any] | None:
    event_type = str(event.get("event") or "")
    entity = (
        event.get("payload", {})
        .get("refund", {})
        .get("entity", {})
    )
    provider_refund_id = str(entity.get("id") or "")
    provider_payment_id = str(entity.get("payment_id") or "")
    if event_type not in {"refund.created", "refund.processed", "refund.failed"}:
        return None
    if not event_id or not provider_refund_id or not provider_payment_id:
        raise HTTPException(400, "Refund webhook is missing provider references")

    async def reconcile(session: Any) -> dict[str, Any] | None:
        if await db["payment_webhooks"].find_one(
            {"provider": "razorpay", "event_id": event_id},
            session=session,
        ):
            return None
        await db["payment_webhooks"].insert_one(
            {
                "provider": "razorpay",
                "event_id": event_id,
                "event_type": event_type,
                "received_at": datetime.now(UTC).isoformat(),
            },
            session=session,
        )
        payment = await db["payments"].find_one(
            {
                "$or": [
                    {"provider_transaction_id": provider_payment_id},
                    {"razorpay_payment_id": provider_payment_id},
                ]
            },
            session=session,
        )
        if not payment:
            return None
        tenant_id = str(payment.get("tenant_id") or "")
        payment_id = str(payment.get("id") or "")
        refund_request_id = str(
            (entity.get("notes") or {}).get("refund_request_id") or ""
        )
        query: dict[str, Any] = {
            "tenant_id": tenant_id,
            "payment_id": payment_id,
        }
        if refund_request_id:
            query["id"] = refund_request_id
        else:
            query["provider_refund_id"] = provider_refund_id
        refund = await db["refunds"].find_one(query, session=session)
        if not refund:
            await db["refund_transactions"].insert_one(
                {
                    "id": str(uuid4()),
                    "tenant_id": tenant_id,
                    "refund_id": provider_refund_id,
                    "payment_id": payment_id,
                    "event_id": event_id,
                    "status": "unmatched",
                    "provider_payload": {
                        "amount": entity.get("amount"),
                        "payment_id": provider_payment_id,
                        "status": entity.get("status"),
                    },
                    "created_at": datetime.now(UTC).isoformat(),
                },
                session=session,
            )
            return None
        requested_amount = int(refund.get("amount_paise") or 0)
        if int(entity.get("amount") or 0) != requested_amount:
            raise HTTPException(409, "Razorpay refund webhook amount does not match the request")

        now = datetime.now(UTC)
        if event_type == "refund.created":
            updated = await db["refunds"].find_one_and_update(
                {"tenant_id": tenant_id, "id": refund["id"], "status": PROCESSING},
                {
                    "$set": {
                        "provider_refund_id": provider_refund_id,
                        "provider_response": {
                            "id": provider_refund_id,
                            "status": str(entity.get("status") or "created"),
                            "amount": requested_amount,
                            "payment_id": provider_payment_id,
                        },
                        "updated_at": now.isoformat(),
                    }
                },
                return_document=ReturnDocument.AFTER,
                session=session,
            )
            return updated or refund

        target_status = PROCESSED if event_type == "refund.processed" else FAILED
        updated = await db["refunds"].find_one_and_update(
            {
                "tenant_id": tenant_id,
                "id": refund["id"],
                "status": {"$in": [PROCESSING, APPROVED, FAILED]},
            },
            {
                "$set": {
                    "status": target_status,
                    "provider_refund_id": provider_refund_id,
                    "provider_event_id": event_id,
                    "provider_response": {
                        "id": provider_refund_id,
                        "status": str(entity.get("status") or event_type),
                        "amount": requested_amount,
                        "payment_id": provider_payment_id,
                    },
                    "processed_at": now.isoformat() if target_status == PROCESSED else None,
                    "provider_error": entity.get("error_description") if target_status == FAILED else None,
                    "updated_at": now.isoformat(),
                },
                "$push": {
                    "approval_history": {
                        "actor_id": "razorpay_webhook",
                        "actor_role": "provider",
                        "action": target_status.lower(),
                        "reason": str(entity.get("error_description") or event_type),
                        "event_id": event_id,
                        "created_at": now.isoformat(),
                    }
                },
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        if not updated:
            return refund

        current_payment = await db["payments"].find_one(
            {"tenant_id": tenant_id, "id": payment_id},
            session=session,
        )
        if not current_payment:
            raise HTTPException(404, "Payment record not found during refund reconciliation")
        reserved = max(
            0,
            int(current_payment.get("refund_reserved_paise") or 0) - requested_amount,
        )
        refund_status = await _active_refund_status(
            db,
            session,
            tenant_id=tenant_id,
            payment_id=payment_id,
            fallback=target_status,
        )
        if target_status == PROCESSED:
            refunded_total = int(current_payment.get("refunded_amount_paise") or 0) + requested_amount
            full_refund = refunded_total >= int(current_payment.get("amount_paise") or 0)
            await db["payments"].update_one(
                {"tenant_id": tenant_id, "id": payment_id},
                {
                    "$set": {
                        "status": "refunded" if full_refund else "captured",
                        "refund_status": refund_status,
                        "refunded_amount_paise": refunded_total,
                        "refund_reserved_paise": reserved,
                        "razorpay_refund_id": provider_refund_id,
                        "refunded_at": now.isoformat() if full_refund else None,
                    }
                },
                session=session,
            )
            if payment.get("appointment_id"):
                await db["appointments"].update_one(
                    {"tenant_id": tenant_id, "id": str(payment["appointment_id"])},
                    {
                        "$set": {
                            "payment_status": "refunded" if full_refund else "partially_refunded",
                            "refunded_amount_paise": refunded_total,
                            "refund_status": refund_status,
                            "resolution_status": "resolved",
                            "resolved_at": now.isoformat(),
                        }
                    },
                    session=session,
                )
            await _release_payment_entitlement_lock(
                db,
                tenant_id=tenant_id,
                payment_id=payment_id,
                reference_id=str(refund["id"]),
                session=session,
            )
            await sync_payout_ledger_reversal(
                db,
                tenant_id,
                payment_id=payment_id,
                appointment_id=str(payment.get("appointment_id") or "") or None,
                reason=f"Verified Razorpay refund {provider_refund_id}",
                reversal_status="refunded" if full_refund else "partially_refunded",
                session=session,
            )
        else:
            await db["payments"].update_one(
                {"tenant_id": tenant_id, "id": payment_id},
                {"$set": {"refund_status": refund_status, "refund_reserved_paise": reserved}},
                session=session,
            )
            if payment.get("appointment_id"):
                await db["appointments"].update_one(
                    {"tenant_id": tenant_id, "id": str(payment["appointment_id"])},
                    {"$set": {"refund_status": refund_status, "payment_status": "captured"}},
                    session=session,
                )

        await db["refund_transactions"].update_one(
            {"tenant_id": tenant_id, "refund_id": provider_refund_id},
            {
                "$setOnInsert": {
                    "id": str(uuid4()),
                    "tenant_id": tenant_id,
                    "refund_id": provider_refund_id,
                    "payment_id": payment_id,
                    "event_id": event_id,
                    "amount_paise": requested_amount,
                    "status": target_status,
                    "created_at": now.isoformat(),
                }
            },
            upsert=True,
            session=session,
        )
        await db["audit_logs"].insert_one(
            _audit_document(
                tenant_id=tenant_id,
                actor_id="razorpay_webhook",
                action=f"payment.refund.{target_status.lower()}",
                refund=updated,
                reason=f"Verified Razorpay webhook {event_type}",
                now=now,
            ),
            session=session,
        )
        if updated.get("patient_id"):
            await db["notifications"].insert_one(
                _notification_document(
                    tenant_id=tenant_id,
                    patient_id=updated["patient_id"],
                    refund_id=updated["id"],
                    status_text=target_status,
                    amount_paise=requested_amount,
                    now=now,
                ),
                session=session,
            )
        return updated

    try:
        return await _refund_transaction(client, reconcile)
    except DuplicateKeyError:
        return None


async def retry_failed_refund(
    db: Any,
    client: Any,
    *,
    tenant_id: str,
    refund_id: str,
    actor_id: str,
    actor_role: str,
    reason: str = "Safe retry of failed refund",
) -> dict[str, Any]:
    """Safely retry a Failed refund without risking double refund."""
    if str(actor_role).lower() not in {"finance", "refund_supervisor", "supervisor", "platform_admin", "admin", "clinic_admin"}:
        raise HTTPException(403, "Finance or authorized approver permission required to retry refunds")

    async def prepare_retry(session: Any) -> dict[str, Any]:
        refund = await db["refunds"].find_one({"tenant_id": tenant_id, "id": refund_id}, session=session)
        if not refund:
            raise HTTPException(404, "Refund request not found")
        if refund.get("status") == PROCESSED:
            return refund
        if refund.get("status") != FAILED:
            raise HTTPException(409, f"Only Failed refunds may be retried (current status: {refund.get('status')})")
        if refund.get("provider_refund_id"):
            raise HTTPException(409, "Refund already has a gateway reference; reconcile webhook before retrying")

        payment = await db["payments"].find_one({"tenant_id": tenant_id, "id": refund["payment_id"]}, session=session)
        if not payment:
            raise HTTPException(404, "Payment not found")
        all_refunds = await _to_list(db["refunds"], {"tenant_id": tenant_id, "payment_id": refund["payment_id"]}, session)
        remaining = calculate_remaining_refundable_paise(payment, all_refunds)
        amt = int(refund.get("amount_paise") or 0)
        if amt <= 0 or amt > remaining:
            raise HTTPException(409, "Insufficient remaining refundable balance to retry")

        await _acquire_payment_entitlement_lock(
            db,
            tenant_id=tenant_id,
            payment_id=str(refund["payment_id"]),
            appointment_id=str(refund.get("appointment_id") or ""),
            lock_type="refund",
            reference_id=str(refund["id"]),
            session=session,
        )
        now = datetime.now(UTC)
        updated = await db["refunds"].find_one_and_update(
            {"tenant_id": tenant_id, "id": refund_id, "status": FAILED},
            {
                "$set": {
                    "status": PROCESSING,
                    "provider_error": None,
                    "provider_submission_started_at": now.isoformat(),
                    "updated_at": now.isoformat(),
                },
                "$push": {
                    "approval_history": {
                        "actor_id": actor_id,
                        "actor_role": actor_role,
                        "action": "retry_requested",
                        "reason": reason,
                        "created_at": now.isoformat(),
                    }
                },
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        if not updated:
            raise HTTPException(409, "Refund state changed concurrently")
        await db["payments"].update_one(
            {"tenant_id": tenant_id, "id": refund["payment_id"]},
            {
                "$set": {
                    "refund_reserved_paise": int(payment.get("refund_reserved_paise") or 0) + amt,
                    "refund_status": PROCESSING,
                }
            },
            session=session,
        )
        return updated

    retrying = await _refund_transaction(client, prepare_retry)
    if retrying.get("status") == PROCESSED:
        return retrying
    return await _submit_to_razorpay(db, client, retrying, actor_id)


async def build_refund_acknowledgement(
    db: Any,
    *,
    tenant_id: str,
    refund_id: str,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """Return structured, downloadable refund acknowledgement payload."""
    query: dict[str, Any] = {"tenant_id": str(tenant_id), "id": str(refund_id)}
    if patient_id:
        query["patient_id"] = str(patient_id)
    refund = await db["refunds"].find_one(query)
    if not refund:
        raise HTTPException(404, "Refund record not found")
    payment = await db["payments"].find_one({"tenant_id": str(tenant_id), "id": str(refund.get("payment_id"))})
    apt = await db["appointments"].find_one({"tenant_id": str(tenant_id), "id": str(refund.get("appointment_id"))})
    amount_paise = int(refund.get("amount_paise") or 0)
    return {
        "acknowledgement_number": f"KC-RFD-{str(refund['id'])[:8].upper()}",
        "refund_id": str(refund["id"]),
        "status": str(refund.get("status") or ""),
        "booking_id": str(refund.get("appointment_id") or ""),
        "payment_id": str(refund.get("payment_id") or ""),
        "payment_reference": str((payment or {}).get("provider_transaction_id") or (payment or {}).get("razorpay_payment_id") or ""),
        "gateway_refund_id": str(refund.get("provider_refund_id") or ""),
        "currency": str(refund.get("currency") or "INR"),
        "amount_paise": amount_paise,
        "amount_formatted": f"₹{amount_paise / 100:.2f}",
        "reason": str(refund.get("reason") or ""),
        "refund_reason_code": str(refund.get("refund_reason_code") or ""),
        "policy_version": refund.get("policy_version") or (apt or {}).get("refund_policy_version") or 1,
        "consultation_fee_deduction_paise": int(refund.get("consultation_fee_deduction_paise") or 0),
        "platform_fee_deduction_paise": int(refund.get("platform_fee_deduction_paise") or 0),
        "gateway_fee_deduction_paise": int(refund.get("gateway_fee_deduction_paise") or 0),
        "processing_fee_deduction_paise": int(refund.get("processing_fee_deduction_paise") or 0),
        "requested_at": refund.get("created_at"),
        "processed_at": refund.get("processed_at"),
        "updated_at": refund.get("updated_at"),
        "test_mode": get_settings().razorpay_key_id.startswith("rzp_test_"),
    }


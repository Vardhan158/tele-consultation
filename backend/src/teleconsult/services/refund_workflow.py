"""Refund authorization, provider submission, and webhook reconciliation."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, OperationFailure

from teleconsult.config.settings import get_settings
from teleconsult.modules.patient_portal.appointment_access import appointment_times

PENDING = "Pending Approval"
APPROVED = "Approved"
REJECTED = "Rejected"
PROCESSING = "Processing"
PROCESSED = "Processed"
FAILED = "Failed"

PROCESSED_STATUSES = frozenset({PROCESSED, "refunded", "confirmed", "processed", "settled"})
RESERVED_STATUSES = frozenset({
    PENDING,
    APPROVED,
    PROCESSING,
    "pending_approval",
    "refund_pending",
    "processing",
})
CAPTURED_PAYMENT_STATUSES = frozenset({"captured"})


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
) -> Any:
    if client is None or not hasattr(client, "start_session"):
        raise HTTPException(503, "Refund workflow requires MongoDB transaction support")
    async with client.start_session() as session:
        async with await session.start_transaction():
            return await operation(session)


async def _eligible_limit(
    db: Any,
    tenant_id: str,
    payment: dict[str, Any],
    session: Any,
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
    if str(appointment.get("status") or "").lower() in {"completed", "no_show"}:
        raise HTTPException(409, "Completed or missed appointments are not eligible for refund")

    try:
        starts_at, _ = appointment_times(appointment)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "Appointment time is invalid; refund eligibility cannot be calculated") from exc

    clinic_settings = await db["clinic_settings"].find_one({"tenant_id": tenant_id}, session=session)
    deadline_hours = int(
        (clinic_settings or {}).get("cancellation_deadline_hours")
        or get_settings().cancellation_deadline_hours
        or 24
    )
    now = datetime.now(UTC)
    if starts_at <= now or starts_at - now < timedelta(hours=deadline_hours):
        raise HTTPException(409, "The existing cancellation refund deadline has passed")

    refunds = await _to_list(
        db["refunds"],
        {"tenant_id": tenant_id, "payment_id": str(payment.get("id"))},
        session,
    )
    remaining = calculate_remaining_refundable_paise(payment, refunds)
    if remaining <= 0:
        raise HTTPException(409, "No refundable balance remains for this payment")
    return remaining, refunds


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
    return {
        "id": str(uuid4()),
        "tenant_id": tenant_id,
        "recipient_id": patient_id,
        "patient_id": patient_id,
        "event_type": f"refund_{status_text.lower().replace(' ', '_')}",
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

        await db["refunds"].insert_one(refund, session=session)
        await db["appointments"].update_one(
            {"tenant_id": tenant_id, "id": str(payment["appointment_id"])},
            {"$set": {"refund_status": PENDING, "payment_status": "refund_pending_approval"}},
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
        await db["refunds"].insert_one(refund, session=session)
        if refund["appointment_id"]:
            await db["appointments"].update_one(
                {"tenant_id": tenant_id, "id": refund["appointment_id"]},
                {"$set": {"refund_status": PROCESSING, "payment_status": "refund_processing"}},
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
                        }
                    },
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


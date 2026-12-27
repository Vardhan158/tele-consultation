from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal, get_principal, require
from teleconsult.kernel.mongodb.client import (
    find_one_with_projection,
    find_with_projection,
    mongo_database,
)
from teleconsult.kernel.timezone import DEFAULT_CLINIC_TIMEZONE, get_safe_timezone, to_utc_datetime
from teleconsult.modules.notifications.service import (
    ensure_doctor_appointment_notification,
    ensure_patient_notification,
)
from teleconsult.modules.patient_portal.appointment_access import expire_pending_payment
from teleconsult.modules.payments.mongodb_repositories import verify_webhook_signature
from teleconsult.modules.payments.schemas import (
    PaymentInitiateRequest,
    PaymentResponse,
    PaymentVerifyRequest,
    RefundResponse,
)
from teleconsult.services.refund_workflow import reconcile_refund_webhook

try:
    import razorpay
except ModuleNotFoundError:
    razorpay = None

router = APIRouter(prefix="/patient/payments", tags=["payments"])
logger = logging.getLogger("teleconsult.payments")


async def payment_session():
    yield None


AsyncSession = Any
tenant_session = payment_session


def get_razorpay_client():
    settings = get_settings()
    key_id = settings.razorpay_key_id or os.getenv("RAZORPAY_KEY_ID", "")
    key_secret = settings.razorpay_key_secret or os.getenv("RAZORPAY_KEY_SECRET", "")
    if razorpay is None or not key_id or not key_secret:
        return None
    try:
        return razorpay.Client(auth=(key_id, key_secret))
    except Exception:
        return None


class CreateOrderRequest(BaseModel):
    doctor_id: str
    appointment_type: str
    starts_at: str
    visit_format: str = Field(default="Video consultation")
    visit_reason: str = Field(default="Consultation")
    doctor_notes: str | None = None


class VerifyPaymentPayload(BaseModel):
    payment_id: str
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


def _to_uuid(val: Any) -> UUID:
    if isinstance(val, UUID):
        return val
    val_str = str(val or "")
    if len(val_str) == 36:
        try:
            return UUID(val_str)
        except ValueError:
            pass
    raw_bytes = hashlib.md5(val_str.encode(), usedforsecurity=False).digest()
    return UUID(bytes=raw_bytes)


async def _resolve_patient_ids(db: Any, tenant_id: str, user_id: str) -> list[str]:
    patient_ids = [str(user_id)]
    t_id = str(tenant_id)
    uid = str(user_id)
    patient_doc, user_doc = await asyncio.gather(
        find_one_with_projection(
            db["patients"],
            {
                "tenant_id": t_id,
                "$or": [{"id": uid}, {"user_id": uid}, {"user_account_id": uid}],
            },
            projection={"_id": 0, "id": 1, "user_id": 1, "user_account_id": 1},
        ),
        find_one_with_projection(
            db["users"],
            {
                "tenant_id": t_id,
                "$or": [{"id": uid}, {"user_id": uid}],
            },
            projection={"_id": 0, "id": 1, "user_id": 1},
        ),
    )
    if patient_doc:
        for k in ("id", "user_id", "user_account_id"):
            val = patient_doc.get(k)
            if val and str(val) not in patient_ids:
                patient_ids.append(str(val))
    if user_doc:
        for k in ("id", "user_id"):
            val = user_doc.get(k)
            if val and str(val) not in patient_ids:
                patient_ids.append(str(val))

    all_ids = []
    for pid in patient_ids:
        all_ids.extend([pid, pid.lower(), pid.upper()])
    return list(set(all_ids))


def _format_payment_doc(
    doc: dict[str, Any],
    principal_user_id: str,
    apt: dict[str, Any] | None,
    doc_record: dict[str, Any] | None,
    patient_name: str,
) -> PaymentResponse:
    doctor_name = (doc_record.get("full_name") if doc_record else None) or "Authorized Clinician"
    doctor_specialty = (doc_record.get("specialty") if doc_record else None) or "General Teleconsultation"

    raw_status = str(doc.get("status", "pending")).lower()
    formatted_status = (
        "Paid" if raw_status in {"captured", "success", "paid"}
        else "Refunded" if raw_status == "refunded"
        else "Failed" if raw_status == "failed"
        else "Pending"
    )

    amount_paise = int(doc.get("amount_paise") or doc.get("amount") or 0)
    currency = str(doc.get("currency", "INR"))
    symbol = "₹" if currency == "INR" else "$" if currency == "USD" else f"{currency} "
    formatted_amount = f"{symbol}{(amount_paise / 100.0):.2f}"

    apt_date = ""
    if apt and apt.get("starts_at"):
        try:
            dt = datetime.fromisoformat(str(apt["starts_at"]).replace("Z", "+00:00"))
            apt_date = dt.strftime("%B %d, %Y")
        except ValueError:
            apt_date = str(apt["starts_at"])

    return PaymentResponse(
        id=_to_uuid(doc.get("id") or doc.get("_id")),
        appointment_id=_to_uuid(doc.get("appointment_id") or principal_user_id),
        amount_paise=amount_paise,
        currency=currency,
        status=raw_status,
        provider=doc.get("provider", "razorpay"),
        provider_transaction_id=doc.get("provider_transaction_id") or doc.get("razorpay_payment_id"),
        order_id=doc.get("provider_order_id") or doc.get("razorpay_order_id"),
        receipt=doc.get("receipt") or f"KC-RC-{str(doc.get('id'))[:4].upper()}",
        created_at=doc.get("created_at"),
        doctor_name=doctor_name,
        doctor_specialty=doctor_specialty,
        patient_name=patient_name,
        appointment_date=apt_date,
        appointment_type=apt.get("type") if apt else "Video Consultation",
        formatted_amount=formatted_amount,
        formatted_status=formatted_status,
        refund_status=doc.get("refund_status"),
        refunded_amount_paise=int(doc.get("refunded_amount_paise") or 0),
        refund_reserved_paise=int(doc.get("refund_reserved_paise") or 0),
    )


async def _build_payment_response(db: Any, tenant_id: str, principal_user_id: str, doc: dict[str, Any]) -> PaymentResponse:
    apt = None
    apt_id = doc.get("appointment_id")
    t_id = str(tenant_id)
    pat_task = find_one_with_projection(
        db["patients"],
        {"tenant_id": t_id, "$or": [{"id": str(principal_user_id)}, {"user_id": str(principal_user_id)}]},
        projection={"_id": 0, "full_name": 1},
    )
    if apt_id:
        apt, pat_record = await asyncio.gather(
            find_one_with_projection(
                db["appointments"],
                {"tenant_id": t_id, "id": str(apt_id)},
                projection={"_id": 0, "id": 1, "doctor_id": 1, "starts_at": 1, "type": 1},
            ),
            pat_task,
        )
    else:
        pat_record = await pat_task

    doc_record = None
    if apt and apt.get("doctor_id"):
        doc_record = await find_one_with_projection(
            db["doctors"],
            {"tenant_id": t_id, "$or": [{"id": str(apt["doctor_id"])}, {"user_id": str(apt["doctor_id"])}]},
            projection={"_id": 0, "full_name": 1, "specialty": 1},
        )
    patient_name = (pat_record.get("full_name") if pat_record else None) or "Patient"
    return _format_payment_doc(doc, principal_user_id, apt, doc_record, patient_name)


@router.get("", response_model=list[PaymentResponse])
async def list_payments(
    session: Any | None = Depends(payment_session),
    principal: Principal = Depends(require("payment:read")),
) -> list[PaymentResponse]:
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        t_id = str(principal.tenant_id)
        patient_ids = await _resolve_patient_ids(db, t_id, principal.user_id)

        documents, pat_record = await asyncio.gather(
            db["payments"].find({
                "tenant_id": t_id,
                "patient_id": {"$in": patient_ids},
            }).sort("created_at", -1).to_list(500),
            find_one_with_projection(
                db["patients"],
                {"tenant_id": t_id, "$or": [{"id": str(principal.user_id)}, {"user_id": str(principal.user_id)}]},
                projection={"_id": 0, "full_name": 1},
            ),
        )
        patient_name = (pat_record.get("full_name") if pat_record else None) or "Patient"
        if not documents:
            return []

        apt_ids = list({str(doc["appointment_id"]) for doc in documents if doc.get("appointment_id")})
        apts_by_id: dict[str, dict[str, Any]] = {}
        docs_by_id: dict[str, dict[str, Any]] = {}
        if apt_ids:
            apts = await find_with_projection(
                db["appointments"],
                {"tenant_id": t_id, "id": {"$in": apt_ids}},
                projection={"_id": 0, "id": 1, "doctor_id": 1, "starts_at": 1, "type": 1},
            ).to_list(len(apt_ids) + 5)
            doctor_ids: set[str] = set()
            for a in apts:
                if a.get("id"):
                    apts_by_id[str(a["id"])] = a
                if a.get("doctor_id"):
                    doctor_ids.add(str(a["doctor_id"]))
            if doctor_ids:
                doc_id_list = list(doctor_ids)
                doc_records = await find_with_projection(
                    db["doctors"],
                    {
                        "tenant_id": t_id,
                        "$or": [{"id": {"$in": doc_id_list}}, {"user_id": {"$in": doc_id_list}}],
                    },
                    projection={"_id": 0, "id": 1, "user_id": 1, "full_name": 1, "specialty": 1},
                ).to_list(len(doc_id_list) * 2)
                for dr in doc_records:
                    if dr.get("id"):
                        docs_by_id[str(dr["id"])] = dr
                    if dr.get("user_id"):
                        docs_by_id[str(dr["user_id"])] = dr

        return [
            _format_payment_doc(
                doc,
                principal.user_id,
                apts_by_id.get(str(doc.get("appointment_id") or "")),
                docs_by_id.get(str((apts_by_id.get(str(doc.get("appointment_id") or "")) or {}).get("doctor_id") or "")),
                patient_name,
            )
            for doc in documents
        ]

    raise HTTPException(status_code=503, detail="No application database is configured")


@router.get("/{payment_id}", response_model=PaymentResponse)
async def get_payment_receipt(
    payment_id: str,
    session: Any | None = Depends(payment_session),
    principal: Principal = Depends(require("payment:read")),
) -> PaymentResponse:
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

        payment = await db["payments"].find_one({
            "tenant_id": str(principal.tenant_id),
            "$or": [{"id": str(payment_id)}, {"id": str(payment_id).lower()}],
        })
        if not payment:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment record not found")

        # Patient Ownership Enforcement
        if str(payment.get("patient_id")) not in patient_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You are not authorized to view this payment receipt.",
            )

        return await _build_payment_response(db, principal.tenant_id, principal.user_id, payment)

    raise HTTPException(status_code=503, detail="No application database is configured")


@router.get("/{payment_id}/download")
async def download_payment_receipt(
    payment_id: str,
    session: Any | None = Depends(payment_session),
    principal: Principal = Depends(require("payment:read")),
):
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

        payment = await db["payments"].find_one({
            "tenant_id": str(principal.tenant_id),
            "$or": [{"id": str(payment_id)}, {"id": str(payment_id).lower()}],
        })
        if not payment:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment record not found")

        # Patient Ownership Enforcement
        if str(payment.get("patient_id")) not in patient_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You are not authorized to download this payment receipt.",
            )

        resp = await _build_payment_response(db, principal.tenant_id, principal.user_id, payment)

        tx_id = payment.get("provider_transaction_id") or payment.get("razorpay_payment_id") or "TXN-VERIFIED"
        receipt_text = (
            f"KAIZEN CARE TELEHEALTH - OFFICIAL PAYMENT RECEIPT\n"
            f"Receipt No: {resp.receipt}\n"
            f"Transaction ID: {tx_id}\n"
            f"Date Paid: {resp.created_at or resp.appointment_date or 'N/A'}\n"
            f"--------------------------------------------------\n"
            f"Patient Name: {resp.patient_name}\n"
            f"Attending Clinician: {resp.doctor_name} ({resp.doctor_specialty})\n"
            f"Visit Type: {resp.appointment_type}\n"
            f"Amount Paid: {resp.formatted_amount} ({resp.currency})\n"
            f"Payment Status: {resp.formatted_status}\n"
            f"Payment Method: Razorpay Online Payment\n"
            f"--------------------------------------------------\n"
            f"Thank you for choosing Kaizen Care Telehealth.\n"
        )

        from fastapi.responses import PlainTextResponse
        filename = f"KaizenCare_Receipt_{str(payment.get('id'))[:8]}.txt"
        return PlainTextResponse(
            receipt_text,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    raise HTTPException(status_code=503, detail="No application database is configured")


@router.post("/create-order")
async def create_payment_order(
    payload: CreateOrderRequest,
    request: Request,
) -> dict[str, Any]:
    settings = get_settings()
    principal = await get_principal(request)

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="MongoDB payment engine required")

    db = mongo_database.database()

    await expire_pending_payment(db, tenant_id=principal.tenant_id)

    # 1. Recalculate Service Pricing Server-side authoritatively
    from teleconsult.modules.patient_portal.routes import compute_doctor_pricing

    pricing = await compute_doctor_pricing(
        db=db,
        tenant_id=principal.tenant_id,
        doctor_id=payload.doctor_id,
        appointment_type=payload.appointment_type,
    )
    base_fee_paise = pricing["base_fee_paise"]
    platform_fee_paise = pricing["platform_fee_paise"]
    total_payable_paise = pricing["total_payable_paise"]
    # Force INR currency for Razorpay checkout processing
    currency = "INR"

    clinic_settings = await db["clinic_settings"].find_one({"tenant_id": principal.tenant_id})
    clinic_timezone = (clinic_settings or {}).get("timezone") or DEFAULT_CLINIC_TIMEZONE
    clinic_zone = get_safe_timezone(clinic_timezone)
    start_dt = to_utc_datetime(payload.starts_at, default_tz=clinic_zone)
    starts_at_iso = start_dt.isoformat()

    # 2. Check if doctor availability slot exists and is available
    slot = None
    doc_slots = await db["doctor_availability"].find({
        "tenant_id": principal.tenant_id,
        "doctor_id": payload.doctor_id,
    }).to_list(1000)
    for cand in doc_slots:
        if not cand.get("starts_at"):
            continue
        try:
            if abs((to_utc_datetime(cand["starts_at"], default_tz=clinic_zone) - start_dt).total_seconds()) < 1:
                slot = cand
                break
        except (ValueError, TypeError):
            continue
    if slot and (slot.get("booked") is True or slot.get("status") == "booked"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Selected appointment slot is no longer available",
        )

    # 3. Create or reuse appointment in pending_payment status
    existing_apt = None
    doc_apts = await db["appointments"].find({
        "tenant_id": principal.tenant_id,
        "doctor_id": payload.doctor_id,
    }).to_list(500)
    for cand_apt in doc_apts:
        if not cand_apt.get("starts_at"):
            continue
        try:
            if abs((to_utc_datetime(cand_apt["starts_at"], default_tz=UTC) - start_dt).total_seconds()) < 1:
                existing_apt = cand_apt
                break
        except (ValueError, TypeError):
            continue

    from teleconsult.services.refund_policy import build_policy_snapshot, get_or_seed_active_policy
    active_policy = await get_or_seed_active_policy(db, principal.tenant_id)
    policy_version = int(active_policy.get("version") or 1)
    policy_snapshot = build_policy_snapshot(active_policy)

    if existing_apt:
        if existing_apt.get("status") == "expired":
            raise HTTPException(status_code=409, detail="Booking has expired; please select a new slot")
        if existing_apt.get("status") == "confirmed" or existing_apt.get("payment_status") == "captured":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Selected appointment slot is already booked and confirmed.",
            )
        appointment_id = existing_apt["id"]
        update_fields = {
            "type": payload.appointment_type,
            "visit_format": payload.visit_format,
            "visit_reason": payload.visit_reason,
            "doctor_notes": payload.doctor_notes,
            "fee": total_payable_paise / 100.0,
            "fee_paise": total_payable_paise,
            "base_fee_paise": base_fee_paise,
            "platform_fee_paise": platform_fee_paise,
            "status": "pending_payment",
            "payment_status": "pending_payment",
            "payment_deadline_at": (datetime.now(UTC) + timedelta(minutes=get_settings().payment_deadline_minutes)).isoformat(),
        }
        if not existing_apt.get("refund_policy_snapshot"):
            update_fields["refund_policy_version"] = policy_version
            update_fields["refund_policy_snapshot"] = policy_snapshot
        await db["appointments"].update_one({"id": appointment_id}, {"$set": update_fields})
    else:
        appointment_id = f"apt-{secrets.token_hex(6)}"
        idempotency_key = f"idemp-{appointment_id}"
        dur_mins = int(pricing.get("duration_minutes", 30))
        ends_at_str = (start_dt + timedelta(minutes=dur_mins)).isoformat()

        apt_doc = {
            "id": appointment_id,
            "tenant_id": principal.tenant_id,
            "patient_id": principal.user_id,
            "doctor_id": payload.doctor_id,
            "slot_id": str(slot.get("id")) if slot and slot.get("id") else None,
            "starts_at": starts_at_iso,
            "ends_at": ends_at_str,
            "duration_minutes": dur_mins,
            "status": "pending_payment",
            "payment_status": "pending_payment",
            "resolution_status": "none",
            "type": payload.appointment_type,
            "visit_format": payload.visit_format,
            "visit_reason": payload.visit_reason,
            "doctor_notes": payload.doctor_notes,
            "idempotency_key": idempotency_key,
            "fee": total_payable_paise / 100.0,
            "fee_paise": total_payable_paise,
            "base_fee_paise": base_fee_paise,
            "platform_fee_paise": platform_fee_paise,
            "refund_policy_version": policy_version,
            "refund_policy_snapshot": policy_snapshot,
            "created_at": datetime.now(UTC).isoformat(),
            "payment_deadline_at": (datetime.now(UTC) + timedelta(minutes=get_settings().payment_deadline_minutes)).isoformat(),
        }
        await db["appointments"].insert_one(dict(apt_doc))

    # 4. Store or reuse Payment Record in MongoDB payments
    existing_pay = await db["payments"].find_one({
        "tenant_id": principal.tenant_id,
        "appointment_id": appointment_id,
        "status": "created",
    })

    key_id = settings.razorpay_key_id or os.getenv("RAZORPAY_KEY_ID", "")
    key_secret = settings.razorpay_key_secret or os.getenv("RAZORPAY_KEY_SECRET", "")

    if existing_pay and existing_pay.get("razorpay_order_id"):
        payment_id = existing_pay["id"]
        order_id = existing_pay["razorpay_order_id"]
    else:
        rzp_client = get_razorpay_client()
        if rzp_client is None:
            raise HTTPException(status_code=503, detail="Razorpay credentials are not configured")

        try:
            rzp_order = rzp_client.order.create({
                "amount": total_payable_paise,
                "currency": currency,
                "receipt": appointment_id[:40],
                "notes": {"appointment_id": appointment_id, "patient_id": principal.user_id},
            })
            order_id = rzp_order["id"]
        except Exception as exc:
            logger.exception(
                "Razorpay order creation failed for appointment %s (%s %s)",
                appointment_id,
                currency,
                total_payable_paise,
            )
            raise HTTPException(
                status_code=502,
                detail=(
                    "Razorpay rejected the payment order. Verify that the configured API keys "
                    f"and {currency} payments are enabled for the account."
                ),
            ) from exc

        payment_id = f"pay-{secrets.token_hex(6)}"
        payment_doc = {
            "id": payment_id,
            "tenant_id": principal.tenant_id,
            "patient_id": principal.user_id,
            "doctor_id": payload.doctor_id,
            "appointment_id": appointment_id,
            "idempotency_key": f"idemp-{payment_id}",
            "amount": total_payable_paise,
            "amount_paise": total_payable_paise,
            "base_fee_paise": base_fee_paise,
            "platform_fee_paise": platform_fee_paise,
            "currency": currency,
            "status": "created",
            "provider": "razorpay",
            "razorpay_order_id": order_id,
            "provider_order_id": order_id,
            "provider_transaction_id": f"tx_pending_{payment_id}",
            "receipt": appointment_id[:40],
            "created_at": datetime.now(UTC).isoformat(),
        }
        await db["payments"].insert_one(dict(payment_doc))

    return {
        "payment_id": payment_id,
        "appointment_id": appointment_id,
        "order_id": order_id,
        "amount_paise": total_payable_paise,
        "base_fee_paise": base_fee_paise,
        "platform_fee_paise": platform_fee_paise,
        "currency": currency,
        "key_id": key_id,
    }


@router.post("/verify")
async def verify_razorpay_payment(
    payload: VerifyPaymentPayload,
    request: Request,
) -> dict[str, Any]:
    settings = get_settings()
    principal = await get_principal(request)

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="MongoDB payment engine required")

    db = mongo_database.database()
    payment = await db["payments"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": payload.payment_id}, {"razorpay_order_id": payload.razorpay_order_id}],
    })
    if not payment:
        raise HTTPException(status_code=404, detail="Payment record not found")

    await expire_pending_payment(db, tenant_id=principal.tenant_id, appointment_id=payment.get("appointment_id"))
    appointment = await db["appointments"].find_one({"id": payment.get("appointment_id"), "tenant_id": principal.tenant_id})
    if appointment and appointment.get("status") == "expired" and payment.get("status") not in {"captured", "success"}:
        raise HTTPException(status_code=409, detail="Booking payment window has expired")

    # Idempotency check: If already captured/success, return verified state immediately!
    if payment.get("status") in {"captured", "success"}:
        apt = await db["appointments"].find_one({"id": payment.get("appointment_id"), "tenant_id": principal.tenant_id})
        doctor = await db["doctors"].find_one({"tenant_id": principal.tenant_id, "id": payment.get("doctor_id")}) if payment.get("doctor_id") else None
        patient = await db["patients"].find_one({"tenant_id": principal.tenant_id, "$or": [{"id": apt.get("patient_id")} , {"user_id": apt.get("patient_id")}]}) if apt else None
        if apt and doctor:
            await ensure_doctor_appointment_notification(tenant_id=principal.tenant_id, doctor_id=str(doctor.get("user_account_id") or doctor.get("user_id") or doctor.get("id")), appointment=apt, patient_display_name=str((patient or {}).get("full_name") or "Patient"))
        return {
            "status": "success",
            "payment_id": payment.get("id"),
            "appointment_id": payment.get("appointment_id"),
            "amount_paise": payment.get("amount_paise"),
            "currency": payment.get("currency", "INR"),
            "provider_transaction_id": payment.get("provider_transaction_id"),
            "already_verified": True,
        }

    # Verify Razorpay Signature (AUD-09, GAP-02: Enforce environment-only secrets, purge hardcoded fallbacks)
    configured_secret = settings.razorpay_key_secret or os.getenv("RAZORPAY_KEY_SECRET", "")
    if not configured_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payment gateway is misconfigured: missing RAZORPAY_KEY_SECRET.",
        )

    msg = f"{payment.get('razorpay_order_id') or payload.razorpay_order_id}|{payment.get('provider_transaction_id') or payload.razorpay_payment_id}"

    candidate_secrets = [configured_secret] if configured_secret else []
    sig_valid = False
    for sec in candidate_secrets:
        expected_sig = hmac.new(sec.encode(), msg.encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected_sig, payload.razorpay_signature):
            sig_valid = True
            break

    rzp_client = get_razorpay_client()
    if not sig_valid and rzp_client:
        try:
            rzp_client.utility.verify_payment_signature({
                "razorpay_order_id": payload.razorpay_order_id,
                "razorpay_payment_id": payload.razorpay_payment_id,
                "razorpay_signature": payload.razorpay_signature,
            })
            sig_valid = True
        except Exception:
            sig_valid = False

    if not sig_valid:
        await db["payments"].update_one(
            {"id": payment["id"]},
            {"$set": {"status": "failed", "failed_at": datetime.now(UTC).isoformat()}},
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Razorpay payment signature",
        )

    # Verify amount
    if payment.get("amount_paise", 0) <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payment amount mismatch",
        )

    now_iso = datetime.now(UTC).isoformat()

    # Mark Payment Success
    await db["payments"].update_one(
        {"id": payment["id"]},
        {
            "$set": {
                "status": "captured",
                "provider_transaction_id": payload.razorpay_payment_id,
                "verified_at": now_iso,
            }
        },
    )

    # Mark Appointment Confirmed
    apt_id = payment.get("appointment_id")
    await db["appointments"].update_one(
        {"id": apt_id},
        {
            "$set": {
                "status": "confirmed",
                "payment_status": "captured",
                "razorpay_payment_id": payload.razorpay_payment_id,
                "confirmed_at": now_iso,
            }
        },
    )

    # Statutory Section 194J 10% TDS Withholding & Doctor Payout Ledger (AUD-05, GL-07)
    if payment.get("doctor_id") and apt_id:
        try:
            from teleconsult.services.payout_ledger import record_doctor_payout_ledger_entry
            await record_doctor_payout_ledger_entry(
                db=db,
                tenant_id=principal.tenant_id,
                payment=payment,
                appointment_id=apt_id,
                doctor_id=str(payment.get("doctor_id")),
            )
        except Exception as payout_err:
            logging.getLogger("uvicorn").error("Failed to record Section 194J payout ledger: %s", payout_err)

    appointment = await db["appointments"].find_one({"id": apt_id, "tenant_id": principal.tenant_id})
    doctor = await db["doctors"].find_one({"tenant_id": principal.tenant_id, "id": payment.get("doctor_id")})
    patient = await db["patients"].find_one({"tenant_id": principal.tenant_id, "$or": [{"id": appointment.get("patient_id")} , {"user_id": appointment.get("patient_id")}]}) if appointment else None
    if appointment and doctor:
        await ensure_doctor_appointment_notification(tenant_id=principal.tenant_id, doctor_id=str(doctor.get("user_account_id") or doctor.get("user_id") or doctor.get("id")), appointment=appointment, patient_display_name=str((patient or {}).get("full_name") or "Patient"))

        # Queue patient in-app notifications idempotently
        doc_name = doctor.get("full_name") or "your clinician"
        fee_paise = payment.get("amount_paise") or payment.get("amount") or 0
        fee_str = f"₹{(fee_paise / 100.0):.2f}" if fee_paise else "payment"

        raw_start = appointment.get("starts_at")
        time_str = "the scheduled time"
        if raw_start:
            try:
                start_dt = raw_start if isinstance(raw_start, datetime) else datetime.fromisoformat(str(raw_start).replace("Z", "+00:00"))
                if start_dt.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=UTC)
                from teleconsult.kernel.timezone import get_ist_timezone
                time_str = start_dt.astimezone(get_ist_timezone()).strftime("%b %d, %Y at %I:%M %p IST")
            except (ValueError, TypeError):
                time_str = str(raw_start)

        await ensure_patient_notification(
            tenant_id=principal.tenant_id,
            patient_id=principal.user_id,
            event_type="appointment_confirmed",
            subject="Appointment Booking Confirmed",
            body=f"Your appointment with {doc_name} for {time_str} is booked and confirmed.",
            appointment_id=str(appointment.get("id")),
        )
        await ensure_patient_notification(
            tenant_id=principal.tenant_id,
            patient_id=principal.user_id,
            event_type="payment_success",
            subject="Payment Verified",
            body=f"Your payment of {fee_str} for appointment {appointment.get('id')} was successfully verified.",
            appointment_id=str(appointment.get("id")),
        )

    # Mark Doctor Availability Slot Booked
    doctor_id = payment.get("doctor_id")
    apt = await db["appointments"].find_one({"id": apt_id})
    if apt and apt.get("starts_at"):
        apt_start_utc = to_utc_datetime(apt["starts_at"], default_tz=UTC)
        apt_slot_id = apt.get("slot_id")
        doc_slots = await db["doctor_availability"].find({"doctor_id": doctor_id}).to_list(1000)
        for cand in doc_slots:
            matches_id = bool(apt_slot_id and cand.get("id") == apt_slot_id)
            matches_time = False
            if cand.get("starts_at"):
                try:
                    matches_time = abs((to_utc_datetime(cand["starts_at"], default_tz=UTC) - apt_start_utc).total_seconds()) < 1
                except (ValueError, TypeError):
                    matches_time = False
            if matches_id or matches_time:
                cand_filter = {"_id": cand["_id"]} if "_id" in cand else {"id": cand.get("id")}
                await db["doctor_availability"].update_one(
                    cand_filter,
                    {"$set": {"booked": True, "status": "booked"}},
                )

    return {
        "status": "success",
        "payment_id": payment["id"],
        "appointment_id": apt_id,
        "amount_paise": payment.get("amount_paise"),
        "currency": payment.get("currency", "INR"),
        "provider_transaction_id": payload.razorpay_payment_id,
    }


@router.get("/{payment_id}/status")
async def get_payment_status(
    payment_id: str,
    request: Request,
) -> dict[str, Any]:
    settings = get_settings()
    principal = await get_principal(request)

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="MongoDB payment engine required")

    db = mongo_database.database()
    payment = await db["payments"].find_one({
        "tenant_id": principal.tenant_id,
        "id": payment_id,
    })
    if not payment:
        raise HTTPException(status_code=404, detail="Payment record not found")

    apt = await db["appointments"].find_one({"id": payment.get("appointment_id")})
    doctor = await db["doctors"].find_one({"id": payment.get("doctor_id")}) if payment.get("doctor_id") else None

    return {
        "payment": {
            "id": payment.get("id"),
            "amount_paise": payment.get("amount_paise"),
            "base_fee_paise": payment.get("base_fee_paise"),
            "platform_fee_paise": payment.get("platform_fee_paise"),
            "currency": payment.get("currency", "INR"),
            "status": payment.get("status"),
            "provider_transaction_id": payment.get("provider_transaction_id"),
            "razorpay_order_id": payment.get("razorpay_order_id"),
            "created_at": payment.get("created_at"),
        },
        "appointment": {
            "id": apt.get("id") if apt else None,
            "starts_at": apt.get("starts_at") if apt else None,
            "type": apt.get("type") if apt else None,
            "status": apt.get("status") if apt else None,
        },
        "doctor": {
            "full_name": doctor.get("full_name") if doctor else "Dr. Clinician",
            "specialty": doctor.get("specialty") if doctor else "General",
        },
    }


@router.post("/initiate", response_model=PaymentResponse, status_code=status.HTTP_201_CREATED)
async def initiate_payment(
    payload: PaymentInitiateRequest,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    session: Any = Depends(tenant_session),
    principal: Principal = Depends(require("payment:create")),
) -> PaymentResponse:
    settings = get_settings()
    if settings.mongodb_enabled:
        db = mongo_database.database()
        existing = await db["payments"].find_one({"idempotency_key": idempotency_key})
        if existing:
            return await _build_payment_response(db, principal.tenant_id, principal.user_id, existing)

        appointment = await db["appointments"].find_one({
            "id": str(payload.appointment_id),
            "tenant_id": str(principal.tenant_id),
            "patient_id": str(principal.user_id),
        })
        if appointment is None:
            raise HTTPException(status_code=404, detail="Appointment not found")
        if appointment.get("status") not in {"pending_payment", "payment_failed"}:
            raise HTTPException(status_code=409, detail="Appointment is not payable")

        doctor = await db["doctors"].find_one({
            "id": str(appointment.get("doctor_id")),
            "tenant_id": str(principal.tenant_id),
        })
        fee_paise = int(doctor.get("fee_paise", 50000)) if doctor else 50000
        payment_id = str(secrets.token_hex(16))

        rzp_client = get_razorpay_client()
        order_id = f"order_dev_{payment_id[:8]}"
        if rzp_client is not None:
            try:
                order_data = rzp_client.order.create({
                    "amount": fee_paise,
                    "currency": "INR",
                    "receipt": payment_id[:40],
                    "notes": {"appointment_id": str(payload.appointment_id), "patient_id": str(principal.user_id)},
                })
                order_id = order_data["id"]
            except Exception as exc:
                if settings.environment != "dev":
                    raise HTTPException(status_code=502, detail="Unable to create Razorpay order") from exc

        payment_doc = {
            "id": payment_id,
            "tenant_id": str(principal.tenant_id),
            "patient_id": str(principal.user_id),
            "appointment_id": str(payload.appointment_id),
            "idempotency_key": idempotency_key,
            "amount_paise": fee_paise,
            "currency": "INR",
            "provider": "razorpay",
            "provider_order_id": order_id,
            "status": "initiated",
            "created_at": datetime.now(UTC).isoformat(),
        }
        await db["payments"].insert_one(payment_doc)
        await db["appointments"].update_one(
            {"id": str(payload.appointment_id), "tenant_id": str(principal.tenant_id)},
            {"$set": {"payment_status": "pending"}}
        )
        return PaymentResponse(
            id=payment_id,
            appointment_id=str(payload.appointment_id),
            amount_paise=fee_paise,
            currency="INR",
            status="initiated",
            provider="razorpay",
            order_id=order_id,
            razorpay_key_id=settings.razorpay_key_id or "",
        )

    raise HTTPException(status_code=503, detail="No application database is configured")


@router.post("/{payment_id}/verify", response_model=PaymentResponse)
async def verify_payment(
    payment_id: UUID,
    payload: PaymentVerifyRequest,
    session: Any = Depends(tenant_session),
    principal: Principal = Depends(require("payment:verify")),
) -> PaymentResponse:
    settings = get_settings()
    if settings.mongodb_enabled:
        db = mongo_database.database()
        payment = await db["payments"].find_one({
            "tenant_id": str(principal.tenant_id),
            "$or": [{"id": str(payment_id)}, {"provider_order_id": str(payment_id)}],
        })
        if not payment:
            raise HTTPException(status_code=404, detail="Payment not found")
        if payment.get("status") in {"success", "captured"}:
            return await _build_payment_response(db, principal.tenant_id, principal.user_id, payment)

        provider_success = False
        rzp_client = get_razorpay_client()
        if rzp_client and payload.razorpay_signature and payload.razorpay_order_id:
            try:
                rzp_client.utility.verify_payment_signature({
                    "razorpay_order_id": payload.razorpay_order_id,
                    "razorpay_payment_id": payload.provider_transaction_id,
                    "razorpay_signature": payload.razorpay_signature,
                })
                provider_success = True
            except Exception:
                provider_success = False
        elif settings.environment == "dev" and payload.provider_transaction_id.startswith("pay_dev_"):
            provider_success = True

        new_status = "success" if provider_success else "failed"
        await db["payments"].update_one(
            {"_id": payment["_id"]},
            {"$set": {
                "status": new_status,
                "provider_transaction_id": payload.provider_transaction_id,
                "verified_at": datetime.now(UTC).isoformat(),
            }}
        )
        if provider_success and payment.get("appointment_id"):
            await db["appointments"].update_one(
                {"id": payment["appointment_id"], "tenant_id": str(principal.tenant_id)},
                {"$set": {"status": "confirmed", "payment_status": "success"}}
            )
            await ensure_patient_notification(
                tenant_id=str(principal.tenant_id),
                patient_id=str(principal.user_id),
                event_type="payment_success",
                subject="Payment received",
                body="Your payment was verified and your appointment is confirmed.",
            )
        payment["status"] = new_status
        payment["provider_transaction_id"] = payload.provider_transaction_id
        return await _build_payment_response(db, principal.tenant_id, principal.user_id, payment)

    raise HTTPException(status_code=503, detail="No application database is configured")


@router.post("/webhook", status_code=status.HTTP_204_NO_CONTENT)
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str | None = Header(default=None),
    x_razorpay_event_id: str | None = Header(default=None),
) -> None:
    settings = get_settings()
    body = await request.body()
    webhook_secret = settings.razorpay_webhook_secret or os.getenv("RAZORPAY_WEBHOOK_SECRET", "")

    if not x_razorpay_signature:
        raise HTTPException(status_code=401, detail="Webhook signature missing")
    if not webhook_secret:
        raise HTTPException(status_code=503, detail="Razorpay webhook verification is not configured")

    if not verify_webhook_signature(
        body=body,
        signature=x_razorpay_signature,
        secret=webhook_secret,
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    try:
        event = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid Razorpay webhook payload") from exc
    payment_entity = event.get("payload", {}).get("payment", {}).get("entity", {})
    refund_entity = event.get("payload", {}).get("refund", {}).get("entity", {})
    order_id = payment_entity.get("order_id")
    pay_tx_id = payment_entity.get("id") or refund_entity.get("payment_id")
    event_type = event.get("event")

    if not order_id and not pay_tx_id:
        return

    if settings.mongodb_enabled:
        db = mongo_database.database()
        if event_type in {"refund.created", "refund.processed", "refund.failed"}:
            if not x_razorpay_event_id:
                raise HTTPException(status_code=400, detail="Razorpay refund event ID is required")
            await reconcile_refund_webhook(
                db,
                mongo_database.client,
                event_id=x_razorpay_event_id,
                event=event,
            )
            return

        query_conditions = []
        if order_id:
            query_conditions.extend([{"razorpay_order_id": order_id}, {"provider_order_id": order_id}])
        if pay_tx_id:
            query_conditions.extend([{"provider_transaction_id": pay_tx_id}, {"razorpay_payment_id": pay_tx_id}])

        payment = await db["payments"].find_one({"$or": query_conditions})
        if not payment:
            return

        now_iso = datetime.now(UTC).isoformat()
        if event_type in {"payment.captured", "order.paid"}:
            # Out-of-order protection: Do not overwrite refunded or cancelled state
            if payment.get("status") in {"refunded", "cancelled"}:
                return

            if payment.get("status") == "captured":
                # Duplicate callbacks never create duplicates, but repair a
                # transiently missed doctor notification if necessary.
                appointment = await db["appointments"].find_one({"id": payment.get("appointment_id")})
                doctor = await db["doctors"].find_one({"tenant_id": payment.get("tenant_id"), "id": payment.get("doctor_id")})
                patient = await db["patients"].find_one({"tenant_id": payment.get("tenant_id"), "$or": [{"id": appointment.get("patient_id")} , {"user_id": appointment.get("patient_id")}]}) if appointment else None
                if appointment and doctor:
                    await ensure_doctor_appointment_notification(tenant_id=str(payment.get("tenant_id")), doctor_id=str(doctor.get("user_account_id") or doctor.get("user_id") or doctor.get("id")), appointment=appointment, patient_display_name=str((patient or {}).get("full_name") or "Patient"))
                return

            await db["payments"].update_one(
                {"id": payment["id"]},
                {
                    "$set": {
                        "status": "captured",
                        "provider_transaction_id": payment_entity.get("id") or payment.get("provider_transaction_id"),
                        "verified_at": now_iso,
                    }
                },
            )
            await db["appointments"].update_one(
                {"id": payment.get("appointment_id")},
                {
                    "$set": {
                        "status": "confirmed",
                        "payment_status": "captured",
                        "razorpay_payment_id": payment_entity.get("id") or payment.get("provider_transaction_id"),
                        "confirmed_at": now_iso,
                    }
                },
            )
            if payment.get("doctor_id") and payment.get("appointment_id"):
                try:
                    from teleconsult.services.payout_ledger import record_doctor_payout_ledger_entry
                    await record_doctor_payout_ledger_entry(
                        db=db,
                        tenant_id=str(payment.get("tenant_id")),
                        payment=payment,
                        appointment_id=str(payment.get("appointment_id")),
                        doctor_id=str(payment.get("doctor_id")),
                    )
                except Exception as payout_err:
                    logging.getLogger("uvicorn").error("Failed to record webhook payout ledger: %s", payout_err)
            appointment = await db["appointments"].find_one({"id": payment.get("appointment_id")})
            doctor = await db["doctors"].find_one({"tenant_id": payment.get("tenant_id"), "id": payment.get("doctor_id")})
            patient = await db["patients"].find_one({"tenant_id": payment.get("tenant_id"), "$or": [{"id": appointment.get("patient_id")} , {"user_id": appointment.get("patient_id")}]}) if appointment else None
            if appointment and doctor:
                await ensure_doctor_appointment_notification(tenant_id=str(payment.get("tenant_id")), doctor_id=str(doctor.get("user_account_id") or doctor.get("user_id") or doctor.get("id")), appointment=appointment, patient_display_name=str((patient or {}).get("full_name") or "Patient"))
        elif event_type in {"payment.failed", "order.payment_failed"}:
            if payment.get("status") in {"captured", "refunded"}:
                return
            await db["payments"].update_one(
                {"id": payment["id"]},
                {"$set": {"status": "failed", "failed_at": now_iso}},
            )
            await db["appointments"].update_one(
                {"id": payment.get("appointment_id")},
                {"$set": {"status": "payment_failed", "payment_status": "failed"}},
            )


@router.post("/{payment_id}/refund", response_model=RefundResponse)
async def request_refund(
    payment_id: UUID,
    session: Any = Depends(tenant_session),
    principal: Principal = Depends(require("payment:refund")),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> RefundResponse:
    settings = get_settings()
    if settings.mongodb_enabled:
        if not idempotency_key:
            raise HTTPException(status_code=422, detail="Idempotency-Key header is required")
        db = mongo_database.database()
        payment = await db["payments"].find_one({
            "tenant_id": str(principal.tenant_id),
            "patient_id": str(principal.user_id),
            "$or": [{"id": str(payment_id)}, {"provider_order_id": str(payment_id)}],
        })
        if not payment:
            raise HTTPException(status_code=404, detail="Payment not found")
        if payment.get("status") != "captured":
            raise HTTPException(status_code=409, detail="Payment is not eligible for refund")

        from teleconsult.services.refund_workflow import start_policy_refund
        refund = await start_policy_refund(
            db,
            mongo_database.client,
            tenant_id=str(principal.tenant_id),
            payment_id=str(payment.get("id") or payment_id),
            patient_id=str(principal.user_id),
            reason="Patient refund request under existing payment policy",
            idempotency_key=idempotency_key,
        )
        return RefundResponse(
            id=str(refund["id"]),
            status=str(refund["status"]),
            amount_paise=int(refund["amount_paise"]),
        )

    raise HTTPException(status_code=503, detail="No application database is configured")

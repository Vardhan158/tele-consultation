"""Missed Consultation, Versioned Refund Policy, Reschedule Transfer & Resolution API.

All endpoints enforce strict authentication, role-based authorization, tenant
isolation, integer-paise monetary calculations, and audit logging.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal, require
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.modules.patient_portal.appointment_access import (
    appointment_times,
    latest_payment,
    patient_identity_ids,
)
from teleconsult.services.appointment_lifecycle import reschedule_with_payment_transfer
from teleconsult.services.missed_consultation import (
    MISSED_CONSULTATION_STATUSES,
    reconcile_missed_appointments,
    report_consultation_issue,
)
from teleconsult.services.refund_policy import (
    DEFAULT_APPROVAL_STATUS,
    create_new_policy_version,
    get_or_seed_active_policy,
    get_policy_disclosure,
    get_policy_for_appointment,
    get_published_disclosure_policy,
    list_policy_versions,
)
from teleconsult.services.refund_workflow import (
    FAILED,
    PROCESSED_STATUSES,
    RESERVED_STATUSES,
    build_refund_acknowledgement,
    create_refund_request,
    quote_refund,
    retry_failed_refund,
)

router = APIRouter(tags=["resolution"])


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class PolicyUpdateRequest(BaseModel):
    rules: dict[str, Any]
    change_note: str = Field(min_length=5, max_length=500)
    effective_from: str | None = None
    approval_status: str = Field(default=DEFAULT_APPROVAL_STATUS)


class RefundQuoteRequest(BaseModel):
    reason_code: str | None = Field(default=None, max_length=64)
    requested_amount_paise: int | None = Field(default=None, gt=0)


class RefundCreateRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    reason_code: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, max_length=160)


class RescheduleTransferRequest(BaseModel):
    slot_id: str | None = None
    starts_at: str | None = None
    alternate_doctor_id: str | None = None
    patient_consent_alternate_doctor: bool = False
    reason: str = Field(default="Reschedule missed consultation", max_length=500)
    idempotency_key: str | None = Field(default=None, max_length=160)


class ReportIssueRequest(BaseModel):
    issue_type: str = Field(description="technical_failure | patient_no_show | doctor_no_show")
    description: str = Field(min_length=5, max_length=1000)


class SupportRecommendationRequest(BaseModel):
    recommendation: str = Field(
        description="recommend_reschedule | recommend_refund | escalate_finance | reject | close"
    )
    note: str = Field(min_length=3, max_length=1000)


class RetryRefundRequest(BaseModel):
    reason: str = Field(default="Safe retry of failed refund", max_length=500)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _require_db():
    if not get_settings().mongodb_enabled:
        raise HTTPException(503, "Database is unavailable")
    return mongo_database.database()


def _require_client():
    return getattr(mongo_database, "client", None) or getattr(mongo_database, "_client", None)


def _is_platform_admin(principal: Principal) -> bool:
    return "platform_admin" in principal.roles


def _is_clinic_or_platform_admin(principal: Principal) -> bool:
    return bool(principal.roles & {"platform_admin", "clinic_admin", "admin"})


async def _scoped_clinic_id(db: Any, principal: Principal) -> str | None:
    """Return clinic_id restriction for clinic-scoped admins; None for platform roles."""
    if principal.roles & {"platform_admin", "support", "support_supervisor", "supervisor", "finance", "refund_supervisor"}:
        return None
    if "clinic_admin" in principal.roles or "admin" in principal.roles:
        user_doc = await db["users"].find_one({"tenant_id": str(principal.tenant_id), "id": str(principal.user_id)})
        raw_clinic_id = (user_doc or {}).get("clinic_id")
        return str(raw_clinic_id) if raw_clinic_id else None
    return None


def _is_support_role(principal: Principal) -> bool:
    return bool(
        principal.roles
        & {"support", "support_supervisor", "supervisor", "platform_admin", "clinic_admin", "admin"}
    )


def _is_finance_or_approver(principal: Principal) -> bool:
    return bool(
        principal.roles
        & {"finance", "refund_supervisor", "supervisor", "platform_admin", "clinic_admin", "admin"}
    )


async def _find_doctor_ids(db: Any, principal: Principal) -> list[str]:
    ids = {str(principal.user_id)}
    doc = await db["doctors"].find_one({
        "tenant_id": str(principal.tenant_id),
        "$or": [{"id": str(principal.user_id)}, {"user_id": str(principal.user_id)}, {"user_account_id": str(principal.user_id)}],
    })
    if doc:
        for k in ("id", "user_id", "user_account_id"):
            if doc.get(k):
                ids.add(str(doc[k]))
    return list(ids)


async def _find_patient_appointment(db: Any, principal: Principal, appointment_id: str) -> dict[str, Any]:
    pids = await patient_identity_ids(db, principal)
    apt = await db["appointments"].find_one({
        "tenant_id": str(principal.tenant_id),
        "id": str(appointment_id),
    })
    if not apt:
        raise HTTPException(404, "Appointment not found")
    if str(apt.get("patient_id") or "") not in pids and not _is_clinic_or_platform_admin(principal) and not _is_support_role(principal):
        raise HTTPException(403, "Not authorized to access this appointment")
    return apt


def compute_available_actions(
    appointment: dict[str, Any],
    payment: dict[str, Any] | None,
    policy: dict[str, Any] | None,
    refunds: list[dict[str, Any]] | None = None,
    *,
    now: datetime | None = None,
) -> list[str]:
    """Compute backend-authoritative actions permitted for an appointment."""
    actions: list[str] = ["view_details"]
    status = str(appointment.get("status") or "").lower()
    res_status = str(appointment.get("resolution_status") or "none").lower()
    rules = (policy or {}).get("rules") or {}
    now_utc = now or datetime.now(UTC)

    is_transferred_origin = bool(appointment.get("payment_transferred_to_appointment_id"))
    if is_transferred_origin:
        if appointment.get("replaced_by_appointment_id"):
            actions.append("view_replacement")
        return actions

    refunds = refunds or []
    has_active_refund = any(str(r.get("status") or "") in RESERVED_STATUSES for r in refunds)
    has_processed_refund = any(str(r.get("status") or "") in PROCESSED_STATUSES for r in refunds)
    has_paid = bool(
        payment
        and str(payment.get("status") or "").lower() in {"captured", "refunded"}
        and int(payment.get("amount_paise") or payment.get("amount") or 0) > 0
    )
    remaining_paise = 0
    if payment and str(payment.get("status") or "").lower() == "captured":
        cap = int(payment.get("amount_paise") or payment.get("amount") or 0)
        done = int(payment.get("refunded_amount_paise") or 0)
        rsv = int(payment.get("refund_reserved_paise") or 0)
        remaining_paise = max(0, cap - done - rsv)

    if status == "completed":
        if has_processed_refund or has_active_refund:
            actions.append("track_resolution")
        return actions

    if has_active_refund or has_processed_refund:
        actions.append("track_resolution")
        if has_processed_refund:
            actions.append("download_acknowledgement")

    if status in {"confirmed", "checked_in", "in_progress"}:
        try:
            starts_at, _ = appointment_times(appointment)
            if starts_at > now_utc:
                if not has_active_refund:
                    actions.append("reschedule")
                    actions.append("cancel")
            else:
                actions.append("report_issue")
        except (ValueError, TypeError, KeyError):
            actions.append("report_issue")

    elif status in MISSED_CONSULTATION_STATUSES:
        free_limit = int(rules.get("free_reschedule_limit_per_chain", 1))
        used_count = int(appointment.get("free_reschedule_used_count") or 0)
        allow_resched_key = f"{status}_allow_free_reschedule" if status != "patient_no_show" else "patient_no_show_allow_reschedule"
        if not has_active_refund and rules.get(allow_resched_key, False) and used_count < free_limit:
            actions.append("reschedule_transfer")
        if not has_active_refund and has_paid and remaining_paise > 0:
            actions.append("request_refund")
        actions.append("report_issue")
        if res_status != "none":
            actions.append("track_resolution")

    elif status == "cancelled":
        if not has_active_refund and has_paid and remaining_paise > 0:
            actions.append("request_refund")
        if res_status != "none" or has_active_refund or has_processed_refund:
            actions.append("track_resolution")

    return list(dict.fromkeys(actions))


# ---------------------------------------------------------------------------
# Policy endpoints (public disclosure + platform_admin versioned management)
# ---------------------------------------------------------------------------

@router.get("/resolution/policy/disclosure")
async def public_policy_disclosure(
    clinic_id: str | None = Query(default=None, min_length=1, max_length=64),
) -> dict[str, Any]:
    """Read-only patient-facing cancellation & refund disclosure for booking/checkout."""
    db = _require_db()
    tenant_id = get_settings().default_tenant_id
    policy = await get_published_disclosure_policy(db, tenant_id, clinic_id=clinic_id)
    return get_policy_disclosure(policy)


@router.get("/resolution/policy")
async def get_active_policy(
    principal: Principal = Depends(require("platform:policy:read")),
) -> dict[str, Any]:
    db = _require_db()
    return await get_or_seed_active_policy(db, principal.tenant_id)


@router.get("/resolution/policy/versions")
async def get_policy_history(
    principal: Principal = Depends(require("platform:policy:read")),
) -> list[dict[str, Any]]:
    db = _require_db()
    return await list_policy_versions(db, principal.tenant_id)


@router.post("/resolution/policy", status_code=201)
async def publish_policy_version(
    payload: PolicyUpdateRequest,
    principal: Principal = Depends(require("platform:policy:write")),
) -> dict[str, Any]:
    if not _is_platform_admin(principal):
        raise HTTPException(403, "Only platform administrators may modify the cancellation and refund policy")
    db = _require_db()
    return await create_new_policy_version(
        db,
        principal.tenant_id,
        rules=payload.rules,
        actor_id=principal.user_id,
        actor_role="platform_admin",
        change_note=payload.change_note,
        effective_from=payload.effective_from,
        approval_status=payload.approval_status,
    )


# ---------------------------------------------------------------------------
# Patient resolution, quote, refund request, reschedule transfer & ack
# ---------------------------------------------------------------------------

@router.get("/resolution/appointments/{appointment_id}")
async def get_appointment_resolution(
    appointment_id: str,
    principal: Principal = Depends(require("appointment:read")),
) -> dict[str, Any]:
    db = _require_db()
    apt = await _find_patient_appointment(db, principal, appointment_id)
    apt_id = str(apt.get("id") or appointment_id)
    tenant_id = str(principal.tenant_id)

    payment = await latest_payment(db, tenant_id, apt_id)
    policy = await get_policy_for_appointment(db, tenant_id, apt)
    refunds_cursor = db["refunds"].find({"tenant_id": tenant_id, "appointment_id": apt_id}).sort("created_at", -1)
    refunds = await refunds_cursor.to_list(100)
    clean_refunds = []
    for r in refunds:
        item = dict(r)
        item.pop("_id", None)
        clean_refunds.append(item)

    res_cursor = db["appointment_resolutions"].find({"tenant_id": tenant_id, "appointment_id": apt_id}).sort("created_at", -1)
    cases = await res_cursor.to_list(50)
    clean_cases = []
    for c in cases:
        item = dict(c)
        item.pop("_id", None)
        clean_cases.append(item)

    events_cursor = db["appointment_events"].find({"tenant_id": tenant_id, "appointment_id": apt_id}).sort("created_at", 1)
    events = await events_cursor.to_list(100)
    timeline = [
        {
            "from_status": e.get("from_status"),
            "to_status": e.get("to_status"),
            "resolution_status": e.get("resolution_status"),
            "reason": e.get("reason"),
            "actor_role": e.get("actor_role"),
            "created_at": e.get("created_at"),
        }
        for e in events
    ]

    pay_summary = None
    if payment:
        pay_summary = {
            "id": str(payment.get("id") or ""),
            "status": str(payment.get("status") or ""),
            "amount_paise": int(payment.get("amount_paise") or payment.get("amount") or 0),
            "base_fee_paise": int(payment.get("base_fee_paise") or 0) if payment.get("base_fee_paise") is not None else None,
            "platform_fee_paise": int(payment.get("platform_fee_paise") or 0) if payment.get("platform_fee_paise") is not None else None,
            "refunded_amount_paise": int(payment.get("refunded_amount_paise") or 0),
            "refund_reserved_paise": int(payment.get("refund_reserved_paise") or 0),
            "refund_status": payment.get("refund_status"),
            "currency": str(payment.get("currency") or "INR"),
            "provider_transaction_id": payment.get("provider_transaction_id") or payment.get("razorpay_payment_id"),
            "transferred_to_appointment_id": payment.get("transferred_to_appointment_id"),
            "transferred_from_appointment_id": payment.get("transferred_from_appointment_id"),
        }

    return {
        "appointment_id": apt_id,
        "status": str(apt.get("status") or ""),
        "resolution_status": str(apt.get("resolution_status") or "none"),
        "resolution_reason": apt.get("resolution_reason"),
        "starts_at": apt.get("starts_at"),
        "ends_at": apt.get("ends_at"),
        "checked_in_at": apt.get("checked_in_at"),
        "completed_at": apt.get("completed_at"),
        "session_started_at": apt.get("session_started_at"),
        "session_ended_at": apt.get("session_ended_at"),
        "patient_attendance": apt.get("patient_attendance") or {},
        "doctor_attendance": apt.get("doctor_attendance") or {},
        "reschedule_chain_id": apt.get("reschedule_chain_id"),
        "rescheduled_from_appointment_id": apt.get("rescheduled_from_appointment_id"),
        "replaced_by_appointment_id": apt.get("replaced_by_appointment_id"),
        "payment_transferred_to_appointment_id": apt.get("payment_transferred_to_appointment_id"),
        "payment_transferred_from_appointment_id": apt.get("payment_transferred_from_appointment_id"),
        "free_reschedule_used_count": int(apt.get("free_reschedule_used_count") or 0),
        "payment": pay_summary,
        "policy_disclosure": get_policy_disclosure(policy),
        "refunds": clean_refunds,
        "resolution_cases": clean_cases,
        "timeline": timeline,
        "available_actions": compute_available_actions(apt, payment, policy, clean_refunds),
    }


@router.post("/resolution/appointments/{appointment_id}/refund-quote")
async def get_appointment_refund_quote(
    appointment_id: str,
    payload: RefundQuoteRequest,
    principal: Principal = Depends(require("appointment:read")),
) -> dict[str, Any]:
    db = _require_db()
    apt = await _find_patient_appointment(db, principal, appointment_id)
    payment = await latest_payment(db, principal.tenant_id, str(apt.get("id") or appointment_id))
    if not payment:
        raise HTTPException(404, "No payment record found for this appointment")
    is_privileged = _is_clinic_or_platform_admin(principal) or _is_finance_or_approver(principal)
    patient_scope = None if (is_privileged or _is_support_role(principal)) else str(payment.get("patient_id") or principal.user_id)
    effective_reason_code = payload.reason_code if is_privileged else None
    return await quote_refund(
        db,
        tenant_id=principal.tenant_id,
        payment_id=str(payment["id"]),
        reason_code=effective_reason_code,
        requested_amount_paise=payload.requested_amount_paise,
        patient_id=patient_scope,
    )


@router.post("/resolution/appointments/{appointment_id}/refund-request", status_code=201)
async def request_appointment_refund(
    appointment_id: str,
    payload: RefundCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(require("payment:refund")),
) -> dict[str, Any]:
    db = _require_db()
    client = _require_client()
    apt = await _find_patient_appointment(db, principal, appointment_id)
    apt_id = str(apt.get("id") or appointment_id)
    payment = await latest_payment(db, principal.tenant_id, apt_id)
    if not payment:
        raise HTTPException(404, "No payment record found for this appointment")

    key = (idempotency_key or payload.idempotency_key or "").strip()
    if len(key) < 8:
        key = f"rfd-req-{apt_id}-{uuid4().hex[:10]}"

    # Calculate policy-authoritative quote server-side; NEVER accept client refund amount
    # or allow non-privileged callers to override fault classification reason codes.
    is_privileged = _is_clinic_or_platform_admin(principal) or _is_finance_or_approver(principal)
    effective_reason_code = payload.reason_code if is_privileged else None
    quote = await quote_refund(
        db,
        tenant_id=principal.tenant_id,
        payment_id=str(payment["id"]),
        reason_code=effective_reason_code,
    )
    if not quote["eligible"] or int(quote["refundable_amount_paise"]) <= 0:
        raise HTTPException(409, quote.get("explanation") or "This appointment is not eligible for a refund under the policy")

    refund = await create_refund_request(
        db,
        client,
        tenant_id=principal.tenant_id,
        payment_id=str(payment["id"]),
        requester_id=principal.user_id,
        requester_role=next(iter(principal.roles), "patient"),
        reason=payload.reason,
        idempotency_key=key,
        amount_paise=int(quote["refundable_amount_paise"]),
        clinic_id=str(apt.get("clinic_id") or "") or None,
    )

    # Store immutable policy breakdown snapshot on the refund document
    snapshot_fields = {
        "refund_reason_code": quote["reason_code"],
        "policy_version": quote["policy_version"],
        "consultation_fee_paise": quote["consultation_fee_paise"],
        "platform_fee_paise": quote["platform_fee_paise"],
        "consultation_fee_deduction_paise": quote["consultation_fee_deduction_paise"],
        "platform_fee_deduction_paise": quote["platform_fee_deduction_paise"],
        "gateway_fee_deduction_paise": quote["gateway_fee_deduction_paise"],
        "processing_fee_deduction_paise": quote["processing_fee_deduction_paise"],
        "retained_amount_paise": quote["retained_amount_paise"],
        "remaining_refundable_paise": quote["remaining_refundable_paise"],
        "requires_manual_review": quote["requires_manual_review"],
        "manual_review_reason": quote.get("manual_review_reason"),
    }
    await db["refunds"].update_one(
        {"tenant_id": principal.tenant_id, "id": refund["id"]},
        {"$set": snapshot_fields},
    )
    refund.update(snapshot_fields)
    refund.pop("_id", None)
    return {"refund": refund, "quote": quote}


@router.get("/resolution/appointments/{appointment_id}/alternate-doctors")
async def list_alternate_doctors_for_reschedule(
    appointment_id: str,
    principal: Principal = Depends(require("appointment:read")),
) -> list[dict[str, Any]]:
    """Return active approved doctors for optional alternate-doctor rescheduling."""
    db = _require_db()
    apt = await _find_patient_appointment(db, principal, appointment_id)
    orig_doc_id = str(apt.get("doctor_id") or "")
    cursor = db["doctors"].find({
        "tenant_id": str(principal.tenant_id),
        "active": True,
        "approval_status": "approved",
        "approved_for_consultation": True,
        "suspended": {"$ne": True},
    }).sort("full_name", 1)
    docs = await cursor.to_list(100)
    results = []
    for d in docs:
        did = str(d.get("id") or d.get("user_id") or "")
        if did == orig_doc_id:
            continue
        fee = int(d.get("fee_paise") or 0)
        plat = int(d.get("platform_fee_paise") or 0)
        results.append({
            "id": did,
            "full_name": d.get("full_name") or "Doctor",
            "specialty": d.get("specialty") or "Specialist",
            "clinic_name": d.get("clinic_name") or "Kaizen Care",
            "base_fee_paise": fee,
            "platform_fee_paise": plat,
            "total_payable_paise": fee + plat,
            "currency": d.get("currency") or "INR",
        })
    return results


@router.post("/resolution/appointments/{appointment_id}/reschedule", status_code=201)
async def reschedule_missed_with_transfer(
    appointment_id: str,
    payload: RescheduleTransferRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(require("appointment:write")),
) -> dict[str, Any]:
    db = _require_db()
    client = _require_client()
    apt = await _find_patient_appointment(db, principal, appointment_id)
    pids = await patient_identity_ids(db, principal)
    key = (idempotency_key or payload.idempotency_key or "").strip() or None
    return await reschedule_with_payment_transfer(
        db,
        client=client,
        tenant_id=principal.tenant_id,
        appointment_id=str(apt.get("id") or appointment_id),
        actor_id=principal.user_id,
        actor_role=next(iter(principal.roles), "patient"),
        slot_id=payload.slot_id,
        starts_at=payload.starts_at,
        alternate_doctor_id=payload.alternate_doctor_id,
        patient_consent_alternate_doctor=payload.patient_consent_alternate_doctor,
        reason=payload.reason,
        idempotency_key=key,
        patient_identity_ids=pids if not _is_clinic_or_platform_admin(principal) else None,
        override_policy=_is_clinic_or_platform_admin(principal),
    )


@router.post("/resolution/appointments/{appointment_id}/report-issue", status_code=201)
async def patient_report_issue(
    appointment_id: str,
    payload: ReportIssueRequest,
    principal: Principal = Depends(require("appointment:write")),
) -> dict[str, Any]:
    db = _require_db()
    apt = await _find_patient_appointment(db, principal, appointment_id)
    return await report_consultation_issue(
        db,
        tenant_id=principal.tenant_id,
        appointment_id=str(apt.get("id") or appointment_id),
        actor_id=principal.user_id,
        actor_role="patient",
        issue_type=payload.issue_type,
        description=payload.description,
    )


@router.get("/resolution/refunds/{refund_id}/acknowledgement")
async def get_refund_acknowledgement(
    refund_id: str,
    principal: Principal = Depends(require("payment:read")),
) -> dict[str, Any]:
    db = _require_db()
    patient_scope = None if (_is_clinic_or_platform_admin(principal) or _is_finance_or_approver(principal) or _is_support_role(principal)) else str(principal.user_id)
    return await build_refund_acknowledgement(
        db,
        tenant_id=principal.tenant_id,
        refund_id=refund_id,
        patient_id=patient_scope,
    )


@router.get("/resolution/refunds/{refund_id}/acknowledgement/download")
async def download_refund_acknowledgement(
    refund_id: str,
    principal: Principal = Depends(require("payment:read")),
) -> PlainTextResponse:
    db = _require_db()
    patient_scope = None if (_is_clinic_or_platform_admin(principal) or _is_finance_or_approver(principal) or _is_support_role(principal)) else str(principal.user_id)
    ack = await build_refund_acknowledgement(
        db,
        tenant_id=principal.tenant_id,
        refund_id=refund_id,
        patient_id=patient_scope,
    )
    text = (
        "KAIZEN CARE TELEHEALTH — OFFICIAL REFUND ACKNOWLEDGEMENT\n"
        f"Acknowledgement No: {ack['acknowledgement_number']}\n"
        f"Refund ID: {ack['refund_id']}\n"
        f"Status: {ack['status']}\n"
        f"Booking ID: {ack['booking_id']}\n"
        f"Payment Reference: {ack['payment_reference'] or 'N/A'}\n"
        f"Gateway Refund ID: {ack['gateway_refund_id'] or 'Pending settlement'}\n"
        "--------------------------------------------------\n"
        f"Refund Amount: {ack['amount_formatted']} ({ack['currency']})\n"
        f"Policy Version: v{ack['policy_version']}\n"
        f"Reason Code: {ack['refund_reason_code'] or 'N/A'}\n"
        f"Reason: {ack['reason']}\n"
        f"Consultation Fee Deduction: ₹{ack['consultation_fee_deduction_paise'] / 100:.2f}\n"
        f"Platform Fee Deduction: ₹{ack['platform_fee_deduction_paise'] / 100:.2f}\n"
        f"Gateway Fee Deduction: ₹{ack['gateway_fee_deduction_paise'] / 100:.2f}\n"
        f"Processing Fee Deduction: ₹{ack['processing_fee_deduction_paise'] / 100:.2f}\n"
        f"Requested At: {ack['requested_at'] or 'N/A'}\n"
        f"Processed At: {ack['processed_at'] or 'Pending'}\n"
        f"Mode: {'Test Mode (Razorpay Test)' if ack['test_mode'] else 'Standard'}\n"
        "--------------------------------------------------\n"
    )
    return PlainTextResponse(
        text,
        headers={"Content-Disposition": f'attachment; filename="{ack["acknowledgement_number"]}.txt"'},
    )


# ---------------------------------------------------------------------------
# Doctor endpoints: attendance timeline + report issue
# ---------------------------------------------------------------------------

@router.get("/doctor/appointments/{appointment_id}/attendance")
async def doctor_get_appointment_attendance(
    appointment_id: str,
    principal: Principal = Depends(require("doctor:appointment:read")),
) -> dict[str, Any]:
    db = _require_db()
    doctor_ids = await _find_doctor_ids(db, principal)
    apt = await db["appointments"].find_one({"tenant_id": str(principal.tenant_id), "id": str(appointment_id)})
    if not apt:
        raise HTTPException(404, "Appointment not found")
    if str(apt.get("doctor_id") or "") not in doctor_ids and not _is_clinic_or_platform_admin(principal):
        raise HTTPException(403, "Not authorized to inspect this appointment")
    events_cursor = db["video_session_events"].find({
        "tenant_id": str(principal.tenant_id),
        "appointment_id": str(appointment_id),
    }).sort("created_at", 1)
    events = await events_cursor.to_list(100)
    return {
        "appointment_id": str(apt.get("id") or appointment_id),
        "status": str(apt.get("status") or ""),
        "resolution_status": str(apt.get("resolution_status") or "none"),
        "checked_in_at": apt.get("checked_in_at"),
        "session_started_at": apt.get("session_started_at"),
        "session_ended_at": apt.get("session_ended_at"),
        "completed_at": apt.get("completed_at"),
        "patient_attendance": apt.get("patient_attendance") or {},
        "doctor_attendance": apt.get("doctor_attendance") or {},
        "events": [
            {
                "event_type": e.get("event_type"),
                "actor_role": e.get("actor_role"),
                "source": e.get("source"),
                "created_at": e.get("created_at"),
            }
            for e in events
        ],
    }


@router.post("/doctor/appointments/{appointment_id}/report-issue", status_code=201)
async def doctor_report_issue(
    appointment_id: str,
    payload: ReportIssueRequest,
    principal: Principal = Depends(require("doctor:appointment:write")),
) -> dict[str, Any]:
    db = _require_db()
    doctor_ids = await _find_doctor_ids(db, principal)
    apt = await db["appointments"].find_one({"tenant_id": str(principal.tenant_id), "id": str(appointment_id)})
    if not apt:
        raise HTTPException(404, "Appointment not found")
    if str(apt.get("doctor_id") or "") not in doctor_ids:
        raise HTTPException(403, "Only the assigned doctor may report an issue for this appointment")
    if payload.issue_type not in {"technical_failure", "patient_no_show"}:
        raise HTTPException(422, "Doctors may report 'technical_failure' or 'patient_no_show'")
    return await report_consultation_issue(
        db,
        tenant_id=principal.tenant_id,
        appointment_id=str(apt.get("id") or appointment_id),
        actor_id=principal.user_id,
        actor_role="doctor",
        issue_type=payload.issue_type,
        description=payload.description,
    )


# ---------------------------------------------------------------------------
# Support endpoints: view resolution queue + record recommendation only
# (Support NEVER executes refunds directly and NEVER receives clinical records)
# ---------------------------------------------------------------------------

@router.get("/support/resolutions")
async def support_list_resolutions(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require("support:read")),
) -> list[dict[str, Any]]:
    if not _is_support_role(principal):
        raise HTTPException(403, "Support authorization required")
    db = _require_db()
    clinic_id = await _scoped_clinic_id(db, principal)
    query: dict[str, Any] = {"tenant_id": str(principal.tenant_id)}
    if status_filter:
        query["status"] = status_filter
    cursor = db["appointment_resolutions"].find(query).sort("created_at", -1)
    docs = await cursor.to_list(limit)
    out = []
    for d in docs:
        apt = await db["appointments"].find_one({"tenant_id": str(principal.tenant_id), "id": str(d.get("appointment_id") or "")})
        if clinic_id and str((apt or {}).get("clinic_id") or "") != clinic_id:
            continue
        pay = await latest_payment(db, str(principal.tenant_id), str(d.get("appointment_id") or ""))
        out.append({
            "id": str(d.get("id") or ""),
            "appointment_id": str(d.get("appointment_id") or ""),
            "issue_type": d.get("issue_type"),
            "reported_by_role": d.get("reported_by_role"),
            "description": d.get("description"),
            "status": d.get("status"),
            "recommendation": d.get("recommendation"),
            "history": d.get("history") or [],
            "created_at": d.get("created_at"),
            "updated_at": d.get("updated_at"),
            # Minimal operational context only — NO clinical notes/SOAP/prescriptions
            "appointment_status": (apt or {}).get("status"),
            "resolution_status": (apt or {}).get("resolution_status"),
            "starts_at": (apt or {}).get("starts_at"),
            "payment_status": (pay or {}).get("status"),
            "payment_amount_paise": int((pay or {}).get("amount_paise") or 0) if pay else 0,
            "refund_status": (pay or {}).get("refund_status"),
            "refund_policy_version": (apt or {}).get("refund_policy_version"),
        })
    return out


@router.post("/support/resolutions/{resolution_id}/recommend")
async def support_recommend_resolution(
    resolution_id: str,
    payload: SupportRecommendationRequest,
    principal: Principal = Depends(require("support:read")),
) -> dict[str, Any]:
    if not _is_support_role(principal):
        raise HTTPException(403, "Support authorization required")
    allowed = {"recommend_reschedule", "recommend_refund", "escalate_finance", "reject", "close"}
    rec = payload.recommendation.strip().lower()
    if rec not in allowed:
        raise HTTPException(422, f"Recommendation must be one of: {', '.join(sorted(allowed))}")

    db = _require_db()
    clinic_id = await _scoped_clinic_id(db, principal)
    now_iso = datetime.now(UTC).isoformat()
    case = await db["appointment_resolutions"].find_one({"tenant_id": str(principal.tenant_id), "id": resolution_id})
    if not case:
        raise HTTPException(404, "Resolution case not found")
    if clinic_id:
        apt = await db["appointments"].find_one({"tenant_id": str(principal.tenant_id), "id": str(case.get("appointment_id") or "")})
        if str((apt or {}).get("clinic_id") or "") != clinic_id:
            raise HTTPException(404, "Resolution case not found")

    new_status = (
        "under_review" if rec in {"recommend_refund", "escalate_finance"}
        else "resolution_available" if rec == "recommend_reschedule"
        else "rejected" if rec == "reject"
        else "resolved"
    )
    entry = {
        "actor_id": principal.user_id,
        "actor_role": next(iter(principal.roles), "support"),
        "action": rec,
        "note": payload.note[:1000],
        "created_at": now_iso,
    }
    await db["appointment_resolutions"].update_one(
        {"tenant_id": str(principal.tenant_id), "id": resolution_id},
        {"$set": {"status": new_status, "recommendation": rec, "updated_at": now_iso}, "$push": {"history": entry}},
    )
    await db["appointments"].update_one(
        {"tenant_id": str(principal.tenant_id), "id": str(case.get("appointment_id") or "")},
        {"$set": {"resolution_status": new_status, "updated_at": now_iso}},
    )
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": str(principal.tenant_id),
        "actor_id": principal.user_id,
        "actor_role": next(iter(principal.roles), "support"),
        "action": f"resolution.support.{rec}",
        "resource_type": "appointment_resolution",
        "resource_id": resolution_id,
        "target_id": str(case.get("appointment_id") or ""),
        "metadata": {"recommendation": rec, "new_status": new_status},
        "created_at": now_iso,
    })
    return {"id": resolution_id, "status": new_status, "recommendation": rec, "updated_at": now_iso}


# ---------------------------------------------------------------------------
# Finance / Admin endpoints: retry failed refund, reconcile missed, live metrics
# ---------------------------------------------------------------------------

@router.post("/resolution/refunds/{refund_id}/retry")
async def finance_retry_failed_refund(
    refund_id: str,
    payload: RetryRefundRequest,
    request: Request,
    principal: Principal = Depends(require("payment:read")),
) -> dict[str, Any]:
    if not _is_finance_or_approver(principal):
        raise HTTPException(403, "Finance or authorized approver permission required")
    db = _require_db()
    clinic_id = await _scoped_clinic_id(db, principal)
    if clinic_id:
        ref_doc = await db["refunds"].find_one({"tenant_id": str(principal.tenant_id), "id": refund_id})
        if not ref_doc:
            raise HTTPException(404, "Refund not found")
        apt_doc = await db["appointments"].find_one({
            "tenant_id": str(principal.tenant_id),
            "id": str(ref_doc.get("appointment_id") or ""),
        })
        if str((apt_doc or {}).get("clinic_id") or ref_doc.get("clinic_id") or "") != clinic_id:
            raise HTTPException(404, "Refund not found")
    client = _require_client()
    refund = await retry_failed_refund(
        db,
        client,
        tenant_id=principal.tenant_id,
        refund_id=refund_id,
        actor_id=principal.user_id,
        actor_role=next(iter(principal.roles), "finance"),
        reason=payload.reason,
    )
    refund.pop("_id", None)
    return refund


@router.post("/resolution/reconcile-missed")
async def trigger_missed_reconciliation(
    dry_run: bool = Query(default=False),
    principal: Principal = Depends(require("clinic:admin")),
) -> dict[str, Any]:
    if not _is_clinic_or_platform_admin(principal):
        raise HTTPException(403, "Admin access required")
    db = _require_db()
    return await reconcile_missed_appointments(db, tenant_id=principal.tenant_id, dry_run=dry_run)


@router.get("/admin/resolution-metrics")
async def get_admin_resolution_metrics(
    principal: Principal = Depends(require("clinic:admin")),
) -> dict[str, Any]:
    """Live DB-backed missed consultation, refund liability, and fee retention metrics."""
    if not _is_clinic_or_platform_admin(principal):
        raise HTTPException(403, "Admin access required")
    db = _require_db()
    tenant_id = str(principal.tenant_id)
    is_platform = _is_platform_admin(principal)
    clinic_id: str | None = None
    if not is_platform:
        user_doc = await db["users"].find_one({"tenant_id": tenant_id, "id": str(principal.user_id)})
        raw_clinic_id = (user_doc or {}).get("clinic_id")
        if raw_clinic_id:
            clinic_id = str(raw_clinic_id)

    apt_query: dict[str, Any] = {"tenant_id": tenant_id}
    if clinic_id:
        apt_query["clinic_id"] = clinic_id
    apts = await db["appointments"].find(apt_query).to_list(10000)
    clinic_apt_ids = [str(a.get("id")) for a in apts if a.get("id")]

    counts = {
        "patient_no_show": 0,
        "doctor_no_show": 0,
        "technical_failure": 0,
        "not_conducted": 0,
        "cancelled": 0,
        "rescheduled": 0,
        "completed": 0,
        "review_required": 0,
        "pending_resolution": 0,
    }
    for a in apts:
        st = str(a.get("status") or "").lower()
        rs = str(a.get("resolution_status") or "none").lower()
        if st in counts:
            counts[st] += 1
        elif st == "no_show":
            counts["patient_no_show"] += 1
        if rs == "review_required":
            counts["review_required"] += 1
        if rs in {"review_required", "resolution_available", "reschedule_requested", "refund_requested", "under_review"}:
            counts["pending_resolution"] += 1

    refund_query: dict[str, Any] = {"tenant_id": tenant_id}
    adjustment_query: dict[str, Any] = {"tenant_id": tenant_id}
    if clinic_id:
        refund_query["$or"] = [
            {"clinic_id": clinic_id},
            {"appointment_id": {"$in": clinic_apt_ids}},
        ]
        adjustment_query["$or"] = [
            {"clinic_id": clinic_id},
            {"appointment_id": {"$in": clinic_apt_ids}},
        ]
    refunds = await db["refunds"].find(refund_query).to_list(10000)
    pending_refund_liability_paise = 0
    processed_refund_paise = 0
    failed_refund_count = 0
    retained_fees_paise = 0
    gateway_deductions_paise = 0
    for r in refunds:
        st = str(r.get("status") or "")
        amt = int(r.get("amount_paise") or 0)
        if st in RESERVED_STATUSES:
            pending_refund_liability_paise += amt
        elif st in PROCESSED_STATUSES:
            processed_refund_paise += amt
            retained_fees_paise += int(r.get("retained_amount_paise") or 0)
            gateway_deductions_paise += int(r.get("gateway_fee_deduction_paise") or 0)
        elif st == FAILED:
            failed_refund_count += 1

    adjustments = await db["payout_adjustments"].find(adjustment_query).to_list(10000)
    payout_adjustment_total_paise = sum(
        abs(int(a.get("adjustment_amount_paise") if a.get("adjustment_amount_paise") is not None else (a.get("amount_paise") or 0)))
        for a in adjustments
    )

    active_policy = await get_or_seed_active_policy(db, tenant_id)
    now_iso = datetime.now(UTC).isoformat()

    return {
        "scope": "platform" if is_platform else "clinic",
        "clinic_id": clinic_id,
        "generated_at": now_iso,
        "policy_version": int(active_policy.get("version") or 1),
        "policy_approval_status": active_policy.get("approval_status"),
        "appointment_counts": counts,
        "refund_metrics": {
            "pending_refund_liability_paise": pending_refund_liability_paise,
            "processed_refund_paise": processed_refund_paise,
            "failed_refund_count": failed_refund_count,
            "retained_fees_paise": retained_fees_paise,
            "retained_fee_bucket": "platform_retained_fees",
            "gateway_deductions_paise": gateway_deductions_paise,
            "total_refund_requests": len(refunds),
        },
        "payout_adjustments": {
            "count": len(adjustments),
            "total_amount_paise": payout_adjustment_total_paise,
        },
    }

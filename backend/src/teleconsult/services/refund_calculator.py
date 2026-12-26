"""Centralized integer-paise Refund Calculator (single source of truth).

Never uses floating-point arithmetic for monetary totals or trusts client-sent
refund amounts. All percentages are computed with Decimal ROUND_HALF_UP directly
into integer paise, capped strictly by remaining refundable balance.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from teleconsult.kernel.timezone import to_utc_datetime
from teleconsult.services.refund_policy import DEFAULT_POLICY_RULES

REASON_CODES = frozenset({
    "patient_cancelled",
    "doctor_cancelled",
    "patient_no_show",
    "doctor_no_show",
    "technical_failure",
    "not_conducted",
    "duplicate_payment",
    "exception_refund",
})


def _pct_of_paise(amount_paise: int, pct: int | float) -> int:
    if amount_paise <= 0 or pct <= 0:
        return 0
    if pct >= 100:
        return int(amount_paise)
    result = (Decimal(str(amount_paise)) * Decimal(str(pct)) / Decimal("100")).quantize(
        Decimal("1"),
        rounding=ROUND_HALF_UP,
    )
    return max(0, min(int(amount_paise), int(result)))


def resolve_fee_split_paise(
    payment: dict[str, Any],
    appointment: dict[str, Any] | None = None,
) -> tuple[int, int, int]:
    """Return (captured_paise, consultation_fee_paise, platform_fee_paise) cleanly."""
    captured_raw = payment.get("amount_paise")
    if captured_raw is None:
        captured_raw = payment.get("amount")
    captured = int(captured_raw) if isinstance(captured_raw, (int, float)) and not isinstance(captured_raw, bool) else 0
    captured = max(0, captured)

    raw_base = payment.get("base_fee_paise")
    if raw_base is None and appointment:
        raw_base = appointment.get("base_fee_paise")
    raw_plat = payment.get("platform_fee_paise")
    if raw_plat is None and appointment:
        raw_plat = appointment.get("platform_fee_paise")

    has_base = isinstance(raw_base, (int, float)) and not isinstance(raw_base, bool) and int(raw_base) >= 0
    has_plat = isinstance(raw_plat, (int, float)) and not isinstance(raw_plat, bool) and int(raw_plat) >= 0

    if has_base and has_plat:
        base = int(raw_base)
        plat = int(raw_plat)
        if base + plat == captured:
            return captured, base, plat
        if base + plat > 0:
            # Clamp proportionally if captured differs from original split
            scaled_plat = min(captured, plat)
            return captured, max(0, captured - scaled_plat), scaled_plat
    elif has_base:
        base = min(captured, int(raw_base))
        return captured, base, max(0, captured - base)
    elif has_plat:
        plat = min(captured, int(raw_plat))
        return captured, max(0, captured - plat), plat

    return captured, captured, 0


def calculate_refund(
    *,
    payment: dict[str, Any],
    appointment: dict[str, Any] | None,
    policy: dict[str, Any],
    reason_code: str,
    remaining_refundable_paise: int,
    already_refunded_paise: int = 0,
    reserved_refund_paise: int = 0,
    requested_amount_paise: int | None = None,
    now: datetime | None = None,
    free_reschedule_used_count: int = 0,
    clinic_timezone: str = "Asia/Kolkata",
) -> dict[str, Any]:
    """Compute authoritative refund quotation strictly from policy & server state."""
    reason = str(reason_code or "").strip().lower()
    if reason not in REASON_CODES:
        raise ValueError(f"Unsupported refund reason code: {reason_code}")

    rules = {**DEFAULT_POLICY_RULES, **(policy.get("rules") or {})}
    now_utc = (now or datetime.now(UTC))
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)
    else:
        now_utc = now_utc.astimezone(UTC)

    captured_paise, consultation_fee_paise, platform_fee_paise = resolve_fee_split_paise(payment, appointment)
    remaining_paise = max(0, int(remaining_refundable_paise))
    already_ref = max(0, int(already_refunded_paise))
    reserved_ref = max(0, int(reserved_refund_paise))
    free_limit = int(rules["free_reschedule_limit_per_chain"])
    free_reschedule_available = int(free_reschedule_used_count) < free_limit

    hours_before_start: float | None = None
    if appointment and appointment.get("starts_at"):
        try:
            starts_utc = to_utc_datetime(appointment["starts_at"], default_tz=clinic_timezone)
            hours_before_start = (starts_utc - now_utc).total_seconds() / 3600.0
        except (ValueError, TypeError):
            hours_before_start = None

    consultation_pct: int | float = 0
    platform_pct: int | float = 0
    requires_manual_review = False
    manual_review_reason: str | None = None
    eligible_reschedule = False
    rule_applied = reason
    explanation = ""

    # Determine rule percentages strictly from versioned DB policy
    if reason == "patient_cancelled":
        full_min = float(rules["patient_cancel_full_refund_min_hours"])
        partial_min = float(rules["patient_cancel_partial_refund_min_hours"])
        if hours_before_start is None:
            requires_manual_review = True
            manual_review_reason = "Appointment timestamp unavailable for automatic cancellation window check"
            rule_applied = "patient_cancel_missing_timestamp"
            explanation = "Scheduled time is missing; routed for manual review."
        elif hours_before_start >= full_min:
            consultation_pct = rules["patient_cancel_full_consultation_refund_pct"]
            platform_pct = rules["patient_cancel_full_platform_refund_pct"]
            rule_applied = f"patient_cancel_gte_{int(full_min)}h"
            explanation = f"Cancelled {int(full_min)}+ hours before start."
        elif hours_before_start >= partial_min:
            consultation_pct = rules["patient_cancel_partial_consultation_refund_pct"]
            platform_pct = rules["patient_cancel_partial_platform_refund_pct"]
            rule_applied = f"patient_cancel_gte_{int(partial_min)}h_lt_{int(full_min)}h"
            explanation = f"Cancelled between {int(partial_min)} and {int(full_min)} hours before start."
        else:
            consultation_pct = rules["patient_cancel_late_consultation_refund_pct"]
            platform_pct = rules["patient_cancel_late_platform_refund_pct"]
            rule_applied = f"patient_cancel_lt_{int(partial_min)}h"
            explanation = f"Cancelled less than {int(partial_min)} hours before start."
        if hours_before_start is not None and hours_before_start >= float(rules["reschedule_min_hours_before_start"]):
            eligible_reschedule = True

    elif reason == "doctor_cancelled":
        consultation_pct = rules["doctor_cancel_consultation_refund_pct"]
        platform_pct = rules["doctor_cancel_platform_refund_pct"]
        eligible_reschedule = bool(rules["doctor_cancel_allow_free_reschedule"])
        rule_applied = "doctor_cancelled"
        explanation = "Consultation cancelled by doctor."

    elif reason == "doctor_no_show":
        consultation_pct = rules["doctor_no_show_consultation_refund_pct"]
        platform_pct = rules["doctor_no_show_platform_refund_pct"]
        eligible_reschedule = bool(rules["doctor_no_show_allow_free_reschedule"])
        requires_manual_review = bool(rules["doctor_no_show_requires_manual_review"])
        if requires_manual_review:
            manual_review_reason = "Policy requires manual review for doctor no-show refunds"
        rule_applied = "doctor_no_show"
        explanation = "Doctor did not attend the scheduled consultation."

    elif reason == "technical_failure":
        consultation_pct = rules["technical_failure_consultation_refund_pct"]
        platform_pct = rules["technical_failure_platform_refund_pct"]
        eligible_reschedule = bool(rules["technical_failure_allow_free_reschedule"])
        requires_manual_review = bool(rules["technical_failure_requires_manual_review"])
        if requires_manual_review:
            manual_review_reason = "Policy requires manual review for technical failure refunds"
        rule_applied = "technical_failure"
        explanation = "Consultation could not be completed due to a verified technical issue."

    elif reason == "not_conducted":
        consultation_pct = rules["not_conducted_consultation_refund_pct"]
        platform_pct = rules["not_conducted_platform_refund_pct"]
        eligible_reschedule = bool(rules["not_conducted_allow_free_reschedule"])
        requires_manual_review = bool(rules["not_conducted_requires_manual_review"])
        if requires_manual_review:
            manual_review_reason = "Consultation was not conducted; requires review before refund approval"
        rule_applied = "not_conducted"
        explanation = "Consultation was not conducted and requires resolution."

    elif reason == "patient_no_show":
        consultation_pct = rules["patient_no_show_consultation_refund_pct"]
        platform_pct = rules["patient_no_show_platform_refund_pct"]
        eligible_reschedule = bool(rules["patient_no_show_allow_reschedule"])
        requires_manual_review = bool(rules["patient_no_show_requires_manual_review"])
        if requires_manual_review:
            manual_review_reason = "Policy requires review for patient no-show requests"
        rule_applied = "patient_no_show"
        explanation = "Patient did not attend the scheduled consultation."

    elif reason == "duplicate_payment":
        consultation_pct = rules["duplicate_payment_refund_pct"]
        platform_pct = rules["duplicate_payment_refund_pct"]
        requires_manual_review = bool(rules["duplicate_payment_requires_manual_review"])
        if requires_manual_review:
            manual_review_reason = "Duplicate payment verification required"
        rule_applied = "duplicate_payment"
        explanation = "Duplicate payment capture identified for refund."

    elif reason == "exception_refund":
        consultation_pct = 100
        platform_pct = 100
        requires_manual_review = True
        manual_review_reason = "Exception refund always requires authorized finance approval"
        rule_applied = "exception_refund"
        explanation = "Exception refund request submitted for authorized review."

    # Integer paise fee breakdown
    consultation_refund = _pct_of_paise(consultation_fee_paise, consultation_pct)
    platform_refund = _pct_of_paise(platform_fee_paise, platform_pct)
    consultation_deduction = max(0, consultation_fee_paise - consultation_refund)
    platform_deduction = max(0, platform_fee_paise - platform_refund)

    gross_eligible = consultation_refund + platform_refund

    # Optional gateway deduction (DISABLED by default per requirement)
    gateway_deduction = 0
    if bool(rules.get("gateway_fee_deduction_enabled")) and gross_eligible > 0:
        gateway_deduction = _pct_of_paise(gross_eligible, float(rules.get("gateway_fee_deduction_pct") or 0))

    # Optional extra processing fee (0 by default)
    processing_deduction = 0
    configured_proc_fee = int(rules.get("extra_refund_processing_fee_paise") or 0)
    if configured_proc_fee > 0 and gross_eligible > 0:
        processing_deduction = min(max(0, gross_eligible - gateway_deduction), configured_proc_fee)

    net_after_deductions = max(0, gross_eligible - gateway_deduction - processing_deduction)

    # Cap strictly at remaining refundable balance
    max_refundable_paise = min(net_after_deductions, remaining_paise)

    if requested_amount_paise is not None:
        if isinstance(requested_amount_paise, bool) or not isinstance(requested_amount_paise, int) or requested_amount_paise <= 0:
            raise ValueError("Requested refund amount must be a positive integer in paise")
        refundable_amount_paise = min(requested_amount_paise, remaining_paise) if reason == "exception_refund" else min(requested_amount_paise, max_refundable_paise)
    else:
        refundable_amount_paise = max_refundable_paise

    # Auto-route high-value refunds to manual review
    threshold = int(rules.get("manual_review_threshold_paise") or 0)
    if threshold > 0 and refundable_amount_paise >= threshold and not requires_manual_review:
        requires_manual_review = True
        manual_review_reason = f"Refund amount meets or exceeds manual review threshold (₹{threshold / 100:.2f})"

    # If the appointment was already transferred to a replacement, origin payment is not directly refundable
    is_transferred_origin = bool(
        (appointment or {}).get("payment_transferred_to_appointment_id")
        or payment.get("transferred_to_appointment_id")
    )
    if is_transferred_origin:
        refundable_amount_paise = 0
        eligible_reschedule = False
        explanation = "This payment has already been transferred to a replacement appointment."

    # Never allow refund on already-completed consultation unless explicit exception or duplicate payment
    apt_status = str((appointment or {}).get("status") or "").strip().lower()
    if apt_status == "completed" and reason not in {"exception_refund", "duplicate_payment"}:
        refundable_amount_paise = 0
        eligible_reschedule = False
        explanation = "Completed consultations are not eligible for automatic policy refunds."

    retained_amount_paise = max(0, remaining_paise - refundable_amount_paise) if not is_transferred_origin else 0

    return {
        "eligible": refundable_amount_paise > 0 and not is_transferred_origin,
        "reason_code": reason,
        "rule_applied": rule_applied,
        "policy_version": int(policy.get("version") or 1),
        "policy_approval_status": policy.get("approval_status") or "pending_business_legal_approval",
        "currency": str(payment.get("currency") or "INR").upper(),
        "captured_amount_paise": captured_paise,
        "consultation_fee_paise": consultation_fee_paise,
        "platform_fee_paise": platform_fee_paise,
        "consultation_fee_refund_pct": consultation_pct,
        "platform_fee_refund_pct": platform_pct,
        "consultation_fee_refund_paise": consultation_refund,
        "platform_fee_refund_paise": platform_refund,
        "consultation_fee_deduction_paise": consultation_deduction,
        "platform_fee_deduction_paise": platform_deduction,
        "gateway_fee_deduction_paise": gateway_deduction,
        "processing_fee_deduction_paise": processing_deduction,
        "gross_eligible_refund_paise": gross_eligible,
        "already_refunded_paise": already_ref,
        "reserved_refund_paise": reserved_ref,
        "remaining_refundable_paise": remaining_paise,
        "max_policy_refund_paise": max_refundable_paise,
        "refundable_amount_paise": refundable_amount_paise,
        "retained_amount_paise": retained_amount_paise,
        "retained_fee_bucket": str(rules.get("retained_fee_accounting_bucket") or "platform_retained_fees"),
        "requires_manual_review": requires_manual_review,
        "manual_review_reason": manual_review_reason,
        "eligible_reschedule": eligible_reschedule,
        "free_reschedule_available": free_reschedule_available,
        "free_reschedule_used_count": int(free_reschedule_used_count),
        "free_reschedule_limit_per_chain": free_limit,
        "is_transferred_origin": is_transferred_origin,
        "hours_before_start": round(hours_before_start, 2) if hours_before_start is not None else None,
        "explanation": explanation,
        "calculation_timestamp": now_utc.isoformat(),
    }

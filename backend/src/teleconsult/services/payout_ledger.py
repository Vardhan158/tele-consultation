"""Doctor Earnings, Commercial Commission, Statutory TDS & Payout Ledger Service.

Provides authoritative financial reconciliation across:
1. Verified payment captures (`payments`) and refunds (`refunds`), excluding
   orphaned, unlinked, duplicate, failed, refunded, and cancelled records from
   doctor earnings.
2. Eligible completed consultations (`status == "completed"`) for
   settlement-ready / disbursed earnings vs. active/upcoming paid consultations
   for pending consultation earnings.
3. Actual configured commercial terms (`doctor`, `service`, `payment`,
   `clinic_settings`) rather than hardcoded commission rates.
4. Indian Income Tax Act Section 194J / 206AA / 195 validation:
   - Indian Financial Year (April 1 – March 31 IST)
   - Statutory FY aggregate threshold (₹50,000 for FY 2025-26+, ₹30,000 for
     FY 2024-25 and earlier, or configured override)
   - Taxable base calculation (doctor fee net of platform convenience fee or
     configured commission model)
   - PAN format & verification status check (Section 194J 10% vs Section 206AA
     20% when PAN is missing/unverified after crossing the FY threshold; Section
     197 LDC override; TDS exempt flag; Section 195 non-resident review flag)
5. Separation of payment reconciliation status, tax deduction status, and
   actual bank payout status (with real payout reference and settlement date).
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from teleconsult.kernel.mongodb.client import find_one_with_projection, find_with_projection

logger = logging.getLogger("teleconsult.finance.payout_ledger")

IST_TZ = timezone(timedelta(hours=5, minutes=30), name="IST")
PAN_REGEX = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
TAN_REGEX = re.compile(r"^[A-Z]{4}[0-9]{5}[A-Z]$")

CAPTURED_PAYMENT_STATUSES = {"captured", "success", "paid"}
COMPLETED_CONSULTATION_STATUSES = {"completed"}
PENDING_CONSULTATION_STATUSES = {
    "confirmed",
    "checked_in",
    "in_progress",
    "rescheduled",
    "booked",
    "requested",
}
CANCELLED_OR_UNFULFILLED_STATUSES = {
    "cancelled",
    "cancelled_by_patient",
    "cancelled_by_doctor",
    "cancelled_by_admin",
    "no_show",
    "no-show",
    "patient_no_show",
    "doctor_no_show",
    "technical_failure",
    "not_conducted",
    "expired",
    "payment_failed",
    "pending_payment",
}
REFUND_SETTLED_STATUSES = {"refunded", "confirmed", "processed", "settled"}
DISBURSED_PAYOUT_STATUSES = {"settled", "disbursed", "paid"}


def _field(item: Any, name: str, default: Any = None) -> Any:
    return item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            try:
                return datetime.strptime(raw[:10], "%Y-%m-%d").replace(tzinfo=UTC)
            except ValueError:
                return None
    return None


async def _cursor_to_list(cursor: Any, limit: int = 10000) -> list[Any]:
    if hasattr(cursor, "to_list"):
        return await cursor.to_list(limit)
    items: list[Any] = []
    async for doc in cursor:
        items.append(doc)
        if len(items) >= limit:
            break
    return items


async def _find_one(
    collection: Any,
    query: dict[str, Any],
    *,
    projection: dict[str, int] | None = None,
) -> Any:
    if hasattr(collection, "find_one"):
        return await find_one_with_projection(collection, query, projection=projection)
    items = await _cursor_to_list(find_with_projection(collection, query, projection=projection), 1)
    return items[0] if items else None


def get_current_financial_year(dt: datetime | None = None) -> str:
    """Calculate the Indian Financial Year (April 1 to March 31 IST)."""
    target = dt or datetime.now(UTC)
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    local_dt = target.astimezone(IST_TZ)
    year = local_dt.year
    if local_dt.month >= 4:
        return f"{year}-{year + 1}"
    return f"{year - 1}-{year}"


def get_statutory_194j_threshold_paise(
    financial_year: str,
    clinic_settings: dict[str, Any] | None = None,
) -> int:
    """Return statutory Section 194J aggregate FY threshold in paise.

    Finance Act 2025 increased the Section 194J annual aggregate threshold from
    ₹30,000 to ₹50,000 effective FY 2025-26 (1 April 2025).
    """
    tax_cfg = (clinic_settings or {}).get("tax_config") or {}
    if tax_cfg.get("tds_annual_threshold_paise") is not None:
        return max(0, int(tax_cfg["tds_annual_threshold_paise"]))
    if tax_cfg.get("tds_annual_threshold_inr") is not None:
        return max(0, round(float(tax_cfg["tds_annual_threshold_inr"]) * 100))

    try:
        fy_start = int(str(financial_year).split("-")[0])
    except (ValueError, IndexError):
        fy_start = 2025
    return 5_000_000 if fy_start >= 2025 else 3_000_000


def is_valid_pan(pan_value: Any) -> bool:
    if not pan_value:
        return False
    return bool(PAN_REGEX.match(str(pan_value).strip().upper()))


def is_valid_tan(tan_value: Any) -> bool:
    if not tan_value:
        return False
    return bool(TAN_REGEX.match(str(tan_value).strip().upper()))


def mask_pan(pan_value: Any) -> str | None:
    if not pan_value:
        return None
    s = str(pan_value).strip().upper()
    if len(s) < 6:
        return None
    return f"{s[:4]}****{s[-1]}"


def mask_tan(tan_value: Any) -> str | None:
    if not tan_value:
        return None
    s = str(tan_value).strip().upper()
    if len(s) < 6:
        return None
    return f"{s[:4]}****{s[-1]}"


def resolve_commercial_terms(
    *,
    patient_paid_paise: int,
    payment: dict[str, Any] | None = None,
    appointment: dict[str, Any] | None = None,
    doctor: dict[str, Any] | None = None,
    service: dict[str, Any] | None = None,
    clinic_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute platform commission & doctor taxable fee from actual configured terms."""
    if patient_paid_paise < 0:
        raise ValueError("Payment amount cannot be negative")

    doc_terms = (doctor or {}).get("commercial_terms") or {}
    clinic_terms = (clinic_settings or {}).get("commercial_terms") or {}

    # Inspect explicit checkout split if recorded
    raw_base_fee = _field(payment, "base_fee_paise")
    if raw_base_fee is None and appointment is not None:
        raw_base_fee = _field(appointment, "base_fee_paise")
    raw_plat_fee = _field(payment, "platform_fee_paise")
    if raw_plat_fee is None and appointment is not None:
        raw_plat_fee = _field(appointment, "platform_fee_paise")

    # 1. Doctor-level explicit percentage commission or flat fee
    doc_rate = (
        doc_terms.get("platform_commission_rate")
        if doc_terms.get("platform_commission_rate") is not None
        else _field(doctor, "platform_commission_rate")
        if _field(doctor, "platform_commission_rate") is not None
        else _field(doctor, "commission_rate")
    )
    doc_flat = (
        doc_terms.get("platform_fee_paise")
        if doc_terms.get("platform_fee_paise") is not None
        else _field(doctor, "platform_fee_paise")
    )

    # 2. Service-level commission rate or flat platform fee
    srv_rate = (
        _field(service, "platform_commission_rate")
        if _field(service, "platform_commission_rate") is not None
        else _field(service, "commission_rate")
    )
    srv_flat: int | None = None
    if service is not None:
        if _field(service, "platform_fee_paise") is not None:
            srv_flat = int(_field(service, "platform_fee_paise"))
        elif _field(service, "platform_fee") is not None:
            srv_flat = round(float(_field(service, "platform_fee")) * 100)

    # 3. Clinic-level commercial terms
    clinic_rate = (
        clinic_terms.get("platform_commission_rate")
        if clinic_terms.get("platform_commission_rate") is not None
        else (clinic_settings or {}).get("platform_commission_rate")
        if (clinic_settings or {}).get("platform_commission_rate") is not None
        else (clinic_settings or {}).get("commission_rate")
    )
    clinic_flat = (
        clinic_terms.get("platform_fee_paise")
        if clinic_terms.get("platform_fee_paise") is not None
        else (clinic_settings or {}).get("platform_fee_paise")
    )

    tax_cfg = (clinic_settings or {}).get("tax_config") or {}
    tds_taxable_base = str(
        doc_terms.get("tds_taxable_base")
        or clinic_terms.get("tds_taxable_base")
        or tax_cfg.get("tds_taxable_base")
        or "doctor_fee"
    ).lower()

    platform_fee_paise = 0
    doctor_gross_fee_paise = patient_paid_paise
    commission_rate_effective = 0.0
    commercial_source = "unconfigured"
    commercial_terms_label = "No commission configured"
    commission_configured = False

    if doc_rate is not None:
        rate = max(0.0, min(1.0, float(doc_rate)))
        base_for_comm = int(raw_base_fee) if (raw_base_fee is not None and int(raw_base_fee) > 0 and doc_terms.get("commission_base") == "base_fee") else patient_paid_paise
        platform_fee_paise = min(patient_paid_paise, round(base_for_comm * rate))
        doctor_gross_fee_paise = max(0, patient_paid_paise - platform_fee_paise)
        commission_rate_effective = round(platform_fee_paise / patient_paid_paise, 4) if patient_paid_paise > 0 else rate
        commercial_source = "doctor_contract"
        commercial_terms_label = f"Doctor contract ({round(rate * 100, 1)}%)"
        commission_configured = True
    elif doc_flat is not None and int(doc_flat) >= 0 and raw_plat_fee is None:
        platform_fee_paise = min(patient_paid_paise, max(0, int(doc_flat)))
        doctor_gross_fee_paise = max(0, patient_paid_paise - platform_fee_paise)
        commission_rate_effective = round(platform_fee_paise / patient_paid_paise, 4) if patient_paid_paise > 0 else 0.0
        commercial_source = "doctor_flat_fee"
        commercial_terms_label = f"Doctor flat fee (₹{platform_fee_paise / 100.0:.2f})"
        commission_configured = True
    elif srv_rate is not None:
        rate = max(0.0, min(1.0, float(srv_rate)))
        platform_fee_paise = min(patient_paid_paise, round(patient_paid_paise * rate))
        doctor_gross_fee_paise = max(0, patient_paid_paise - platform_fee_paise)
        commission_rate_effective = round(platform_fee_paise / patient_paid_paise, 4) if patient_paid_paise > 0 else rate
        commercial_source = "service_commission_rate"
        commercial_terms_label = f"Service rate ({round(rate * 100, 1)}%)"
        commission_configured = True
    elif raw_plat_fee is not None or raw_base_fee is not None:
        if raw_plat_fee is not None:
            platform_fee_paise = min(patient_paid_paise, max(0, int(raw_plat_fee)))
        elif raw_base_fee is not None:
            platform_fee_paise = max(0, patient_paid_paise - max(0, int(raw_base_fee)))
        doctor_gross_fee_paise = max(0, patient_paid_paise - platform_fee_paise)
        commission_rate_effective = round(platform_fee_paise / patient_paid_paise, 4) if patient_paid_paise > 0 else 0.0
        commercial_source = "checkout_fee_split"
        commercial_terms_label = (
            f"Configured fee split (₹{platform_fee_paise / 100.0:.2f})"
            if platform_fee_paise > 0
            else "Zero platform fee configured"
        )
        commission_configured = True
    elif srv_flat is not None:
        platform_fee_paise = min(patient_paid_paise, max(0, srv_flat))
        doctor_gross_fee_paise = max(0, patient_paid_paise - platform_fee_paise)
        commission_rate_effective = round(platform_fee_paise / patient_paid_paise, 4) if patient_paid_paise > 0 else 0.0
        commercial_source = "service_schedule"
        srv_name = _field(service, "name") or "Service"
        commercial_terms_label = f"{srv_name} fee (₹{platform_fee_paise / 100.0:.2f})"
        commission_configured = True
    elif clinic_rate is not None:
        rate = max(0.0, min(1.0, float(clinic_rate)))
        platform_fee_paise = min(patient_paid_paise, round(patient_paid_paise * rate))
        doctor_gross_fee_paise = max(0, patient_paid_paise - platform_fee_paise)
        commission_rate_effective = round(platform_fee_paise / patient_paid_paise, 4) if patient_paid_paise > 0 else rate
        commercial_source = "clinic_commercial_terms"
        commercial_terms_label = f"Clinic terms ({round(rate * 100, 1)}%)"
        commission_configured = True
    elif clinic_flat is not None:
        platform_fee_paise = min(patient_paid_paise, max(0, int(clinic_flat)))
        doctor_gross_fee_paise = max(0, patient_paid_paise - platform_fee_paise)
        commission_rate_effective = round(platform_fee_paise / patient_paid_paise, 4) if patient_paid_paise > 0 else 0.0
        commercial_source = "clinic_flat_fee"
        commercial_terms_label = f"Clinic flat fee (₹{platform_fee_paise / 100.0:.2f})"
        commission_configured = True

    if tds_taxable_base == "gross_collected":
        taxable_gross_paise = patient_paid_paise
    else:
        taxable_gross_paise = doctor_gross_fee_paise

    return {
        "patient_paid_paise": patient_paid_paise,
        "platform_fee_paise": platform_fee_paise,
        "platform_fee_rate": commission_rate_effective,
        "platform_fee_rate_percent": round(commission_rate_effective * 100.0, 2),
        "doctor_gross_fee_paise": doctor_gross_fee_paise,
        "taxable_gross_paise": taxable_gross_paise,
        "tds_taxable_base_mode": tds_taxable_base,
        "commercial_source": commercial_source,
        "commercial_terms_label": commercial_terms_label,
        "commission_configured": commission_configured,
    }


def evaluate_tds_for_entry(
    *,
    entry_taxable_paise: int,
    prior_fy_taxable_paise: int,
    financial_year: str,
    doctor: dict[str, Any] | None = None,
    clinic_settings: dict[str, Any] | None = None,
    net_before_tds_paise: int | None = None,
) -> dict[str, Any]:
    """Validate statutory TDS rules, FY threshold, PAN/206AA, and taxable amount."""
    tax_cfg = (clinic_settings or {}).get("tax_config") or {}
    threshold_paise = get_statutory_194j_threshold_paise(financial_year, clinic_settings)
    new_cumulative_paise = prior_fy_taxable_paise + max(0, entry_taxable_paise)
    max_deductible_paise = max(0, net_before_tds_paise if net_before_tds_paise is not None else entry_taxable_paise)

    pan_raw = _field(doctor, "pan_number")
    pan_format_valid = is_valid_pan(pan_raw)
    pan_explicit_unverified = _field(doctor, "pan_verified") is False
    pan_valid = pan_format_valid and not pan_explicit_unverified
    pan_status = (
        "verified" if (pan_format_valid and _field(doctor, "pan_verified") is True)
        else "valid_format" if pan_valid
        else "unverified" if (pan_raw and pan_explicit_unverified)
        else "invalid" if pan_raw
        else "missing"
    )

    tds_exempt = bool(_field(doctor, "tds_exempt"))
    ldc_rate = _field(doctor, "ldc_rate")
    tax_residency = str(_field(doctor, "tax_residency") or "resident").lower()
    deduct_below_threshold = bool(
        _field(doctor, "force_tds_deduction") or tax_cfg.get("deduct_below_threshold")
    )
    retroactive_on_cross = bool(tax_cfg.get("retroactive_on_threshold_cross"))

    if entry_taxable_paise <= 0:
        return {
            "tds_applicable": False,
            "tds_section": "N/A",
            "tds_rate": 0.0,
            "tds_rate_percent": 0.0,
            "taxable_amount_paise": 0,
            "tds_withheld_paise": 0,
            "tax_deduction_status": "not_applicable",
            "tds_rule_reason": "No positive taxable consultation fee",
            "threshold_paise": threshold_paise,
            "cumulative_fy_taxable_paise": new_cumulative_paise,
            "threshold_crossed": new_cumulative_paise > threshold_paise,
            "pan_status": pan_status,
            "pan_masked": mask_pan(pan_raw),
        }

    if tds_exempt:
        return {
            "tds_applicable": False,
            "tds_section": "Exempt",
            "tds_rate": 0.0,
            "tds_rate_percent": 0.0,
            "taxable_amount_paise": 0,
            "tds_withheld_paise": 0,
            "tax_deduction_status": "tds_exempt",
            "tds_rule_reason": "Doctor marked exempt from TDS deduction",
            "threshold_paise": threshold_paise,
            "cumulative_fy_taxable_paise": new_cumulative_paise,
            "threshold_crossed": new_cumulative_paise > threshold_paise,
            "pan_status": pan_status,
            "pan_masked": mask_pan(pan_raw),
        }

    if tax_residency in {"non_resident", "nri"}:
        nri_rate = _field(doctor, "tds_rate_override")
        if nri_rate is None:
            nri_rate = tax_cfg.get("section_195_rate")
        if nri_rate is not None:
            rate = max(0.0, min(0.50, float(nri_rate)))
            tds_paise = min(max_deductible_paise, round(entry_taxable_paise * rate))
            return {
                "tds_applicable": tds_paise > 0,
                "tds_section": "195",
                "tds_rate": rate,
                "tds_rate_percent": round(rate * 100.0, 2),
                "taxable_amount_paise": entry_taxable_paise,
                "tds_withheld_paise": tds_paise,
                "tax_deduction_status": "deducted_195" if tds_paise > 0 else "section_195_review_required",
                "tds_rule_reason": f"Non-resident clinician: Section 195 rate ({round(rate * 100, 1)}%) applied",
                "threshold_paise": 0,
                "cumulative_fy_taxable_paise": new_cumulative_paise,
                "threshold_crossed": True,
                "pan_status": pan_status,
                "pan_masked": mask_pan(pan_raw),
            }
        return {
            "tds_applicable": False,
            "tds_section": "195",
            "tds_rate": 0.0,
            "tds_rate_percent": 0.0,
            "taxable_amount_paise": entry_taxable_paise,
            "tds_withheld_paise": 0,
            "tax_deduction_status": "section_195_review_required",
            "tds_rule_reason": "Non-resident clinician requires Section 195 withholding review",
            "threshold_paise": 0,
            "cumulative_fy_taxable_paise": new_cumulative_paise,
            "threshold_crossed": True,
            "pan_status": pan_status,
            "pan_masked": mask_pan(pan_raw),
        }

    threshold_crossed = new_cumulative_paise > threshold_paise
    if not threshold_crossed and not deduct_below_threshold:
        return {
            "tds_applicable": False,
            "tds_section": "194J",
            "tds_rate": 0.0,
            "tds_rate_percent": 0.0,
            "taxable_amount_paise": 0,
            "tds_withheld_paise": 0,
            "tax_deduction_status": "below_threshold",
            "tds_rule_reason": (
                f"FY {financial_year} cumulative ₹{new_cumulative_paise / 100.0:,.2f} "
                f"<= ₹{threshold_paise / 100.0:,.2f} threshold"
            ),
            "threshold_paise": threshold_paise,
            "cumulative_fy_taxable_paise": new_cumulative_paise,
            "threshold_crossed": False,
            "pan_status": pan_status,
            "pan_masked": mask_pan(pan_raw),
        }

    # Determine taxable slice for this consultation
    if deduct_below_threshold or prior_fy_taxable_paise >= threshold_paise or retroactive_on_cross:
        taxable_slice_paise = entry_taxable_paise
    else:
        taxable_slice_paise = min(entry_taxable_paise, max(0, new_cumulative_paise - threshold_paise))

    # Determine applicable statutory rate (Section 197 LDC vs Section 206AA vs Section 194J)
    if ldc_rate is not None:
        rate = max(0.0, min(0.30, float(ldc_rate)))
        tds_section = "197/194J"
        tax_status = "lower_deduction_applied"
        reason = f"Section 197 Lower/Nil Deduction Certificate ({round(rate * 100, 1)}%)"
    elif not pan_valid:
        rate = max(0.20, float(tax_cfg.get("section_206aa_rate") or 0.20))
        tds_section = "206AA"
        tax_status = "deducted_206aa_no_pan"
        reason = f"Section 206AA: 20% TDS (PAN {pan_status} after crossing ₹{threshold_paise / 100.0:,.0f} FY threshold)"
    else:
        default_194j = 0.02 if str(_field(doctor, "service_tax_category") or "").lower() == "technical" else 0.10
        rate = max(0.0, min(0.30, float(tax_cfg.get("section_194j_rate") or default_194j)))
        tds_section = "194J"
        tax_status = "deducted_194j"
        reason = f"Section 194J ({round(rate * 100, 1)}%) — FY {financial_year} threshold crossed with valid PAN"

    tds_withheld_paise = min(max_deductible_paise, round(taxable_slice_paise * rate))

    return {
        "tds_applicable": tds_withheld_paise > 0,
        "tds_section": tds_section,
        "tds_rate": rate,
        "tds_rate_percent": round(rate * 100.0, 2),
        "taxable_amount_paise": taxable_slice_paise,
        "tds_withheld_paise": tds_withheld_paise,
        "tax_deduction_status": tax_status,
        "tds_rule_reason": reason,
        "threshold_paise": threshold_paise,
        "cumulative_fy_taxable_paise": new_cumulative_paise,
        "threshold_crossed": threshold_crossed,
        "pan_status": pan_status,
        "pan_masked": mask_pan(pan_raw),
    }


def calculate_doctor_payout_breakdown(
    gross_amount_paise: int,
    platform_commission_rate: float = 0.15,
    tds_rate: float = 0.10,
    *,
    platform_fee_paise: int | None = None,
    taxable_amount_paise: int | None = None,
    tds_section: str = "194J",
) -> dict[str, Any]:
    """Calculate deterministic financial breakdown in paise and INR."""
    if gross_amount_paise < 0:
        raise ValueError("Gross consultation amount cannot be negative")

    resolved_platform_paise = (
        min(gross_amount_paise, max(0, int(platform_fee_paise)))
        if platform_fee_paise is not None
        else round(gross_amount_paise * platform_commission_rate)
    )
    resolved_taxable_paise = (
        max(0, int(taxable_amount_paise))
        if taxable_amount_paise is not None
        else gross_amount_paise
    )
    max_after_platform = max(0, gross_amount_paise - resolved_platform_paise)
    tds_withheld_paise = min(max_after_platform, round(resolved_taxable_paise * tds_rate))
    net_payable_paise = max(0, gross_amount_paise - resolved_platform_paise - tds_withheld_paise)

    effective_platform_rate = (
        round(resolved_platform_paise / gross_amount_paise, 4)
        if (gross_amount_paise > 0 and platform_fee_paise is not None)
        else platform_commission_rate
    )

    return {
        "gross_amount_paise": gross_amount_paise,
        "gross_amount_inr": gross_amount_paise / 100.0,
        "platform_fee_rate": effective_platform_rate,
        "platform_fee_paise": resolved_platform_paise,
        "platform_fee_inr": resolved_platform_paise / 100.0,
        "taxable_amount_paise": resolved_taxable_paise,
        "taxable_amount_inr": resolved_taxable_paise / 100.0,
        "tds_section": tds_section,
        "tds_rate": tds_rate,
        "tds_withheld_paise": tds_withheld_paise,
        "tds_withheld_inr": tds_withheld_paise / 100.0,
        "net_payable_paise": net_payable_paise,
        "net_payable_inr": net_payable_paise / 100.0,
    }


async def record_doctor_payout_ledger_entry(
    db: Any,
    tenant_id: str,
    payment: dict[str, Any],
    appointment_id: str,
    doctor_id: str,
    platform_commission_rate: float | None = None,
    tds_rate: float | None = None,
) -> dict[str, Any] | None:
    """Idempotently record a consultation payout ledger entry upon verified payment capture."""
    if not payment or not appointment_id or not doctor_id:
        return None
    p_status = str(payment.get("status") or "").lower()
    if p_status and p_status not in CAPTURED_PAYMENT_STATUSES:
        return None

    payment_id = str(payment.get("id") or payment.get("_id") or "")
    if not payment_id:
        return None
    idempotency_key = f"payout-{payment_id}"

    existing = await _find_one(db["doctor_payout_ledger"], {
        "tenant_id": str(tenant_id),
        "$or": [
            {"payment_id": payment_id},
            {"idempotency_key": idempotency_key},
        ],
    })
    if existing:
        logger.info("Doctor payout ledger entry already exists for payment %s", payment_id)
        return existing

    # Prevent duplicate ledger creation if another verified payment already exists for this appointment
    prior_apt_ledger = await _find_one(db["doctor_payout_ledger"], {
        "tenant_id": str(tenant_id),
        "appointment_id": str(appointment_id),
    })
    if prior_apt_ledger and str(prior_apt_ledger.get("status") or "").lower() not in {"reversed", "cancelled", "refunded"}:
        logger.warning(
            "Skipping duplicate payout ledger creation for appointment %s (payment %s)",
            appointment_id,
            payment_id,
        )
        return None

    clinic_settings = await _find_one(db["clinic_settings"], {"tenant_id": str(tenant_id)})
    doctor_doc = await _find_one(db["doctors"], {
        "tenant_id": str(tenant_id),
        "$or": [{"id": str(doctor_id)}, {"user_id": str(doctor_id)}, {"user_account_id": str(doctor_id)}],
    })
    apt_doc = await _find_one(db["appointments"], {
        "tenant_id": str(tenant_id),
        "id": str(appointment_id),
    })
    service_doc = None
    if apt_doc and apt_doc.get("service_id"):
        service_doc = await _find_one(db["services"], {
            "tenant_id": str(tenant_id),
            "id": str(apt_doc.get("service_id")),
        })

    gross_amount_paise = max(0, int(payment.get("amount_paise") or payment.get("amount") or 0))
    terms = resolve_commercial_terms(
        patient_paid_paise=gross_amount_paise,
        payment=payment,
        appointment=apt_doc,
        doctor=doctor_doc,
        service=service_doc,
        clinic_settings=clinic_settings,
    )
    if platform_commission_rate is not None:
        plat_paise = min(gross_amount_paise, round(gross_amount_paise * float(platform_commission_rate)))
    else:
        plat_paise = terms["platform_fee_paise"]

    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    financial_year = get_current_financial_year(now_dt)

    # At capture time consultation is typically confirmed (pending completion);
    # TDS is finalized once consultation reaches `completed`.
    apt_status = str(_field(apt_doc, "status", "confirmed")).lower() if apt_doc else "confirmed"
    is_completed = apt_status in COMPLETED_CONSULTATION_STATUSES
    taxable_paise = terms["taxable_gross_paise"] if is_completed else 0
    if is_completed and tds_rate is not None:
        rate = max(0.0, float(tds_rate))
        tds_paise = min(max(0, gross_amount_paise - plat_paise), round(taxable_paise * rate))
        tds_section = "194J"
        tax_status = "deducted_194j" if tds_paise > 0 else "below_threshold"
    else:
        rate = 0.0
        tds_paise = 0
        tds_section = "194J"
        tax_status = "pending_completion"

    net_paise = max(0, gross_amount_paise - plat_paise - tds_paise)

    ledger_doc = {
        "id": f"payout-{secrets.token_hex(8)}",
        "tenant_id": str(tenant_id),
        "payment_id": payment_id,
        "appointment_id": str(appointment_id),
        "doctor_id": str(_field(doctor_doc, "id") or doctor_id),
        "currency": payment.get("currency", "INR"),
        "financial_year": financial_year,
        "idempotency_key": idempotency_key,
        "gross_amount_paise": gross_amount_paise,
        "platform_fee_rate": terms["platform_fee_rate"],
        "platform_fee_paise": plat_paise,
        "commercial_source": terms["commercial_source"],
        "taxable_amount_paise": taxable_paise,
        "tds_section": tds_section,
        "tds_rate": rate,
        "tds_withheld_paise": tds_paise,
        "net_payable_paise": net_paise,
        "status": "settlement_ready" if is_completed else "pending_consultation",
        "settlement_status": "settlement_ready" if is_completed else "pending_consultation",
        "payment_reconciliation_status": "verified_completed" if is_completed else "verified_pending_completion",
        "tax_deduction_status": tax_status,
        "created_at": now_iso,
        "reconciled_at": now_iso,
    }

    try:
        await db["doctor_payout_ledger"].insert_one(ledger_doc)
    except Exception as exc:
        logger.warning("Concurrent insert detected for payout ledger %s: %s", idempotency_key, exc)
        found = await _find_one(db["doctor_payout_ledger"], {"idempotency_key": idempotency_key})
        if found:
            return found
        raise

    return ledger_doc


async def sync_payout_ledger_reversal(
    db: Any,
    tenant_id: str,
    *,
    payment_id: str | None = None,
    appointment_id: str | None = None,
    reason: str = "Payment refunded or appointment cancelled",
    reversal_status: str = "reversed",
    session: Any = None,
) -> None:
    """Mark stored payout ledger records as reversed when refunded or cancelled."""
    or_clauses: list[dict[str, Any]] = []
    if payment_id:
        or_clauses.append({"payment_id": str(payment_id)})
    if appointment_id:
        or_clauses.append({"appointment_id": str(appointment_id)})
    if not or_clauses:
        return

    now_iso = datetime.now(UTC).isoformat()
    ledger_col = db["doctor_payout_ledger"]
    query = {"tenant_id": str(tenant_id), "$or": or_clauses}
    kwargs: dict[str, Any] = {"session": session} if session is not None else {}

    # Check if any matching ledger entry was already paid out / settled; if so,
    # record an immutable reconciliation adjustment instead of silently erasing payout history.
    existing_entries: list[dict[str, Any]] = []
    if hasattr(ledger_col, "find"):
        cursor = ledger_col.find(query, **kwargs) if kwargs else ledger_col.find(query)
        existing_entries = await _cursor_to_list(cursor, 50)
    for entry in existing_entries:
        prior_status = str(_field(entry, "payout_status") or _field(entry, "settlement_status") or _field(entry, "status") or "").lower()
        prior_net = int(_field(entry, "net_payable_paise") or 0)
        if prior_status in DISBURSED_PAYOUT_STATUSES and prior_net > 0:
            adj_doc = {
                "id": f"padj-{secrets.token_hex(6)}",
                "tenant_id": str(tenant_id),
                "ledger_id": str(_field(entry, "id") or ""),
                "payment_id": str(_field(entry, "payment_id") or payment_id or ""),
                "appointment_id": str(_field(entry, "appointment_id") or appointment_id or ""),
                "doctor_id": str(_field(entry, "doctor_id") or ""),
                "adjustment_type": "post_payout_reversal",
                "adjustment_amount_paise": -prior_net,
                "prior_payout_status": prior_status,
                "reason": reason,
                "status": "pending_reconciliation",
                "created_at": now_iso,
            }
            if not isinstance(db, dict) or "payout_adjustments" in db:
                try:
                    await db["payout_adjustments"].insert_one(adj_doc, **kwargs)
                except Exception as adj_exc:
                    logger.warning("Failed to record payout adjustment: %s", adj_exc)

    update_doc = {
        "$set": {
            "status": reversal_status,
            "settlement_status": "ineligible_reversed",
            "payment_reconciliation_status": reversal_status,
            "tax_deduction_status": "reversed_or_excluded",
            "tds_withheld_paise": 0,
            "net_payable_paise": 0,
            "reversal_reason": reason,
            "reversed_at": now_iso,
        }
    }
    if hasattr(ledger_col, "update_many"):
        await ledger_col.update_many(query, update_doc, **kwargs)
    elif hasattr(ledger_col, "update_one"):
        await ledger_col.update_one(query, update_doc, **kwargs)


async def compute_verified_payout_ledger(
    db: Any,
    tenant_id: str,
    *,
    doctor_id: str | None = None,
    financial_year: str | None = None,
    time_range: str = "all",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute authoritative Doctor Earnings, TDS, and Payout Ledger from live DB state."""
    ref_now = now or datetime.now(UTC)
    current_fy = get_current_financial_year(ref_now)

    # Resolve time bounds
    start_at: datetime | None = None
    end_at: datetime | None = None
    if time_range == "7d":
        start_at, end_at = ref_now - timedelta(days=7), ref_now
    elif time_range == "30d":
        start_at, end_at = ref_now - timedelta(days=30), ref_now
    elif time_range == "90d":
        start_at, end_at = ref_now - timedelta(days=90), ref_now
    elif time_range == "ytd":
        start_at, end_at = datetime(ref_now.year, 1, 1, tzinfo=UTC), ref_now

    (
        clinic_settings,
        raw_doctors,
        raw_services,
        raw_appointments,
        raw_payments,
        raw_refunds,
        raw_ledger_docs,
        raw_payouts,
    ) = await asyncio.gather(
        _find_one(db["clinic_settings"], {"tenant_id": tenant_id}),
        _cursor_to_list(find_with_projection(db["doctors"], {"tenant_id": tenant_id}), 10000),
        _cursor_to_list(find_with_projection(db["services"], {"tenant_id": tenant_id}), 1000),
        _cursor_to_list(find_with_projection(db["appointments"], {"tenant_id": tenant_id}), 10000),
        _cursor_to_list(find_with_projection(db["payments"], {"tenant_id": tenant_id}), 10000),
        _cursor_to_list(find_with_projection(db["refunds"], {"tenant_id": tenant_id}), 10000),
        _cursor_to_list(find_with_projection(db["doctor_payout_ledger"], {"tenant_id": tenant_id}), 10000),
        _cursor_to_list(find_with_projection(db["doctor_payouts"], {"tenant_id": tenant_id}), 10000),
    )

    # Exclude synthetic test claims and test appointments from real financial reports (Requirement 8)
    raw_appointments = [
        a for a in raw_appointments
        if not a.get("is_test_claim") and not a.get("is_synthetic")
    ]
    raw_payments = [
        p for p in raw_payments
        if not p.get("is_test_claim") and not p.get("is_synthetic")
    ]

    doctors_by_any_id: dict[str, dict[str, Any]] = {}
    canonical_doctor_id_map: dict[str, str] = {}
    for d in raw_doctors:
        canon_id = str(_field(d, "id") or _field(d, "user_id") or "")
        for key_field in ("id", "user_id", "user_account_id"):
            val = _field(d, key_field)
            if val:
                doctors_by_any_id[str(val)] = d
                if canon_id:
                    canonical_doctor_id_map[str(val)] = canon_id

    services_by_id: dict[str, dict[str, Any]] = {}
    services_by_doctor: dict[str, dict[str, Any]] = {}
    services_by_specialty: dict[str, dict[str, Any]] = {}
    for s in raw_services:
        sid = str(_field(s, "id") or _field(s, "_id") or "")
        if sid:
            services_by_id[sid] = s
        for assigned_doc in (_field(s, "assigned_doctors") or []):
            canon_doc = canonical_doctor_id_map.get(str(assigned_doc), str(assigned_doc))
            services_by_doctor.setdefault(canon_doc, s)
        spec_key = str(_field(s, "specialty") or "").strip().lower()
        if spec_key:
            services_by_specialty.setdefault(spec_key, s)

    apts_by_id: dict[str, dict[str, Any]] = {}
    for a in raw_appointments:
        aid = str(_field(a, "id") or _field(a, "appointment_id") or "")
        if aid:
            apts_by_id[aid] = a

    # Map existing ledger rows and payout settlement metadata by payment_id & appointment_id
    ledger_by_payment_id: dict[str, dict[str, Any]] = {}
    ledger_by_apt_id: dict[str, dict[str, Any]] = {}
    for ldoc in raw_ledger_docs:
        l_pid = str(_field(ldoc, "payment_id") or "")
        l_aid = str(_field(ldoc, "appointment_id") or "")
        if l_pid:
            ledger_by_payment_id[l_pid] = ldoc
        if l_aid and l_aid not in ledger_by_apt_id:
            ledger_by_apt_id[l_aid] = ldoc

    payout_by_ref: dict[str, dict[str, Any]] = {}
    for pdoc in raw_payouts:
        for k in ("payment_id", "appointment_id", "ledger_id"):
            v = str(_field(pdoc, k) or "")
            if v:
                payout_by_ref[v] = pdoc

    # Track refunded payment IDs (from `payments` + standalone `refunds`)
    refunded_payment_ids: set[str] = set()
    refunded_apt_ids: set[str] = set()
    for p in raw_payments:
        if str(_field(p, "status") or "").lower() == "refunded":
            pid = str(_field(p, "id") or _field(p, "_id") or "")
            if pid:
                refunded_payment_ids.add(pid)
    for r in raw_refunds:
        if str(_field(r, "status") or "").lower() in REFUND_SETTLED_STATUSES:
            r_pid = str(_field(r, "payment_id") or "")
            r_aid = str(_field(r, "appointment_id") or "")
            if r_pid:
                refunded_payment_ids.add(r_pid)
            if r_aid:
                refunded_apt_ids.add(r_aid)

    # Sort all payments chronologically so primary vs duplicate capture and FY cumulative thresholds are deterministic
    def _payment_chrono_key(p: dict[str, Any]) -> tuple[float, str]:
        dt = _parse_dt(_field(p, "verified_at") or _field(p, "created_at"))
        return (dt.timestamp() if dt else 0.0, str(_field(p, "id") or _field(p, "_id") or ""))

    sorted_payments = sorted(raw_payments, key=_payment_chrono_key)

    seen_primary_apt_ids: set[str] = set()
    verified_payment_ids: set[str] = set()
    eligible_completed_candidates: list[dict[str, Any]] = []
    pending_candidates: list[dict[str, Any]] = []
    excluded_items: list[dict[str, Any]] = []
    excluded_counts = {
        "refunded": 0,
        "cancelled_or_unfulfilled": 0,
        "duplicate_capture": 0,
        "unlinked_payment": 0,
        "orphaned_payment": 0,
        "orphaned_ledger_entries": 0,
    }

    target_canon_doctor = (
        canonical_doctor_id_map.get(str(doctor_id), str(doctor_id))
        if doctor_id
        else None
    )

    for payment in sorted_payments:
        pay_id = str(_field(payment, "id") or _field(payment, "_id") or "")
        p_status = str(_field(payment, "status") or "").lower()
        amt_paise = max(0, int(_field(payment, "amount_paise") or _field(payment, "amount") or 0))
        apt_id = str(_field(payment, "appointment_id") or "") or None
        linked_apt = apts_by_id.get(apt_id) if apt_id else None
        raw_doc_id = str(
            _field(payment, "doctor_id")
            or (_field(linked_apt, "doctor_id") if linked_apt else "")
            or ""
        ) or None
        canon_doc_id = canonical_doctor_id_map.get(raw_doc_id or "", raw_doc_id or "") or None
        doctor_doc = doctors_by_any_id.get(raw_doc_id or "") or doctors_by_any_id.get(canon_doc_id or "")

        if target_canon_doctor and canon_doc_id != target_canon_doctor:
            # Keep only matching doctor when scoped to a doctor, unless unlinked/orphaned excluded counts for clinic admin
            if target_canon_doctor is not None:
                continue

        cap_dt = _parse_dt(_field(payment, "verified_at") or _field(payment, "created_at"))
        if cap_dt is None and linked_apt:
            cap_dt = _parse_dt(_field(linked_apt, "confirmed_at") or _field(linked_apt, "created_at") or _field(linked_apt, "starts_at"))

        # Ignore non-captured, non-refunded transient/failed payment attempts from doctor earnings
        if p_status not in CAPTURED_PAYMENT_STATUSES and p_status != "refunded":
            continue

        verified_payment_ids.add(pay_id)

        # 1. Refunded payments
        if p_status == "refunded" or pay_id in refunded_payment_ids:
            excluded_counts["refunded"] += 1
            excluded_items.append({
                "id": pay_id,
                "payment_id": pay_id,
                "appointment_id": apt_id,
                "doctor_id": canon_doc_id,
                "doctor_name": _field(doctor_doc, "full_name") or "Unassigned",
                "amount_inr": round(amt_paise / 100.0, 2),
                "payment_reconciliation_status": "refunded",
                "tax_deduction_status": "reversed_or_excluded",
                "payout_status": "ineligible_reversed",
                "reason": "Payment refunded — excluded from doctor earnings and TDS",
                "occurred_at": _field(payment, "refunded_at") or (cap_dt.isoformat() if cap_dt else None),
            })
            continue

        # 2. Unlinked payment (no appointment_id)
        if not apt_id:
            excluded_counts["unlinked_payment"] += 1
            excluded_items.append({
                "id": pay_id,
                "payment_id": pay_id,
                "appointment_id": None,
                "doctor_id": canon_doc_id,
                "doctor_name": _field(doctor_doc, "full_name") or "Unlinked",
                "amount_inr": round(amt_paise / 100.0, 2),
                "payment_reconciliation_status": "unlinked_payment",
                "tax_deduction_status": "reversed_or_excluded",
                "payout_status": "excluded",
                "reason": "Unlinked payment (missing appointment_id) — excluded from doctor earnings",
                "occurred_at": cap_dt.isoformat() if cap_dt else None,
            })
            continue

        # 3. Orphaned payment (missing appointment or missing doctor record)
        if not linked_apt or not doctor_doc or not canon_doc_id:
            excluded_counts["orphaned_payment"] += 1
            excluded_items.append({
                "id": pay_id,
                "payment_id": pay_id,
                "appointment_id": apt_id,
                "doctor_id": canon_doc_id,
                "doctor_name": _field(doctor_doc, "full_name") if doctor_doc else "Orphaned / Missing Doctor",
                "amount_inr": round(amt_paise / 100.0, 2),
                "payment_reconciliation_status": "orphaned_payment",
                "tax_deduction_status": "reversed_or_excluded",
                "payout_status": "excluded",
                "reason": "Orphaned payment (missing appointment or doctor record) — excluded from doctor earnings",
                "occurred_at": cap_dt.isoformat() if cap_dt else None,
            })
            continue

        # 4. Duplicate capture on the same appointment
        if apt_id in seen_primary_apt_ids:
            excluded_counts["duplicate_capture"] += 1
            excluded_items.append({
                "id": pay_id,
                "payment_id": pay_id,
                "appointment_id": apt_id,
                "doctor_id": canon_doc_id,
                "doctor_name": _field(doctor_doc, "full_name") or "Clinician",
                "amount_inr": round(amt_paise / 100.0, 2),
                "payment_reconciliation_status": "duplicate_capture",
                "tax_deduction_status": "reversed_or_excluded",
                "payout_status": "excluded",
                "reason": "Duplicate captured payment on same appointment — excluded from doctor earnings",
                "occurred_at": cap_dt.isoformat() if cap_dt else None,
            })
            continue
        seen_primary_apt_ids.add(apt_id)

        apt_status = str(_field(linked_apt, "status") or "").lower()

        # 5. Refund recorded against appointment even if payment status wasn't updated yet
        if apt_id in refunded_apt_ids:
            excluded_counts["refunded"] += 1
            excluded_items.append({
                "id": pay_id,
                "payment_id": pay_id,
                "appointment_id": apt_id,
                "doctor_id": canon_doc_id,
                "doctor_name": _field(doctor_doc, "full_name") or "Clinician",
                "amount_inr": round(amt_paise / 100.0, 2),
                "payment_reconciliation_status": "refunded",
                "tax_deduction_status": "reversed_or_excluded",
                "payout_status": "ineligible_reversed",
                "reason": "Refund recorded for appointment — excluded from doctor earnings",
                "occurred_at": cap_dt.isoformat() if cap_dt else None,
            })
            continue

        # 5B. Transferred-origin appointment: payment moved to replacement appointment;
        # avoid double revenue recognition on the original appointment.
        transferred_to = _field(linked_apt, "payment_transferred_to_appointment_id") or _field(payment, "transferred_to_appointment_id")
        if transferred_to:
            excluded_counts["cancelled_or_unfulfilled"] += 1
            excluded_items.append({
                "id": pay_id,
                "payment_id": pay_id,
                "appointment_id": apt_id,
                "doctor_id": canon_doc_id,
                "doctor_name": _field(doctor_doc, "full_name") or "Clinician",
                "amount_inr": round(amt_paise / 100.0, 2),
                "payment_reconciliation_status": "payment_transferred",
                "tax_deduction_status": "reversed_or_excluded",
                "payout_status": "transferred_to_replacement",
                "reason": f"Payment transferred to replacement appointment {transferred_to} — recognized only on replacement completion",
                "occurred_at": cap_dt.isoformat() if cap_dt else None,
            })
            continue

        # 6. Cancelled / No-Show / Technical Failure / Not Conducted / Expired / Unfulfilled appointment
        if apt_status in CANCELLED_OR_UNFULFILLED_STATUSES or apt_status not in (
            COMPLETED_CONSULTATION_STATUSES | PENDING_CONSULTATION_STATUSES
        ):
            excluded_counts["cancelled_or_unfulfilled"] += 1
            excluded_items.append({
                "id": pay_id,
                "payment_id": pay_id,
                "appointment_id": apt_id,
                "doctor_id": canon_doc_id,
                "doctor_name": _field(doctor_doc, "full_name") or "Clinician",
                "amount_inr": round(amt_paise / 100.0, 2),
                "payment_reconciliation_status": "cancelled_unrefunded" if "cancel" in apt_status else "unfulfilled_appointment",
                "tax_deduction_status": "reversed_or_excluded",
                "payout_status": "ineligible_cancelled",
                "reason": f"Appointment status is '{apt_status or 'unknown'}' — excluded from doctor earnings",
                "occurred_at": cap_dt.isoformat() if cap_dt else None,
            })
            continue

        # Resolve matched service and commercial terms
        srv_doc = services_by_id.get(str(_field(linked_apt, "service_id") or ""))
        if srv_doc is None:
            srv_doc = services_by_doctor.get(canon_doc_id)
        if srv_doc is None and _field(doctor_doc, "specialty"):
            srv_doc = services_by_specialty.get(str(_field(doctor_doc, "specialty")).strip().lower())

        terms = resolve_commercial_terms(
            patient_paid_paise=amt_paise,
            payment=payment,
            appointment=linked_apt,
            doctor=doctor_doc,
            service=srv_doc,
            clinic_settings=clinic_settings,
        )

        stored_ledger = ledger_by_payment_id.get(pay_id) or ledger_by_apt_id.get(apt_id)
        ext_payout = (
            payout_by_ref.get(pay_id)
            or payout_by_ref.get(apt_id)
            or (payout_by_ref.get(str(_field(stored_ledger, "id") or "")) if stored_ledger else None)
        )

        event_dt = (
            _parse_dt(_field(linked_apt, "completed_at") or _field(linked_apt, "ends_at") or _field(linked_apt, "starts_at"))
            or cap_dt
            or ref_now
        )
        entry_fy = get_current_financial_year(event_dt)

        candidate = {
            "ledger_id": str(_field(stored_ledger, "id") or f"pay-{pay_id}"),
            "payment_id": pay_id,
            "appointment_id": apt_id,
            "appointment_status": apt_status,
            "doctor_id": canon_doc_id,
            "doctor_name": str(_field(doctor_doc, "full_name") or "Clinician"),
            "doctor_doc": doctor_doc,
            "event_dt": event_dt,
            "created_at": event_dt.isoformat(),
            "financial_year": entry_fy,
            "terms": terms,
            "stored_ledger": stored_ledger,
            "ext_payout": ext_payout,
            "razorpay_order_id": _field(payment, "razorpay_order_id") or _field(payment, "provider_order_id"),
            "provider_transaction_id": _field(payment, "provider_transaction_id") or _field(payment, "razorpay_payment_id"),
        }

        if apt_status in COMPLETED_CONSULTATION_STATUSES:
            eligible_completed_candidates.append(candidate)
        else:
            pending_candidates.append(candidate)

    # Detect orphaned `doctor_payout_ledger` documents with no matching verified payment or valid appointment
    for ldoc in raw_ledger_docs:
        l_pid = str(_field(ldoc, "payment_id") or "")
        l_aid = str(_field(ldoc, "appointment_id") or "")
        l_doc_id = canonical_doctor_id_map.get(str(_field(ldoc, "doctor_id") or ""), str(_field(ldoc, "doctor_id") or ""))
        if target_canon_doctor and l_doc_id != target_canon_doctor:
            continue
        if l_pid not in verified_payment_ids or l_aid not in apts_by_id:
            excluded_counts["orphaned_ledger_entries"] += 1
            l_amt = int(_field(ldoc, "gross_amount_paise") or 0)
            excluded_items.append({
                "id": str(_field(ldoc, "id") or _field(ldoc, "_id") or ""),
                "payment_id": l_pid or None,
                "appointment_id": l_aid or None,
                "doctor_id": l_doc_id or None,
                "doctor_name": str(_field(doctors_by_any_id.get(l_doc_id or ""), "full_name") or _field(ldoc, "doctor_name") or "Orphaned"),
                "amount_inr": round(l_amt / 100.0, 2),
                "payment_reconciliation_status": "orphaned_ledger_entry",
                "tax_deduction_status": "reversed_or_excluded",
                "payout_status": "excluded",
                "reason": "Stored payout ledger row lacks a verified payment or valid appointment — excluded",
                "occurred_at": _field(ldoc, "created_at"),
            })

    # Sort eligible completed candidates chronologically so FY cumulative TDS threshold crossing is accurate
    eligible_completed_candidates.sort(key=lambda c: (c["event_dt"].timestamp(), c["payment_id"]))

    fy_cumulative_by_doc: dict[tuple[str, str], int] = {}
    all_completed_entries: list[dict[str, Any]] = []
    all_pending_entries: list[dict[str, Any]] = []
    available_fys: set[str] = {current_fy}

    for item in eligible_completed_candidates:
        doc_id_key = item["doctor_id"]
        fy_key = item["financial_year"]
        available_fys.add(fy_key)
        terms = item["terms"]
        prior_taxable = fy_cumulative_by_doc.get((doc_id_key, fy_key), 0)
        net_before_tds = max(0, terms["patient_paid_paise"] - terms["platform_fee_paise"])

        tds_eval = evaluate_tds_for_entry(
            entry_taxable_paise=terms["taxable_gross_paise"],
            prior_fy_taxable_paise=prior_taxable,
            financial_year=fy_key,
            doctor=item["doctor_doc"],
            clinic_settings=clinic_settings,
            net_before_tds_paise=net_before_tds,
        )
        fy_cumulative_by_doc[(doc_id_key, fy_key)] = tds_eval["cumulative_fy_taxable_paise"]

        stored_ledger = item["stored_ledger"] or {}
        ext_payout = item["ext_payout"] or {}
        payout_reference = (
            _field(ext_payout, "payout_reference")
            or _field(ext_payout, "utr")
            or _field(stored_ledger, "payout_reference")
            or _field(stored_ledger, "utr")
            or _field(stored_ledger, "bank_reference")
            or _field(stored_ledger, "razorpay_payout_id")
            or None
        )
        settled_at = (
            _field(ext_payout, "settled_at")
            or _field(ext_payout, "disbursed_at")
            or _field(stored_ledger, "settled_at")
            or _field(stored_ledger, "disbursed_at")
            or _field(stored_ledger, "payout_date")
            or None
        )
        payout_mode = _field(ext_payout, "payout_mode") or _field(stored_ledger, "payout_mode") or None
        tds_challan_ref = _field(stored_ledger, "tds_challan_ref") or _field(stored_ledger, "challan_cin") or None
        tds_deposited_at = _field(stored_ledger, "tds_deposited_at") or None

        raw_settlement_state = str(
            _field(ext_payout, "status")
            or _field(stored_ledger, "settlement_status")
            or _field(stored_ledger, "status")
            or ""
        ).lower()
        if payout_reference and settled_at and raw_settlement_state in {"settled", "disbursed", "paid", ""}:
            payout_status = "settled"
        elif raw_settlement_state == "processing":
            payout_status = "processing"
        elif raw_settlement_state == "on_hold":
            payout_status = "on_hold"
        else:
            payout_status = "settlement_ready"

        tax_deduction_status = (
            "tds_challan_deposited"
            if (tds_challan_ref and tds_eval["tds_withheld_paise"] > 0)
            else tds_eval["tax_deduction_status"]
        )

        net_payable_paise = max(0, net_before_tds - tds_eval["tds_withheld_paise"])

        all_completed_entries.append({
            "id": item["ledger_id"],
            "doctor_id": doc_id_key,
            "doctor_name": item["doctor_name"],
            "appointment_id": item["appointment_id"],
            "appointment_status": item["appointment_status"],
            "payment_id": item["payment_id"],
            "razorpay_order_id": item["razorpay_order_id"],
            "provider_transaction_id": item["provider_transaction_id"],
            "gross_amount_inr": round(terms["patient_paid_paise"] / 100.0, 2),
            "doctor_fee_inr": round(terms["doctor_gross_fee_paise"] / 100.0, 2),
            "platform_commission_inr": round(terms["platform_fee_paise"] / 100.0, 2),
            "platform_fee_inr": round(terms["platform_fee_paise"] / 100.0, 2),
            "platform_fee_rate_percent": terms["platform_fee_rate_percent"],
            "commercial_source": terms["commercial_source"],
            "commercial_terms_label": terms["commercial_terms_label"],
            "taxable_amount_inr": round(tds_eval["taxable_amount_paise"] / 100.0, 2),
            "tds_section": tds_eval["tds_section"],
            "tds_rate": tds_eval["tds_rate"],
            "tds_rate_percent": tds_eval["tds_rate_percent"],
            "tds_withheld_inr": round(tds_eval["tds_withheld_paise"] / 100.0, 2),
            "tds_threshold_inr": round(tds_eval["threshold_paise"] / 100.0, 2),
            "fy_cumulative_taxable_inr": round(tds_eval["cumulative_fy_taxable_paise"] / 100.0, 2),
            "threshold_crossed": tds_eval["threshold_crossed"],
            "tds_rule_reason": tds_eval["tds_rule_reason"],
            "pan_status": tds_eval["pan_status"],
            "pan_masked": tds_eval["pan_masked"],
            "net_payable_inr": round(net_payable_paise / 100.0, 2),
            "payment_reconciliation_status": "verified_completed",
            "tax_deduction_status": tax_deduction_status,
            "payout_status": payout_status,
            "status": payout_status,
            "payout_reference": payout_reference,
            "settled_at": settled_at,
            "payout_mode": payout_mode,
            "tds_challan_ref": tds_challan_ref,
            "tds_deposited_at": tds_deposited_at,
            "financial_year": fy_key,
            "created_at": item["created_at"],
            "_event_dt": item["event_dt"],
            "_gross_paise": terms["patient_paid_paise"],
            "_doctor_fee_paise": terms["doctor_gross_fee_paise"],
            "_platform_paise": terms["platform_fee_paise"],
            "_taxable_paise": tds_eval["taxable_amount_paise"],
            "_tds_paise": tds_eval["tds_withheld_paise"],
            "_net_paise": net_payable_paise,
        })

    for item in pending_candidates:
        terms = item["terms"]
        available_fys.add(item["financial_year"])
        net_est_paise = max(0, terms["patient_paid_paise"] - terms["platform_fee_paise"])
        all_pending_entries.append({
            "id": item["ledger_id"],
            "doctor_id": item["doctor_id"],
            "doctor_name": item["doctor_name"],
            "appointment_id": item["appointment_id"],
            "appointment_status": item["appointment_status"],
            "payment_id": item["payment_id"],
            "gross_amount_inr": round(terms["patient_paid_paise"] / 100.0, 2),
            "doctor_fee_inr": round(terms["doctor_gross_fee_paise"] / 100.0, 2),
            "platform_commission_inr": round(terms["platform_fee_paise"] / 100.0, 2),
            "platform_fee_inr": round(terms["platform_fee_paise"] / 100.0, 2),
            "platform_fee_rate_percent": terms["platform_fee_rate_percent"],
            "commercial_terms_label": terms["commercial_terms_label"],
            "taxable_amount_inr": 0.0,
            "tds_rate": 0.0,
            "tds_rate_percent": 0.0,
            "tds_withheld_inr": 0.0,
            "net_payable_inr": round(net_est_paise / 100.0, 2),
            "payment_reconciliation_status": "verified_pending_completion",
            "tax_deduction_status": "pending_completion",
            "payout_status": "pending_consultation",
            "status": "pending_consultation",
            "financial_year": item["financial_year"],
            "created_at": item["created_at"],
            "_event_dt": item["event_dt"],
            "_gross_paise": terms["patient_paid_paise"],
            "_platform_paise": terms["platform_fee_paise"],
            "_net_paise": net_est_paise,
        })

    def _matches_filters(entry_dt: datetime, entry_fy: str) -> bool:
        if financial_year and financial_year.lower() != "all" and entry_fy != financial_year:
            return False
        if start_at is not None and end_at is not None:
            if not (start_at <= entry_dt <= end_at):
                return False
        return True

    filtered_entries = [
        e for e in all_completed_entries
        if _matches_filters(e["_event_dt"], e["financial_year"])
    ]
    filtered_pending = [
        e for e in all_pending_entries
        if _matches_filters(e["_event_dt"], e["financial_year"])
    ]

    # Sort descending (most recent first) for display
    filtered_entries.sort(key=lambda e: e["_event_dt"].timestamp(), reverse=True)
    filtered_pending.sort(key=lambda e: e["_event_dt"].timestamp(), reverse=True)

    total_gross_paise = sum(e["_gross_paise"] for e in filtered_entries)
    total_doctor_fee_paise = sum(e["_doctor_fee_paise"] for e in filtered_entries)
    total_platform_paise = sum(e["_platform_paise"] for e in filtered_entries)
    total_taxable_paise = sum(e["_taxable_paise"] for e in filtered_entries)
    total_tds_paise = sum(e["_tds_paise"] for e in filtered_entries)
    total_net_paise = sum(e["_net_paise"] for e in filtered_entries)

    settlement_ready_paise = sum(e["_net_paise"] for e in filtered_entries if e["payout_status"] != "settled")
    disbursed_paise = sum(e["_net_paise"] for e in filtered_entries if e["payout_status"] == "settled")
    settlement_ready_count = sum(1 for e in filtered_entries if e["payout_status"] != "settled")
    disbursed_count = sum(1 for e in filtered_entries if e["payout_status"] == "settled")

    pending_gross_paise = sum(e["_gross_paise"] for e in filtered_pending)
    pending_platform_paise = sum(e["_platform_paise"] for e in filtered_pending)
    pending_net_paise = sum(e["_net_paise"] for e in filtered_pending)

    # Per-doctor FY summary for clear threshold & tax auditability
    doc_fy_acc: dict[tuple[str, str], dict[str, Any]] = {}
    for e in filtered_entries:
        key = (e["doctor_id"], e["financial_year"])
        bucket = doc_fy_acc.setdefault(key, {
            "doctor_id": e["doctor_id"],
            "doctor_name": e["doctor_name"],
            "financial_year": e["financial_year"],
            "pan_status": e["pan_status"],
            "pan_masked": e["pan_masked"],
            "consultations_count": 0,
            "gross_paise": 0,
            "doctor_fee_paise": 0,
            "platform_paise": 0,
            "taxable_paise": 0,
            "tds_paise": 0,
            "settlement_ready_paise": 0,
            "disbursed_paise": 0,
            "pending_net_paise": 0,
            "pending_count": 0,
            "fy_cumulative_taxable_inr": e["fy_cumulative_taxable_inr"],
            "tds_threshold_inr": e["tds_threshold_inr"],
            "threshold_crossed": e["threshold_crossed"],
        })
        bucket["consultations_count"] += 1
        bucket["gross_paise"] += e["_gross_paise"]
        bucket["doctor_fee_paise"] += e["_doctor_fee_paise"]
        bucket["platform_paise"] += e["_platform_paise"]
        bucket["taxable_paise"] += e["_taxable_paise"]
        bucket["tds_paise"] += e["_tds_paise"]
        if e["payout_status"] == "settled":
            bucket["disbursed_paise"] += e["_net_paise"]
        else:
            bucket["settlement_ready_paise"] += e["_net_paise"]
        bucket["fy_cumulative_taxable_inr"] = max(bucket["fy_cumulative_taxable_inr"], e["fy_cumulative_taxable_inr"])
        bucket["threshold_crossed"] = bucket["threshold_crossed"] or e["threshold_crossed"]

    for p in filtered_pending:
        key = (p["doctor_id"], p["financial_year"])
        d_doc = doctors_by_any_id.get(p["doctor_id"])
        pan_raw = _field(d_doc, "pan_number")
        bucket = doc_fy_acc.setdefault(key, {
            "doctor_id": p["doctor_id"],
            "doctor_name": p["doctor_name"],
            "financial_year": p["financial_year"],
            "pan_status": "verified" if (is_valid_pan(pan_raw) and _field(d_doc, "pan_verified") is True) else ("valid_format" if is_valid_pan(pan_raw) else "missing"),
            "pan_masked": mask_pan(pan_raw),
            "consultations_count": 0,
            "gross_paise": 0,
            "doctor_fee_paise": 0,
            "platform_paise": 0,
            "taxable_paise": 0,
            "tds_paise": 0,
            "settlement_ready_paise": 0,
            "disbursed_paise": 0,
            "pending_net_paise": 0,
            "pending_count": 0,
            "fy_cumulative_taxable_inr": round(fy_cumulative_by_doc.get(key, 0) / 100.0, 2),
            "tds_threshold_inr": round(get_statutory_194j_threshold_paise(p["financial_year"], clinic_settings) / 100.0, 2),
            "threshold_crossed": fy_cumulative_by_doc.get(key, 0) > get_statutory_194j_threshold_paise(p["financial_year"], clinic_settings),
        })
        bucket["pending_count"] += 1
        bucket["pending_net_paise"] += p["_net_paise"]

    doctor_fy_summaries = [
        {
            "doctor_id": b["doctor_id"],
            "doctor_name": b["doctor_name"],
            "financial_year": b["financial_year"],
            "pan_status": b["pan_status"],
            "pan_masked": b["pan_masked"],
            "consultations_count": b["consultations_count"],
            "gross_inr": round(b["gross_paise"] / 100.0, 2),
            "doctor_fee_inr": round(b["doctor_fee_paise"] / 100.0, 2),
            "platform_commission_inr": round(b["platform_paise"] / 100.0, 2),
            "taxable_amount_inr": round(b["taxable_paise"] / 100.0, 2),
            "tds_withheld_inr": round(b["tds_paise"] / 100.0, 2),
            "settlement_ready_net_inr": round(b["settlement_ready_paise"] / 100.0, 2),
            "disbursed_net_inr": round(b["disbursed_paise"] / 100.0, 2),
            "pending_consultations_count": b["pending_count"],
            "pending_net_estimated_inr": round(b["pending_net_paise"] / 100.0, 2),
            "fy_cumulative_taxable_inr": b["fy_cumulative_taxable_inr"],
            "tds_threshold_inr": b["tds_threshold_inr"],
            "threshold_crossed": b["threshold_crossed"],
        }
        for b in doc_fy_acc.values()
    ]

    # Strip internal sort keys before returning
    clean_entries = [{k: v for k, v in e.items() if not k.startswith("_")} for e in filtered_entries]
    clean_pending = [{k: v for k, v in e.items() if not k.startswith("_")} for e in filtered_pending]

    tax_cfg = (clinic_settings or {}).get("tax_config") or {}
    raw_tan = tax_cfg.get("tan_number") or (clinic_settings or {}).get("tan_number")
    clinic_tan_valid = is_valid_tan(raw_tan)
    active_fy_label = (
        financial_year
        if (financial_year and financial_year.lower() != "all")
        else (clean_entries[0]["financial_year"] if len({e["financial_year"] for e in clean_entries}) == 1 else current_fy)
    )
    active_threshold_inr = round(get_statutory_194j_threshold_paise(active_fy_label, clinic_settings) / 100.0, 2)

    distinct_comm_labels = sorted({e["commercial_terms_label"] for e in clean_entries})
    commercial_terms_summary = (
        ", ".join(distinct_comm_labels[:2]) + (f" (+{len(distinct_comm_labels) - 2} more)" if len(distinct_comm_labels) > 2 else "")
        if distinct_comm_labels
        else "Derived from configured doctor/service/clinic commercial terms"
    )

    effective_comm_pct = round((total_platform_paise / total_gross_paise) * 100.0, 2) if total_gross_paise > 0 else 0.0
    effective_tds_pct = round((total_tds_paise / total_taxable_paise) * 100.0, 2) if total_taxable_paise > 0 else 0.0

    return {
        "financial_year": active_fy_label,
        "current_financial_year": current_fy,
        "available_financial_years": sorted(available_fys, reverse=True),
        "tds_threshold_inr": active_threshold_inr,
        "clinic_tan_configured": bool(raw_tan),
        "clinic_tan_valid": clinic_tan_valid,
        "clinic_tan_masked": mask_tan(raw_tan),
        "commercial_terms_summary": commercial_terms_summary,
        "effective_commission_percent": effective_comm_pct,
        "effective_tds_percent": effective_tds_pct,
        "total_gross_inr": round(total_gross_paise / 100.0, 2),
        "total_doctor_fee_inr": round(total_doctor_fee_paise / 100.0, 2),
        "total_platform_commission_inr": round(total_platform_paise / 100.0, 2),
        "total_taxable_amount_inr": round(total_taxable_paise / 100.0, 2),
        "total_tds_withheld_inr": round(total_tds_paise / 100.0, 2),
        "total_net_payable_inr": round(total_net_paise / 100.0, 2),
        "settlement_ready_net_inr": round(settlement_ready_paise / 100.0, 2),
        "disbursed_net_inr": round(disbursed_paise / 100.0, 2),
        "settlement_ready_count": settlement_ready_count,
        "disbursed_count": disbursed_count,
        "total_transactions": len(clean_entries),
        "entries": clean_entries,
        "pending_consultations_count": len(clean_pending),
        "pending_gross_inr": round(pending_gross_paise / 100.0, 2),
        "pending_platform_commission_inr": round(pending_platform_paise / 100.0, 2),
        "pending_net_estimated_inr": round(pending_net_paise / 100.0, 2),
        "pending_entries": clean_pending,
        "excluded_count": len(excluded_items),
        "excluded_breakdown": excluded_counts,
        "excluded_entries": excluded_items,
        "doctor_fy_summaries": doctor_fy_summaries,
        "retained_fee_accounting_bucket": "platform_retained_fees",
    }

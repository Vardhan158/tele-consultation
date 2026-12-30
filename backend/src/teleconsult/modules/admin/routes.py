"""Clinic Administrator endpoints for the 8-screen admin dashboard."""
import asyncio
import math
import os
import secrets
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal, get_principal, require
from teleconsult.kernel.cache import invalidate_tenant_reference_cache
from teleconsult.kernel.mongodb.client import (
    find_one_with_projection,
    find_with_projection,
    mongo_database,
)
from teleconsult.kernel.timezone import get_ist_timezone
from teleconsult.services.refund_workflow import create_refund_request

router = APIRouter(
    prefix="/admin",
    tags=["clinic-admin"],
    dependencies=[Depends(require("clinic:admin"))],
)


async def _verify_admin(request: Request) -> Principal:
    principal = await get_principal(request)
    if (
        "clinic_admin" not in principal.roles
        and "clinic:doctor:approve" not in principal.permissions
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Clinic Administrator access required",
        )
    return principal


async def _audit_log(
    principal: Principal,
    action: str,
    resource_type: str,
    resource_id: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    settings = get_settings()
    now = datetime.now(UTC)
    item = {
        "id": f"audit-{secrets.token_hex(8)}",
        "actor_id": principal.user_id,
        "tenant_id": principal.tenant_id or settings.default_tenant_id,
        "action": action,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "metadata": metadata or {},
        "occurred_at": now.isoformat(),
        "created_at": now.isoformat(),
    }
    if settings.mongodb_enabled:
        db = mongo_database.database()
        await db["audit_logs"].insert_one(dict(item))


def _format_activity_timestamp(dt_val: Any) -> str:
    if not dt_val:
        return "Recent"
    try:
        dt = dt_val if isinstance(dt_val, datetime) else datetime.fromisoformat(str(dt_val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        ist_dt = dt.astimezone(get_ist_timezone())
        return ist_dt.strftime("%d %b %Y, %I:%M %p IST")
    except Exception:
        return str(dt_val or "Recent")


SUPPORTED_TIME_RANGES = {"7d", "30d", "90d", "ytd", "all"}
COMPLETED_STATUSES = {"completed"}
BOOKED_ACTIVE_STATUSES = {
    "confirmed",
    "completed",
    "checked_in",
    "in_progress",
    "rescheduled",
    "booked",
}
CANCELLED_STATUSES = {
    "cancelled",
    "cancelled_by_patient",
    "cancelled_by_doctor",
    "cancelled_by_admin",
}
NO_SHOW_STATUSES = {"no_show", "no-show"}
CAPTURED_PAYMENT_STATUSES = {"captured", "success", "paid"}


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
                parsed_date = datetime.strptime(raw[:10], "%Y-%m-%d").replace(tzinfo=UTC)
                return parsed_date
            except ValueError:
                return None
    return None


def _resolve_time_bounds(
    time_range: str,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    if time_range not in SUPPORTED_TIME_RANGES:
        raise HTTPException(status_code=422, detail="Unsupported report time range")
    ref_now = now or datetime.now(UTC)
    if time_range == "all":
        return None, None
    if time_range == "7d":
        return ref_now - timedelta(days=7), ref_now
    if time_range == "90d":
        return ref_now - timedelta(days=90), ref_now
    if time_range == "ytd":
        return datetime(ref_now.year, 1, 1, tzinfo=UTC), ref_now
    return ref_now - timedelta(days=30), ref_now


def _field(item: Any, name: str, default: Any = None) -> Any:
    return item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)


def _format_percent(value: int, total: int) -> str:
    return f"{(value / total) * 100:.1f}%" if total > 0 else "0.0%"


async def _cursor_to_list(cursor: Any, limit: int = 10000) -> list[Any]:
    if hasattr(cursor, "to_list"):
        return await cursor.to_list(limit)
    items: list[Any] = []
    async for doc in cursor:
        items.append(doc)
        if len(items) >= limit:
            break
    return items


async def _collect_real_ratings(
    db: Any,
    tenant_id: str,
    appointments: list[Any],
    start_at: datetime | None,
    end_at: datetime | None,
    doctor_id: str | None = None,
) -> list[float]:
    ratings: list[float] = []
    rated_appointment_ids: set[str] = set()

    async def _query_rating_col(col_name: str) -> list[Any]:
        query: dict[str, Any] = {"tenant_id": tenant_id}
        if doctor_id:
            query["doctor_id"] = doctor_id
        return await _cursor_to_list(
            find_with_projection(
                db[col_name],
                query,
                projection={
                    "_id": 0,
                    "created_at": 1,
                    "submitted_at": 1,
                    "updated_at": 1,
                    "rating": 1,
                    "score": 1,
                    "satisfaction_rating": 1,
                    "appointment_id": 1,
                },
            ),
            10000,
        )

    all_col_docs = await asyncio.gather(
        _query_rating_col("consultation_feedback"),
        _query_rating_col("patient_ratings"),
        _query_rating_col("reviews"),
    )
    for docs in all_col_docs:
        for doc in docs:
            ts = _parse_dt(_field(doc, "created_at") or _field(doc, "submitted_at") or _field(doc, "updated_at"))
            if start_at is not None and end_at is not None:
                if ts is None or not (start_at <= ts <= end_at):
                    continue
            raw_score = (
                _field(doc, "rating")
                if _field(doc, "rating") is not None
                else _field(doc, "score")
                if _field(doc, "score") is not None
                else _field(doc, "satisfaction_rating")
            )
            if raw_score is None:
                continue
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                continue
            if 1.0 <= score <= 5.0:
                ratings.append(score)
                apt_ref = _field(doc, "appointment_id")
                if apt_ref:
                    rated_appointment_ids.add(str(apt_ref))

    for apt in appointments:
        if doctor_id and str(_field(apt, "doctor_id") or "") != doctor_id:
            continue
        apt_id = str(_field(apt, "id") or _field(apt, "appointment_id") or "")
        if apt_id and apt_id in rated_appointment_ids:
            continue
        raw_score = (
            _field(apt, "patient_rating")
            if _field(apt, "patient_rating") is not None
            else _field(apt, "rating")
            if _field(apt, "rating") is not None
            else _field(apt, "satisfaction_rating")
            if _field(apt, "satisfaction_rating") is not None
            else _field(apt, "feedback_rating")
        )
        if raw_score is None:
            continue
        try:
            score = float(raw_score)
        except (TypeError, ValueError):
            continue
        if 1.0 <= score <= 5.0:
            ratings.append(score)
            if apt_id:
                rated_appointment_ids.add(apt_id)

    return ratings


async def _compute_clinic_analytics(
    db: Any,
    tenant_id: str,
    time_range: str = "all",
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = now or datetime.now(UTC)
    start_at, end_at = _resolve_time_bounds(time_range, now=ref_now)

    raw_appointments, raw_doctors, raw_payments, raw_refunds, raw_slots = await asyncio.gather(
        _cursor_to_list(
            find_with_projection(
                db["appointments"],
                {"tenant_id": tenant_id},
                projection={
                    "_id": 1,
                    "id": 1,
                    "appointment_id": 1,
                    "doctor_id": 1,
                    "patient_id": 1,
                    "status": 1,
                    "starts_at": 1,
                    "ends_at": 1,
                    "confirmed_at": 1,
                    "created_at": 1,
                    "duration_minutes": 1,
                    "specialty": 1,
                    "slot_id": 1,
                    "patient_rating": 1,
                    "rating": 1,
                    "satisfaction_rating": 1,
                    "feedback_rating": 1,
                    "is_test_claim": 1,
                    "is_synthetic": 1,
                },
            ),
            10000,
        ),
        _cursor_to_list(
            find_with_projection(
                db["doctors"],
                {"tenant_id": tenant_id},
                projection={
                    "_id": 0,
                    "id": 1,
                    "user_id": 1,
                    "user_account_id": 1,
                    "specialty": 1,
                    "approval_status": 1,
                    "active": 1,
                },
            ),
            10000,
        ),
        _cursor_to_list(
            find_with_projection(
                db["payments"],
                {"tenant_id": tenant_id, "status": {"$in": ["captured", "success", "paid", "refunded"]}},
                projection={
                    "_id": 1,
                    "id": 1,
                    "status": 1,
                    "amount_paise": 1,
                    "amount": 1,
                    "appointment_id": 1,
                    "doctor_id": 1,
                    "patient_id": 1,
                    "razorpay_order_id": 1,
                    "provider_order_id": 1,
                    "provider_transaction_id": 1,
                    "razorpay_payment_id": 1,
                    "verified_at": 1,
                    "created_at": 1,
                    "refunded_at": 1,
                    "updated_at": 1,
                    "is_test_claim": 1,
                    "is_synthetic": 1,
                },
            ),
            10000,
        ),
        _cursor_to_list(
            find_with_projection(
                db["refunds"],
                {"tenant_id": tenant_id},
                projection={
                    "_id": 0,
                    "status": 1,
                    "payment_id": 1,
                    "reconciled_at": 1,
                    "created_at": 1,
                    "amount_paise": 1,
                    "amount": 1,
                    "appointment_id": 1,
                },
            ),
            10000,
        ),
        _cursor_to_list(
            find_with_projection(
                db["doctor_availability"],
                {"tenant_id": tenant_id},
                projection={
                    "_id": 1,
                    "id": 1,
                    "doctor_id": 1,
                    "status": 1,
                    "active": 1,
                    "starts_at": 1,
                    "date": 1,
                    "is_booked": 1,
                    "booked": 1,
                },
            ),
            10000,
        ),
    )

    # Exclude synthetic test claims and test appointments from real clinic overview & financial reconciliation (Requirement 10)
    raw_appointments = [
        a for a in raw_appointments
        if not _field(a, "is_test_claim") and not _field(a, "is_synthetic")
    ]
    raw_payments = [
        p for p in raw_payments
        if not _field(p, "is_test_claim") and not _field(p, "is_synthetic")
    ]

    doctors: dict[str, Any] = {}
    for doc in raw_doctors:
        for key_field in ("id", "user_id", "user_account_id"):
            val = _field(doc, key_field)
            if val:
                doctors[str(val)] = doc

    apt_by_id: dict[str, Any] = {}
    for apt in raw_appointments:
        aid = str(_field(apt, "id") or _field(apt, "appointment_id") or "")
        if aid:
            apt_by_id[aid] = apt

    # 1. Reconcile Payments & Refunds consistently across all flow styles
    #    - In-place update after verified settlement: a fully refunded payment is excluded from net revenue
    #    - Dual payment docs for same appointment (captured + refunded): captured - refunded -> net 0
    #    - Unlinked ledger docs (no appointment_id): max(0, captured - refunded)
    apt_captured_paise: dict[str, int] = {}
    apt_refunded_paise: dict[str, int] = {}
    apt_payment_ts: dict[str, datetime] = {}
    apt_payment_doctor: dict[str, str] = {}
    unlinked_captured_paise = 0
    unlinked_refunded_paise = 0
    unlinked_payments_detail: list[tuple[int, datetime | None, str | None]] = []
    refunded_payment_ids: set[str] = set()
    in_range_payment_apt_ids: set[str] = set()
    in_range_captured_payments: list[tuple[str, str, int, datetime | None]] = []
    outside_period_captured_payments: list[tuple[str, str, int, datetime | None]] = []
    payment_meta_by_id: dict[str, dict[str, Any]] = {}
    all_time_captured_paise = 0
    all_time_captured_count = 0
    in_range_captured_count = 0
    in_range_refunded_count = 0

    def _in_bounds(ts: datetime | None) -> bool:
        if start_at is None or end_at is None:
            return True
        return ts is not None and start_at <= ts <= end_at

    for payment in raw_payments:
        p_status = str(_field(payment, "status", "")).lower()
        amt_paise = int(_field(payment, "amount_paise") or _field(payment, "amount") or 0)
        if amt_paise < 0:
            amt_paise = 0
        raw_apt_id = _field(payment, "appointment_id")
        apt_id_key = str(raw_apt_id) if raw_apt_id else ""
        pay_id = str(_field(payment, "id") or _field(payment, "_id") or "")
        doc_id_ref = str(_field(payment, "doctor_id") or "") or None
        pat_id_ref = str(_field(payment, "patient_id") or "") or None
        rzp_order_ref = _field(payment, "razorpay_order_id") or _field(payment, "provider_order_id")
        prov_tx_ref = _field(payment, "provider_transaction_id") or _field(payment, "razorpay_payment_id")
        if pay_id:
            payment_meta_by_id[pay_id] = {
                "patient_id": pat_id_ref,
                "razorpay_order_id": rzp_order_ref,
                "provider_transaction_id": prov_tx_ref,
            }

        cap_ts = _parse_dt(_field(payment, "verified_at") or _field(payment, "created_at"))
        ref_ts = _parse_dt(_field(payment, "refunded_at") or _field(payment, "updated_at") or _field(payment, "created_at"))
        if cap_ts is None and apt_id_key and apt_id_key in apt_by_id:
            linked_apt = apt_by_id[apt_id_key]
            cap_ts = _parse_dt(_field(linked_apt, "confirmed_at") or _field(linked_apt, "created_at") or _field(linked_apt, "starts_at"))
        if ref_ts is None:
            ref_ts = cap_ts

        if p_status in CAPTURED_PAYMENT_STATUSES:
            all_time_captured_paise += amt_paise
            all_time_captured_count += 1
            if _in_bounds(cap_ts):
                in_range_captured_count += 1
                in_range_captured_payments.append((pay_id, apt_id_key, amt_paise, cap_ts))
                if apt_id_key:
                    apt_captured_paise[apt_id_key] = apt_captured_paise.get(apt_id_key, 0) + amt_paise
                    in_range_payment_apt_ids.add(apt_id_key)
                    if cap_ts and apt_id_key not in apt_payment_ts:
                        apt_payment_ts[apt_id_key] = cap_ts
                    if doc_id_ref and apt_id_key not in apt_payment_doctor:
                        apt_payment_doctor[apt_id_key] = doc_id_ref
                else:
                    unlinked_captured_paise += amt_paise
                    unlinked_payments_detail.append((amt_paise, cap_ts, doc_id_ref))
            else:
                outside_period_captured_payments.append((pay_id, apt_id_key, amt_paise, cap_ts))
        elif p_status == "refunded":
            if pay_id:
                refunded_payment_ids.add(pay_id)
            if _in_bounds(ref_ts):
                in_range_refunded_count += 1
                if apt_id_key:
                    apt_refunded_paise[apt_id_key] = apt_refunded_paise.get(apt_id_key, 0) + amt_paise
                    if cap_ts and _in_bounds(cap_ts):
                        in_range_payment_apt_ids.add(apt_id_key)
                else:
                    unlinked_refunded_paise += amt_paise
                    unlinked_payments_detail.append((-amt_paise, ref_ts, doc_id_ref))

    # Reconcile standalone refunds in `refunds` collection that aren't already marked on `payments`
    for refund in raw_refunds:
        r_status = str(_field(refund, "status", "")).lower()
        if r_status not in {"refunded", "confirmed", "processed", "settled"}:
            continue
        r_pid = str(_field(refund, "payment_id") or "")
        if r_pid and r_pid in refunded_payment_ids:
            continue
        r_ts = _parse_dt(_field(refund, "reconciled_at") or _field(refund, "created_at"))
        if not _in_bounds(r_ts):
            continue
        r_amt = int(_field(refund, "amount_paise") or _field(refund, "amount") or 0)
        if r_amt <= 0:
            continue
        raw_apt_id = _field(refund, "appointment_id")
        apt_id_key = str(raw_apt_id) if raw_apt_id else ""
        if apt_id_key:
            apt_refunded_paise[apt_id_key] = apt_refunded_paise.get(apt_id_key, 0) + r_amt
        else:
            unlinked_refunded_paise += r_amt
            unlinked_payments_detail.append((-r_amt, r_ts, None))

    apt_net_paise: dict[str, int] = {}
    for aid in set(apt_captured_paise.keys()) | set(apt_refunded_paise.keys()):
        apt_net_paise[aid] = max(0, apt_captured_paise.get(aid, 0) - apt_refunded_paise.get(aid, 0))

    unlinked_net_paise = max(0, unlinked_captured_paise - unlinked_refunded_paise)
    gross_paise = sum(apt_captured_paise.values()) + unlinked_captured_paise
    refunded_paise = sum(apt_refunded_paise.values()) + unlinked_refunded_paise
    net_revenue_paise = sum(apt_net_paise.values()) + unlinked_net_paise

    # Reconcile every captured payment into mutually exclusive appointment-linked vs unreconciled buckets
    completed_rev_paise = 0
    active_booked_rev_paise = 0
    cancelled_unrefunded_rev_paise = 0
    unlinked_or_orphan_rev_paise = 0
    duplicate_excess_paise = 0
    outside_period_captured_paise = 0
    discrepancy_items: list[dict[str, Any]] = []
    remaining_net_by_apt = dict(apt_net_paise)
    remaining_unlinked_net = unlinked_net_paise
    seen_apt_capture_count: dict[str, int] = {}

    for pay_id, apt_id_key, amt_paise, cap_ts in in_range_captured_payments:
        p_meta = payment_meta_by_id.get(pay_id, {})
        if apt_id_key:
            seen_apt_capture_count[apt_id_key] = seen_apt_capture_count.get(apt_id_key, 0) + 1
            effective_paise = min(amt_paise, remaining_net_by_apt.get(apt_id_key, 0))
            remaining_net_by_apt[apt_id_key] = max(0, remaining_net_by_apt.get(apt_id_key, 0) - effective_paise)
            if effective_paise <= 0:
                continue
            is_duplicate = seen_apt_capture_count[apt_id_key] > 1
            linked_apt = apt_by_id.get(apt_id_key)
            apt_status = str(_field(linked_apt, "status", "unknown")).lower() if linked_apt else "missing"
            pat_id_val = p_meta.get("patient_id") or (_field(linked_apt, "patient_id") if linked_apt else None)

            if is_duplicate:
                duplicate_excess_paise += effective_paise
                discrepancy_items.append({
                    "payment_id": pay_id,
                    "patient_id": pat_id_val,
                    "appointment_id": apt_id_key,
                    "razorpay_order_id": p_meta.get("razorpay_order_id"),
                    "provider_transaction_id": p_meta.get("provider_transaction_id"),
                    "amount_inr": round(effective_paise / 100.0, 2),
                    "appointment_status": apt_status,
                    "category": "duplicate_capture",
                    "captured_at": cap_ts.isoformat() if cap_ts else None,
                    "reason": "Duplicate captured payment on the same appointment (unreconciled excess)",
                })
                continue

            if not linked_apt:
                unlinked_or_orphan_rev_paise += effective_paise
                discrepancy_items.append({
                    "payment_id": pay_id,
                    "patient_id": pat_id_val,
                    "appointment_id": apt_id_key,
                    "razorpay_order_id": p_meta.get("razorpay_order_id"),
                    "provider_transaction_id": p_meta.get("provider_transaction_id"),
                    "amount_inr": round(effective_paise / 100.0, 2),
                    "appointment_status": "missing",
                    "category": "orphaned_payment",
                    "captured_at": cap_ts.isoformat() if cap_ts else None,
                    "reason": "Captured payment references missing appointment record",
                })
                continue

            if apt_status in COMPLETED_STATUSES:
                completed_rev_paise += effective_paise
            elif apt_status in BOOKED_ACTIVE_STATUSES:
                active_booked_rev_paise += effective_paise
                discrepancy_items.append({
                    "payment_id": pay_id,
                    "patient_id": pat_id_val,
                    "appointment_id": apt_id_key,
                    "razorpay_order_id": p_meta.get("razorpay_order_id"),
                    "provider_transaction_id": p_meta.get("provider_transaction_id"),
                    "amount_inr": round(effective_paise / 100.0, 2),
                    "appointment_status": apt_status,
                    "category": "upcoming_or_active_booking",
                    "captured_at": cap_ts.isoformat() if cap_ts else None,
                    "reason": f"Paid consultation is '{apt_status}' (not yet completed)",
                })
            else:
                cancelled_unrefunded_rev_paise += effective_paise
                discrepancy_items.append({
                    "payment_id": pay_id,
                    "patient_id": pat_id_val,
                    "appointment_id": apt_id_key,
                    "razorpay_order_id": p_meta.get("razorpay_order_id"),
                    "provider_transaction_id": p_meta.get("provider_transaction_id"),
                    "amount_inr": round(effective_paise / 100.0, 2),
                    "appointment_status": apt_status,
                    "category": "cancelled_or_unfulfilled_capture",
                    "captured_at": cap_ts.isoformat() if cap_ts else None,
                    "reason": f"Captured payment attached to '{apt_status}' appointment without refund",
                })
        else:
            effective_paise = min(amt_paise, remaining_unlinked_net)
            remaining_unlinked_net = max(0, remaining_unlinked_net - effective_paise)
            if effective_paise <= 0:
                continue
            unlinked_or_orphan_rev_paise += effective_paise
            discrepancy_items.append({
                "payment_id": pay_id,
                "patient_id": p_meta.get("patient_id"),
                "appointment_id": None,
                "razorpay_order_id": p_meta.get("razorpay_order_id"),
                "provider_transaction_id": p_meta.get("provider_transaction_id"),
                "amount_inr": round(effective_paise / 100.0, 2),
                "appointment_status": None,
                "category": "unlinked_payment",
                "captured_at": cap_ts.isoformat() if cap_ts else None,
                "reason": "Captured payment has no linked appointment_id",
            })

    for pay_id, apt_id_key, amt_paise, cap_ts in outside_period_captured_payments:
        outside_period_captured_paise += amt_paise
        p_meta = payment_meta_by_id.get(pay_id, {})
        linked_apt = apt_by_id.get(apt_id_key) if apt_id_key else None
        apt_status = str(_field(linked_apt, "status", "unknown")).lower() if linked_apt else ("missing" if apt_id_key else None)
        discrepancy_items.append({
            "payment_id": pay_id,
            "patient_id": p_meta.get("patient_id") or (_field(linked_apt, "patient_id") if linked_apt else None),
            "appointment_id": apt_id_key or None,
            "razorpay_order_id": p_meta.get("razorpay_order_id"),
            "provider_transaction_id": p_meta.get("provider_transaction_id"),
            "amount_inr": round(amt_paise / 100.0, 2),
            "appointment_status": apt_status,
            "category": "outside_selected_period",
            "captured_at": cap_ts.isoformat() if cap_ts else None,
            "reason": f"Captured payment falls outside '{time_range}' reporting window",
        })

    # 2. Filter appointments consistently within time range
    #    Include appointments scheduled inside [start_at, end_at], plus upcoming booked/paid
    #    appointments created or paid inside [start_at, end_at].
    appointments: list[Any] = []
    included_apt_ids: set[str] = set()
    for appointment in raw_appointments:
        aid = str(_field(appointment, "id") or _field(appointment, "appointment_id") or "")
        if start_at is None or end_at is None:
            appointments.append(appointment)
            if aid:
                included_apt_ids.add(aid)
            continue

        starts_at = _parse_dt(_field(appointment, "starts_at"))
        booked_ts = _parse_dt(_field(appointment, "confirmed_at") or _field(appointment, "created_at"))
        in_range = False
        if starts_at:
            if start_at <= starts_at <= end_at:
                in_range = True
            elif starts_at > end_at and (
                (booked_ts is not None and start_at <= booked_ts <= end_at)
                or (aid and aid in in_range_payment_apt_ids)
            ):
                in_range = True
        elif booked_ts is not None and start_at <= booked_ts <= end_at:
            in_range = True
        elif aid and aid in in_range_payment_apt_ids:
            in_range = True

        if in_range:
            appointments.append(appointment)
            if aid:
                included_apt_ids.add(aid)

    # 3. Compute appointment status metrics & specialty/monthly breakdowns
    by_specialty: dict[str, dict[str, Any]] = {}
    by_month: dict[tuple[int, int], dict[str, Any]] = {}
    status_counts: dict[str, int] = {}
    completed_minutes = 0
    completed_with_duration = 0
    completed = confirmed = checked_in_cnt = in_progress_cnt = cancelled = no_show = booked_slots = 0

    for appointment in appointments:
        status_value = str(_field(appointment, "status", "unknown")).lower()
        status_counts[status_value] = status_counts.get(status_value, 0) + 1
        if status_value in COMPLETED_STATUSES:
            completed += 1
        if status_value == "confirmed":
            confirmed += 1
        if status_value == "checked_in":
            checked_in_cnt += 1
        if status_value == "in_progress":
            in_progress_cnt += 1
        if status_value in CANCELLED_STATUSES:
            cancelled += 1
        if status_value in NO_SHOW_STATUSES:
            no_show += 1
        if status_value in BOOKED_ACTIVE_STATUSES:
            booked_slots += 1

        starts_at = _parse_dt(_field(appointment, "starts_at"))
        ends_at = _parse_dt(_field(appointment, "ends_at"))
        if status_value in COMPLETED_STATUSES:
            if starts_at and ends_at:
                completed_minutes += max(0, int((ends_at - starts_at).total_seconds() / 60))
                completed_with_duration += 1
            elif _field(appointment, "duration_minutes") is not None:
                completed_minutes += max(0, int(_field(appointment, "duration_minutes") or 0))
                completed_with_duration += 1

        doc_id = str(_field(appointment, "doctor_id") or "")
        doctor = doctors.get(doc_id, {})
        specialty = _field(doctor, "specialty") or _field(appointment, "specialty") or "General Teleconsultation"

        aid = str(_field(appointment, "id") or _field(appointment, "appointment_id") or "")
        revenue = round(apt_net_paise.get(aid, 0) / 100.0, 2)

        row = by_specialty.setdefault(specialty, {"specialty": specialty, "count": 0, "revenue": 0.0})
        row["count"] += 1
        row["revenue"] = round(row["revenue"] + revenue, 2)

        month_ref = starts_at or apt_payment_ts.get(aid) or _parse_dt(_field(appointment, "created_at"))
        if month_ref:
            month_key = (month_ref.year, month_ref.month)
            month = by_month.setdefault(month_key, {"month": month_ref.strftime("%b %Y"), "revenue": 0.0, "consultations": 0})
            month["consultations"] += 1
            month["revenue"] = round(month["revenue"] + revenue, 2)

    # Attribute any net payments whose appointments are outside the appointment list or unlinked,
    # so summary.net_revenue matches sum(by_specialty.revenue) and sum(monthly_revenue.revenue),
    # while keeping unlinked/orphaned payments visibly separated from clinical specialties.
    for aid, p_paise in apt_net_paise.items():
        if aid not in included_apt_ids and p_paise > 0:
            rev = round(p_paise / 100.0, 2)
            doc_id = apt_payment_doctor.get(aid, "")
            doctor = doctors.get(doc_id, {})
            if aid not in apt_by_id:
                specialty = "Unreconciled / Unlinked Payments"
            else:
                specialty = _field(doctor, "specialty") or "Direct / Other Payments"
            row = by_specialty.setdefault(specialty, {"specialty": specialty, "count": 0, "revenue": 0.0})
            row["revenue"] = round(row["revenue"] + rev, 2)
            p_ts = apt_payment_ts.get(aid) or ref_now
            month_key = (p_ts.year, p_ts.month)
            month = by_month.setdefault(month_key, {"month": p_ts.strftime("%b %Y"), "revenue": 0.0, "consultations": 0})
            month["revenue"] = round(month["revenue"] + rev, 2)

    if unlinked_net_paise > 0:
        unlinked_rev = round(unlinked_net_paise / 100.0, 2)
        row = by_specialty.setdefault("Unreconciled / Unlinked Payments", {"specialty": "Unreconciled / Unlinked Payments", "count": 0, "revenue": 0.0})
        row["revenue"] = round(row["revenue"] + unlinked_rev, 2)
        ts_candidates = [ts for amt, ts, _ in unlinked_payments_detail if amt > 0 and ts is not None]
        p_ts = ts_candidates[0] if ts_candidates else ref_now
        month_key = (p_ts.year, p_ts.month)
        month = by_month.setdefault(month_key, {"month": p_ts.strftime("%b %Y"), "revenue": 0.0, "consultations": 0})
        month["revenue"] = round(month["revenue"] + unlinked_rev, 2)

    # 4. Calculate Doctor Utilization dynamically within the exact same period
    included_slot_starts: set[tuple[str, str]] = set()
    included_slot_ids: set[str] = set()
    for apt in appointments:
        if str(_field(apt, "status", "")).lower() in BOOKED_ACTIVE_STATUSES:
            d_key = str(_field(apt, "doctor_id") or "")
            s_dt = _parse_dt(_field(apt, "starts_at"))
            if d_key and s_dt:
                included_slot_starts.add((d_key, s_dt.astimezone(UTC).isoformat()))
            s_id = _field(apt, "slot_id")
            if s_id:
                included_slot_ids.add(str(s_id))

    slots_in_range = 0
    for slot in raw_slots:
        if str(_field(slot, "status", "")).lower() in {"blocked", "deleted", "cancelled"} or _field(slot, "active") is False:
            continue
        if start_at is None or end_at is None:
            slots_in_range += 1
            continue
        slot_dt = _parse_dt(_field(slot, "starts_at") or _field(slot, "date"))
        slot_id_val = str(_field(slot, "id") or _field(slot, "_id") or "")
        if slot_dt is None:
            slots_in_range += 1
        elif start_at <= slot_dt <= end_at:
            slots_in_range += 1
        else:
            slot_doc = str(_field(slot, "doctor_id") or "")
            slot_booked = (
                str(_field(slot, "status", "")).lower() in {"booked", "reserved"}
                or bool(_field(slot, "is_booked"))
                or bool(_field(slot, "booked"))
            )
            if slot_booked and (
                (slot_id_val and slot_id_val in included_slot_ids)
                or (slot_doc, slot_dt.astimezone(UTC).isoformat()) in included_slot_starts
            ):
                slots_in_range += 1

    total = len(appointments)
    if slots_in_range > 0:
        utilization_denominator = max(slots_in_range, booked_slots)
        utilization_rate = _format_percent(booked_slots, utilization_denominator)
        utilization_definition = (
            f"{booked_slots} active/completed booked consultation(s) / "
            f"{utilization_denominator} eligible availability slot(s)"
        )
    else:
        utilization_denominator = 0
        utilization_rate = "0.0%"
        utilization_definition = "0.0% (no eligible doctor availability slots in period)"

    # 5. Calculate Patient Satisfaction dynamically from actual rating records
    ratings = await _collect_real_ratings(db, tenant_id, appointments, start_at, end_at)
    if ratings:
        avg_score = round(sum(ratings) / len(ratings), 1)
        patient_satisfaction = f"{avg_score:.1f} ⭐"
        patient_satisfaction_score: float | None = avg_score
    else:
        patient_satisfaction = "No ratings yet"
        patient_satisfaction_score = None

    appointment_linked_paise = completed_rev_paise + active_booked_rev_paise
    unreconciled_paise = (
        unlinked_or_orphan_rev_paise + duplicate_excess_paise + cancelled_unrefunded_rev_paise
    )
    unreconciled_categories = {
        "unlinked_payment",
        "orphaned_payment",
        "duplicate_capture",
        "cancelled_or_unfulfilled_capture",
    }
    unreconciled_items = [
        item for item in discrepancy_items if item.get("category") in unreconciled_categories
    ]

    return {
        "time_range": time_range,
        "start_at": start_at,
        "end_at": end_at,
        "raw_doctors": raw_doctors,
        "raw_appointments": raw_appointments,
        "raw_slots": raw_slots,
        "total_consultations": total,
        "confirmed_consultations": confirmed,
        "checked_in_consultations": checked_in_cnt,
        "in_progress_consultations": in_progress_cnt,
        "completed_consultations": completed,
        "cancelled_consultations": cancelled,
        "no_show_consultations": no_show,
        "booked_slots": booked_slots,
        "total_slots_in_range": slots_in_range,
        "utilization_denominator": utilization_denominator,
        "doctor_utilization_rate": utilization_rate,
        "utilization_definition": utilization_definition,
        "completion_rate": _format_percent(completed, total),
        "completion_rate_definition": "completed_consultations / total_consultations (completed_statuses=['completed'])",
        "cancellation_rate": _format_percent(cancelled, total),
        "no_show_rate": _format_percent(no_show, total),
        "avg_consultation_duration": (
            f"{round(completed_minutes / completed_with_duration)} mins"
            if completed_with_duration > 0
            else None
        ),
        "patient_satisfaction": patient_satisfaction,
        "patient_satisfaction_score": patient_satisfaction_score,
        "patient_ratings_count": len(ratings),
        "net_revenue": round(net_revenue_paise / 100.0, 2),
        "gross_revenue": round(gross_paise / 100.0, 2),
        "refunded_amount": round(refunded_paise / 100.0, 2),
        "appointment_linked_revenue": round(appointment_linked_paise / 100.0, 2),
        "unreconciled_payments_total": round(unreconciled_paise / 100.0, 2),
        "unreconciled_payments_count": len(unreconciled_items),
        "reconciliation": {
            "time_range": time_range,
            "captured_payments_count": in_range_captured_count,
            "captured_payments_total": round(gross_paise / 100.0, 2),
            "refunded_payments_count": in_range_refunded_count,
            "refunded_payments_total": round(refunded_paise / 100.0, 2),
            "net_revenue": round(net_revenue_paise / 100.0, 2),
            "appointment_linked_revenue": round(appointment_linked_paise / 100.0, 2),
            "completed_consultations_revenue": round(completed_rev_paise / 100.0, 2),
            "upcoming_or_active_consultations_revenue": round(active_booked_rev_paise / 100.0, 2),
            "unreconciled_payments_total": round(unreconciled_paise / 100.0, 2),
            "unreconciled_payments_count": len(unreconciled_items),
            "cancelled_or_unfulfilled_unrefunded_revenue": round(cancelled_unrefunded_rev_paise / 100.0, 2),
            "unlinked_or_orphaned_payments_revenue": round(unlinked_or_orphan_rev_paise / 100.0, 2),
            "duplicate_capture_excess_revenue": round(duplicate_excess_paise / 100.0, 2),
            "all_time_captured_payments_count": all_time_captured_count,
            "all_time_captured_payments_total": round(all_time_captured_paise / 100.0, 2),
            "outside_selected_period_captured_revenue": round(outside_period_captured_paise / 100.0, 2),
            "unreconciled_items": unreconciled_items,
            "discrepancy_count": len(discrepancy_items),
            "discrepancy_items": discrepancy_items,
        },
        "by_status": status_counts,
        "by_specialty": sorted(by_specialty.values(), key=lambda item: (item["count"], item["revenue"]), reverse=True),
        "monthly_revenue": [by_month[key] for key in sorted(by_month)],
    }


# --- 01. Clinic Overview ---
@router.get("/overview")
async def get_overview(
    request: Request,
    time_range: str = "all",
    session: Any | None = None,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()

    if settings.mongodb_enabled:
        db = mongo_database.database()
        t_id = str(getattr(principal, "tenant_id", None) or settings.default_tenant_id)
        now = datetime.now(UTC)
        ist_tz = get_ist_timezone()
        today_ist = now.astimezone(ist_tz).date()

        (
            analytics,
            open_tickets,
            pending_payments_count,
            audit_docs,
        ) = await asyncio.gather(
            _compute_clinic_analytics(db, t_id, time_range=time_range, now=now),
            db["support_tickets"].count_documents({"tenant_id": t_id, "status": "open"}),
            db["appointments"].count_documents({"tenant_id": t_id, "status": "pending_payment"}),
            _cursor_to_list(
                find_with_projection(
                    db["audit_logs"],
                    {"tenant_id": t_id},
                    projection={
                        "_id": 1,
                        "id": 1,
                        "occurred_at": 1,
                        "created_at": 1,
                        "action": 1,
                        "actor_id": 1,
                        "resource_type": 1,
                    },
                ).sort("occurred_at", -1),
                10,
            ),
        )

        raw_doctors = analytics["raw_doctors"]
        total_doctors = len(raw_doctors)
        pending_approvals = sum(
            1 for d in raw_doctors if _field(d, "approval_status") == "pending"
        )
        active_doctors = sum(
            1
            for d in raw_doctors
            if _field(d, "approval_status") == "approved" and _field(d, "active") is True
        )

        today_appointments = 0
        for apt in analytics["raw_appointments"]:
            apt_dt = _parse_dt(_field(apt, "starts_at"))
            if apt_dt and apt_dt.astimezone(ist_tz).date() == today_ist:
                today_appointments += 1

        today_slots = 0
        for slot in analytics["raw_slots"]:
            if str(_field(slot, "status", "")).lower() == "blocked":
                continue
            slot_dt = _parse_dt(_field(slot, "starts_at") or _field(slot, "date"))
            if slot_dt and slot_dt.astimezone(ist_tz).date() == today_ist:
                today_slots += 1

        alerts = []
        if pending_approvals > 0:
            alerts.append({
                "id": "alert-pending-docs",
                "type": "warning",
                "message": f"{pending_approvals} clinician application(s) awaiting verification and approval.",
            })
        if open_tickets > 0:
            alerts.append({
                "id": "alert-open-tickets",
                "type": "warning",
                "message": f"{open_tickets} open patient support / refill request ticket(s) require care team review.",
            })
        if pending_payments_count > 0:
            alerts.append({
                "id": "alert-pending-payments",
                "type": "warning",
                "message": f"{pending_payments_count} appointment booking(s) awaiting payment verification.",
            })
        if today_slots == 0:
            alerts.append({
                "id": "alert-no-slots",
                "type": "info",
                "message": "No clinician availability slots currently scheduled for today.",
            })

        actor_ids = list({
            str(ev.get("actor_id"))
            for ev in audit_docs
            if ev.get("actor_id") and str(ev.get("actor_id")) != "System"
        })
        actors_by_id: dict[str, str] = {}
        if actor_ids:
            actor_docs = await find_with_projection(
                db["users"],
                {
                    "tenant_id": t_id,
                    "$or": [{"id": {"$in": actor_ids}}, {"user_id": {"$in": actor_ids}}],
                },
                projection={"_id": 0, "id": 1, "user_id": 1, "full_name": 1},
            ).to_list(len(actor_ids) * 2)
            for a_doc in actor_docs:
                fname = a_doc.get("full_name")
                if fname:
                    if a_doc.get("id"):
                        actors_by_id[str(a_doc["id"])] = fname
                    if a_doc.get("user_id"):
                        actors_by_id[str(a_doc["user_id"])] = fname

        recent_activity = []
        for event in audit_docs:
            occurred_at = event.get("occurred_at") or event.get("created_at")
            formatted_ts = _format_activity_timestamp(occurred_at)
            action_raw = str(event.get("action", "Clinic Event")).replace(".", " ").replace("_", " ").strip().title()
            actor_id = str(event.get("actor_id") or "System")
            resource_type = str(event.get("resource_type") or "Resource").replace("_", " ").title()
            actor_label = actors_by_id.get(actor_id) or ("Clinic Admin" if "admin" in action_raw.lower() else "Authorized Actor")
            recent_activity.append({
                "id": str(event.get("id", event.get("_id"))),
                "timestamp": formatted_ts,
                "text": f"{action_raw} by {actor_label} · {resource_type}",
            })

        return {
            "time_range": time_range,
            "kpis": {
                "total_doctors": total_doctors,
                "active_doctors": active_doctors,
                "pending_approvals": pending_approvals,
                "total_appointments": analytics["total_consultations"],
                "confirmed_appointments": analytics["confirmed_consultations"],
                "checked_in_appointments": analytics["checked_in_consultations"],
                "in_progress_appointments": analytics["in_progress_consultations"],
                "completed_consultations": analytics["completed_consultations"],
                "cancelled_appointments": analytics["cancelled_consultations"],
                "no_show_appointments": analytics["no_show_consultations"],
                "completion_rate": analytics["completion_rate"],
                "completion_rate_definition": analytics["completion_rate_definition"],
                "doctor_utilization_rate": analytics["doctor_utilization_rate"],
                "utilization_definition": analytics["utilization_definition"],
                "booked_slots": analytics["booked_slots"],
                "available_capacity_slots": analytics["total_slots_in_range"],
                "today_appointments": today_appointments,
                "total_revenue": analytics["net_revenue"],
                "net_revenue": analytics["net_revenue"],
                "gross_revenue": analytics["gross_revenue"],
                "refunded_amount": analytics["refunded_amount"],
                "appointment_linked_revenue": analytics["appointment_linked_revenue"],
                "unreconciled_payments_total": analytics["unreconciled_payments_total"],
                "unreconciled_payments_count": analytics["unreconciled_payments_count"],
                "patient_satisfaction": analytics["patient_satisfaction"],
                "patient_ratings_count": analytics["patient_ratings_count"],
                "by_status": analytics["by_status"],
            },
            "reconciliation": analytics["reconciliation"],
            "alerts": alerts,
            "recent_activity": recent_activity,
        }
    return {}


# --- 02. Doctor Management ---
@router.get("/doctors")
async def get_doctors(
    request: Request,
) -> list[dict[str, Any]]:
    principal = await _verify_admin(request)
    settings = get_settings()

    if settings.mongodb_enabled:
        db = mongo_database.database()
        doctor_query: dict[str, Any] = {"tenant_id": str(principal.tenant_id or settings.default_tenant_id)}
        if "platform_admin" not in principal.roles:
            admin_user = await find_one_with_projection(
                db["users"],
                {
                    "tenant_id": str(principal.tenant_id or settings.default_tenant_id),
                    "id": str(principal.user_id),
                },
                projection={"_id": 0, "clinic_id": 1},
            )
            if admin_user and admin_user.get("clinic_id"):
                doctor_query["clinic_id"] = str(admin_user["clinic_id"])
        docs = await db["doctors"].find(doctor_query).to_list(200)
        users_by_id = {}
        user_ids = [
            d.get("user_account_id") or d.get("user_id") or d.get("id") for d in docs
        ]
        if user_ids:
            users, credentials = await asyncio.gather(
                find_with_projection(
                    db["users"],
                    {"id": {"$in": user_ids}},
                    projection={"_id": 0, "id": 1, "full_name": 1, "email": 1, "mobile_number": 1, "phone": 1, "date_of_birth": 1, "gender": 1, "verified_at": 1},
                ).to_list(200),
                find_with_projection(
                    db["doctor_credentials"],
                    {"tenant_id": settings.default_tenant_id, "doctor_id": {"$in": user_ids}},
                    projection={"_id": 1, "id": 1, "doctor_id": 1, "document_type": 1, "document_title": 1, "file_name": 1, "content_type": 1, "size_bytes": 1, "status": 1, "uploaded_at": 1, "created_at": 1},
                ).to_list(1000),
            )
        else:
            users, credentials = [], []
        credentials_by_doctor = {}
        all_docs_by_doctor = {}
        for item in credentials:
            d_id = item.get("doctor_id")
            if d_id not in credentials_by_doctor:
                credentials_by_doctor[d_id] = item
            if d_id not in all_docs_by_doctor:
                all_docs_by_doctor[d_id] = []
            all_docs_by_doctor[d_id].append({
                "id": item.get("id") or str(item.get("_id")),
                "document_type": item.get("document_type", "medical_council_certificate"),
                "document_title": item.get("document_title") or item.get("file_name"),
                "file_name": item.get("file_name"),
                "content_type": item.get("content_type", "application/pdf"),
                "size_bytes": item.get("size_bytes", 0),
                "status": item.get("status", "pending_verification"),
                "uploaded_at": item.get("uploaded_at") or item.get("created_at"),
            })

        for u in users:
            users_by_id[u["id"]] = u

        result = []
        for d in docs:
            u_id = d.get("user_account_id") or d.get("user_id") or d.get("id")
            u_info = users_by_id.get(u_id, {})
            result.append({
                "id": d.get("id") or d.get("user_id"),
                "user_account_id": u_id,
                "full_name": d.get("full_name") or u_info.get("full_name", "Doctor"),
                "email": u_info.get("email", ""),
                "mobile_number": u_info.get("mobile_number") or u_info.get("phone", ""),
                "date_of_birth": d.get("date_of_birth") or u_info.get("date_of_birth"),
                "gender": d.get("gender") or u_info.get("gender"),
                "state": d.get("state") or d.get("state_of_practice", ""),
                "state_of_practice": d.get("state_of_practice") or d.get("state", ""),
                "specialty": d.get("specialty", "General"),
                "clinic_name": d.get("clinic_name", "Kaizentrix Care Clinic"),
                "registration_number": d.get("registration_number", "N/A"),
                "medical_council": d.get("medical_council", "N/A"),
                "experience_years": d.get("experience_years", 0),
                "qualifications": d.get("qualifications", []),
                "languages": d.get("languages", ["English"]),
                "approval_status": d.get("approval_status", "pending"),
                "approval_reason": d.get("approval_reason"),
                "rejection_reason": d.get("rejection_reason"),
                "active": d.get("active", False),
                "approved_for_consultation": d.get("approved_for_consultation", False),
                "email_verified": bool(u_info.get("verified_at")),
                "verification_status": d.get("verification_status") or "pending_verification",
                "verification_details": d.get("verification_details") or None,
                "is_simulated": bool((d.get("verification_details") or {}).get("is_simulated", True)),
                "council_code": d.get("council_code") or (d.get("verification_details") or {}).get("council_code") or "SMC",
                "hpr_id": d.get("hpr_id"),
                "hpr_verified": d.get("hpr_verified", False),
                "confidence_score": d.get("confidence_score") or (d.get("verification_details") or {}).get("confidence_score"),
                "created_at": d.get("created_at"),
                "documents": all_docs_by_doctor.get(u_id, []),
                "credential_document": ({
                    "file_name": credentials_by_doctor[u_id].get("file_name"),
                    "uploaded_at": credentials_by_doctor[u_id].get("created_at"),
                    "status": credentials_by_doctor[u_id].get("status", "pending_verification"),
                } if u_id in credentials_by_doctor else None),
            })
        return result
    return []


class ToggleDoctorStatusRequest(BaseModel):
    active: bool
    reason: str | None = None


@router.post("/doctors/seed-pending-fixtures")
async def seed_pending_doctor_fixtures(request: Request):
    """Seed synthetic pending doctors for Playwright and integration test suites.

    Strictly isolated: Requires explicit test environment allowlist ('test', 'testing', 'local_test'),
    ENABLE_TEST_FIXTURE_ENDPOINTS=true, and database name strictly equal to 'teleconsult_test'.
    """
    settings = get_settings()
    env = settings.environment.lower().strip()
    if env not in ("test", "testing", "local_test"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Test fixture endpoints are strictly restricted to isolated test environments ('test', 'testing', 'local_test')",
        )

    if not settings.enable_test_fixture_endpoints:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Test fixture endpoints are disabled. Set ENABLE_TEST_FIXTURE_ENDPOINTS=true in test runner environment.",
        )

    principal = await _verify_admin(request)
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()

    if db.name != "teleconsult_test":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Test fixture endpoints are strictly restricted to isolated test database 'teleconsult_test'",
        )

    tenant_id = str(principal.tenant_id or settings.default_tenant_id)
    now_iso = datetime.now(UTC).isoformat()

    doc1_id = f"doc-pending-seed-{secrets.token_hex(4)}"
    doc2_id = f"doc-pending-seed-{secrets.token_hex(4)}"

    await db["doctors"].insert_one({
        "id": doc1_id,
        "user_id": doc1_id,
        "tenant_id": tenant_id,
        "full_name": "Dr. Synthetic Pending One",
        "specialty": "Internal Medicine",
        "qualification": "MBBS, MD",
        "registration_number": f"KMC-{secrets.token_hex(3)}",
        "experience_years": 6,
        "approval_status": "pending",
        "active": True,
        "approved_for_consultation": False,
        "created_at": now_iso,
    })

    await db["doctors"].insert_one({
        "id": doc2_id,
        "user_id": doc2_id,
        "tenant_id": tenant_id,
        "full_name": "Dr. Synthetic Pending Two",
        "specialty": "Pediatrics",
        "qualification": "MBBS, DCH",
        "registration_number": f"KMC-{secrets.token_hex(3)}",
        "experience_years": 4,
        "approval_status": "pending",
        "active": True,
        "approved_for_consultation": False,
        "created_at": now_iso,
    })

    return {"status": "seeded", "doc1_id": doc1_id, "doc2_id": doc2_id}


@router.patch("/doctors/{doctor_id}/status")
async def toggle_doctor_status(
    doctor_id: str,
    payload: ToggleDoctorStatusRequest,
    request: Request,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()
    update_dict = {"active": payload.active}
    if payload.reason:
        update_dict["suspension_reason"] = payload.reason

    if settings.mongodb_enabled:
        db = mongo_database.database()
        res = await db["doctors"].update_one(
            {
                "tenant_id": settings.default_tenant_id,
                "$or": [
                    {"id": doctor_id},
                    {"user_id": doctor_id},
                    {"user_account_id": doctor_id},
                ],
            },
            {"$set": update_dict},
        )
        if res.matched_count == 0:
            raise HTTPException(status_code=404, detail="Doctor not found")
        invalidate_tenant_reference_cache(settings.default_tenant_id)
        await _audit_log(
            principal,
            action="doctor.status_toggle",
            resource_type="doctor",
            resource_id=doctor_id,
            metadata={"active": payload.active, "reason": payload.reason},
        )
        return {"status": "success", "doctor_id": doctor_id, "active": payload.active}
    return {}


@router.post("/doctors/{doctor_id}/reverify-license")
async def reverify_doctor_license(doctor_id: str, request: Request) -> dict[str, Any]:
    """Trigger real-time re-verification of doctor credentials against NMC/SMC registries."""
    principal = await _verify_admin(request)
    settings = get_settings()
    if not settings.mongodb_enabled:
        raise HTTPException(503, "Database unavailable")
    db = mongo_database.database()
    doctor = await db["doctors"].find_one({
        "tenant_id": settings.default_tenant_id,
        "$or": [{"id": doctor_id}, {"user_id": doctor_id}, {"user_account_id": doctor_id}],
    })
    if not doctor:
        raise HTTPException(404, "Doctor record not found")

    from teleconsult.modules.identity.nmc_verifier import (
        DoctorVerificationRequest,
        MedicalCouncilVerificationEngine,
    )
    verif_req = DoctorVerificationRequest(
        registration_number=doctor.get("registration_number", "KMC-0000"),
        medical_council=doctor.get("medical_council") or "National Medical Commission",
        full_name=doctor.get("full_name", "Doctor"),
        state_of_practice=doctor.get("state_of_practice") or doctor.get("state"),
        specialty=doctor.get("specialty"),
        hpr_id=doctor.get("hpr_id"),
    )
    verif_res = MedicalCouncilVerificationEngine.verify_license(verif_req)
    await db["doctors"].update_one(
        {"tenant_id": settings.default_tenant_id, "id": doctor["id"]},
        {"$set": {
            "verification_status": "verified_active" if verif_res.is_valid else "format_unverified",
            "verification_details": verif_res.model_dump(),
            "confidence_score": verif_res.confidence_score,
            "council_code": verif_res.council_code,
            "reverified_at": datetime.now(UTC).isoformat(),
        }},
    )
    await _audit_log(
        principal,
        action="doctor.license_reverification",
        resource_type="doctor",
        resource_id=doctor_id,
        metadata={"verification_status": verif_res.status, "confidence": verif_res.confidence_score},
    )
    return {
        "status": "success",
        "doctor_id": doctor_id,
        "verification_status": "verified_active" if verif_res.is_valid else "format_unverified",
        "status_label": verif_res.status_label,
        "council_code": verif_res.council_code,
        "confidence_score": verif_res.confidence_score,
        "hpr_verified": verif_res.hpr_verified,
        "verification_details": verif_res.model_dump(),
        "verification_result": verif_res.model_dump(),
    }


class DocumentReviewRequest(BaseModel):
    notes: str = Field(default="Credential document reviewed and verified", min_length=3, max_length=500)


@router.post("/doctors/{doctor_id}/documents/{document_id}/approve")
async def approve_doctor_document(doctor_id: str, document_id: str, payload: DocumentReviewRequest, request: Request):
    """Approve a doctor's uploaded credential document after manual review."""
    principal = await _verify_admin(request)
    settings = get_settings()
    if not settings.mongodb_enabled:
        raise HTTPException(503, "Database unavailable")
    db = mongo_database.database()
    now_iso = datetime.now(UTC).isoformat()

    doc = await db["doctor_credentials"].find_one({
        "tenant_id": settings.default_tenant_id,
        "$or": [{"id": document_id}, {"_id": document_id}, {"document_type": document_id}],
    })
    if not doc:
        raise HTTPException(404, "Credential document not found")

    if doc.get("status") in ("verified", "approved"):
        raise HTTPException(400, detail="Credential document is already approved. Duplicate approval is rejected.")

    target_doc_id = doc.get("id") or str(doc.get("_id"))
    await db["doctor_credentials"].update_one(
        {"tenant_id": settings.default_tenant_id, "$or": [{"id": target_doc_id}, {"_id": target_doc_id}]},
        {"$set": {
            "status": "verified",
            "reviewed_by_user_id": str(principal.user_id),
            "reviewed_by_name": str(principal.user_id),
            "reviewed_at": now_iso,
            "review_notes": payload.notes,
        }},
    )
    await _audit_log(
        principal,
        action="doctor.document_approval",
        resource_type="doctor",
        resource_id=doctor_id,
        metadata={"document_id": target_doc_id, "notes": payload.notes, "status": "verified"},
    )
    return {"status": "verified", "document_id": target_doc_id, "reviewed_at": now_iso}


@router.post("/doctors/{doctor_id}/documents/{document_id}/reject")
async def reject_doctor_document(doctor_id: str, document_id: str, payload: DocumentReviewRequest, request: Request):
    """Reject a doctor's uploaded credential document after manual review."""
    principal = await _verify_admin(request)
    settings = get_settings()
    if not settings.mongodb_enabled:
        raise HTTPException(503, "Database unavailable")
    db = mongo_database.database()
    now_iso = datetime.now(UTC).isoformat()

    doc = await db["doctor_credentials"].find_one({
        "tenant_id": settings.default_tenant_id,
        "$or": [{"id": document_id}, {"_id": document_id}, {"document_type": document_id}],
    })
    if not doc:
        raise HTTPException(404, "Credential document not found")

    target_doc_id = doc.get("id") or str(doc.get("_id"))
    await db["doctor_credentials"].update_one(
        {"tenant_id": settings.default_tenant_id, "$or": [{"id": target_doc_id}, {"_id": target_doc_id}]},
        {"$set": {
            "status": "rejected",
            "reviewed_by_user_id": str(principal.user_id),
            "reviewed_by_name": str(principal.user_id),
            "reviewed_at": now_iso,
            "review_notes": payload.notes,
            "rejection_reason": payload.notes,
        }},
    )
    await _audit_log(
        principal,
        action="doctor.document_rejection",
        resource_type="doctor",
        resource_id=doctor_id,
        metadata={"document_id": target_doc_id, "notes": payload.notes, "status": "rejected"},
    )
    return {"status": "rejected", "document_id": target_doc_id, "reviewed_at": now_iso}


@router.post("/doctors/{doctor_id}/documents/{document_id}/revoke")
async def revoke_doctor_document_approval(doctor_id: str, document_id: str, payload: DocumentReviewRequest, request: Request):
    """Revoke an approved doctor credential document with mandatory reason and confirmation."""
    principal = await _verify_admin(request)
    settings = get_settings()
    if not settings.mongodb_enabled:
        raise HTTPException(503, "Database unavailable")
    db = mongo_database.database()
    now_iso = datetime.now(UTC).isoformat()

    doc = await db["doctor_credentials"].find_one({
        "tenant_id": settings.default_tenant_id,
        "$or": [{"id": document_id}, {"_id": document_id}, {"document_type": document_id}],
    })
    if not doc:
        raise HTTPException(404, "Credential document not found")

    if doc.get("status") not in ("verified", "approved"):
        raise HTTPException(400, detail="Only approved credential documents can have approval revoked.")

    target_doc_id = doc.get("id") or str(doc.get("_id"))
    await db["doctor_credentials"].update_one(
        {"tenant_id": settings.default_tenant_id, "$or": [{"id": target_doc_id}, {"_id": target_doc_id}]},
        {"$set": {
            "status": "rejected",
            "revocation_reason": payload.notes,
            "review_notes": f"Revoked approval: {payload.notes}",
            "revoked_by_user_id": str(principal.user_id),
            "revoked_at": now_iso,
        }},
    )
    await _audit_log(
        principal,
        action="doctor.document_revocation",
        resource_type="doctor",
        resource_id=doctor_id,
        metadata={"document_id": target_doc_id, "revocation_reason": payload.notes, "status": "rejected"},
    )
    return {"status": "rejected", "document_id": target_doc_id, "revoked_at": now_iso}


@router.post("/doctors/{doctor_id}/documents/{document_id}/resubmit")
async def resubmit_doctor_document(doctor_id: str, document_id: str, request: Request):
    """Resubmit a rejected doctor credential document for review."""
    principal = await _verify_admin(request)
    settings = get_settings()
    if not settings.mongodb_enabled:
        raise HTTPException(503, "Database unavailable")
    db = mongo_database.database()
    now_iso = datetime.now(UTC).isoformat()

    doc = await db["doctor_credentials"].find_one({
        "tenant_id": settings.default_tenant_id,
        "$or": [{"id": document_id}, {"_id": document_id}, {"document_type": document_id}],
    })
    if not doc:
        raise HTTPException(404, "Credential document not found")

    if doc.get("status") not in ("rejected", "invalid"):
        raise HTTPException(400, detail="Only rejected credential documents can be resubmitted for review.")

    target_doc_id = doc.get("id") or str(doc.get("_id"))
    await db["doctor_credentials"].update_one(
        {"tenant_id": settings.default_tenant_id, "$or": [{"id": target_doc_id}, {"_id": target_doc_id}]},
        {"$set": {
            "status": "pending_verification",
            "resubmitted_at": now_iso,
        }},
    )
    await _audit_log(
        principal,
        action="doctor.document_resubmission",
        resource_type="doctor",
        resource_id=doctor_id,
        metadata={"document_id": target_doc_id, "status": "pending_verification"},
    )
    return {"status": "pending_verification", "document_id": target_doc_id, "resubmitted_at": now_iso}


@router.get("/doctors/{doctor_id}/audit-timeline")
async def get_doctor_audit_timeline(doctor_id: str, request: Request):
    """Retrieve full chronological audit timeline for a specific clinician."""
    principal = await _verify_admin(request)
    settings = get_settings()
    if not settings.mongodb_enabled:
        raise HTTPException(503, "Database unavailable")
    db = mongo_database.database()

    doctor = await db["doctors"].find_one({
        "$or": [{"id": doctor_id}, {"user_id": doctor_id}, {"user_account_id": doctor_id}],
    })
    doc_ids = list(set(filter(None, [
        doctor_id,
        doctor.get("id") if doctor else None,
        doctor.get("user_id") if doctor else None,
        doctor.get("user_account_id") if doctor else None,
    ])))

    cursor = db["audit_logs"].find({
        "$or": [
            {"resource_id": {"$in": doc_ids}},
            {"actor_id": {"$in": doc_ids}},
            {"metadata.doctor_id": {"$in": doc_ids}},
            {"metadata.resource_id": {"$in": doc_ids}},
            {"metadata.target_doctor_id": {"$in": doc_ids}},
        ],
    }).sort("created_at", -1)
    logs = await _cursor_to_list(cursor, 100)
    return logs


# --- 03. Service & Fee Configuration ---
DEFAULT_SERVICES = [
    {
        "id": "srv-1",
        "name": "General Teleconsultation",
        "specialty": "General Medicine",
        "duration_minutes": 30,
        "currency": "INR",
        "base_fee": 500,
        "platform_fee": 50,
        "active": True,
        "effective_date": "2026-01-01",
    },
    {
        "id": "srv-2",
        "name": "Cardiology Consultation",
        "specialty": "Cardiology",
        "duration_minutes": 45,
        "currency": "INR",
        "base_fee": 1200,
        "platform_fee": 100,
        "active": True,
        "effective_date": "2026-01-01",
    },
    {
        "id": "srv-3",
        "name": "Dermatology Skin Audit",
        "specialty": "Dermatology",
        "duration_minutes": 30,
        "currency": "INR",
        "base_fee": 800,
        "platform_fee": 75,
        "active": True,
        "effective_date": "2026-01-01",
    },
    {
        "id": "srv-4",
        "name": "Pediatric Consultation",
        "specialty": "Pediatrics",
        "duration_minutes": 30,
        "currency": "INR",
        "base_fee": 600,
        "platform_fee": 50,
        "active": True,
        "effective_date": "2026-01-01",
    },
    {
        "id": "srv-5",
        "name": "Neurology Evaluation",
        "specialty": "Neurology",
        "duration_minutes": 60,
        "currency": "INR",
        "base_fee": 1500,
        "platform_fee": 150,
        "active": True,
        "effective_date": "2026-01-01",
    },
    {
        "id": "srv-6",
        "name": "Orthopedic Checkup",
        "specialty": "Orthopedics",
        "duration_minutes": 30,
        "currency": "INR",
        "base_fee": 900,
        "platform_fee": 80,
        "active": True,
        "effective_date": "2026-01-01",
    },
]


@router.get("/services")
async def get_services(request: Request) -> list[dict[str, Any]]:
    await _verify_admin(request)
    settings = get_settings()
    if settings.mongodb_enabled:
        db = mongo_database.database()
        services = (
            await db["services"]
            .find({"tenant_id": settings.default_tenant_id})
            .to_list(100)
        )
        return [
            {
                "id": s.get("id") or str(s.get("_id")),
                "name": s.get("name"),
                "specialty": s.get("specialty"),
                "duration_minutes": s.get("duration_minutes", 30),
                "currency": s.get("currency", "INR"),
                "base_fee": s.get("base_fee", 0),
                "platform_fee": s.get("platform_fee", 0),
                "active": s.get("active", True),
                "effective_date": s.get("effective_date", datetime.now(UTC).strftime("%Y-%m-%d")),
                "assigned_doctors": s.get("assigned_doctors", []),
                "appointment_types": s.get("appointment_types", []),
            }
            for s in services
        ]
    return []


class ServiceSavePayload(BaseModel):
    id: str | None = None
    name: str = Field(min_length=2, max_length=120)
    specialty: str = Field(min_length=2, max_length=120)
    duration_minutes: int = Field(ge=10, le=240, default=30)
    currency: str = Field(default="INR")
    base_fee: int = Field(ge=0)
    platform_fee: int = Field(ge=0)
    active: bool = True
    effective_date: str = Field(default="2026-01-01")
    assigned_doctors: list[str] = Field(default_factory=list)
    appointment_types: list[str] = Field(default_factory=list)


@router.post("/services")
async def save_service(
    payload: ServiceSavePayload,
    request: Request,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()

    if not payload.name or not payload.name.strip():
        raise HTTPException(status_code=422, detail="Service name is required.")
    if not payload.specialty or not payload.specialty.strip():
        raise HTTPException(status_code=422, detail="Specialty is required.")
    if not payload.effective_date or len(payload.effective_date.strip()) != 10:
        raise HTTPException(status_code=422, detail="Effective date must be in YYYY-MM-DD format.")
    if not payload.assigned_doctors:
        raise HTTPException(status_code=422, detail="Please assign at least one eligible clinician to this service.")
    if not payload.appointment_types:
        raise HTTPException(status_code=422, detail="Please select at least one applicable appointment type.")
    if payload.currency != "INR":
        raise HTTPException(status_code=422, detail="Only INR currency is currently supported.")
    if payload.duration_minutes <= 0:
        raise HTTPException(status_code=422, detail="Service duration must be a positive integer.")
    if payload.base_fee < 0 or payload.platform_fee < 0:
        raise HTTPException(status_code=422, detail="Base fee and platform fee must be non-negative.")

    srv_id = payload.id or f"srv-{secrets.token_hex(4)}"

    if settings.mongodb_enabled:
        db = mongo_database.database()
        if payload.assigned_doctors and payload.appointment_types and payload.active:
            conflict = await db["services"].find_one({
                "tenant_id": settings.default_tenant_id,
                "id": {"$ne": srv_id},
                "active": True,
                "effective_date": payload.effective_date,
                "assigned_doctors": {"$in": payload.assigned_doctors},
                "appointment_types": {"$in": payload.appointment_types},
            })
            if conflict:
                raise HTTPException(
                    status_code=400,
                    detail=f"Conflicting active service '{conflict.get('name')}' is already configured for assigned clinician(s) and appointment type(s) on effective date {payload.effective_date}."
                )

    item = {
        "id": srv_id,
        "name": payload.name,
        "specialty": payload.specialty,
        "duration_minutes": payload.duration_minutes,
        "currency": payload.currency,
        "base_fee": payload.base_fee,
        "platform_fee": payload.platform_fee,
        "active": payload.active,
        "effective_date": payload.effective_date,
        "tenant_id": settings.default_tenant_id,
        "assigned_doctors": payload.assigned_doctors,
        "appointment_types": payload.appointment_types,
    }
    if settings.mongodb_enabled:
        db = mongo_database.database()
        await db["services"].update_one(
            {"tenant_id": settings.default_tenant_id, "id": srv_id},
            {"$set": item},
            upsert=True,
        )
        invalidate_tenant_reference_cache(settings.default_tenant_id)
    await _audit_log(
        principal,
        action="service.save_fee",
        resource_type="service",
        resource_id=srv_id,
        metadata={"base_fee": payload.base_fee, "platform_fee": payload.platform_fee, "assigned_doctors": payload.assigned_doctors, "appointment_types": payload.appointment_types},
    )
    return item


@router.delete("/services/{service_id}")
async def delete_service(
    service_id: str,
    request: Request,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()
    if settings.mongodb_enabled:
        db = mongo_database.database()
        res = await db["services"].delete_one({"tenant_id": settings.default_tenant_id, "id": service_id})
        if res.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Service configuration not found")
        invalidate_tenant_reference_cache(settings.default_tenant_id)
    await _audit_log(
        principal,
        action="service.delete",
        resource_type="service",
        resource_id=service_id,
        metadata={"deleted": True},
    )
    return {"status": "deleted", "id": service_id}


# --- 04. Schedule Management ---
class BlockDatePayload(BaseModel):
    date: str
    reason: str = Field(default="Clinic holiday / maintenance")


@router.get("/schedules")
async def get_schedules(request: Request, doctor_id: str | None = None) -> dict[str, Any]:
    await _verify_admin(request)
    settings = get_settings()
    if settings.mongodb_enabled:
        db = mongo_database.database()
        t_id = settings.default_tenant_id
        q = {"tenant_id": t_id}
        if doctor_id:
            q["doctor_id"] = doctor_id

        clinic_settings, active_blocked_dates, slots, doctors = await asyncio.gather(
            find_one_with_projection(
                db["clinic_settings"],
                {"tenant_id": t_id},
                projection={"_id": 0, "timezone": 1},
            ),
            _cursor_to_list(
                find_with_projection(
                    db["blocked_dates"],
                    {"tenant_id": t_id},
                    projection={"_id": 1, "id": 1, "date": 1, "reason": 1},
                ),
                500,
            ),
            _cursor_to_list(
                find_with_projection(
                    db["doctor_availability"],
                    q,
                    projection={
                        "_id": 1,
                        "id": 1,
                        "doctor_id": 1,
                        "starts_at": 1,
                        "ends_at": 1,
                        "booked": 1,
                        "status": 1,
                    },
                ),
                500,
            ),
            _cursor_to_list(
                find_with_projection(
                    db["doctors"],
                    {"tenant_id": t_id},
                    projection={"_id": 0, "id": 1, "user_id": 1, "full_name": 1},
                ),
                200,
            ),
        )

        clinic_timezone = clinic_settings.get("timezone", DEFAULT_CLINIC_SETTINGS["timezone"]) if clinic_settings else DEFAULT_CLINIC_SETTINGS["timezone"]
        try:
            clinic_zone = ZoneInfo(clinic_timezone)
        except (ZoneInfoNotFoundError, Exception):
            from datetime import timezone
            clinic_zone = timezone(timedelta(hours=5, minutes=30), name="IST") if "kolkata" in str(clinic_timezone).lower() else UTC

        reconciled_slots = 0
        eligible_unblocked = [
            s for s in slots
            if s.get("booked") is not True
            and s.get("status") not in {"blocked", "booked", "reserved"}
            and s.get("starts_at")
            and s.get("ends_at")
        ]
        if active_blocked_dates and eligible_unblocked:
            blocked_windows = []
            for blocked_date in active_blocked_dates:
                blocked_day = datetime.strptime(blocked_date["date"], "%Y-%m-%d").date()
                day_start = datetime.combine(blocked_day, time.min, tzinfo=clinic_zone).astimezone(UTC)
                day_end = day_start + timedelta(days=1)
                day_start_iso = day_start.isoformat()
                day_end_iso = day_end.isoformat()
                if any(
                    str(s.get("starts_at")) < day_end_iso and str(s.get("ends_at")) > day_start_iso
                    for s in eligible_unblocked
                ):
                    blocked_windows.append((day_start_iso, day_end_iso))
            if blocked_windows:
                results = await asyncio.gather(*(
                    db["doctor_availability"].update_many(
                        {
                            "tenant_id": t_id,
                            "starts_at": {"$lt": day_end_iso},
                            "ends_at": {"$gt": day_start_iso},
                            "booked": {"$ne": True},
                            "status": {"$nin": ["blocked", "booked", "reserved"]},
                        },
                        {"$set": {"status": "blocked"}},
                    )
                    for day_start_iso, day_end_iso in blocked_windows
                ))
                reconciled_slots = sum(r.modified_count for r in results)
                for s in eligible_unblocked:
                    s_start, s_end = str(s.get("starts_at")), str(s.get("ends_at"))
                    if any(s_start < end_iso and s_end > start_iso for start_iso, end_iso in blocked_windows):
                        s["status"] = "blocked"

        slots.sort(key=lambda slot: (slot.get("starts_at") or "", slot.get("ends_at") or ""))
        blocked = active_blocked_dates
        docs_by_id = {
            d.get("id") or d.get("user_id"): d.get("full_name") for d in doctors
        }

        slot_list = [
            {
                "id": s.get("id") or str(s.get("_id")),
                "doctor_id": s.get("doctor_id"),
                "doctor_name": docs_by_id.get(s.get("doctor_id"), "Dr. Clinician"),
                "starts_at": s.get("starts_at"),
                "ends_at": s.get("ends_at"),
                "booked": s.get("booked", False),
                "status": s.get("status", "available"),
                "blocked": s.get("status") == "blocked",
            }
            for s in slots
        ]

        seen_dates = set()
        blocked_list = []
        for b in blocked:
            b_date = b.get("date")
            if b_date and b_date not in seen_dates:
                seen_dates.add(b_date)
                blocked_list.append({
                    "id": b.get("id") or str(b.get("_id")),
                    "date": b_date,
                    "reason": b.get("reason"),
                })

        return {
            "slots": slot_list,
            "blocked_dates": blocked_list,
            "doctors": list(docs_by_id.items()),
            "timezone": clinic_timezone,
            "reconciled_blocked_slots": reconciled_slots,
        }
    return {"slots": [], "blocked_dates": [], "doctors": [], "timezone": "UTC"}


@router.post("/schedules/block-date")
async def block_clinic_date(
    payload: BlockDatePayload,
    request: Request,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()
    now = datetime.now(UTC)

    if settings.mongodb_enabled:
        db = mongo_database.database()
        clinic_settings = await db["clinic_settings"].find_one({"tenant_id": settings.default_tenant_id})
        timezone_name = clinic_settings.get("timezone", DEFAULT_CLINIC_SETTINGS["timezone"]) if clinic_settings else DEFAULT_CLINIC_SETTINGS["timezone"]
        try:
            clinic_timezone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, Exception):
            from datetime import timezone
            clinic_timezone = timezone(timedelta(hours=5, minutes=30), name="IST") if "kolkata" in str(timezone_name).lower() else UTC
        existing = await db["blocked_dates"].find_one({
            "tenant_id": settings.default_tenant_id,
            "date": payload.date,
        })
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This clinic date is already blocked.",
            )

        block_id = f"blk-{secrets.token_hex(4)}"
        item = {
            "id": block_id,
            "date": payload.date,
            "reason": payload.reason,
            "tenant_id": settings.default_tenant_id,
            "created_at": now.isoformat(),
        }
        try:
            await db["blocked_dates"].insert_one(dict(item))
        except DuplicateKeyError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This clinic date is already blocked.",
            ) from None
        local_day_start = datetime.combine(datetime.strptime(payload.date, "%Y-%m-%d").date(), time.min, tzinfo=clinic_timezone).astimezone(UTC)
        local_day_end = local_day_start + timedelta(days=1)
        await db["doctor_availability"].update_many(
            {
                "tenant_id": settings.default_tenant_id,
                "starts_at": {"$lt": local_day_end.isoformat()},
                "ends_at": {"$gt": local_day_start.isoformat()},
                "booked": {"$ne": True},
                "status": {"$nin": ["booked", "reserved"]},
            },
            {"$set": {"status": "blocked"}},
        )
        await _audit_log(
            principal,
            action="schedule.block_date",
            resource_type="blocked_date",
            resource_id=block_id,
            metadata={"date": payload.date, "reason": payload.reason},
        )
        return item

    block_id = f"blk-{secrets.token_hex(4)}"
    return {
        "id": block_id,
        "date": payload.date,
        "reason": payload.reason,
        "tenant_id": settings.default_tenant_id,
        "created_at": now.isoformat(),
    }


@router.delete("/schedules/block-date/{blocked_date}")
async def unblock_clinic_date(blocked_date: str, request: Request) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()
    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="Schedule database is unavailable")
    db = mongo_database.database()
    clinic_settings = await db["clinic_settings"].find_one({"tenant_id": settings.default_tenant_id})
    timezone_name = clinic_settings.get("timezone", DEFAULT_CLINIC_SETTINGS["timezone"]) if clinic_settings else DEFAULT_CLINIC_SETTINGS["timezone"]
    try:
        clinic_timezone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, Exception):
        from datetime import timezone
        clinic_timezone = timezone(timedelta(hours=5, minutes=30), name="IST") if "kolkata" in str(timezone_name).lower() else UTC
    local_day_start = datetime.combine(datetime.strptime(blocked_date, "%Y-%m-%d").date(), time.min, tzinfo=clinic_timezone).astimezone(UTC)
    local_day_end = local_day_start + timedelta(days=1)
    result = await db["blocked_dates"].delete_one({"tenant_id": settings.default_tenant_id, "date": blocked_date})
    if not result.deleted_count:
        raise HTTPException(status_code=404, detail="Blocked clinic date not found")
    await db["doctor_availability"].update_many(
        {
            "tenant_id": settings.default_tenant_id,
            "starts_at": {"$lt": local_day_end.isoformat()},
            "ends_at": {"$gt": local_day_start.isoformat()},
            "status": "blocked",
            "booked": {"$ne": True},
        },
        {"$set": {"status": "available"}},
    )
    await _audit_log(principal, action="schedule.unblock_date", resource_type="blocked_date", resource_id=blocked_date)
    return {"status": "unblocked", "date": blocked_date}


class AddShiftPayload(BaseModel):
    doctor_id: str
    date: str
    start_time: str
    end_time: str
    slot_duration_minutes: int = Field(default=30, ge=10, le=120)
    break_start_time: str | None = "13:00"
    break_duration_minutes: int = Field(default=60, ge=0, le=180)
    recurrence: str = Field(default="none")


@router.post("/schedules/shifts")
async def create_doctor_shift(
    payload: AddShiftPayload,
    request: Request,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()

    base_dt = datetime.strptime(payload.date, "%Y-%m-%d").date()
    target_dates = [base_dt]
    if payload.recurrence == "daily_5d":
        target_dates = [base_dt + timedelta(days=i) for i in range(5)]
    elif payload.recurrence == "weekly_4w":
        target_dates = [base_dt + timedelta(weeks=i) for i in range(4)]

    start_h, start_m = map(int, payload.start_time.split(":"))
    end_h, end_m = map(int, payload.end_time.split(":"))
    start_minutes = start_h * 60 + start_m
    end_minutes = end_h * 60 + end_m
    if start_minutes == end_minutes:
        raise HTTPException(status_code=422, detail="Shift end time must be after shift start time.")
    is_overnight = end_minutes < start_minutes

    b_dur = payload.break_duration_minutes
    break_start_minutes = 0
    break_end_minutes = 0
    if payload.break_start_time and b_dur > 0:
        b_start_h, b_start_m = map(int, payload.break_start_time.split(":"))
        break_start_minutes = b_start_h * 60 + b_start_m
        break_end_minutes = break_start_minutes + b_dur

    created_slots = []
    total_slots = 0
    if settings.mongodb_enabled:
        db = mongo_database.database()
        clinic_settings = await db["clinic_settings"].find_one({"tenant_id": settings.default_tenant_id})
        clinic_timezone_name = clinic_settings.get("timezone", DEFAULT_CLINIC_SETTINGS["timezone"]) if clinic_settings else DEFAULT_CLINIC_SETTINGS["timezone"]
        try:
            clinic_timezone = ZoneInfo(clinic_timezone_name)
        except (ZoneInfoNotFoundError, Exception):
            from datetime import timezone
            clinic_timezone = timezone(timedelta(hours=5, minutes=30), name="IST") if "kolkata" in str(clinic_timezone_name).lower() else UTC

        for dt in target_dates:
            shift_start = datetime.combine(dt, time(start_h, start_m), tzinfo=clinic_timezone)
            shift_end = datetime.combine(dt + timedelta(days=1), time(end_h, end_m), tzinfo=clinic_timezone) if is_overnight else datetime.combine(dt, time(end_h, end_m), tzinfo=clinic_timezone)

            break_start = None
            break_end = None
            if payload.break_start_time and b_dur > 0:
                break_start = datetime.combine(dt, time(b_start_h, b_start_m), tzinfo=clinic_timezone)
                if break_start < shift_start:
                    break_start = datetime.combine(dt + timedelta(days=1), time(b_start_h, b_start_m), tzinfo=clinic_timezone)
                break_end = break_start + timedelta(minutes=b_dur)

            if b_dur > 0 and break_start and (break_start < shift_start or break_end > shift_end):
                raise HTTPException(status_code=422, detail="Break window must be fully within the shift.")

            shift_start_utc = shift_start.astimezone(UTC)
            shift_end_utc = shift_end.astimezone(UTC)
            break_start_utc = break_start.astimezone(UTC) if break_start else None
            break_end_utc = break_end.astimezone(UTC) if break_start else None

            local_day_start = datetime.combine(dt, time.min, tzinfo=clinic_timezone).astimezone(UTC)
            local_day_end = local_day_start + timedelta(days=2)
            day_slots = await db["doctor_availability"].find({
                "tenant_id": settings.default_tenant_id,
                "doctor_id": payload.doctor_id,
                "starts_at": {"$lt": local_day_end.isoformat()},
                "ends_at": {"$gt": local_day_start.isoformat()},
            }).to_list(1000)

            # Repair only unbooked malformed test slots. Booked appointments and
            # records outside this clinic-local date are never touched.
            existing = []
            for item in day_slots:
                if not item.get("starts_at") or not item.get("ends_at"):
                    continue
                item_start = datetime.fromisoformat(item["starts_at"].replace("Z", "+00:00"))
                item_end = datetime.fromisoformat(item["ends_at"].replace("Z", "+00:00"))
                malformed = (
                    item_start < shift_start_utc
                    or item_end > shift_end_utc
                    or (b_dur > 0 and break_start_utc and break_end_utc and item_start < break_end_utc and item_end > break_start_utc)
                )
                is_booked = item.get("booked") is True or item.get("status") == "booked"
                if malformed and not is_booked and item.get("id"):
                    await db["doctor_availability"].delete_one({
                        "tenant_id": settings.default_tenant_id,
                        "id": item.get("id"),
                    })
                    continue
                if item_start < shift_end_utc and item_end > shift_start_utc:
                    existing.append(item)

            curr = shift_start
            slot_delta = timedelta(minutes=payload.slot_duration_minutes)
            while curr + slot_delta <= shift_end:
                curr_end = curr + slot_delta
                curr_utc = curr.astimezone(UTC)
                curr_end_utc = curr_end.astimezone(UTC)

                # Reject any slot that intersects the break, including partial overlaps.
                overlaps_break = b_dur > 0 and break_start_utc and break_end_utc and curr_utc < break_end_utc and curr_end_utc > break_start_utc
                if not overlaps_break:
                    total_slots += 1
                overlaps_existing = any(
                    curr_utc < datetime.fromisoformat(item["ends_at"].replace("Z", "+00:00"))
                    and curr_end_utc > datetime.fromisoformat(item["starts_at"].replace("Z", "+00:00"))
                    for item in existing
                    if item.get("starts_at") and item.get("ends_at")
                )
                if not overlaps_break and not overlaps_existing:
                    slot_id = f"slot-{secrets.token_hex(6)}"
                    slot_doc = {
                        "id": slot_id,
                        "tenant_id": settings.default_tenant_id,
                        "doctor_id": payload.doctor_id,
                        "starts_at": curr_utc.isoformat(),
                        "ends_at": curr_end_utc.isoformat(),
                        "status": "available",
                        "booked": False,
                        "created_at": datetime.now(UTC).isoformat(),
                    }
                    await db["doctor_availability"].insert_one(dict(slot_doc))
                    created_slots.append(slot_id)
                    existing.append(slot_doc)
                curr = curr_end

        await _audit_log(
            principal,
            action="schedule.create_shift",
            resource_type="doctor_shift",
            resource_id=payload.doctor_id,
            metadata={"date": payload.date, "created_slots": len(created_slots)},
        )

    return {
        "status": "success",
        "created_slots_count": len(created_slots),
        "total_slots_count": total_slots,
        "doctor_id": payload.doctor_id,
    }


@router.delete("/schedules/slots/{slot_id}")
async def cancel_doctor_slot(
    slot_id: str,
    request: Request,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()

    if settings.mongodb_enabled:
        db = mongo_database.database()
        slot = await db["doctor_availability"].find_one({
            "tenant_id": settings.default_tenant_id,
            "id": slot_id,
        })
        if not slot:
            raise HTTPException(status_code=404, detail="Slot not found")
        if slot.get("booked") or slot.get("status") == "booked":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot delete a slot with an active patient booking.",
            )
        await db["doctor_availability"].delete_one({"id": slot_id})
        await _audit_log(
            principal,
            action="schedule.delete_slot",
            resource_type="doctor_slot",
            resource_id=slot_id,
        )
        return {"status": "deleted", "id": slot_id}

    return {"status": "deleted", "id": slot_id}


# --- 05. Appointment Management ---
class CancelAppointmentPayload(BaseModel):
    reason: str = Field(default="Administrative scheduling adjustment")
    idempotency_key: str | None = Field(default=None, max_length=200)
    override_policy: bool = False


@router.get("/appointments")
async def get_appointments(
    request: Request,
    status_filter: str | None = None,
    q: str | None = None,
    time_range: str = "all",
) -> list[dict[str, Any]]:
    principal = await _verify_admin(request)
    settings = get_settings()
    if time_range not in SUPPORTED_TIME_RANGES:
        raise HTTPException(status_code=422, detail="Unsupported appointment time range")

    if settings.mongodb_enabled:
        db = mongo_database.database()
        tenant_id = str(getattr(principal, "tenant_id", None) or settings.default_tenant_id)
        start_at, end_at = _resolve_time_bounds(time_range)

        query: dict[str, Any] = {"tenant_id": tenant_id}
        if status_filter and status_filter != "all":
            query["status"] = status_filter
        clinic_settings, apts, raw_doctors, raw_patients, raw_payments = await asyncio.gather(
            find_one_with_projection(db["clinic_settings"], {"tenant_id": tenant_id}, projection={"_id": 0, "timezone": 1}),
            _cursor_to_list(db["appointments"].find(query), 10000),
            _cursor_to_list(
                find_with_projection(
                    db["doctors"],
                    {"tenant_id": tenant_id},
                    projection={"_id": 0, "id": 1, "user_id": 1, "user_account_id": 1, "full_name": 1, "specialty": 1},
                ),
                10000,
            ),
            _cursor_to_list(
                find_with_projection(
                    db["patients"],
                    {"tenant_id": tenant_id},
                    projection={"_id": 0, "id": 1, "user_id": 1, "user_account_id": 1, "full_name": 1},
                ),
                10000,
            ),
            _cursor_to_list(
                find_with_projection(
                    db["payments"],
                    {"tenant_id": tenant_id},
                    projection={"_id": 0, "id": 1, "appointment_id": 1, "status": 1, "amount_paise": 1, "amount": 1, "verified_at": 1, "created_at": 1},
                ),
                10000,
            ),
        )
        clinic_timezone = (clinic_settings or {}).get("timezone") or "Asia/Kolkata"

        docs_by_id: dict[str, Any] = {}
        for d in raw_doctors:
            for key_field in ("id", "user_id", "user_account_id"):
                val = _field(d, key_field)
                if val:
                    docs_by_id[str(val)] = d

        patients_by_id: dict[str, Any] = {}
        for p in raw_patients:
            for key_field in ("id", "user_id", "user_account_id"):
                val = _field(p, key_field)
                if val:
                    patients_by_id[str(val)] = p
        apt_captured_paise: dict[str, int] = {}
        apt_refunded_paise: dict[str, int] = {}
        apt_latest_payment: dict[str, dict[str, Any]] = {}
        in_range_payment_apt_ids: set[str] = set()

        for p in raw_payments:
            aid_ref = str(_field(p, "appointment_id") or "")
            if not aid_ref:
                continue
            p_status = str(_field(p, "status", "")).lower()
            amt_paise = max(0, int(_field(p, "amount_paise") or _field(p, "amount") or 0))
            cap_ts = _parse_dt(_field(p, "verified_at") or _field(p, "created_at"))
            if p_status in CAPTURED_PAYMENT_STATUSES:
                apt_captured_paise[aid_ref] = apt_captured_paise.get(aid_ref, 0) + amt_paise
                if start_at is None or end_at is None or (cap_ts is not None and start_at <= cap_ts <= end_at):
                    in_range_payment_apt_ids.add(aid_ref)
            elif p_status == "refunded":
                apt_refunded_paise[aid_ref] = apt_refunded_paise.get(aid_ref, 0) + amt_paise
            if aid_ref not in apt_latest_payment:
                apt_latest_payment[aid_ref] = p

        def _apt_sort_key(item: Any) -> float:
            dt = _parse_dt(_field(item, "starts_at") or _field(item, "created_at"))
            return dt.timestamp() if dt else 0.0

        apts.sort(key=_apt_sort_key, reverse=True)

        res = []
        for a in apts:
            aid = str(a.get("id") or a.get("_id") or "")
            if start_at is not None and end_at is not None:
                starts_dt = _parse_dt(a.get("starts_at"))
                booked_dt = _parse_dt(a.get("confirmed_at") or a.get("created_at"))
                in_range = False
                if starts_dt:
                    if start_at <= starts_dt <= end_at:
                        in_range = True
                    elif starts_dt > end_at and (
                        (booked_dt is not None and start_at <= booked_dt <= end_at)
                        or (aid and aid in in_range_payment_apt_ids)
                    ):
                        in_range = True
                elif booked_dt is not None and start_at <= booked_dt <= end_at:
                    in_range = True
                elif aid and aid in in_range_payment_apt_ids:
                    in_range = True
                if not in_range:
                    continue

            doc_obj = docs_by_id.get(str(a.get("doctor_id") or ""), {})
            pat_obj = patients_by_id.get(str(a.get("patient_id") or ""), {})
            doc_name = _field(doc_obj, "full_name") or a.get("doctor_name") or "Dr. Clinician"
            patient_name = _field(pat_obj, "full_name") or a.get("patient_name") or "Patient"
            specialty = _field(doc_obj, "specialty") or a.get("specialty") or "General Teleconsultation"
            if q and q.strip():
                query_str = q.strip().lower()
                if (
                    query_str not in str(doc_name).lower()
                    and query_str not in str(patient_name).lower()
                    and query_str not in aid.lower()
                ):
                    continue

            linked_pay = apt_latest_payment.get(aid)
            captured_paise = apt_captured_paise.get(aid, 0)
            refunded_paise = apt_refunded_paise.get(aid, 0)
            net_paid_paise = max(0, captured_paise - refunded_paise)
            raw_fee_paise = (
                a.get("total_payable_paise")
                or a.get("fee_paise")
                or (round(float(a["fee"]) * 100) if a.get("fee") is not None else None)
                or (captured_paise if captured_paise > 0 else None)
                or (int(_field(linked_pay, "amount_paise") or _field(linked_pay, "amount") or 0) if linked_pay else 0)
            )
            fee_paise = int(raw_fee_paise or 0)
            pay_status = (
                str(_field(linked_pay, "status")).lower()
                if linked_pay and _field(linked_pay, "status")
                else str(a.get("payment_status") or ("unpaid" if fee_paise > 0 else "not_applicable")).lower()
            )
            if refunded_paise > 0 and net_paid_paise == 0:
                pay_status = "refunded"
            elif net_paid_paise > 0 and pay_status not in CAPTURED_PAYMENT_STATUSES:
                pay_status = "captured"

            res.append({
                "id": aid,
                "patient_id": a.get("patient_id"),
                "patient_name": patient_name,
                "doctor_id": a.get("doctor_id"),
                "doctor_name": doc_name,
                "specialty": specialty,
                "starts_at": a.get("starts_at"),
                "ends_at": a.get("ends_at"),
                "timezone": clinic_timezone,
                "checked_in_at": a.get("checked_in_at"),
                "duration_minutes": a.get("duration_minutes", 30),
                "status": a.get("status", "confirmed"),
                "cancel_reason": a.get("cancel_reason"),
                "type": a.get("type", "Video Consultation"),
                "fee": round(fee_paise / 100.0, 2),
                "fee_paise": fee_paise,
                "paid_amount": round(net_paid_paise / 100.0, 2),
                "captured_amount": round(captured_paise / 100.0, 2),
                "refunded_amount": round(refunded_paise / 100.0, 2),
                "payment_status": pay_status,
                "payment_id": _field(linked_pay, "id") if linked_pay else None,
                "created_at": a.get("created_at"),
            })
        return res
    return []


@router.post("/appointments/{appointment_id}/cancel")
async def cancel_appointment_admin(
    appointment_id: str,
    payload: CancelAppointmentPayload,
    request: Request,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()

    if settings.mongodb_enabled:
        from teleconsult.services.appointment_lifecycle import cancel_appointment_core

        db = mongo_database.database()
        tenant_id = str(getattr(principal, "tenant_id", None) or settings.default_tenant_id)
        actor_role = "clinic_admin" if "clinic_admin" in principal.roles else "admin"
        idempotency_key = payload.idempotency_key or request.headers.get("Idempotency-Key")
        await cancel_appointment_core(
            db,
            client=mongo_database.client,
            tenant_id=tenant_id,
            appointment_id=appointment_id,
            actor_id=str(principal.user_id),
            actor_role=actor_role,
            reason=payload.reason,
            idempotency_key=idempotency_key,
            override_policy=payload.override_policy,
            audit_action="appointment.cancel",
        )
        return {"status": "cancelled", "id": appointment_id, "reason": payload.reason}
    return {}


# --- 06. Payment Oversight ---
class RefundPayload(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    amount_paise: int | None = Field(default=None, gt=0)


@router.get("/payments")
async def get_payments(
    request: Request,
    status_filter: str | None = None,
    time_range: str = "all",
) -> list[dict[str, Any]]:
    principal = await _verify_admin(request)
    settings = get_settings()
    if time_range not in SUPPORTED_TIME_RANGES:
        raise HTTPException(status_code=422, detail="Unsupported payment time range")

    if settings.mongodb_enabled:
        db = mongo_database.database()
        tenant_id = str(getattr(principal, "tenant_id", None) or settings.default_tenant_id)
        start_at, end_at = _resolve_time_bounds(time_range)

        q: dict[str, Any] = {"tenant_id": tenant_id}
        if status_filter and status_filter != "all":
            if status_filter.lower() == "captured":
                q["status"] = {"$in": ["captured", "success", "paid"]}
            else:
                q["status"] = status_filter
        records, raw_patients, raw_doctors, raw_appointments = await asyncio.gather(
            _cursor_to_list(db["payments"].find(q), 10000),
            _cursor_to_list(
                find_with_projection(
                    db["patients"],
                    {"tenant_id": tenant_id},
                    projection={"_id": 0, "id": 1, "user_id": 1, "user_account_id": 1, "full_name": 1},
                ),
                10000,
            ),
            _cursor_to_list(
                find_with_projection(
                    db["doctors"],
                    {"tenant_id": tenant_id},
                    projection={"_id": 0, "id": 1, "user_id": 1, "user_account_id": 1, "full_name": 1},
                ),
                10000,
            ),
            _cursor_to_list(
                find_with_projection(
                    db["appointments"],
                    {"tenant_id": tenant_id},
                    projection={"_id": 1, "id": 1, "appointment_id": 1, "status": 1, "starts_at": 1, "doctor_id": 1, "patient_id": 1},
                ),
                10000,
            ),
        )
        patients_by_id: dict[str, str] = {}
        for p in raw_patients:
            for key_field in ("id", "user_id", "user_account_id"):
                val = _field(p, key_field)
                if val and _field(p, "full_name"):
                    patients_by_id[str(val)] = str(_field(p, "full_name"))

        doctors_by_id: dict[str, str] = {}
        for d in raw_doctors:
            for key_field in ("id", "user_id", "user_account_id"):
                val = _field(d, key_field)
                if val and _field(d, "full_name"):
                    doctors_by_id[str(val)] = str(_field(d, "full_name"))

        apts_by_id: dict[str, Any] = {}
        for a in raw_appointments:
            aid = str(_field(a, "id") or _field(a, "appointment_id") or "")
            if aid:
                apts_by_id[aid] = a

        def _pay_sort_key(item: Any) -> float:
            dt = _parse_dt(_field(item, "verified_at") or _field(item, "created_at"))
            return dt.timestamp() if dt else 0.0

        records.sort(key=_pay_sort_key, reverse=True)

        # Count non-refunded captures per appointment across all tenant payments for duplicate detection
        all_captured_by_apt: dict[str, list[str]] = {}
        for rec in records:
            rec_status = str(rec.get("status", "")).lower()
            rec_apt = str(rec.get("appointment_id") or "")
            rec_id = str(rec.get("id") or rec.get("_id") or "")
            if rec_status in CAPTURED_PAYMENT_STATUSES and rec_apt:
                all_captured_by_apt.setdefault(rec_apt, []).append(rec_id)
        # Earliest captured payment is primary; subsequent captures on same appointment are duplicate excess
        duplicate_pay_ids: set[str] = set()
        for _apt_key, pay_ids_desc in all_captured_by_apt.items():
            if len(pay_ids_desc) > 1:
                for dup_pid in pay_ids_desc[:-1]:
                    duplicate_pay_ids.add(dup_pid)

        result: list[dict[str, Any]] = []
        for r in records:
            p_status = str(r.get("status", "captured")).lower()
            ref_dt = _parse_dt(
                r.get("refunded_at") if p_status == "refunded" else (r.get("verified_at") or r.get("created_at"))
            ) or _parse_dt(r.get("created_at"))
            if start_at is not None and end_at is not None:
                if ref_dt is None or not (start_at <= ref_dt <= end_at):
                    continue

            pay_id_str = str(r.get("id") or r.get("_id") or "")
            amount_paise = max(0, int(r.get("amount_paise") or r.get("amount") or 0))
            base_fee_paise = int(r.get("base_fee_paise") or 0)
            platform_fee_paise = int(r.get("platform_fee_paise") or 0)
            apt_id = str(r.get("appointment_id") or "") or None
            linked_apt = apts_by_id.get(apt_id) if apt_id else None
            apt_status = str(_field(linked_apt, "status", "")).lower() if linked_apt else None
            doc_id = str(r.get("doctor_id") or (_field(linked_apt, "doctor_id") if linked_apt else "") or "") or None
            pat_id = str(r.get("patient_id") or (_field(linked_apt, "patient_id") if linked_apt else "") or "") or None
            currency = str(r.get("currency", "INR"))
            symbol = "₹" if currency == "INR" else "$" if currency == "USD" else f"{currency} "
            is_dup = pay_id_str in duplicate_pay_ids

            if p_status in CAPTURED_PAYMENT_STATUSES:
                if is_dup:
                    recon_status = "duplicate_capture"
                    reconciled_flag = False
                elif not apt_id:
                    recon_status = "unlinked_payment"
                    reconciled_flag = False
                elif not linked_apt:
                    recon_status = "orphaned_payment"
                    reconciled_flag = False
                elif apt_status in COMPLETED_STATUSES:
                    recon_status = "completed_visit"
                    reconciled_flag = True
                elif apt_status in BOOKED_ACTIVE_STATUSES:
                    recon_status = "upcoming_or_active_visit"
                    reconciled_flag = True
                else:
                    recon_status = "unrefunded_cancelled_or_expired"
                    reconciled_flag = False
            elif p_status == "refunded":
                recon_status = "refunded"
                reconciled_flag = True
            else:
                recon_status = p_status
                reconciled_flag = False

            result.append({
                "id": pay_id_str,
                "appointment_id": apt_id,
                "appointment_status": apt_status,
                "appointment_starts_at": _field(linked_apt, "starts_at") if linked_apt else None,
                "patient_id": pat_id,
                "patient_name": patients_by_id.get(pat_id or "", r.get("patient_name") or "Patient"),
                "doctor_id": doc_id,
                "doctor_name": doctors_by_id.get(doc_id or "", "Dr. Clinician") if doc_id else None,
                "amount": round(amount_paise / 100.0, 2),
                "amount_paise": amount_paise,
                "formatted_amount": f"{symbol}{(amount_paise / 100.0):.2f}",
                "base_fee_inr": round(base_fee_paise / 100.0, 2) if base_fee_paise else None,
                "platform_fee_inr": round(platform_fee_paise / 100.0, 2) if platform_fee_paise else None,
                "currency": currency,
                "status": r.get("status", "captured"),
                "reconciled": reconciled_flag,
                "is_duplicate_capture": is_dup,
                "reconciliation_status": recon_status,
                "provider": r.get("provider", "razorpay"),
                "provider_transaction_id": r.get("provider_transaction_id") or r.get("razorpay_payment_id"),
                "razorpay_order_id": r.get("razorpay_order_id") or r.get("provider_order_id"),
                "refund_reason": r.get("refund_reason"),
                "refunded_at": r.get("refunded_at"),
                "verified_at": r.get("verified_at"),
                "created_at": r.get("created_at"),
            })
        return result
    return []


@router.get("/payments/reconciliation")
async def get_payments_reconciliation(
    request: Request,
    time_range: str = "all",
) -> dict[str, Any]:
    """Return authoritative payment-to-revenue reconciliation matching Overview and Reports."""
    principal = await _verify_admin(request)
    settings = get_settings()
    if time_range not in SUPPORTED_TIME_RANGES:
        raise HTTPException(status_code=422, detail="Unsupported reconciliation time range")

    if not settings.mongodb_enabled:
        return {
            "time_range": time_range,
            "captured_payments_count": 0,
            "captured_payments_total": 0.0,
            "refunded_payments_count": 0,
            "refunded_payments_total": 0.0,
            "net_revenue": 0.0,
            "appointment_linked_revenue": 0.0,
            "completed_consultations_revenue": 0.0,
            "upcoming_or_active_consultations_revenue": 0.0,
            "unreconciled_payments_total": 0.0,
            "unreconciled_payments_count": 0,
            "cancelled_or_unfulfilled_unrefunded_revenue": 0.0,
            "unlinked_or_orphaned_payments_revenue": 0.0,
            "duplicate_capture_excess_revenue": 0.0,
            "all_time_captured_payments_count": 0,
            "all_time_captured_payments_total": 0.0,
            "outside_selected_period_captured_revenue": 0.0,
            "unreconciled_items": [],
            "discrepancy_count": 0,
            "discrepancy_items": [],
        }

    db = mongo_database.database()
    tenant_id = str(getattr(principal, "tenant_id", None) or settings.default_tenant_id)
    analytics = await _compute_clinic_analytics(db, tenant_id, time_range=time_range)
    return {
        **analytics["reconciliation"],
        "total_consultations": analytics["total_consultations"],
        "completed_consultations": analytics["completed_consultations"],
        "completion_rate": analytics["completion_rate"],
    }


@router.post("/payments/{payment_id}/refund", status_code=status.HTTP_202_ACCEPTED)
async def refund_payment_admin(
    payment_id: str,
    payload: RefundPayload,
    request: Request,
    session: Any | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()

    if settings.mongodb_enabled:
        if not idempotency_key:
            raise HTTPException(status_code=422, detail="Idempotency-Key header is required")
        db = mongo_database.database()
        refund = await create_refund_request(
            db,
            mongo_database.client,
            tenant_id=str(principal.tenant_id),
            payment_id=str(payment_id),
            requester_id=str(principal.user_id),
            requester_role=next(iter(principal.roles)),
            reason=payload.reason,
            idempotency_key=idempotency_key,
            amount_paise=payload.amount_paise,
        )
        return {
            "status": refund["status"],
            "id": refund["id"],
            "payment_id": refund["payment_id"],
            "amount_paise": refund["amount_paise"],
            "currency": refund["currency"],
            "reason": refund["reason"],
        }
    raise HTTPException(status_code=503, detail="Refund requests require the MongoDB refund workflow")


# --- 07. Operational Reports ---
@router.get("/reports")
async def get_reports(
    request: Request,
    time_range: str = "30d",
    session: Any | None = None,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()
    if time_range not in SUPPORTED_TIME_RANGES:
        raise HTTPException(status_code=422, detail="Unsupported report time range")

    if settings.mongodb_enabled:
        db = mongo_database.database()
        tenant_id = str(getattr(principal, "tenant_id", None) or settings.default_tenant_id)
        analytics = await _compute_clinic_analytics(db, tenant_id, time_range=time_range)
    else:
        start_at, end_at = _resolve_time_bounds(time_range)
        analytics = {
            "start_at": start_at,
            "end_at": end_at,
            "total_consultations": 0,
            "completed_consultations": 0,
            "confirmed_consultations": 0,
            "checked_in_consultations": 0,
            "in_progress_consultations": 0,
            "cancelled_consultations": 0,
            "no_show_consultations": 0,
            "booked_slots": 0,
            "total_slots_in_range": 0,
            "net_revenue": 0.0,
            "gross_revenue": 0.0,
            "refunded_amount": 0.0,
            "appointment_linked_revenue": 0.0,
            "unreconciled_payments_total": 0.0,
            "unreconciled_payments_count": 0,
            "doctor_utilization_rate": "0.0%",
            "utilization_definition": "0.0% (database disabled)",
            "completion_rate": "0.0%",
            "completion_rate_definition": "completed_consultations / total_consultations (completed_statuses=['completed'])",
            "cancellation_rate": "0.0%",
            "no_show_rate": "0.0%",
            "avg_consultation_duration": None,
            "patient_satisfaction": "No ratings yet",
            "patient_satisfaction_score": None,
            "patient_ratings_count": 0,
            "reconciliation": {
                "time_range": time_range,
                "captured_payments_count": 0,
                "captured_payments_total": 0.0,
                "refunded_payments_count": 0,
                "refunded_payments_total": 0.0,
                "net_revenue": 0.0,
                "appointment_linked_revenue": 0.0,
                "completed_consultations_revenue": 0.0,
                "upcoming_or_active_consultations_revenue": 0.0,
                "unreconciled_payments_total": 0.0,
                "unreconciled_payments_count": 0,
                "cancelled_or_unfulfilled_unrefunded_revenue": 0.0,
                "unlinked_or_orphaned_payments_revenue": 0.0,
                "duplicate_capture_excess_revenue": 0.0,
                "all_time_captured_payments_count": 0,
                "all_time_captured_payments_total": 0.0,
                "outside_selected_period_captured_revenue": 0.0,
                "unreconciled_items": [],
                "discrepancy_count": 0,
                "discrepancy_items": [],
            },
            "by_status": {},
            "by_specialty": [],
            "monthly_revenue": [],
        }

    return {
        "time_range": time_range,
        "date_range": {
            "start_at": analytics["start_at"].isoformat() if analytics["start_at"] else None,
            "end_at": analytics["end_at"].isoformat() if analytics["end_at"] else None,
        },
        "summary": {
            "total_consultations": analytics["total_consultations"],
            "completed_consultations": analytics["completed_consultations"],
            "confirmed_consultations": analytics["confirmed_consultations"],
            "checked_in_consultations": analytics["checked_in_consultations"],
            "in_progress_consultations": analytics["in_progress_consultations"],
            "cancelled_consultations": analytics["cancelled_consultations"],
            "no_show_consultations": analytics["no_show_consultations"],
            "booked_slots": analytics["booked_slots"],
            "available_capacity_slots": analytics["total_slots_in_range"],
            "net_revenue": analytics["net_revenue"],
            "gross_revenue": analytics["gross_revenue"],
            "refunded_amount": analytics["refunded_amount"],
            "appointment_linked_revenue": analytics["appointment_linked_revenue"],
            "unreconciled_payments_total": analytics["unreconciled_payments_total"],
            "unreconciled_payments_count": analytics["unreconciled_payments_count"],
            "doctor_utilization_rate": analytics["doctor_utilization_rate"],
            "utilization_definition": analytics["utilization_definition"],
            "completion_rate": analytics["completion_rate"],
            "completion_rate_definition": analytics["completion_rate_definition"],
            "cancellation_rate": analytics["cancellation_rate"],
            "no_show_rate": analytics["no_show_rate"],
            "avg_consultation_duration": analytics["avg_consultation_duration"],
            "patient_satisfaction": analytics["patient_satisfaction"],
            "patient_satisfaction_score": analytics["patient_satisfaction_score"],
            "patient_ratings_count": analytics["patient_ratings_count"],
            "by_status": analytics["by_status"],
        },
        "reconciliation": analytics["reconciliation"],
        "by_specialty": analytics["by_specialty"],
        "monthly_revenue": analytics["monthly_revenue"],
    }


# --- 08. Clinic Settings ---
class ClinicSettingsPayload(BaseModel):
    clinic_name: str = Field(min_length=2, max_length=150)
    address: str = Field(min_length=2, max_length=300)
    contact_email: str = Field(min_length=3, max_length=320)
    contact_phone: str = Field(min_length=7, max_length=32)
    timezone: str = Field(default="America/New_York")
    cancellation_deadline_hours: int = Field(ge=1, le=168)
    intake_policy: str = Field(min_length=2, max_length=50)
    prescriptions_enabled: bool = True
    operating_hours: str = Field(min_length=2, max_length=100)
    authorized_administrators: list[str] = Field(default_factory=list)
    email_alerts_new_doctor: bool = True
    email_alerts_daily_summary: bool = True
    email_alerts_payment_failures: bool = True
    appointment_types: list[Any] = Field(default_factory=list)
    visit_formats: list[Any] = Field(default_factory=list)


DEFAULT_CLINIC_SETTINGS = {
    "clinic_name": "Kaizen Care Telehealth Center",
    "address": "Kaizen Care Health Tower, MG Road, Bengaluru, Karnataka 560001, India",
    "contact_email": "support@kaizencare.in",
    "contact_phone": "+91 80 4567 8900",
    "timezone": "Asia/Kolkata",
    "cancellation_deadline_hours": 24,
    "intake_policy": "clinic_configured",
    "prescriptions_enabled": True,
    "operating_hours": "Mon - Sat: 08:00 AM - 08:00 PM IST",
    "authorized_administrators": [
        e for e in [(os.getenv("CLINIC_ADMIN_EMAIL") or "").strip().lower()] if e
    ],
    "email_alerts_new_doctor": True,
    "email_alerts_daily_summary": True,
    "email_alerts_payment_failures": True,
    "appointment_types": [
        "Initial Consultation",
        "Follow-up Consultation",
        "Urgent Consultation",
        "Specialty Assessment",
        "Prescription Review",
    ],
    "tax_config": {
        "status": "unconfigured",
        "tax_rate_pct": None,
        "tax_name": None,
        "is_configured": False,
        "remarks": "No statutory addon tax configured for this clinic.",
    },
}


@router.get("/settings")
async def get_clinic_settings(request: Request) -> dict[str, Any]:
    await _verify_admin(request)
    settings = get_settings()
    if settings.mongodb_enabled:
        db = mongo_database.database()
        doc = await db["clinic_settings"].find_one({"tenant_id": settings.default_tenant_id})
        if doc:
            return {
                "clinic_name": doc.get("clinic_name", DEFAULT_CLINIC_SETTINGS["clinic_name"]),
                "address": doc.get("address", DEFAULT_CLINIC_SETTINGS["address"]),
                "contact_email": doc.get(
                    "contact_email", DEFAULT_CLINIC_SETTINGS["contact_email"]
                ),
                "contact_phone": doc.get(
                    "contact_phone", DEFAULT_CLINIC_SETTINGS["contact_phone"]
                ),
                "timezone": doc.get("timezone", DEFAULT_CLINIC_SETTINGS["timezone"]),
                "cancellation_deadline_hours": doc.get("cancellation_deadline_hours", 24),
                "intake_policy": doc.get("intake_policy", "clinic_configured"),
                "prescriptions_enabled": doc.get("prescriptions_enabled", True),
                "operating_hours": doc.get(
                    "operating_hours", DEFAULT_CLINIC_SETTINGS["operating_hours"]
                ),
                "authorized_administrators": doc.get(
                    "authorized_administrators",
                    DEFAULT_CLINIC_SETTINGS["authorized_administrators"],
                ),
                "email_alerts_new_doctor": doc.get("email_alerts_new_doctor", True),
                "email_alerts_daily_summary": doc.get("email_alerts_daily_summary", True),
                "email_alerts_payment_failures": doc.get("email_alerts_payment_failures", True),
                "appointment_types": doc.get("appointment_types") or DEFAULT_CLINIC_SETTINGS["appointment_types"],
                "visit_formats": doc.get("visit_formats", ["Video consultation", "In-person visit"]),
                "tax_config": doc.get("tax_config") or DEFAULT_CLINIC_SETTINGS["tax_config"],
            }
    return DEFAULT_CLINIC_SETTINGS


@router.patch("/settings")
async def update_clinic_settings(
    payload: ClinicSettingsPayload,
    request: Request,
) -> dict[str, Any]:
    principal = await _verify_admin(request)
    settings = get_settings()
    data = payload.model_dump()
    data["tenant_id"] = settings.default_tenant_id

    if settings.mongodb_enabled:
        db = mongo_database.database()
        await db["clinic_settings"].update_one(
            {"tenant_id": settings.default_tenant_id},
            {"$set": data},
            upsert=True,
        )
        invalidate_tenant_reference_cache(settings.default_tenant_id)
    await _audit_log(
        principal,
        action="settings.update",
        resource_type="clinic_settings",
        resource_id=settings.default_tenant_id,
        metadata={"clinic_name": payload.clinic_name, "timezone": payload.timezone},
    )
    return data


# =============================================================================
# CLINIC APPOINTMENT REASSIGNMENT & STATUTORY TDS LEDGER (Phase 2.2 / 2.3)
# =============================================================================

class ReassignAppointmentPayload(BaseModel):
    new_doctor_id: str
    reason: str = ""


@router.post("/appointments/{appointment_id}/reassign")
async def reassign_appointment_admin(
    appointment_id: str,
    payload: ReassignAppointmentPayload,
    request: Request,
):
    principal = await _verify_admin(request)
    settings = get_settings()
    tenant_id = settings.default_tenant_id

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()

    new_doctor = await db["doctors"].find_one({
        "tenant_id": tenant_id,
        "$or": [{"id": payload.new_doctor_id}, {"id": str(payload.new_doctor_id).lower()}],
        "active": True,
    })
    if not new_doctor:
        raise HTTPException(status_code=404, detail="Target reassignment doctor not found")

    appointment = await db["appointments"].find_one({
        "tenant_id": tenant_id,
        "$or": [{"id": appointment_id}, {"id": str(appointment_id).lower()}],
    })
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found")

    old_doctor_id = appointment.get("doctor_id")

    await db["appointments"].update_one(
        {"tenant_id": tenant_id, "id": str(appointment["id"])},
        {
            "$set": {
                "doctor_id": str(new_doctor["id"]),
                "reassigned_from": old_doctor_id,
                "reassignment_reason": payload.reason,
                "reassigned_at": datetime.now(UTC).isoformat(),
                "reassigned_by": str(principal.user_id),
            }
        },
    )

    doc_name = new_doctor.get("full_name") or "Specialist"
    await db["notifications"].insert_one({
        "id": f"notif-{secrets.token_hex(6)}",
        "tenant_id": tenant_id,
        "patient_id": str(appointment.get("patient_id")),
        "recipient_id": str(appointment.get("patient_id")),
        "event_type": "doctor_reassigned",
        "subject": "Treating Clinician Updated",
        "body": f"Your consultation has been reassigned to Dr. {doc_name}. Reason: {payload.reason or 'Clinical schedule rebalancing'}",
        "channel": "in_app",
        "status": "queued",
        "created_at": datetime.now(UTC).isoformat(),
    })

    await _audit_log(
        principal,
        action="appointment.reassign",
        resource_type="appointment",
        resource_id=appointment_id,
        metadata={"from_doctor": old_doctor_id, "to_doctor": payload.new_doctor_id, "reason": payload.reason},
    )

    return {
        "status": "reassigned",
        "appointment_id": appointment_id,
        "doctor_id": str(new_doctor["id"]),
        "doctor_name": new_doctor.get("full_name"),
    }


@router.get("/payout-ledger")
async def get_clinic_payout_ledger(
    request: Request,
    financial_year: str | None = None,
    doctor_id: str | None = None,
    time_range: str = "all",
):
    principal = await _verify_admin(request)
    settings = get_settings()
    tenant_id = str(getattr(principal, "tenant_id", None) or settings.default_tenant_id)
    if time_range not in SUPPORTED_TIME_RANGES:
        raise HTTPException(status_code=422, detail="Unsupported payout ledger time range")

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()

    from teleconsult.services.payout_ledger import compute_verified_payout_ledger

    return await compute_verified_payout_ledger(
        db,
        tenant_id,
        doctor_id=doctor_id,
        financial_year=financial_year,
        time_range=time_range,
    )


@router.get("/payout-ledger/export")
async def export_clinic_payout_ledger_csv(
    request: Request,
    financial_year: str | None = None,
    doctor_id: str | None = None,
    time_range: str = "all",
):
    """Export verified Doctor Earnings, TDS, and Payout Ledger as CSV matching backend records."""
    import csv
    import io

    from fastapi.responses import Response

    principal = await _verify_admin(request)
    settings = get_settings()
    tenant_id = str(getattr(principal, "tenant_id", None) or settings.default_tenant_id)
    if time_range not in SUPPORTED_TIME_RANGES:
        raise HTTPException(status_code=422, detail="Unsupported payout ledger time range")
    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()

    from teleconsult.services.payout_ledger import compute_verified_payout_ledger

    ledger = await compute_verified_payout_ledger(
        db,
        tenant_id,
        doctor_id=doctor_id,
        financial_year=financial_year,
        time_range=time_range,
    )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["DOCTOR EARNINGS, TDS & PAYOUT LEDGER (VERIFIED)"])
    writer.writerow(["Financial Year", ledger["financial_year"]])
    writer.writerow(["Time Range", time_range])
    writer.writerow(["Verified Completed Consultations", ledger["total_transactions"]])
    writer.writerow(["Total Gross Collected (INR)", f"{ledger['total_gross_inr']:.2f}"])
    writer.writerow(["Configured Platform Commission (INR)", f"{ledger['total_platform_commission_inr']:.2f}"])
    writer.writerow(["Total Taxable Amount (INR)", f"{ledger['total_taxable_amount_inr']:.2f}"])
    writer.writerow(["Total TDS Withheld (INR)", f"{ledger['total_tds_withheld_inr']:.2f}"])
    writer.writerow(["Settlement-Ready Net Payable (INR)", f"{ledger['settlement_ready_net_inr']:.2f}"])
    writer.writerow(["Disbursed Net Paid (INR)", f"{ledger['disbursed_net_inr']:.2f}"])
    writer.writerow(["Pending Consultation Net Estimate (INR)", f"{ledger['pending_net_estimated_inr']:.2f}"])
    writer.writerow(["Excluded Records Count", ledger["excluded_count"]])
    writer.writerow([])
    writer.writerow([
        "Ledger ID",
        "Financial Year",
        "Doctor ID",
        "Doctor Name",
        "Appointment ID",
        "Payment ID",
        "Gross Collected (INR)",
        "Doctor Fee (INR)",
        "Commercial Terms",
        "Platform Commission (INR)",
        "Taxable Amount (INR)",
        "TDS Section",
        "TDS Rate (%)",
        "TDS Withheld (INR)",
        "Net Payable (INR)",
        "Payment Reconciliation Status",
        "Tax Deduction Status",
        "Payout Status",
        "Payout Reference",
        "Settlement Date",
        "Created At",
    ])
    for e in ledger["entries"]:
        writer.writerow([
            e["id"],
            e["financial_year"],
            e["doctor_id"],
            e["doctor_name"],
            e["appointment_id"],
            e["payment_id"],
            f"{e['gross_amount_inr']:.2f}",
            f"{e['doctor_fee_inr']:.2f}",
            e["commercial_terms_label"],
            f"{e['platform_fee_inr']:.2f}",
            f"{e['taxable_amount_inr']:.2f}",
            e["tds_section"],
            f"{e['tds_rate_percent']:.2f}",
            f"{e['tds_withheld_inr']:.2f}",
            f"{e['net_payable_inr']:.2f}",
            e["payment_reconciliation_status"],
            e["tax_deduction_status"],
            e["payout_status"],
            e.get("payout_reference") or "",
            e.get("settled_at") or "",
            e.get("created_at") or "",
        ])

    filename = f"doctor_earnings_tds_payout_ledger_{ledger['financial_year']}.csv"
    return Response(
        content="\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# =============================================================================
# CLINIC AUDIT TRAIL EXPLORER (Phase 4.3)
# =============================================================================

@router.get("/audit-logs")
async def get_clinic_audit_logs(
    request: Request,
    action: str | None = None,
    limit: int = 50,
    skip: int = 0,
):
    await _verify_admin(request)
    settings = get_settings()
    tenant_id = settings.default_tenant_id

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()

    query: dict[str, Any] = {"tenant_id": tenant_id}
    if action and action.strip():
        query["action"] = action.strip()

    total, raw_items = await asyncio.gather(
        db["audit_logs"].count_documents(query),
        db["audit_logs"].find(query).sort("created_at", -1).skip(skip).limit(limit).to_list(limit),
    )

    logs = []
    for item in raw_items:
        logs.append({
            "id": item.get("id", str(item.get("_id"))),
            "actor_id": str(item.get("actor_id", "System")),
            "action": item.get("action", "unknown"),
            "resource_type": item.get("resource_type", "general"),
            "resource_id": str(item.get("resource_id", "")),
            "metadata": item.get("metadata", {}),
            "occurred_at": item.get("occurred_at") or item.get("created_at"),
        })

    return {
        "total": total,
        "limit": limit,
        "skip": skip,
        "logs": logs,
    }


# =============================================================================
# PHASE 3 (F-07): CLINICAL SLA MONITOR & QUEUE ESCALATION PREDICTOR
# =============================================================================

class SlaQueueTicketItem(BaseModel):
    ticket_id: str
    source_type: str = "urgent_care_queue"  # "urgent_care_queue" | "checked_in_appointment"
    appointment_id: str | None = None
    patient_id: str
    patient_name: str
    chief_complaint: str
    queued_at: str
    wait_time_minutes: float
    assigned_doctor_id: str | None = None
    assigned_doctor_name: str | None = None
    sla_target_minutes: int = 15
    sla_status: str  # "normal" | "warning" | "breached"
    breach_probability: float  # 0.0 to 1.0
    recommended_action: str


class SlaSummary(BaseModel):
    total_waiting: int
    urgent_care_waiting_count: int = 0
    checked_in_waiting_count: int = 0
    normal_count: int
    warning_count: int
    breached_count: int
    available_doctors_count: int
    active_clinicians_count: int = 0
    avg_wait_minutes: float


class SlaMonitorResponse(BaseModel):
    tickets: list[SlaQueueTicketItem]
    summary: SlaSummary
    last_evaluated_at: str


class ReassignTicketRequest(BaseModel):
    ticket_id: str
    target_doctor_id: str
    reason: str = "SLA Breach Mitigation & Load Balancing"


class NudgeDoctorRequest(BaseModel):
    ticket_id: str
    doctor_id: str
    message: str = "Urgent: Patient wait time approaching clinical SLA limit. Please admit consultation."


def _evaluate_sla_wait(
    wait_mins: float,
    target_mins: int = 15,
    *,
    waiting_count: int = 1,
    available_doctors: int = 0,
    active_clinicians: int = 0,
    has_assigned_doctor: bool = True,
) -> tuple[str, float, str]:
    safe_target = max(1, int(target_mins))
    warn_threshold = safe_target * (2.0 / 3.0)
    breach_threshold = safe_target * (4.0 / 3.0)

    effective_capacity = available_doctors if available_doctors > 0 else active_clinicians
    if effective_capacity <= 0:
        queue_load_factor = 0.06
    else:
        queue_load_factor = min(
            0.06,
            max(0.0, ((waiting_count - effective_capacity) / max(1, effective_capacity)) * 0.02),
        )
    unassigned_factor = 0.03 if not has_assigned_doctor else 0.0

    if wait_mins <= 0.0:
        return (
            "normal",
            0.0,
            "Routine intake: monitoring active queue.",
        )

    if wait_mins < warn_threshold:
        wait_ratio = wait_mins / float(safe_target)
        prob = round(
            min(
                0.45,
                max(0.01, wait_ratio * 0.40 + (queue_load_factor * 0.5) + (unassigned_factor * 0.5)),
            ),
            2,
        )
        return (
            "normal",
            prob,
            "Routine intake: monitoring active queue.",
        )

    if wait_mins < breach_threshold:
        progress = (wait_mins - warn_threshold) / max(1.0, breach_threshold - warn_threshold)
        prob = round(
            min(0.89, max(0.50, 0.50 + progress * 0.32 + queue_load_factor + unassigned_factor)),
            2,
        )
        return (
            "warning",
            prob,
            "Priority Nudge: Alert attending doctor to commence consultation within 5 minutes.",
        )

    excess_ratio = max(0.0, wait_mins - breach_threshold) / float(safe_target)
    dynamic_excess = 0.06 * (1.0 - math.exp(-(excess_ratio + 0.15) * 0.35))
    prob = round(
        min(
            0.99,
            max(0.90, 0.90 + dynamic_excess + (queue_load_factor * 0.35) + (unassigned_factor * 0.5)),
        ),
        2,
    )
    return (
        "breached",
        prob,
        "CRITICAL BREACH: Immediate re-routing to alternate on-duty clinician required.",
    )


@router.get("/sla/monitor", response_model=SlaMonitorResponse)
async def get_clinical_sla_monitor(
    request: Request,
):
    """Retrieve real-time waiting queue status across urgent care lobby and checked-in appointments."""
    principal = await _verify_admin(request)
    settings = get_settings()
    tenant_id = str(principal.tenant_id or settings.default_tenant_id)

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()

    now = datetime.now(UTC)
    now_iso = now.isoformat()

    # 1 & 2. Gather counts, clinician/patient lookups, and queue entries concurrently
    (
        available_docs_count,
        active_clinicians_count,
        raw_doctors,
        raw_patients,
        urgent_docs,
        checked_in_apts,
        video_sessions,
    ) = await asyncio.gather(
        db["doctors"].count_documents({
            "tenant_id": tenant_id,
            "active": True,
            "urgent_care_duty": True,
        }),
        db["doctors"].count_documents({
            "tenant_id": tenant_id,
            "active": True,
            "approval_status": "approved",
        }),
        _cursor_to_list(
            find_with_projection(
                db["doctors"],
                {"tenant_id": tenant_id},
                projection={"_id": 0, "id": 1, "user_id": 1, "user_account_id": 1, "full_name": 1},
            ),
            10000,
        ),
        _cursor_to_list(
            find_with_projection(
                db["patients"],
                {"tenant_id": tenant_id},
                projection={"_id": 0, "id": 1, "user_id": 1, "user_account_id": 1, "full_name": 1},
            ),
            10000,
        ),
        _cursor_to_list(
            db["urgent_care_queue"].find({
                "tenant_id": tenant_id,
                "status": {"$in": ["waiting", "claimed"]},
            }),
            1000,
        ),
        _cursor_to_list(
            db["appointments"].find({
                "tenant_id": tenant_id,
                "status": "checked_in",
            }),
            1000,
        ),
        _cursor_to_list(
            find_with_projection(
                db["video_sessions"],
                {"tenant_id": tenant_id},
                projection={"_id": 0, "appointment_id": 1, "created_at": 1},
            ),
            2000,
        ),
    )

    doctors_by_id: dict[str, str] = {}
    for d in raw_doctors:
        for key_field in ("id", "user_id", "user_account_id"):
            val = _field(d, key_field)
            if val and _field(d, "full_name"):
                doctors_by_id[str(val)] = str(_field(d, "full_name"))

    patients_by_id: dict[str, str] = {}
    for p in raw_patients:
        for key_field in ("id", "user_id", "user_account_id"):
            val = _field(p, key_field)
            if val and _field(p, "full_name"):
                patients_by_id[str(val)] = str(_field(p, "full_name"))
    video_by_apt: dict[str, Any] = {}
    for vs in video_sessions:
        v_apt_id = str(_field(vs, "appointment_id") or "")
        if v_apt_id:
            video_by_apt[v_apt_id] = vs

    raw_queue_entries: list[dict[str, Any]] = []
    seen_appointment_ids: set[str] = set()

    for doc in urgent_docs:
        created_at_raw = doc.get("created_at") or now_iso
        created_dt = _parse_dt(created_at_raw) or now
        wait_mins = max(0.0, round((now - created_dt).total_seconds() / 60.0, 1))
        linked_apt_id = str(doc.get("appointment_id") or "") or None
        if linked_apt_id:
            seen_appointment_ids.add(linked_apt_id)
        pat_id = str(doc.get("patient_id") or "patient")
        assigned_doc_id = str(doc.get("claimed_by_doctor_id") or "") or None
        assigned_doc_name = (
            str(doc.get("claimed_by_doctor_name") or "")
            or (doctors_by_id.get(assigned_doc_id, "") if assigned_doc_id else "")
            or None
        )
        raw_queue_entries.append({
            "ticket_id": str(doc.get("id") or doc.get("_id")),
            "source_type": "urgent_care_queue",
            "appointment_id": linked_apt_id,
            "patient_id": pat_id,
            "patient_name": str(doc.get("patient_name") or patients_by_id.get(pat_id) or "Waiting Patient"),
            "chief_complaint": str(doc.get("chief_complaint") or "Teleconsultation Queue"),
            "queued_at": str(created_at_raw),
            "wait_time_minutes": wait_mins,
            "assigned_doctor_id": assigned_doc_id,
            "assigned_doctor_name": assigned_doc_name,
            "sla_target_minutes": int(doc.get("sla_target_minutes") or 15),
        })

    for apt in checked_in_apts:
        apt_id = str(apt.get("id") or apt.get("_id") or "")
        if not apt_id or apt_id in seen_appointment_ids:
            continue
        vs = video_by_apt.get(apt_id)
        queued_raw = (
            apt.get("checked_in_at")
            or (_field(vs, "created_at") if vs else None)
            or apt.get("starts_at")
            or apt.get("updated_at")
            or apt.get("created_at")
            or now_iso
        )
        queued_dt = _parse_dt(queued_raw) or now
        wait_mins = max(0.0, round((now - queued_dt).total_seconds() / 60.0, 1))
        pat_id = str(apt.get("patient_id") or "patient")
        doc_id = str(apt.get("doctor_id") or "") or None
        pat_name = patients_by_id.get(pat_id) or str(apt.get("patient_name") or "Checked-In Patient")
        doc_name = doctors_by_id.get(doc_id or "") or str(apt.get("doctor_name") or "") or None
        complaint = str(
            apt.get("visit_reason")
            or apt.get("chief_complaint")
            or apt.get("reason")
            or apt.get("type")
            or "Checked-in Video Consultation"
        )
        raw_queue_entries.append({
            "ticket_id": apt_id,
            "source_type": "checked_in_appointment",
            "appointment_id": apt_id,
            "patient_id": pat_id,
            "patient_name": pat_name,
            "chief_complaint": complaint,
            "queued_at": str(queued_raw),
            "wait_time_minutes": wait_mins,
            "assigned_doctor_id": doc_id,
            "assigned_doctor_name": doc_name,
            "sla_target_minutes": int(apt.get("sla_target_minutes") or 15),
        })

    total_waiting = len(raw_queue_entries)
    tickets: list[SlaQueueTicketItem] = []
    normal_c = 0
    warning_c = 0
    breached_c = 0
    urgent_c = 0
    checked_in_c = 0
    total_wait_mins = 0.0

    for entry in raw_queue_entries:
        sla_status, breach_prob, recommended_action = _evaluate_sla_wait(
            entry["wait_time_minutes"],
            entry["sla_target_minutes"],
            waiting_count=total_waiting,
            available_doctors=available_docs_count,
            active_clinicians=active_clinicians_count,
            has_assigned_doctor=bool(entry["assigned_doctor_id"]),
        )
        if sla_status == "normal":
            normal_c += 1
        elif sla_status == "warning":
            warning_c += 1
        else:
            breached_c += 1

        if entry["source_type"] == "urgent_care_queue":
            urgent_c += 1
        else:
            checked_in_c += 1
        total_wait_mins += entry["wait_time_minutes"]

        tickets.append(
            SlaQueueTicketItem(
                ticket_id=entry["ticket_id"],
                source_type=entry["source_type"],
                appointment_id=entry["appointment_id"],
                patient_id=entry["patient_id"],
                patient_name=entry["patient_name"],
                chief_complaint=entry["chief_complaint"],
                queued_at=entry["queued_at"],
                wait_time_minutes=entry["wait_time_minutes"],
                assigned_doctor_id=entry["assigned_doctor_id"],
                assigned_doctor_name=entry["assigned_doctor_name"],
                sla_target_minutes=entry["sla_target_minutes"],
                sla_status=sla_status,
                breach_probability=breach_prob,
                recommended_action=recommended_action,
            )
        )

    tickets.sort(key=lambda t: t.wait_time_minutes, reverse=True)

    avg_wait = round(total_wait_mins / total_waiting, 1) if total_waiting > 0 else 0.0

    summary = SlaSummary(
        total_waiting=total_waiting,
        urgent_care_waiting_count=urgent_c,
        checked_in_waiting_count=checked_in_c,
        normal_count=normal_c,
        warning_count=warning_c,
        breached_count=breached_c,
        available_doctors_count=available_docs_count,
        active_clinicians_count=active_clinicians_count,
        avg_wait_minutes=avg_wait,
    )

    return SlaMonitorResponse(
        tickets=tickets,
        summary=summary,
        last_evaluated_at=now_iso,
    )


@router.post("/sla/reassign-ticket")
async def reassign_queue_ticket(
    payload: ReassignTicketRequest,
    request: Request,
):
    """Reassign a delayed urgent-care ticket or checked-in appointment to an alternate doctor."""
    principal = await _verify_admin(request)
    settings = get_settings()
    tenant_id = str(principal.tenant_id or settings.default_tenant_id)

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()

    target_doctor = await db["doctors"].find_one({
        "tenant_id": tenant_id,
        "$or": [
            {"id": payload.target_doctor_id},
            {"user_id": payload.target_doctor_id},
            {"user_account_id": payload.target_doctor_id},
        ],
    })
    target_doc_name = target_doctor.get("full_name") if target_doctor else f"Dr. {payload.target_doctor_id}"
    resolved_doc_id = str(target_doctor.get("id") or payload.target_doctor_id) if target_doctor else payload.target_doctor_id

    update_res = await db["urgent_care_queue"].update_one(
        {
            "tenant_id": tenant_id,
            "$or": [{"id": payload.ticket_id}, {"_id": payload.ticket_id}],
        },
        {
            "$set": {
                "claimed_by_doctor_id": resolved_doc_id,
                "claimed_by_doctor_name": target_doc_name,
                "status": "claimed",
                "reassigned_at": datetime.now(UTC).isoformat(),
                "reassignment_reason": payload.reason,
            }
        },
    )

    resource_type = "urgent_care_ticket"
    if update_res.matched_count == 0:
        apt_doc = await db["appointments"].find_one({
            "tenant_id": tenant_id,
            "$or": [{"id": payload.ticket_id}, {"_id": payload.ticket_id}],
        })
        if not apt_doc or str(apt_doc.get("status", "")).lower() != "checked_in":
            raise HTTPException(status_code=404, detail="Queue ticket or checked-in appointment not found")
        await db["appointments"].update_one(
            {"tenant_id": tenant_id, "id": str(apt_doc.get("id") or payload.ticket_id)},
            {
                "$set": {
                    "doctor_id": resolved_doc_id,
                    "reassigned_from": apt_doc.get("doctor_id"),
                    "reassigned_at": datetime.now(UTC).isoformat(),
                    "reassignment_reason": payload.reason,
                    "reassigned_by": str(principal.user_id),
                }
            },
        )
        resource_type = "checked_in_appointment"

    # Send high-priority nudge notification to target doctor
    await db["notifications"].insert_one({
        "id": f"notif-{secrets.token_hex(8)}",
        "tenant_id": tenant_id,
        "recipient_id": resolved_doc_id,
        "recipient_role": "doctor",
        "title": "URGENT: Patient Queue Reassigned (SLA Priority)",
        "message": f"Patient ticket #{payload.ticket_id[:8]} reassigned to you. Reason: {payload.reason}.",
        "priority": "urgent",
        "read": False,
        "created_at": datetime.now(UTC).isoformat(),
    })

    await _audit_log(
        principal=principal,
        action="sla.ticket_reassign",
        resource_type=resource_type,
        resource_id=payload.ticket_id,
        metadata={"target_doctor_id": resolved_doc_id, "reason": payload.reason},
    )

    return {
        "status": "reassigned",
        "ticket_id": payload.ticket_id,
        "source_type": resource_type,
        "assigned_to": target_doc_name,
        "reason": payload.reason,
    }


@router.post("/sla/nudge-doctor")
async def nudge_queue_doctor(
    payload: NudgeDoctorRequest,
    request: Request,
):
    """Dispatch an immediate clinical nudge to the attending doctor to prevent an SLA breach."""
    principal = await _verify_admin(request)
    settings = get_settings()
    tenant_id = str(principal.tenant_id or settings.default_tenant_id)

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()

    await db["notifications"].insert_one({
        "id": f"notif-{secrets.token_hex(8)}",
        "tenant_id": tenant_id,
        "recipient_id": payload.doctor_id,
        "recipient_role": "doctor",
        "title": "Clinical SLA Escalation Alert",
        "message": payload.message,
        "priority": "high",
        "read": False,
        "created_at": datetime.now(UTC).isoformat(),
    })

    await _audit_log(
        principal=principal,
        action="sla.nudge_doctor",
        resource_type="sla_ticket",
        resource_id=payload.ticket_id,
        metadata={"doctor_id": payload.doctor_id},
    )

    return {
        "status": "nudged",
        "doctor_id": payload.doctor_id,
        "ticket_id": payload.ticket_id,
        "dispatched_at": datetime.now(UTC).isoformat(),
    }


# =============================================================================
# PHASE 3 (F-08): CLINIC-WIDE DOCTOR PERFORMANCE & PAYOUT TIERS
# =============================================================================

class DoctorTierOverviewItem(BaseModel):
    doctor_id: str
    doctor_name: str
    specialty: str
    tier: str  # "Platinum" | "Gold" | "Silver" | "Standard"
    multiplier: float
    bonus_percentage: float
    punctuality_rate: float | None = None
    avg_rating: float | None = None
    completed_consultations: int
    total_payout_inr: float
    performance_bonus_inr: float


class ClinicDoctorTiersResponse(BaseModel):
    total_doctors: int
    tier_distribution: dict[str, int]
    total_performance_bonus_paid_inr: float
    doctors: list[DoctorTierOverviewItem]


@router.get("/payouts/doctor-tiers", response_model=ClinicDoctorTiersResponse)
async def get_clinic_doctor_performance_tiers(
    request: Request,
):
    """Retrieve clinic-wide doctor performance tiers, multipliers, and earned bonus allocations."""
    principal = await _verify_admin(request)
    settings = get_settings()
    tenant_id = str(principal.tenant_id or settings.default_tenant_id)

    if not settings.mongodb_enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()

    from teleconsult.services.payout_ledger import compute_verified_payout_ledger
    clinic_ledger = await compute_verified_payout_ledger(db, tenant_id)
    verified_net_by_doc: dict[str, float] = {}
    for entry in clinic_ledger.get("entries", []):
        did = str(entry.get("doctor_id") or "")
        if did:
            verified_net_by_doc[did] = round(verified_net_by_doc.get(did, 0.0) + float(entry.get("net_payable_inr") or 0.0), 2)

    doctors_cursor = db["doctors"].find({"tenant_id": tenant_id, "active": True})
    doctors_list: list[DoctorTierOverviewItem] = []
    distribution = {"Platinum": 0, "Gold": 0, "Silver": 0, "Standard": 0}
    total_bonus_pool = 0.0

    async for doc in doctors_cursor:
        doc_id = str(doc.get("id") or doc.get("user_id"))
        doc_name = str(doc.get("full_name") or "Clinician")
        specialty = str(doc.get("specialty") or "General Practice")

        # Compute completed consultations & payout totals
        completed_apts = await _cursor_to_list(db["appointments"].find({
            "tenant_id": tenant_id,
            "doctor_id": doc_id,
            "status": "completed",
        }), 1000)
        completed_count = len(completed_apts)

        # Calculate verified base payout from completed consultations with verified payments
        base_net_inr = float(verified_net_by_doc.get(doc_id, 0.0))

        # Real punctuality & rating calculation (no hardcoded fallback ratings)
        raw_punctuality = doc.get("punctuality_rate")
        punctuality_rate: float | None = float(raw_punctuality) if raw_punctuality is not None else None

        real_ratings = await _collect_real_ratings(db, tenant_id, completed_apts, None, None, doctor_id=doc_id)
        if real_ratings:
            avg_rating: float | None = sum(real_ratings) / len(real_ratings)
        elif doc.get("avg_rating") is not None:
            avg_rating = float(doc["avg_rating"])
        else:
            avg_rating = None

        # Dynamic Tiering Logic
        if punctuality_rate is not None and avg_rating is not None and punctuality_rate >= 0.95 and avg_rating >= 4.8:
            tier = "Platinum"
            multiplier = 1.20
            bonus_pct = 20.0
        elif punctuality_rate is not None and avg_rating is not None and punctuality_rate >= 0.88 and avg_rating >= 4.5:
            tier = "Gold"
            multiplier = 1.10
            bonus_pct = 10.0
        elif (punctuality_rate is not None and punctuality_rate >= 0.80) or (avg_rating is not None and avg_rating >= 4.0):
            tier = "Silver"
            multiplier = 1.05
            bonus_pct = 5.0
        else:
            tier = "Standard"
            multiplier = 1.00
            bonus_pct = 0.0

        distribution[tier] += 1
        bonus_inr = round(base_net_inr * (bonus_pct / 100.0), 2)
        total_payout = round(base_net_inr + bonus_inr, 2)
        total_bonus_pool += bonus_inr

        doctors_list.append(
            DoctorTierOverviewItem(
                doctor_id=doc_id,
                doctor_name=doc_name,
                specialty=specialty,
                tier=tier,
                multiplier=multiplier,
                bonus_percentage=bonus_pct,
                punctuality_rate=round(punctuality_rate * 100, 1) if punctuality_rate is not None else None,
                avg_rating=round(avg_rating, 2) if avg_rating is not None else None,
                completed_consultations=completed_count,
                total_payout_inr=total_payout,
                performance_bonus_inr=bonus_inr,
            )
        )

    # Sort descending by performance tier and total payout
    tier_ranks = {"Platinum": 4, "Gold": 3, "Silver": 2, "Standard": 1}
    doctors_list.sort(key=lambda d: (tier_ranks.get(d.tier, 0), d.total_payout_inr), reverse=True)

    return ClinicDoctorTiersResponse(
        total_doctors=len(doctors_list),
        tier_distribution=distribution,
        total_performance_bonus_paid_inr=round(total_bonus_pool, 2),
        doctors=doctors_list,
    )




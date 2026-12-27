"""Versioned, database-backed Cancellation, Rescheduling & Refund Policy service.

Single source of truth for policy rules, validation, immutable versioning, and
booking-time policy snapshot resolution. Proposed default policy values are
seeded ONLY when a tenant has no configured policy yet, and are explicitly
flagged as pending business/legal approval.
"""
from __future__ import annotations

import time
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

DEFAULT_APPROVAL_STATUS = "pending_business_legal_approval"
APPROVED_STATUS = "approved"

_DISCLOSURE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_DISCLOSURE_TTL_SECONDS = 60.0

def clear_disclosure_policy_cache() -> None:
    _DISCLOSURE_CACHE.clear()

DEFAULT_POLICY_RULES: dict[str, Any] = {
    # Cancellation time windows (hours before scheduled start, UTC-compared)
    "patient_cancel_full_refund_min_hours": 24,
    "patient_cancel_partial_refund_min_hours": 2,
    # >= 24h before start: 100% consultation + 100% platform fee refunded
    "patient_cancel_full_consultation_refund_pct": 100,
    "patient_cancel_full_platform_refund_pct": 100,
    # 2h to < 24h before start: 100% consultation fee refunded, 0% platform fee (configurable)
    "patient_cancel_partial_consultation_refund_pct": 100,
    "patient_cancel_partial_platform_refund_pct": 0,
    # < 2h before start: 0% consultation fee, 0% platform fee (configurable)
    "patient_cancel_late_consultation_refund_pct": 0,
    "patient_cancel_late_platform_refund_pct": 0,
    # Doctor-initiated cancellation
    "doctor_cancel_consultation_refund_pct": 100,
    "doctor_cancel_platform_refund_pct": 100,
    "doctor_cancel_allow_free_reschedule": True,
    # Missed consultation & fault categories
    "patient_no_show_consultation_refund_pct": 0,
    "patient_no_show_platform_refund_pct": 0,
    "patient_no_show_allow_reschedule": False,
    "patient_no_show_requires_manual_review": False,
    "doctor_no_show_consultation_refund_pct": 100,
    "doctor_no_show_platform_refund_pct": 100,
    "doctor_no_show_allow_free_reschedule": True,
    "doctor_no_show_requires_manual_review": False,
    "technical_failure_consultation_refund_pct": 100,
    "technical_failure_platform_refund_pct": 100,
    "technical_failure_allow_free_reschedule": True,
    "technical_failure_requires_manual_review": False,
    "not_conducted_consultation_refund_pct": 100,
    "not_conducted_platform_refund_pct": 100,
    "not_conducted_allow_free_reschedule": True,
    "not_conducted_requires_manual_review": True,
    # Duplicate payment & exception handling
    "duplicate_payment_refund_pct": 100,
    "duplicate_payment_requires_manual_review": False,
    "exception_refund_requires_manual_review": True,
    # Fees & deductions (gateway deduction strictly DISABLED by default)
    "gateway_fee_deduction_enabled": False,
    "gateway_fee_deduction_pct": 0,
    "extra_refund_processing_fee_paise": 0,
    "retained_fee_accounting_bucket": "platform_retained_fees",
    # Manual review routing threshold in integer paise (₹5,000 default)
    "manual_review_threshold_paise": 500_000,
    # Rescheduling rules (chain-wide enforcement across linked replacements)
    "free_reschedule_limit_per_chain": 1,
    "reschedule_min_hours_before_start": 2,
    "allow_alternate_doctor_reschedule": True,
    # Attendance reconciliation grace periods (minutes)
    "patient_no_show_grace_minutes": 15,
    "doctor_no_show_grace_minutes": 10,
    "post_end_reconciliation_grace_minutes": 15,
    # Post-missed consultation resolution window (hours after scheduled end)
    "resolution_window_hours": 72,
}

_PCT_KEYS = (
    "patient_cancel_full_consultation_refund_pct",
    "patient_cancel_full_platform_refund_pct",
    "patient_cancel_partial_consultation_refund_pct",
    "patient_cancel_partial_platform_refund_pct",
    "patient_cancel_late_consultation_refund_pct",
    "patient_cancel_late_platform_refund_pct",
    "doctor_cancel_consultation_refund_pct",
    "doctor_cancel_platform_refund_pct",
    "patient_no_show_consultation_refund_pct",
    "patient_no_show_platform_refund_pct",
    "doctor_no_show_consultation_refund_pct",
    "doctor_no_show_platform_refund_pct",
    "technical_failure_consultation_refund_pct",
    "technical_failure_platform_refund_pct",
    "not_conducted_consultation_refund_pct",
    "not_conducted_platform_refund_pct",
    "duplicate_payment_refund_pct",
    "gateway_fee_deduction_pct",
)

_NON_NEGATIVE_INT_KEYS = (
    "patient_cancel_full_refund_min_hours",
    "patient_cancel_partial_refund_min_hours",
    "extra_refund_processing_fee_paise",
    "manual_review_threshold_paise",
    "free_reschedule_limit_per_chain",
    "reschedule_min_hours_before_start",
    "patient_no_show_grace_minutes",
    "doctor_no_show_grace_minutes",
    "post_end_reconciliation_grace_minutes",
    "resolution_window_hours",
)


def _as_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def validate_policy_rules(raw_rules: dict[str, Any]) -> dict[str, Any]:
    """Validate & normalize policy rules. Raises HTTP 422 on invalid configuration."""
    rules = deepcopy(DEFAULT_POLICY_RULES)
    for key, value in (raw_rules or {}).items():
        if key in rules:
            rules[key] = value

    for key in _PCT_KEYS:
        val = rules.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise HTTPException(422, f"Policy field '{key}' must be a numeric percentage between 0 and 100")
        if val < 0 or val > 100:
            raise HTTPException(422, f"Policy field '{key}' must be between 0 and 100")
        rules[key] = round(float(val), 2) if isinstance(val, float) and not val.is_integer() else int(val)

    for key in _NON_NEGATIVE_INT_KEYS:
        val = rules.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise HTTPException(422, f"Policy field '{key}' must be a non-negative integer")

    full_min = int(rules["patient_cancel_full_refund_min_hours"])
    partial_min = int(rules["patient_cancel_partial_refund_min_hours"])
    if partial_min >= full_min:
        raise HTTPException(
            422,
            "Overlapping cancellation windows: 'patient_cancel_partial_refund_min_hours' must be strictly less than 'patient_cancel_full_refund_min_hours'",
        )

    if int(rules["patient_cancel_full_refund_min_hours"]) > 720:
        raise HTTPException(422, "Cancellation full-refund window cannot exceed 720 hours (30 days)")
    if int(rules["resolution_window_hours"]) < 1 or int(rules["resolution_window_hours"]) > 720:
        raise HTTPException(422, "Resolution window must be between 1 and 720 hours")
    if int(rules["extra_refund_processing_fee_paise"]) > 100_000:
        raise HTTPException(422, "Extra refund processing fee exceeds allowed policy ceiling")
    if bool(rules["gateway_fee_deduction_enabled"]) and float(rules["gateway_fee_deduction_pct"]) > 10:
        raise HTTPException(422, "Gateway fee deduction percentage cannot exceed 10%")
    if not bool(rules["gateway_fee_deduction_enabled"]):
        rules["gateway_fee_deduction_pct"] = 0

    bucket = str(rules.get("retained_fee_accounting_bucket") or "").strip()
    if not bucket:
        raise HTTPException(422, "retained_fee_accounting_bucket is required")
    rules["retained_fee_accounting_bucket"] = bucket

    return rules


def _clean(doc: dict[str, Any]) -> dict[str, Any]:
    out = dict(doc)
    out.pop("_id", None)
    return out


async def _find_one(collection: Any, query: dict[str, Any], *, session: Any = None, sort: Any = None) -> dict[str, Any] | None:
    kwargs: dict[str, Any] = {}
    if session is not None:
        kwargs["session"] = session
    if sort is not None:
        kwargs["sort"] = sort
    return await collection.find_one(query, **kwargs)


async def get_or_seed_active_policy(
    db: Any,
    tenant_id: str,
    *,
    seed_if_missing: bool = True,
    session: Any = None,
) -> dict[str, Any]:
    """Return the active tenant refund policy; seed proposed default ONLY if none exists."""
    tenant_str = str(tenant_id)
    if isinstance(db, dict) and "refund_policies" not in db:
        # Unit-test minimal fake dict DB fallback: return non-persisted proposed default structure
        return {
            "id": "policy-default-v1",
            "tenant_id": tenant_str,
            "version": 1,
            "is_active": True,
            "is_proposed_default": True,
            "approval_status": DEFAULT_APPROVAL_STATUS,
            "change_note": "Initial proposed policy pending business/legal approval",
            "effective_from": datetime.now(UTC).isoformat(),
            "effective_until": None,
            "rules": deepcopy(DEFAULT_POLICY_RULES),
        }

    col = db["refund_policies"]
    active = await _find_one(
        col,
        {"tenant_id": tenant_str, "is_active": True},
        session=session,
        sort=[("version", -1)],
    )
    if active:
        return _clean(active)

    latest = await _find_one(
        col,
        {"tenant_id": tenant_str},
        session=session,
        sort=[("version", -1)],
    )
    if latest:
        return _clean(latest)

    if not seed_if_missing:
        raise HTTPException(404, "No cancellation and refund policy is configured for this tenant")

    now_iso = datetime.now(UTC).isoformat()
    doc = {
        "id": f"pol-{uuid4().hex[:12]}",
        "tenant_id": tenant_str,
        "version": 1,
        "is_active": True,
        "is_proposed_default": True,
        "approval_status": DEFAULT_APPROVAL_STATUS,
        "change_note": "Seeded initial proposed default policy — pending business and legal approval.",
        "effective_from": now_iso,
        "effective_until": None,
        "created_by": "system_seed",
        "created_by_role": "system",
        "created_at": now_iso,
        "updated_at": now_iso,
        "approved_by": None,
        "approved_at": None,
        "rules": deepcopy(DEFAULT_POLICY_RULES),
    }
    try:
        if session is not None:
            await col.insert_one(doc, session=session)
        else:
            await col.insert_one(doc)
        return _clean(doc)
    except DuplicateKeyError:
        existing = await _find_one(
            col,
            {"tenant_id": tenant_str, "is_active": True},
            session=session,
            sort=[("version", -1)],
        )
        if existing:
            return _clean(existing)
        existing_v1 = await _find_one(col, {"tenant_id": tenant_str, "version": 1}, session=session)
        if existing_v1:
            return _clean(existing_v1)
        raise


def _parse_version_int(value: Any, default: int = 1) -> int:
    if value is None:
        return default
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raw = str(value).strip().lstrip("vV")
    if not raw:
        return default
    try:
        return int(float(raw))
    except (ValueError, TypeError):
        return default


async def get_policy_for_appointment(
    db: Any,
    tenant_id: str,
    appointment: dict[str, Any] | None,
    *,
    session: Any = None,
) -> dict[str, Any]:
    """Return the exact immutable policy version pinned to the booking (never retroactive)."""
    tenant_str = str(tenant_id)
    pinned_version = (appointment or {}).get("refund_policy_version")
    pinned_snapshot = (appointment or {}).get("refund_policy_snapshot")

    if isinstance(pinned_snapshot, dict) and pinned_snapshot.get("rules"):
        return {
            "id": pinned_snapshot.get("id") or f"snapshot-v{_parse_version_int(pinned_version)}",
            "tenant_id": tenant_str,
            "version": _parse_version_int(pinned_snapshot.get("version") or pinned_version, 1),
            "approval_status": pinned_snapshot.get("approval_status") or DEFAULT_APPROVAL_STATUS,
            "is_proposed_default": bool(pinned_snapshot.get("is_proposed_default", False)),
            "effective_from": pinned_snapshot.get("effective_from"),
            "rules": pinned_snapshot["rules"],
        }

    if pinned_version is not None and (not isinstance(db, dict) or "refund_policies" in db):
        ver = _parse_version_int(pinned_version, -1)
        if ver >= 0:
            found = await _find_one(
                db["refund_policies"],
                {"tenant_id": tenant_str, "version": ver},
                session=session,
            )
            if found:
                return _clean(found)

    return await get_or_seed_active_policy(db, tenant_str, seed_if_missing=True, session=session)


def build_policy_snapshot(policy: dict[str, Any]) -> dict[str, Any]:
    """Compact immutable snapshot stored directly on bookings at creation/confirmation time."""
    return {
        "id": policy.get("id"),
        "version": int(policy.get("version") or 1),
        "approval_status": policy.get("approval_status") or DEFAULT_APPROVAL_STATUS,
        "is_proposed_default": bool(policy.get("is_proposed_default", False)),
        "effective_from": policy.get("effective_from"),
        "rules": deepcopy(policy.get("rules") or DEFAULT_POLICY_RULES),
    }


async def create_new_policy_version(
    db: Any,
    tenant_id: str,
    *,
    rules: dict[str, Any],
    actor_id: str,
    actor_role: str,
    change_note: str,
    effective_from: str | None = None,
    approval_status: str = DEFAULT_APPROVAL_STATUS,
) -> dict[str, Any]:
    """Create a new immutable policy version without mutating historical versions or bookings."""
    if str(actor_role).lower() != "platform_admin":
        raise HTTPException(403, "Only platform administrators may modify the cancellation and refund policy")

    note = (change_note or "").strip()
    if len(note) < 5:
        raise HTTPException(422, "A change note of at least 5 characters is required for policy updates")

    validated_rules = validate_policy_rules(rules)
    if approval_status not in {DEFAULT_APPROVAL_STATUS, APPROVED_STATUS}:
        raise HTTPException(422, "Invalid policy approval status")

    tenant_str = str(tenant_id)
    now = datetime.now(UTC)
    now_iso = now.isoformat()
    eff_dt = _as_utc(effective_from) or now
    eff_iso = eff_dt.isoformat()

    col = db["refund_policies"]
    latest = await _find_one(col, {"tenant_id": tenant_str}, sort=[("version", -1)])
    next_version = int((latest or {}).get("version") or 0) + 1

    # Retire previous active version cleanly
    await col.update_many(
        {"tenant_id": tenant_str, "is_active": True},
        {"$set": {"is_active": False, "effective_until": eff_iso, "updated_at": now_iso}},
    )

    new_doc = {
        "id": f"pol-{uuid4().hex[:12]}",
        "tenant_id": tenant_str,
        "version": next_version,
        "is_active": True,
        "is_proposed_default": False,
        "approval_status": approval_status,
        "change_note": note,
        "effective_from": eff_iso,
        "effective_until": None,
        "created_by": str(actor_id),
        "created_by_role": str(actor_role),
        "created_at": now_iso,
        "updated_at": now_iso,
        "approved_by": str(actor_id) if approval_status == APPROVED_STATUS else None,
        "approved_at": now_iso if approval_status == APPROVED_STATUS else None,
        "rules": validated_rules,
    }
    await col.insert_one(new_doc)

    if not isinstance(db, dict) or "audit_logs" in db:
        await db["audit_logs"].insert_one({
            "id": str(uuid4()),
            "tenant_id": tenant_str,
            "actor_id": str(actor_id),
            "actor_role": str(actor_role),
            "action": "refund_policy.version_created",
            "resource_type": "refund_policy",
            "resource_id": new_doc["id"],
            "target_id": f"v{next_version}",
            "metadata": {
                "version": next_version,
                "previous_version": int((latest or {}).get("version") or 0) or None,
                "approval_status": approval_status,
                "change_note": note,
                "effective_from": eff_iso,
                "gateway_fee_deduction_enabled": validated_rules["gateway_fee_deduction_enabled"],
            },
            "created_at": now_iso,
        })

    clear_disclosure_policy_cache()
    return _clean(new_doc)


async def list_policy_versions(db: Any, tenant_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
    tenant_str = str(tenant_id)
    if isinstance(db, dict) and "refund_policies" not in db:
        return [await get_or_seed_active_policy(db, tenant_str)]
    cursor = db["refund_policies"].find({"tenant_id": tenant_str}).sort("version", -1)
    docs = await cursor.to_list(limit) if hasattr(cursor, "to_list") else [d async for d in cursor]
    return [_clean(d) for d in docs]


def _is_effective_published_policy(doc: dict[str, Any], now_utc: datetime) -> bool:
    if not bool(doc.get("is_active", False)):
        return False
    if str(doc.get("approval_status") or "") != APPROVED_STATUS:
        return False
    eff_from = _as_utc(doc.get("effective_from"))
    if eff_from is None or eff_from > now_utc:
        return False
    eff_until = _as_utc(doc.get("effective_until"))
    if eff_until is not None and eff_until <= now_utc:
        return False
    return True


async def get_published_disclosure_policy(
    db: Any,
    tenant_id: str,
    *,
    clinic_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only lookup of the published, approved, currently effective policy for disclosure.

    Never seeds or mutates database state, and never exposes unpublished, pending-approval,
    retired, or future-dated policies.
    """
    tenant_str = str(tenant_id)
    clean_clinic_id = clinic_id.strip() if isinstance(clinic_id, str) and clinic_id.strip() else None

    if now is None:
        cache_key = f"{tenant_str}:{clean_clinic_id or 'default'}"
        now_ts = time.time()
        if cache_key in _DISCLOSURE_CACHE:
            ts, cached_val = _DISCLOSURE_CACHE[cache_key]
            if now_ts - ts < _DISCLOSURE_TTL_SECONDS:
                return deepcopy(cached_val)

    if isinstance(db, dict) and "refund_policies" not in db:
        raise HTTPException(404, "No published cancellation and refund policy is currently effective")

    if clean_clinic_id is not None:
        if isinstance(db, dict) and "clinics" not in db:
            raise HTTPException(404, "Clinic not found")
        clinic_doc = await db["clinics"].find_one({
            "tenant_id": tenant_str,
            "$or": [{"id": clean_clinic_id}, {"clinic_id": clean_clinic_id}],
        })
        if not clinic_doc:
            raise HTTPException(404, "Clinic not found")

    now_utc = now or datetime.now(UTC)
    cursor = db["refund_policies"].find({
        "tenant_id": tenant_str,
        "is_active": True,
        "approval_status": APPROVED_STATUS,
    }).sort("version", -1)
    candidates = await cursor.to_list(50) if hasattr(cursor, "to_list") else [d async for d in cursor]

    if clean_clinic_id is not None:
        for doc in candidates:
            if str(doc.get("clinic_id") or "") == clean_clinic_id and _is_effective_published_policy(doc, now_utc):
                cleaned = _clean(doc)
                if now is None:
                    cache_key = f"{tenant_str}:{clean_clinic_id or 'default'}"
                    _DISCLOSURE_CACHE[cache_key] = (time.time(), deepcopy(cleaned))
                return cleaned

    for doc in candidates:
        if not doc.get("clinic_id") and _is_effective_published_policy(doc, now_utc):
            cleaned = _clean(doc)
            if now is None:
                cache_key = f"{tenant_str}:{clean_clinic_id or 'default'}"
                _DISCLOSURE_CACHE[cache_key] = (time.time(), deepcopy(cleaned))
            return cleaned

    raise HTTPException(404, "No published cancellation and refund policy is currently effective")


def get_policy_disclosure(policy: dict[str, Any]) -> dict[str, Any]:
    """Structured patient-facing cancellation & refund disclosure for booking/checkout screens."""
    rules = policy.get("rules") or DEFAULT_POLICY_RULES
    full_h = int(rules["patient_cancel_full_refund_min_hours"])
    partial_h = int(rules["patient_cancel_partial_refund_min_hours"])
    return {
        "policy_version": int(policy.get("version") or 1),
        "approval_status": policy.get("approval_status") or DEFAULT_APPROVAL_STATUS,
        "is_proposed_default": bool(policy.get("is_proposed_default", False)),
        "effective_from": policy.get("effective_from"),
        "windows": [
            {
                "key": "full_refund",
                "label": f"{full_h}+ hours before consultation",
                "consultation_fee_refund_pct": rules["patient_cancel_full_consultation_refund_pct"],
                "platform_fee_refund_pct": rules["patient_cancel_full_platform_refund_pct"],
            },
            {
                "key": "partial_refund",
                "label": f"{partial_h} to under {full_h} hours before consultation",
                "consultation_fee_refund_pct": rules["patient_cancel_partial_consultation_refund_pct"],
                "platform_fee_refund_pct": rules["patient_cancel_partial_platform_refund_pct"],
            },
            {
                "key": "late_cancel",
                "label": f"Less than {partial_h} hours before consultation",
                "consultation_fee_refund_pct": rules["patient_cancel_late_consultation_refund_pct"],
                "platform_fee_refund_pct": rules["patient_cancel_late_platform_refund_pct"],
            },
        ],
        "missed_consultation": {
            "doctor_no_show": {
                "consultation_fee_refund_pct": rules["doctor_no_show_consultation_refund_pct"],
                "platform_fee_refund_pct": rules["doctor_no_show_platform_refund_pct"],
                "free_reschedule": bool(rules["doctor_no_show_allow_free_reschedule"]),
            },
            "technical_failure": {
                "consultation_fee_refund_pct": rules["technical_failure_consultation_refund_pct"],
                "platform_fee_refund_pct": rules["technical_failure_platform_refund_pct"],
                "free_reschedule": bool(rules["technical_failure_allow_free_reschedule"]),
            },
            "patient_no_show": {
                "consultation_fee_refund_pct": rules["patient_no_show_consultation_refund_pct"],
                "platform_fee_refund_pct": rules["patient_no_show_platform_refund_pct"],
                "allow_reschedule": bool(rules["patient_no_show_allow_reschedule"]),
            },
            "not_conducted": {
                "consultation_fee_refund_pct": rules["not_conducted_consultation_refund_pct"],
                "platform_fee_refund_pct": rules["not_conducted_platform_refund_pct"],
                "manual_review": bool(rules["not_conducted_requires_manual_review"]),
            },
        },
        "gateway_fee_deduction_enabled": bool(rules["gateway_fee_deduction_enabled"]),
        "extra_refund_processing_fee_paise": int(rules["extra_refund_processing_fee_paise"]),
        "free_reschedule_limit_per_chain": int(rules["free_reschedule_limit_per_chain"]),
        "resolution_window_hours": int(rules["resolution_window_hours"]),
        "note": (
            "Proposed default policy pending business and legal approval."
            if policy.get("approval_status") == DEFAULT_APPROVAL_STATUS
            else "Approved cancellation and refund policy."
        ),
    }

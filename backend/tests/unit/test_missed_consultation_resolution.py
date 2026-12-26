"""Comprehensive unit tests for Kaizen Care Missed Consultation, Rescheduling & Refund Management."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from teleconsult.modules.insurance import routes as insurance_routes
from teleconsult.modules.resolution.routes import compute_available_actions
from teleconsult.services.missed_consultation import (
    classify_missed_appointment,
    reconcile_missed_appointments,
    record_attendance_event,
)
from teleconsult.services.payout_ledger import sync_payout_ledger_reversal
from teleconsult.services.refund_calculator import calculate_refund
from teleconsult.services.refund_policy import (
    DEFAULT_APPROVAL_STATUS,
    DEFAULT_POLICY_RULES,
    build_policy_snapshot,
    create_new_policy_version,
    get_policy_disclosure,
    get_policy_for_appointment,
    validate_policy_rules,
)

# ---------------------------------------------------------------------------
# Minimal in-memory async Mongo collection helper for unit tests
# ---------------------------------------------------------------------------

class _Cursor:
    def __init__(self, docs: list[dict[str, Any]]):
        self._docs = list(docs)

    def sort(self, key: str, direction: int = 1):
        self._docs.sort(key=lambda d: str(d.get(key) or ""), reverse=(direction < 0))
        return self

    async def to_list(self, limit: int = 1000):
        return [dict(d) for d in self._docs[:limit]]

    def __aiter__(self):
        self._idx = 0
        return self

    async def __anext__(self):
        if self._idx >= len(self._docs):
            raise StopAsyncIteration
        item = dict(self._docs[self._idx])
        self._idx += 1
        return item


def _match(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for k, v in query.items():
        if k == "$or":
            if not any(_match(doc, sub) for sub in v):
                return False
            continue
        actual = doc.get(k)
        if isinstance(v, dict):
            if "$in" in v and actual not in v["$in"]:
                return False
            if "$ne" in v and actual == v["$ne"]:
                return False
        elif actual != v:
            return False
    return True


class _Col:
    def __init__(self, rows: list[dict[str, Any]]):
        self.rows = rows

    async def find_one(self, query: dict[str, Any], *, sort=None, session=None):
        matches = [d for d in self.rows if _match(d, query)]
        if sort:
            for key, direction in reversed(sort):
                matches.sort(key=lambda d: (d.get(key) is None, d.get(key) or 0), reverse=(direction < 0))
        return dict(matches[0]) if matches else None

    def find(self, query: dict[str, Any], *, session=None):
        return _Cursor([d for d in self.rows if _match(d, query)])

    async def insert_one(self, doc: dict[str, Any], *, session=None):
        self.rows.append(dict(doc))
        return MagicMock(inserted_id=doc.get("id"))

    async def update_one(self, query: dict[str, Any], update: dict[str, Any], *, session=None):
        for d in self.rows:
            if _match(d, query):
                for k, v in (update.get("$set") or {}).items():
                    if "." in k:
                        parent, child = k.split(".", 1)
                        d.setdefault(parent, {})[child] = v
                    else:
                        d[k] = v
                for k, v in (update.get("$inc") or {}).items():
                    if "." in k:
                        parent, child = k.split(".", 1)
                        d.setdefault(parent, {})[child] = d.get(parent, {}).get(child, 0) + v
                    else:
                        d[k] = d.get(k, 0) + v
                return MagicMock(matched_count=1, modified_count=1)
        return MagicMock(matched_count=0, modified_count=0)

    async def update_many(self, query: dict[str, Any], update: dict[str, Any], *, session=None):
        count = 0
        for d in self.rows:
            if _match(d, query):
                for k, v in (update.get("$set") or {}).items():
                    d[k] = v
                count += 1
        return MagicMock(matched_count=count, modified_count=count)


def _fake_db(**names):
    base = {
        "refund_policies": _Col([]),
        "appointments": _Col([]),
        "payments": _Col([]),
        "refunds": _Col([]),
        "appointment_events": _Col([]),
        "video_session_events": _Col([]),
        "notifications": _Col([]),
        "audit_logs": _Col([]),
        "appointment_resolutions": _Col([]),
        "doctor_payout_ledger": _Col([]),
        "payout_adjustments": _Col([]),
        "doctors": _Col([]),
        "users": _Col([]),
        "consultation_summaries": _Col([]),
        "clinical_notes": _Col([]),
        "prescriptions": _Col([]),
        "insurance_claims": _Col([]),
    }
    for k, v in names.items():
        base[k] = _Col(v)
    return base


# ---------------------------------------------------------------------------
# Policy validation & immutable versioning tests
# ---------------------------------------------------------------------------

def test_default_policy_is_safe_and_flagged_pending_approval():
    assert DEFAULT_POLICY_RULES["gateway_fee_deduction_enabled"] is False
    assert DEFAULT_POLICY_RULES["gateway_fee_deduction_pct"] == 0
    assert DEFAULT_POLICY_RULES["extra_refund_processing_fee_paise"] == 0
    assert DEFAULT_POLICY_RULES["retained_fee_accounting_bucket"] == "platform_retained_fees"
    disc = get_policy_disclosure({"version": 1, "approval_status": DEFAULT_APPROVAL_STATUS, "is_proposed_default": True, "rules": DEFAULT_POLICY_RULES})
    assert disc["approval_status"] == "pending_business_legal_approval"
    assert disc["gateway_fee_deduction_enabled"] is False


def test_validate_policy_rejects_overlapping_windows_and_invalid_values():
    with pytest.raises(HTTPException) as exc:
        validate_policy_rules({"patient_cancel_full_refund_min_hours": 12, "patient_cancel_partial_refund_min_hours": 12})
    assert exc.value.status_code == 422

    with pytest.raises(HTTPException):
        validate_policy_rules({"patient_cancel_full_consultation_refund_pct": 120})

    with pytest.raises(HTTPException):
        validate_policy_rules({"patient_cancel_full_consultation_refund_pct": -5})

    with pytest.raises(HTTPException):
        validate_policy_rules({"gateway_fee_deduction_enabled": True, "gateway_fee_deduction_pct": 25})

    # When gateway deduction is disabled, percentage is forced to 0
    cleaned = validate_policy_rules({"gateway_fee_deduction_enabled": False, "gateway_fee_deduction_pct": 5})
    assert cleaned["gateway_fee_deduction_pct"] == 0


@pytest.mark.asyncio
async def test_policy_versioning_is_platform_admin_only_and_never_retroactive():
    db = _fake_db()
    with pytest.raises(HTTPException) as exc:
        await create_new_policy_version(
            db, "t1", rules=DEFAULT_POLICY_RULES,
            actor_id="clinic-1", actor_role="clinic_admin",
            change_note="Attempt by clinic admin",
        )
    assert exc.value.status_code == 403

    v1 = await create_new_policy_version(
        db, "t1", rules={**DEFAULT_POLICY_RULES, "patient_cancel_partial_platform_refund_pct": 0},
        actor_id="plat-1", actor_role="platform_admin",
        change_note="Initial v1 policy creation",
    )
    assert v1["version"] == 1
    apt_v1 = {"id": "apt-1", "refund_policy_version": 1, "refund_policy_snapshot": build_policy_snapshot(v1)}

    v2 = await create_new_policy_version(
        db, "t1", rules={**DEFAULT_POLICY_RULES, "patient_cancel_partial_platform_refund_pct": 50},
        actor_id="plat-1", actor_role="platform_admin",
        change_note="Updated platform fee rule for new bookings",
    )
    assert v2["version"] == 2
    resolved_for_v1 = await get_policy_for_appointment(db, "t1", apt_v1)
    assert resolved_for_v1["version"] == 1
    assert resolved_for_v1["rules"]["patient_cancel_partial_platform_refund_pct"] == 0


# ---------------------------------------------------------------------------
# Integer-paise Refund Calculator tests (₹550, ₹500, ₹450, ₹400 + boundaries)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "base_paise,plat_paise,hours_ahead,expected_refund,expected_retained",
    [
        # >= 24h exact boundary: 100% consult + 100% platform
        (50000, 5000, 24.0, 55000, 0),
        (45000, 5000, 25.0, 50000, 0),
        (40000, 5000, 30.0, 45000, 0),
        (40000, 0, 24.01, 40000, 0),
        # 2h to < 24h: 100% consult + 0% platform
        (50000, 5000, 23.99, 50000, 5000),
        (45000, 5000, 2.0, 45000, 5000),
        (40000, 5000, 12.0, 40000, 5000),
        # < 2h: 0% refund
        (50000, 5000, 1.99, 0, 55000),
        (40000, 0, 0.5, 0, 40000),
    ],
)
def test_refund_calculator_exact_windows_and_amounts(
    base_paise, plat_paise, hours_ahead, expected_refund, expected_retained,
):
    now = datetime(2026, 6, 1, 10, 0, 0, tzinfo=UTC)
    starts = now + timedelta(hours=hours_ahead)
    captured = base_paise + plat_paise
    q = calculate_refund(
        payment={"amount_paise": captured, "base_fee_paise": base_paise, "platform_fee_paise": plat_paise, "currency": "INR"},
        appointment={"starts_at": starts.isoformat(), "status": "cancelled"},
        policy={"version": 1, "rules": DEFAULT_POLICY_RULES},
        reason_code="patient_cancelled",
        remaining_refundable_paise=captured,
        now=now,
    )
    assert q["refundable_amount_paise"] == expected_refund
    assert q["retained_amount_paise"] == expected_retained
    assert q["gateway_fee_deduction_paise"] == 0
    assert q["processing_fee_deduction_paise"] == 0


def test_refund_calculator_missed_fault_categories_and_deductions():
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    pay = {"amount_paise": 55000, "base_fee_paise": 50000, "platform_fee_paise": 5000, "currency": "INR"}

    # Doctor no-show: full refund + free reschedule
    doc_ns = calculate_refund(
        payment=pay, appointment={"starts_at": now.isoformat(), "status": "doctor_no_show"},
        policy={"version": 1, "rules": DEFAULT_POLICY_RULES}, reason_code="doctor_no_show",
        remaining_refundable_paise=55000, now=now,
    )
    assert doc_ns["refundable_amount_paise"] == 55000
    assert doc_ns["eligible_reschedule"] is True

    # Patient no-show: 0 refund
    pat_ns = calculate_refund(
        payment=pay, appointment={"starts_at": now.isoformat(), "status": "patient_no_show"},
        policy={"version": 1, "rules": DEFAULT_POLICY_RULES}, reason_code="patient_no_show",
        remaining_refundable_paise=55000, now=now,
    )
    assert pat_ns["refundable_amount_paise"] == 0
    assert pat_ns["eligible"] is False

    # Technical failure with custom gateway fee enabled (2.5%) & processing fee (₹10)
    custom_rules = {
        **DEFAULT_POLICY_RULES,
        "gateway_fee_deduction_enabled": True,
        "gateway_fee_deduction_pct": 2.5,
        "extra_refund_processing_fee_paise": 1000,
    }
    tech = calculate_refund(
        payment=pay, appointment={"starts_at": now.isoformat(), "status": "technical_failure"},
        policy={"version": 2, "rules": custom_rules}, reason_code="technical_failure",
        remaining_refundable_paise=55000, now=now,
    )
    # 2.5% of 55000 = 1375 paise, plus 1000 paise = 2375 paise deducted => 52625
    assert tech["gateway_fee_deduction_paise"] == 1375
    assert tech["processing_fee_deduction_paise"] == 1000
    assert tech["refundable_amount_paise"] == 52625

    # Transferred origin payment cannot be refunded directly
    transferred = calculate_refund(
        payment=pay,
        appointment={"starts_at": now.isoformat(), "status": "rescheduled", "payment_transferred_to_appointment_id": "apt-rep"},
        policy={"version": 1, "rules": DEFAULT_POLICY_RULES}, reason_code="doctor_no_show",
        remaining_refundable_paise=55000, now=now,
    )
    assert transferred["eligible"] is False
    assert transferred["refundable_amount_paise"] == 0

    # Completed consultation blocked for automatic policy refunds
    completed = calculate_refund(
        payment=pay, appointment={"starts_at": now.isoformat(), "status": "completed"},
        policy={"version": 1, "rules": DEFAULT_POLICY_RULES}, reason_code="technical_failure",
        remaining_refundable_paise=55000, now=now,
    )
    assert completed["eligible"] is False

    # High-value refund triggers manual review
    high_val = calculate_refund(
        payment={"amount_paise": 600000, "base_fee_paise": 550000, "platform_fee_paise": 50000},
        appointment={"starts_at": now.isoformat(), "status": "doctor_no_show"},
        policy={"version": 1, "rules": DEFAULT_POLICY_RULES}, reason_code="doctor_no_show",
        remaining_refundable_paise=600000, now=now,
    )
    assert high_val["requires_manual_review"] is True


# ---------------------------------------------------------------------------
# Attendance classification & idempotent reconciliation tests
# ---------------------------------------------------------------------------

def test_classify_missed_appointment_matrix():
    assert classify_missed_appointment({"patient_attendance": {"attended": True}, "doctor_attendance": {"attended": False}})[0] == "doctor_no_show"
    assert classify_missed_appointment({"patient_attendance": {"attended": False}, "doctor_attendance": {"attended": True}})[0] == "patient_no_show"
    assert classify_missed_appointment({"patient_attendance": {}, "doctor_attendance": {}})[0] == "not_conducted"
    assert classify_missed_appointment({"technical_failure_reported": True})[0] == "technical_failure"
    # Both joined without clinical finalization => never auto-complete, preserve status, review_required
    new_st, res_st, _ = classify_missed_appointment({"patient_attendance": {"attended": True}, "doctor_attendance": {"attended": True}})
    assert new_st is None
    assert res_st == "review_required"


@pytest.mark.asyncio
async def test_reconcile_missed_appointments_is_idempotent_and_dedups_notifications():
    past_start = datetime.now(UTC) - timedelta(hours=3)
    past_end = past_start + timedelta(minutes=30)
    db = _fake_db(
        appointments=[
            {
                "id": "apt-missed-1",
                "tenant_id": "t1",
                "patient_id": "pat-1",
                "doctor_id": "doc-1",
                "status": "checked_in",
                "payment_status": "captured",
                "starts_at": past_start.isoformat(),
                "ends_at": past_end.isoformat(),
                "patient_attendance": {"attended": True},
                "doctor_attendance": {"attended": False},
            },
            {
                "id": "apt-done-1",
                "tenant_id": "t1",
                "patient_id": "pat-1",
                "doctor_id": "doc-1",
                "status": "completed",
                "payment_status": "captured",
                "starts_at": past_start.isoformat(),
                "ends_at": past_end.isoformat(),
            },
        ]
    )

    first = await reconcile_missed_appointments(db, tenant_id="t1")
    assert first["updated"] == 1
    assert db["appointments"].rows[0]["status"] == "doctor_no_show"
    assert db["appointments"].rows[1]["status"] == "completed"  # untouched
    notif_count = len(db["notifications"].rows)
    assert notif_count == 2  # 1 patient + 1 doctor

    # Second run must be strictly idempotent with zero duplicate notifications
    second = await reconcile_missed_appointments(db, tenant_id="t1")
    assert second["updated"] == 0
    assert len(db["notifications"].rows) == notif_count


@pytest.mark.asyncio
async def test_record_attendance_tracks_roles_independently():
    db = _fake_db(appointments=[{"id": "apt-a", "tenant_id": "t1", "status": "confirmed"}])
    await record_attendance_event(db, tenant_id="t1", appointment_id="apt-a", role="patient", actor_id="p1", event_type="checked_in", session_id="s1")
    apt = db["appointments"].rows[0]
    assert apt["patient_attendance"]["attended"] is True
    assert "doctor_attendance" not in apt
    assert len(db["video_session_events"].rows) == 1


# ---------------------------------------------------------------------------
# Payout ledger reversal & post-payout adjustment tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_payout_reversal_creates_immutable_adjustment_for_disbursed_entry():
    db = _fake_db(
        doctor_payout_ledger=[
            {
                "id": "led-1",
                "tenant_id": "t1",
                "payment_id": "pay-1",
                "appointment_id": "apt-1",
                "doctor_id": "doc-1",
                "net_payable_paise": 45000,
                "payout_status": "paid",
            }
        ]
    )
    await sync_payout_ledger_reversal(
        db, "t1", payment_id="pay-1", appointment_id="apt-1", reason="Verified refund", reversal_status="refunded"
    )
    assert db["doctor_payout_ledger"].rows[0]["settlement_status"] == "ineligible_reversed"
    assert len(db["payout_adjustments"].rows) == 1
    assert db["payout_adjustments"].rows[0]["adjustment_amount_paise"] == -45000


# ---------------------------------------------------------------------------
# Insurance blocking & partial refund cap tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("bad_status", ["patient_no_show", "doctor_no_show", "technical_failure", "not_conducted", "rescheduled"])
async def test_insurance_blocks_missed_and_rescheduled_appointments(bad_status):
    db = _fake_db(
        appointments=[{"id": "apt-bad", "tenant_id": "1", "patient_id": "p1", "doctor_id": "d1", "status": bad_status, "payment_status": "captured", "total_payable_paise": 55000}],
        payments=[{"id": "pay-bad", "tenant_id": "1", "appointment_id": "apt-bad", "status": "captured", "amount_paise": 55000}],
    )
    ctx = await insurance_routes._fetch_claim_appointment_context(db, "1", "apt-bad", ["p1"], "p1")
    assert ctx["is_completed"] is False
    assert ctx["payment_verified"] is False


@pytest.mark.asyncio
async def test_insurance_caps_partially_refunded_completed_consultation():
    db = _fake_db(
        appointments=[{"id": "apt-part", "tenant_id": "1", "patient_id": "p1", "doctor_id": "d1", "status": "completed", "payment_status": "partially_refunded", "total_payable_paise": 55000, "currency": "INR"}],
        payments=[{"id": "pay-part", "tenant_id": "1", "appointment_id": "apt-part", "status": "partially_refunded", "amount_paise": 55000, "refunded_amount_paise": 5000, "refund_reserved_paise": 0, "currency": "INR"}],
    )
    ctx = await insurance_routes._fetch_claim_appointment_context(db, "1", "apt-part", ["p1"], "p1")
    assert ctx["is_completed"] is True
    assert ctx["payment_verified"] is True
    assert ctx["fee_paise"] == 50000  # capped strictly at remaining net balance


def test_available_actions_are_backend_driven():
    apt = {"status": "doctor_no_show", "resolution_status": "resolution_available", "free_reschedule_used_count": 0}
    pay = {"status": "captured", "amount_paise": 55000, "refunded_amount_paise": 0, "refund_reserved_paise": 0}
    pol = {"rules": DEFAULT_POLICY_RULES}
    actions = compute_available_actions(apt, pay, pol, [])
    assert "reschedule_transfer" in actions
    assert "request_refund" in actions

    # After 1 free reschedule used, reschedule_transfer disappears
    apt_used = {**apt, "free_reschedule_used_count": 1}
    assert "reschedule_transfer" not in compute_available_actions(apt_used, pay, pol, [])

    # Transferred origin cannot request refund or reschedule
    apt_xfer = {**apt, "payment_transferred_to_appointment_id": "apt-rep", "replaced_by_appointment_id": "apt-rep"}
    xfer_actions = compute_available_actions(apt_xfer, pay, pol, [])
    assert "request_refund" not in xfer_actions
    assert "reschedule_transfer" not in xfer_actions
    assert "view_replacement" in xfer_actions

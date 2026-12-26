"""Unit verification for Checkpoint 02 fixture pricing, reason-code security,
Checkpoint 05 Support workflow (no PHI, tenant isolation), and Checkpoint 11 accounting.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from teleconsult.kernel.authz.policy import Principal
from teleconsult.modules.resolution import routes as res_routes
from teleconsult.services.refund_calculator import calculate_refund
from teleconsult.services.refund_policy import DEFAULT_POLICY_RULES


@pytest.mark.parametrize(
    ("status", "reason_code", "hours_before", "expected_refund_paise", "expected_retained_paise"),
    [
        ("doctor_no_show", "doctor_no_show", -2.0, 55000, 0),
        ("technical_failure", "technical_failure", -1.0, 55000, 0),
        ("cancelled", "patient_cancelled", 25.0, 55000, 0),
        ("cancelled", "patient_cancelled", 12.0, 50000, 5000),
        ("cancelled", "patient_cancelled", 1.0, 45000, 10000),
        ("patient_no_show", "patient_no_show", -1.0, 40000, 15000),
    ],
)
def test_checkpoint02_synthetic_db_policy_exact_amounts(
    status: str,
    reason_code: str,
    hours_before: float,
    expected_refund_paise: int,
    expected_retained_paise: int,
) -> None:
    """Verify Checkpoint 02 fixture amounts come dynamically from configured DB policy."""
    now = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    starts_at = now + timedelta(hours=hours_before)
    configured_policy = {
        "version": 3,
        "approval_status": "approved",
        "rules": {
            **DEFAULT_POLICY_RULES,
            # Synthetic test fixture policy (NOT hardcoded app defaults):
            # 90% of ₹500 = ₹450 for late cancel; 80% of ₹500 = ₹400 for patient no-show
            "patient_cancel_late_consultation_refund_pct": 90,
            "patient_cancel_late_platform_refund_pct": 0,
            "patient_no_show_consultation_refund_pct": 80,
            "patient_no_show_platform_refund_pct": 0,
        },
    }
    payment = {
        "id": "pay-cp02",
        "amount_paise": 55000,
        "base_fee_paise": 50000,
        "platform_fee_paise": 5000,
        "currency": "INR",
    }
    appointment = {
        "id": "apt-cp02",
        "status": status,
        "starts_at": starts_at.isoformat(),
    }
    result = calculate_refund(
        payment=payment,
        appointment=appointment,
        policy=configured_policy,
        reason_code=reason_code,
        remaining_refundable_paise=55000,
        now=now,
    )
    assert result["policy_version"] == 3
    assert result["refundable_amount_paise"] == expected_refund_paise
    assert result["retained_amount_paise"] == expected_retained_paise
    assert result["refundable_amount_paise"] + result["retained_amount_paise"] == 55000
    assert result["gateway_fee_deduction_paise"] == 0
    assert result["processing_fee_deduction_paise"] == 0


class _FakeCol:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    async def find_one(self, query):
        for d in self.docs:
            matched = True
            for k, v in query.items():
                if k == "$or":
                    if not any(all(d.get(sk) == sv for sk, sv in sub.items()) for sub in v):
                        matched = False
                        break
                elif d.get(k) != v:
                    matched = False
                    break
            if matched:
                return d
        return None

    async def update_one(self, query, update):
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                for k, v in (update.get("$set") or {}).items():
                    d[k] = v
                for k, v in (update.get("$push") or {}).items():
                    d.setdefault(k, []).append(v)
                return

    async def insert_one(self, doc):
        self.docs.append(dict(doc))

    def find(self, query):
        def _match(doc, q):
            for k, v in q.items():
                if k == "$or":
                    if not any(_match(doc, sub) for sub in v):
                        return False
                elif isinstance(v, dict) and "$in" in v:
                    if doc.get(k) not in v["$in"]:
                        return False
                elif doc.get(k) != v:
                    return False
            return True
        return _FakeCursor([d for d in self.docs if _match(d, query)])


class _FakeCursor:
    def __init__(self, docs):
        self.docs = list(docs)

    def sort(self, field, direction=-1):
        self.docs.sort(key=lambda d: str(d.get(field) or ""), reverse=(direction < 0))
        return self

    async def to_list(self, limit=None):
        return self.docs[:limit] if limit else self.docs


@pytest.mark.asyncio
async def test_patient_cannot_override_reason_code_to_escalate_refund() -> None:
    """Security regression: patient passing doctor_no_show on patient_no_show gets server-derived reason."""
    fake_db = {
        "users": _FakeCol([{"id": "pat-1", "tenant_id": "t1"}]),
        "patients": _FakeCol([]),
        "appointments": _FakeCol([{
            "id": "apt-sec-1",
            "tenant_id": "t1",
            "patient_id": "pat-1",
            "status": "patient_no_show",
            "payment_status": "captured",
        }]),
        "payments": _FakeCol([{
            "id": "pay-sec-1",
            "tenant_id": "t1",
            "patient_id": "pat-1",
            "appointment_id": "apt-sec-1",
            "amount_paise": 55000,
            "status": "captured",
        }]),
    }
    captured_reason = {}

    async def _fake_quote(_db, **kwargs):
        captured_reason["reason_code"] = kwargs.get("reason_code")
        return {"eligible": False, "refundable_amount_paise": 0, "reason_code": "patient_no_show"}

    patient = Principal(
        user_id="pat-1",
        tenant_id="t1",
        roles=frozenset({"patient"}),
        permissions=frozenset({"appointment:read", "payment:refund"}),
    )
    with (
        patch.object(res_routes, "_require_db", return_value=fake_db),
        patch.object(res_routes, "_require_client", return_value=object()),
        patch.object(res_routes, "latest_payment", new=AsyncMock(return_value=fake_db["payments"].docs[0])),
        patch.object(res_routes, "quote_refund", side_effect=_fake_quote),
    ):
        await res_routes.get_appointment_refund_quote(
            "apt-sec-1",
            res_routes.RefundQuoteRequest(reason_code="doctor_no_show"),
            principal=patient,
        )
        assert captured_reason["reason_code"] is None, "Patient reason_code override must be ignored"

        with pytest.raises(HTTPException) as exc:
            await res_routes.request_appointment_refund(
                "apt-sec-1",
                res_routes.RefundCreateRequest(reason="Trying to spoof doctor no-show", reason_code="doctor_no_show"),
                idempotency_key="spoof-key-1234",
                principal=patient,
            )
        assert exc.value.status_code == 409
        assert captured_reason["reason_code"] is None


@pytest.mark.asyncio
async def test_support_resolution_workflow_tenant_isolation_and_no_phi() -> None:
    """Checkpoint 05: Support sees only own tenant, zero clinical PHI, and cannot execute refunds."""
    fake_db = {
        "appointment_resolutions": _FakeCol([
            {
                "id": "case-t1",
                "tenant_id": "t1",
                "appointment_id": "apt-1",
                "issue_type": "technical_failure",
                "reported_by_role": "patient",
                "description": "Video disconnected repeatedly",
                "status": "open",
                "history": [],
                "created_at": "2026-06-15T10:00:00+00:00",
            },
            {
                "id": "case-t2",
                "tenant_id": "t2",
                "appointment_id": "apt-2",
                "issue_type": "doctor_no_show",
                "reported_by_role": "patient",
                "description": "Other tenant secret case",
                "status": "open",
                "history": [],
                "created_at": "2026-06-15T10:00:00+00:00",
            },
        ]),
        "appointments": _FakeCol([{
            "id": "apt-1",
            "tenant_id": "t1",
            "status": "technical_failure",
            "resolution_status": "under_review",
            "soap_notes": "CONFIDENTIAL CLINICAL NOTE",
            "prescriptions": [{"drug": "SecretRx"}],
            "diagnosis": "Confidential",
        }]),
        "payments": _FakeCol([{
            "id": "pay-1",
            "tenant_id": "t1",
            "appointment_id": "apt-1",
            "status": "captured",
            "amount_paise": 55000,
        }]),
        "audit_logs": _FakeCol([]),
    }
    support = Principal(
        user_id="sup-1",
        tenant_id="t1",
        roles=frozenset({"support"}),
        permissions=frozenset({"support:read", "payment:read"}),
    )
    with (
        patch.object(res_routes, "_require_db", return_value=fake_db),
        patch.object(res_routes, "latest_payment", new=AsyncMock(return_value=fake_db["payments"].docs[0])),
    ):
        items = await res_routes.support_list_resolutions(status_filter=None, limit=50, principal=support)
        assert len(items) == 1
        assert items[0]["id"] == "case-t1"
        serialized = str(items[0])
        assert "CONFIDENTIAL" not in serialized
        assert "SecretRx" not in serialized
        assert "soap_notes" not in items[0]
        assert "diagnosis" not in items[0]

        rec = await res_routes.support_recommend_resolution(
            "case-t1",
            res_routes.SupportRecommendationRequest(recommendation="recommend_refund", note="Logs show drop"),
            principal=support,
        )
        assert rec["status"] == "under_review"
        assert len(fake_db["audit_logs"].docs) == 1
        assert fake_db["audit_logs"].docs[0]["action"] == "resolution.support.recommend_refund"

        # Cross-tenant recommendation rejected with 404
        with pytest.raises(HTTPException) as exc:
            await res_routes.support_recommend_resolution(
                "case-t2",
                res_routes.SupportRecommendationRequest(recommendation="reject", note="Cross tenant"),
                principal=support,
            )
        assert exc.value.status_code == 404

        # Support CANNOT directly retry/execute refunds
        with pytest.raises(HTTPException) as exc_fin:
            await res_routes.finance_retry_failed_refund(
                "rfd-1",
                res_routes.RetryRefundRequest(reason="Unauthorized retry attempt"),
                request=None,  # type: ignore[arg-type]
                principal=support,
            )
        assert exc_fin.value.status_code == 403


@pytest.mark.asyncio
async def test_public_policy_disclosure_only_exposes_published_effective_scoped_policies() -> None:
    """Task 1: /resolution/policy/disclosure must never seed, leak internal config, or return unpublished/future policies."""
    from teleconsult.config.settings import get_settings

    default_tid = str(get_settings().default_tenant_id)
    now = datetime.now(UTC)
    past_iso = (now - timedelta(days=2)).isoformat()
    future_iso = (now + timedelta(days=2)).isoformat()

    # 1. Pending approval policy is NOT disclosed (returns 404 and does NOT insert/seed)
    pending_db = {
        "refund_policies": _FakeCol([{
            "id": "pol-pending",
            "tenant_id": default_tid,
            "version": 1,
            "is_active": True,
            "is_proposed_default": True,
            "approval_status": "pending_business_legal_approval",
            "effective_from": past_iso,
            "rules": DEFAULT_POLICY_RULES,
        }]),
        "clinics": _FakeCol([]),
    }
    with patch.object(res_routes, "_require_db", return_value=pending_db):
        with pytest.raises(HTTPException) as exc_pending:
            await res_routes.public_policy_disclosure(clinic_id=None)
        assert exc_pending.value.status_code == 404
        assert len(pending_db["refund_policies"].docs) == 1

    # 2. Future-dated approved policy is NOT disclosed before effective_from
    future_db = {
        "refund_policies": _FakeCol([{
            "id": "pol-future",
            "tenant_id": default_tid,
            "version": 2,
            "is_active": True,
            "approval_status": "approved",
            "effective_from": future_iso,
            "rules": DEFAULT_POLICY_RULES,
        }]),
        "clinics": _FakeCol([]),
    }
    with patch.object(res_routes, "_require_db", return_value=future_db):
        with pytest.raises(HTTPException) as exc_future:
            await res_routes.public_policy_disclosure(clinic_id=None)
        assert exc_future.value.status_code == 404

    # 3. Published effective policy exposes only safe non-sensitive terms & enforces clinic scoping
    published_db = {
        "refund_policies": _FakeCol([
            {
                "id": "pol-approved-t1",
                "tenant_id": default_tid,
                "version": 3,
                "is_active": True,
                "is_proposed_default": False,
                "approval_status": "approved",
                "effective_from": past_iso,
                "created_by": "internal-admin-id",
                "rules": {
                    **DEFAULT_POLICY_RULES,
                    "manual_review_threshold_paise": 999900,
                    "retained_fee_accounting_bucket": "secret_internal_bucket",
                },
            },
            {
                "id": "pol-clinic-a",
                "tenant_id": default_tid,
                "clinic_id": "clinic-a",
                "version": 4,
                "is_active": True,
                "is_proposed_default": False,
                "approval_status": "approved",
                "effective_from": past_iso,
                "rules": {**DEFAULT_POLICY_RULES, "resolution_window_hours": 48},
            },
            {
                "id": "pol-other-tenant",
                "tenant_id": "tenant-2",
                "version": 9,
                "is_active": True,
                "approval_status": "approved",
                "effective_from": past_iso,
                "rules": DEFAULT_POLICY_RULES,
            },
        ]),
        "clinics": _FakeCol([
            {"id": "clinic-a", "tenant_id": default_tid, "name": "Clinic A"},
            {"id": "clinic-b-other", "tenant_id": "tenant-2", "name": "Other Tenant Clinic"},
        ]),
    }
    with patch.object(res_routes, "_require_db", return_value=published_db):
        res_default = await res_routes.public_policy_disclosure(clinic_id=None)
        assert res_default["policy_version"] == 3
        assert res_default["approval_status"] == "approved"
        serialized = str(res_default)
        assert "internal-admin-id" not in serialized
        assert "secret_internal_bucket" not in serialized
        assert "manual_review_threshold_paise" not in serialized
        assert "999900" not in serialized

        res_clinic = await res_routes.public_policy_disclosure(clinic_id="clinic-a")
        assert res_clinic["policy_version"] == 4
        assert res_clinic["resolution_window_hours"] == 48

        with pytest.raises(HTTPException) as exc_cross_tenant:
            await res_routes.public_policy_disclosure(clinic_id="clinic-b-other")
        assert exc_cross_tenant.value.status_code == 404

import asyncio
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.main import app
from teleconsult.modules.admin.support_dashboard_routes import refund_approver
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.modules.payments import patient_routes
from teleconsult.modules.payments.mongodb_repositories import verify_webhook_signature
from teleconsult.services.refund_workflow import (
    FAILED,
    REJECTED,
    calculate_remaining_refundable_paise,
    create_refund_request,
    decide_refund_request,
)
from teleconsult.services.support_rbac import ensure_default_departments


def test_refundable_balance_includes_prior_partial_refunds_and_reservations() -> None:
    payment = {
        "amount_paise": 10000,
        "refunded_amount_paise": 2000,
        "refund_reserved_paise": 1000,
    }
    refunds = [
        {"amount_paise": 2500, "status": "Processed"},
        {"amount_paise": 4000, "status": "Pending Approval"},
        {"amount_paise": 500, "status": "Rejected"},
    ]

    assert calculate_remaining_refundable_paise(payment, refunds) == 3500


def test_refundable_balance_is_zero_when_existing_refunds_consume_payment() -> None:
    payment = {"amount_paise": 10000, "refunded_amount_paise": 6000}
    refunds = [{"amount_paise": 4000, "status": "Processing"}]

    assert calculate_remaining_refundable_paise(payment, refunds) == 0


def test_webhook_signature_verification_accepts_only_matching_hmac() -> None:
    body = b'{"event":"refund.processed","synthetic":true}'
    webhook_key = "local-synthetic-webhook-secret"
    signature = hmac.new(webhook_key.encode(), body, hashlib.sha256).hexdigest()

    assert verify_webhook_signature(body=body, signature=signature, secret=webhook_key)
    assert not verify_webhook_signature(body=body, signature="invalid", secret=webhook_key)


@pytest.mark.asyncio
async def test_payment_verification_rejects_placeholder_signatures(monkeypatch) -> None:
    payment = {
        "id": "payment-test",
        "tenant_id": "tenant-test",
        "appointment_id": None,
        "razorpay_order_id": "order-test",
        "status": "created",
    }

    class PaymentCollection:
        async def find_one(self, _query):
            return payment

        async def update_one(self, _query, update):
            payment.update(update["$set"])

    class AppointmentCollection:
        async def find_one(self, _query):
            return None

    class Database:
        def __getitem__(self, name):
            return {
                "payments": PaymentCollection(),
                "appointments": AppointmentCollection(),
            }[name]

    async def get_principal(_request):
        return SimpleNamespace(tenant_id="tenant-test")

    async def no_pending_payment_expiry(*_args, **_kwargs):
        return None

    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "unit-test-key")
    monkeypatch.setattr(
        patient_routes,
        "get_settings",
        lambda: SimpleNamespace(
            mongodb_enabled=True,
            razorpay_key_secret="",
            environment="test",
        ),
    )
    monkeypatch.setattr(patient_routes, "get_principal", get_principal)
    monkeypatch.setattr(patient_routes, "expire_pending_payment", no_pending_payment_expiry)
    monkeypatch.setattr(patient_routes.mongo_database, "database", lambda: Database())
    monkeypatch.setattr(patient_routes, "get_razorpay_client", lambda: None)

    with pytest.raises(HTTPException) as invalid_signature:
        await patient_routes.verify_razorpay_payment(
            patient_routes.VerifyPaymentPayload(
                payment_id="payment-test",
                razorpay_order_id="order-test",
                razorpay_payment_id="pay-test",
                razorpay_signature="test_signature",
            ),
            request=None,
        )

    assert invalid_signature.value.status_code == 400
    assert payment["status"] == "failed"


@pytest.mark.asyncio
async def test_refund_approval_requires_finance_permission() -> None:
    support = Principal(
        user_id="support-agent",
        tenant_id="tenant-test",
        roles=frozenset({"support"}),
        permissions=frozenset({"support:agent"}),
    )
    with pytest.raises(HTTPException) as denied:
        await refund_approver(support)
    assert denied.value.status_code == 403

    finance = Principal(
        user_id="finance-approver",
        tenant_id="tenant-test",
        roles=frozenset({"finance"}),
        permissions=frozenset({"refund:read", "refund:approve"}),
    )
    assert await refund_approver(finance) is finance


def _webhook_request(body: bytes) -> Request:
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/patient/payments/webhook",
            "headers": [],
            "query_string": b"",
            "server": ("test", 443),
            "client": ("test", 10000),
            "scheme": "https",
        },
        receive,
    )


@pytest.mark.asyncio
async def test_refund_webhook_rejects_missing_secret_and_invalid_signature(monkeypatch) -> None:
    body = b'{"event":"refund.processed"}'
    monkeypatch.delenv("RAZORPAY_WEBHOOK_SECRET", raising=False)
    monkeypatch.setattr(
        patient_routes,
        "get_settings",
        lambda: SimpleNamespace(razorpay_webhook_secret="", mongodb_enabled=False),
    )
    with pytest.raises(HTTPException) as missing_secret:
        await patient_routes.razorpay_webhook(
            _webhook_request(body),
            x_razorpay_signature="invalid",
            x_razorpay_event_id="evt-test",
        )
    assert missing_secret.value.status_code == 503

    monkeypatch.setattr(
        patient_routes,
        "get_settings",
        lambda: SimpleNamespace(
            **{
                "razorpay_webhook_secret": "synthetic-webhook-secret",
                "mongodb_enabled": False,
            }
        ),
    )
    with pytest.raises(HTTPException) as invalid_signature:
        await patient_routes.razorpay_webhook(
            _webhook_request(body),
            x_razorpay_signature="invalid",
            x_razorpay_event_id="evt-test",
        )
    assert invalid_signature.value.status_code == 401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_refund_requests_are_tenant_scoped_idempotent_and_require_separate_approval(
    mongodb_test_database,
    monkeypatch,
) -> None:
    db = mongodb_test_database
    settings = get_settings()
    tenant_id = str(settings.default_tenant_id)
    patient_id = "synthetic-refund-patient"
    payment_id = "synthetic-refund-payment"
    appointment_id = "synthetic-refund-appointment"
    await_time = datetime.now(UTC) + timedelta(days=10)
    support_id = "synthetic-refund-support"
    finance_id = "synthetic-refund-finance"
    support_token = secrets.token_urlsafe(24)
    finance_token = secrets.token_urlsafe(24)
    now = datetime.now(UTC)

    # Checkpoint 7: refund requests require Finance department membership.
    finance_departments = {}
    for dept_tenant in (tenant_id, "synthetic-other-tenant"):
        await ensure_default_departments(db, dept_tenant)
        finance_departments[dept_tenant] = (
            await db["support_departments"].find_one({"tenant_id": dept_tenant, "key": "finance"})
        )["id"]

    await db["users"].insert_many([
        {
            "id": support_id,
            "tenant_id": tenant_id,
            "full_name": "Synthetic Refund Support",
            "email": f"{support_id}@teleconsult.local",
            "role": "support",
            "department_ids": [finance_departments[tenant_id]],
            "active": True,
            "must_change_password": False,
        },
        {
            "id": finance_id,
            "tenant_id": tenant_id,
            "full_name": "Synthetic Refund Finance",
            "email": f"{finance_id}@teleconsult.local",
            "role": "finance",
            "active": True,
            "must_change_password": False,
        },
        {
            "id": "synthetic-other-tenant-support",
            "tenant_id": "synthetic-other-tenant",
            "full_name": "Synthetic Other Tenant Support",
            "email": "other-support@teleconsult.local",
            "role": "support",
            "department_ids": [finance_departments["synthetic-other-tenant"]],
            "active": True,
            "must_change_password": False,
        },
    ])
    await db["user_sessions"].insert_many([
        {
            "id": f"refund-session-{support_id}",
            "tenant_id": tenant_id,
            "user_id": support_id,
            "token_hash": token_hash(support_token),
            "expires_at": now + timedelta(hours=1),
        },
        {
            "id": f"refund-session-{finance_id}",
            "tenant_id": tenant_id,
            "user_id": finance_id,
            "token_hash": token_hash(finance_token),
            "expires_at": now + timedelta(hours=1),
        },
        {
            "id": "refund-session-other-tenant-support",
            "tenant_id": "synthetic-other-tenant",
            "user_id": "synthetic-other-tenant-support",
            "token_hash": token_hash("synthetic-other-tenant-support-token"),
            "expires_at": now + timedelta(hours=1),
        },
    ])

    await db["appointments"].insert_one(
        {
            "id": appointment_id,
            "tenant_id": tenant_id,
            "patient_id": patient_id,
            "doctor_id": "synthetic-refund-doctor",
            "status": "confirmed",
            "starts_at": await_time.isoformat(),
            "ends_at": (await_time + timedelta(minutes=30)).isoformat(),
        }
    )
    await db["payments"].insert_one(
        {
            "id": payment_id,
            "tenant_id": tenant_id,
            "patient_id": patient_id,
            "appointment_id": appointment_id,
            "amount_paise": 10000,
            "currency": "INR",
            "status": "captured",
            "verified_at": datetime.now(UTC).isoformat(),
            "provider_transaction_id": "pay_test_synthetic_refund",
            "refunded_amount_paise": 0,
            "refund_reserved_paise": 0,
        }
    )
    before_request = await db["payments"].find_one({"tenant_id": tenant_id, "id": payment_id})
    assert before_request["status"] == "captured"
    assert before_request["refund_reserved_paise"] == 0

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as api:
        request_payload = {
            "reason": "Synthetic partial refund request",
            "amount_paise": 4000,
        }
        request_response = await api.post(
            f"/api/v1/support-dashboard/payments/{payment_id}/refund",
            json=request_payload,
            headers={
                "Idempotency-Key": "synthetic-refund-key-1",
                "Authorization": f"Bearer {support_token}",
            },
        )
        assert request_response.status_code == 202, request_response.text
        request_data = request_response.json()
        assert request_data["status"] == "Pending Approval"
        first_id = request_data["refund_id"]
        after_request = await db["payments"].find_one(
            {"tenant_id": tenant_id, "id": payment_id}
        )
        appointment_after_request = await db["appointments"].find_one(
            {"tenant_id": tenant_id, "id": appointment_id}
        )
        assert after_request["status"] == "captured"
        assert after_request["refund_reserved_paise"] == 4000
        assert after_request["refund_status"] == "Pending Approval"
        assert appointment_after_request["payment_status"] == "refund_pending_approval"

        duplicate_response = await api.post(
            f"/api/v1/support-dashboard/payments/{payment_id}/refund",
            json=request_payload,
            headers={
                "Idempotency-Key": "synthetic-refund-key-1",
                "Authorization": f"Bearer {support_token}",
            },
        )
        assert duplicate_response.status_code == 202
        assert duplicate_response.json()["refund_id"] == first_id

        list_response = await api.get(
            "/api/v1/support-dashboard/refunds",
            headers={"Authorization": f"Bearer {support_token}"},
        )
        assert list_response.status_code == 200
        assert any(item["id"] == first_id for item in list_response.json()["items"])

        cross_tenant_response = await api.post(
            f"/api/v1/support-dashboard/payments/{payment_id}/refund",
            json={"reason": "Cross-tenant API request"},
            headers={
                "Idempotency-Key": "synthetic-refund-cross-tenant",
                "Authorization": "Bearer synthetic-other-tenant-support-token",
            },
        )
        assert cross_tenant_response.status_code == 404

        support_decision = await api.post(
            f"/api/v1/support-dashboard/refunds/{first_id}/decision",
            json={"decision": "reject", "reason": "Ordinary agents cannot approve"},
            headers={"Authorization": f"Bearer {support_token}"},
        )
        assert support_decision.status_code == 403

    concurrent_results = await asyncio.gather(
        *(
            create_refund_request(
                db,
                mongo_database.client,
                tenant_id=tenant_id,
                payment_id=payment_id,
                requester_id=f"support-requester-{index}",
                requester_role="support",
                reason="Synthetic concurrent balance request",
                idempotency_key=f"synthetic-refund-key-{index}",
                amount_paise=6000,
            )
            for index in (2, 3)
        ),
        return_exceptions=True,
    )
    successful = [item for item in concurrent_results if not isinstance(item, Exception)]
    conflicts = [item for item in concurrent_results if isinstance(item, HTTPException)]
    assert len(successful) == 1
    assert len(conflicts) == 1
    assert conflicts[0].status_code == 409
    second = successful[0]
    assert second["amount_paise"] == 6000
    after_concurrent_requests = await db["payments"].find_one(
        {"tenant_id": tenant_id, "id": payment_id}
    )
    assert after_concurrent_requests["refund_reserved_paise"] == 10000
    assert after_concurrent_requests["status"] == "captured"
    with pytest.raises(HTTPException) as over_balance:
        await create_refund_request(
            db,
            mongo_database.client,
            tenant_id=tenant_id,
            payment_id=payment_id,
            requester_id="support-requester",
            requester_role="support",
            reason="Synthetic excess request",
            idempotency_key="synthetic-refund-key-3",
            amount_paise=1,
        )
    assert over_balance.value.status_code == 409

    with pytest.raises(HTTPException) as cross_tenant:
        await create_refund_request(
            db,
            mongo_database.client,
            tenant_id="synthetic-other-tenant",
            payment_id=payment_id,
            requester_id="support-requester",
            requester_role="support",
            reason="Cross-tenant request",
            idempotency_key="synthetic-refund-key-other",
        )
    assert cross_tenant.value.status_code == 404

    with pytest.raises(HTTPException) as self_approval:
        await decide_refund_request(
            db,
            mongo_database.client,
            tenant_id=tenant_id,
            refund_id=first_id,
            approver_id=support_id,
            approver_role="finance",
            decision="approve",
            reason="Cannot approve own request",
        )
    assert self_approval.value.status_code == 403

    async with AsyncClient(transport=transport, base_url="https://test") as api:
        rejection_response = await api.post(
            f"/api/v1/support-dashboard/refunds/{first_id}/decision",
            json={"decision": "reject", "reason": "Synthetic rejection for test"},
            headers={"Authorization": f"Bearer {finance_token}"},
        )
        assert rejection_response.status_code == 200
        assert rejection_response.json()["status"] == REJECTED
    payment_after_rejection = await db["payments"].find_one(
        {"tenant_id": tenant_id, "id": payment_id}
    )
    appointment_after_rejection = await db["appointments"].find_one(
        {"tenant_id": tenant_id, "id": appointment_id}
    )
    assert payment_after_rejection["refund_reserved_paise"] == 6000
    assert payment_after_rejection["refund_status"] == "Pending Approval"
    assert appointment_after_rejection["refund_status"] == "Pending Approval"

    monkeypatch.setattr(patient_routes, "get_razorpay_client", lambda: None)
    async with AsyncClient(transport=transport, base_url="https://test") as api:
        approval_response = await api.post(
            f"/api/v1/support-dashboard/refunds/{second['id']}/decision",
            json={
                "decision": "approve",
                "reason": "Synthetic approval; provider intentionally disabled",
            },
            headers={"Authorization": f"Bearer {finance_token}"},
        )
    assert approval_response.status_code == 503
    assert approval_response.json()["detail"] == "Razorpay credentials are not configured"
    failed = await db["refunds"].find_one({"tenant_id": tenant_id, "id": second["id"]})
    payment = await db["payments"].find_one({"tenant_id": tenant_id, "id": payment_id})
    appointment = await db["appointments"].find_one(
        {"tenant_id": tenant_id, "id": appointment_id}
    )
    assert failed["status"] == FAILED
    assert payment["status"] == "captured"
    assert payment["refund_reserved_paise"] == 0
    assert payment["refund_status"] == FAILED
    assert appointment["refund_status"] == FAILED

    timeout_request = await create_refund_request(
        db,
        mongo_database.client,
        tenant_id=tenant_id,
        payment_id=payment_id,
        requester_id=support_id,
        requester_role="support",
        reason="Synthetic refund retry after confirmed provider failure",
        idempotency_key="synthetic-refund-timeout",
        amount_paise=3000,
    )

    class TimeoutPayment:
        calls = 0

        def refund(self, *_args, **_kwargs):
            self.calls += 1
            raise TimeoutError("Synthetic ambiguous provider timeout")

    timeout_payment = TimeoutPayment()
    monkeypatch.setattr(
        patient_routes,
        "get_razorpay_client",
        lambda: SimpleNamespace(payment=timeout_payment),
    )
    with pytest.raises(HTTPException) as uncertain_submission:
        await decide_refund_request(
            db,
            mongo_database.client,
            tenant_id=tenant_id,
            refund_id=timeout_request["id"],
            approver_id=finance_id,
            approver_role="finance",
            decision="approve",
            reason="Synthetic provider submission timeout",
        )
    assert uncertain_submission.value.status_code == 502

    uncertain_refund = await db["refunds"].find_one(
        {"tenant_id": tenant_id, "id": timeout_request["id"]}
    )
    payment_after_timeout = await db["payments"].find_one(
        {"tenant_id": tenant_id, "id": payment_id}
    )
    assert uncertain_refund["status"] == "Processing"
    assert "uncertain" in uncertain_refund["provider_error"].lower()
    assert payment_after_timeout["status"] == "captured"
    assert payment_after_timeout["refund_reserved_paise"] == 3000

    retry_result = await decide_refund_request(
        db,
        mongo_database.client,
        tenant_id=tenant_id,
        refund_id=timeout_request["id"],
        approver_id=finance_id,
        approver_role="finance",
        decision="approve",
        reason="Retry after reconciliation",
    )
    assert retry_result["status"] == "Processing"
    assert timeout_payment.calls == 1

    await db["refunds"].delete_many({"tenant_id": tenant_id, "payment_id": payment_id})
    await db["payments"].delete_one({"tenant_id": tenant_id, "id": payment_id})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": appointment_id})
    await db["users"].delete_many(
        {
            "id": {
                "$in": [
                    support_id,
                    finance_id,
                    patient_id,
                    "synthetic-other-tenant-support",
                ]
            }
        }
    )
    await db["user_sessions"].delete_many(
        {
            "id": {
                "$in": [
                    f"refund-session-{support_id}",
                    f"refund-session-{finance_id}",
                    "refund-session-other-tenant-support",
                ]
            }
        }
    )
    await db["notifications"].delete_many(
        {"tenant_id": tenant_id, "patient_id": patient_id}
    )
    await db["audit_logs"].delete_many(
        {"tenant_id": tenant_id, "target_id": payment_id}
    )


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_patient_cancellation_keeps_slot_consistent_when_provider_is_unavailable(
    mongodb_test_database,
    monkeypatch,
) -> None:
    db = mongodb_test_database
    tenant_id = str(get_settings().default_tenant_id)
    patient_id = "synthetic-cancel-patient"
    appointment_id = "synthetic-cancel-appointment"
    payment_id = "synthetic-cancel-payment"
    slot_id = "synthetic-cancel-slot"
    token = secrets.token_urlsafe(24)
    starts_at = datetime.now(UTC) + timedelta(days=10)

    await db["users"].insert_one(
        {
            "id": patient_id,
            "tenant_id": tenant_id,
            "full_name": "Synthetic Cancellation Patient",
            "email": f"{patient_id}@teleconsult.local",
            "role": "patient",
            "active": True,
            "must_change_password": False,
        }
    )
    await db["user_sessions"].insert_one(
        {
            "id": f"session-{patient_id}",
            "tenant_id": tenant_id,
            "user_id": patient_id,
            "token_hash": token_hash(token),
            "expires_at": datetime.now(UTC) + timedelta(hours=1),
        }
    )
    await db["appointments"].insert_one(
        {
            "id": appointment_id,
            "tenant_id": tenant_id,
            "patient_id": patient_id,
            "doctor_id": "synthetic-cancel-doctor",
            "slot_id": slot_id,
            "status": "confirmed",
            "payment_status": "captured",
            "starts_at": starts_at.isoformat(),
            "ends_at": (starts_at + timedelta(minutes=30)).isoformat(),
        }
    )
    await db["doctor_availability"].insert_one(
        {
            "id": slot_id,
            "tenant_id": tenant_id,
            "doctor_id": "synthetic-cancel-doctor",
            "starts_at": starts_at.isoformat(),
            "ends_at": (starts_at + timedelta(minutes=30)).isoformat(),
            "status": "booked",
            "booked": True,
        }
    )
    await db["payments"].insert_one(
        {
            "id": payment_id,
            "tenant_id": tenant_id,
            "patient_id": patient_id,
            "appointment_id": appointment_id,
            "amount_paise": 10000,
            "currency": "INR",
            "status": "captured",
            "verified_at": datetime.now(UTC).isoformat(),
            "provider_transaction_id": "pay_test_synthetic_cancel",
            "refunded_amount_paise": 0,
            "refund_reserved_paise": 0,
        }
    )
    monkeypatch.setattr(patient_routes, "get_razorpay_client", lambda: None)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as api:
        response = await api.post(
            f"/patient/appointments/{appointment_id}/cancel",
            json={"reason": "Synthetic cancellation test"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert response.json()["payment_status"] == "refund_failed"
    appointment = await db["appointments"].find_one(
        {"tenant_id": tenant_id, "id": appointment_id}
    )
    payment = await db["payments"].find_one(
        {"tenant_id": tenant_id, "id": payment_id}
    )
    slot = await db["doctor_availability"].find_one(
        {"tenant_id": tenant_id, "id": slot_id}
    )
    assert appointment["status"] == "cancelled"
    assert payment["status"] == "captured"
    assert payment["refund_status"] == FAILED
    assert slot["status"] == "available"
    assert slot["booked"] is False

    await db["refunds"].delete_many({"tenant_id": tenant_id, "payment_id": payment_id})
    await db["payments"].delete_one({"tenant_id": tenant_id, "id": payment_id})
    await db["appointments"].delete_one({"tenant_id": tenant_id, "id": appointment_id})
    await db["doctor_availability"].delete_one({"tenant_id": tenant_id, "id": slot_id})
    await db["users"].delete_one({"tenant_id": tenant_id, "id": patient_id})
    await db["user_sessions"].delete_one({"tenant_id": tenant_id, "user_id": patient_id})
    await db["notifications"].delete_many({"tenant_id": tenant_id, "patient_id": patient_id})
    await db["audit_logs"].delete_many({"tenant_id": tenant_id, "target_id": payment_id})
    await db["appointment_events"].delete_many(
        {"tenant_id": tenant_id, "appointment_id": appointment_id}
    )

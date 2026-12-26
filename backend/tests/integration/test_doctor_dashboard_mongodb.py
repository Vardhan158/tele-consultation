"""Real MongoDB (pymongo.AsyncMongoClient) integration tests for aggregate-based dashboard & reports."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal
from teleconsult.kernel.authz.policy import Principal
from teleconsult.kernel.timezone import get_safe_timezone
from teleconsult.modules.consultation.doctor_routes import dashboard
from teleconsult.modules.tenancy.clinic_admin_routes import reports
from tests.conftest import TEST_ADMIN_ID, TEST_DOCTOR_ID, TEST_TENANT


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_doctor_dashboard_and_clinic_reports_aggregate_on_real_async_mongo(
    mongodb_test_database,
) -> None:
    db = mongodb_test_database
    tz_name = "Asia/Kolkata"
    tz = get_safe_timezone(tz_name)
    now_utc = datetime.now(UTC)
    now_local = now_utc.astimezone(tz)
    today_date = now_local.date()

    await db["doctors"].update_one(
        {"tenant_id": TEST_TENANT, "id": TEST_DOCTOR_ID},
        {"$set": {"user_id": TEST_DOCTOR_ID, "timezone": tz_name, "full_name": "Dr. Ananya Hegde"}},
    )
    await db["clinic_settings"].update_one(
        {"tenant_id": TEST_TENANT},
        {"$set": {"timezone": tz_name}},
    )

    today_future_local = datetime(today_date.year, today_date.month, today_date.day, 23, 30, 0, tzinfo=tz)
    if today_future_local.astimezone(UTC) <= now_utc:
        today_future_local = now_local
    tomorrow_utc = now_utc + timedelta(days=2)
    past_utc = now_utc - timedelta(days=3)

    await db["appointments"].insert_many([
        {
            "id": "dash-apt-today",
            "tenant_id": TEST_TENANT,
            "doctor_id": TEST_DOCTOR_ID,
            "patient_id": "pat-1",
            "starts_at": today_future_local.isoformat(),
            "duration_minutes": 30,
            "status": "confirmed",
            "payment_status": "captured",
        },
        {
            "id": "dash-apt-future",
            "tenant_id": TEST_TENANT,
            "doctor_id": TEST_DOCTOR_ID,
            "patient_id": "pat-2",
            "starts_at": tomorrow_utc.isoformat(),
            "ends_at": (tomorrow_utc + timedelta(minutes=30)).isoformat(),
            "status": "confirmed",
            "payment_status": "captured",
        },
        {
            "id": "dash-apt-completed",
            "tenant_id": TEST_TENANT,
            "doctor_id": TEST_DOCTOR_ID,
            "patient_id": "pat-3",
            "starts_at": past_utc.isoformat(),
            "ends_at": (past_utc + timedelta(minutes=30)).isoformat(),
            "status": "completed",
            "payment_status": "captured",
            "patient_rating": 5,
        },
        {
            "id": "dash-apt-expired-ci",
            "tenant_id": TEST_TENANT,
            "doctor_id": TEST_DOCTOR_ID,
            "patient_id": "pat-4",
            "starts_at": (past_utc - timedelta(hours=2)).isoformat(),
            "ends_at": (past_utc - timedelta(hours=1, minutes=30)).isoformat(),
            "status": "checked_in",
            "payment_status": "captured",
        },
    ])
    await db["clinical_notes"].insert_one({
        "id": "dash-note-draft",
        "tenant_id": TEST_TENANT,
        "doctor_id": TEST_DOCTOR_ID,
        "author_id": TEST_DOCTOR_ID,
        "appointment_id": "dash-apt-completed",
        "status": "draft",
    })

    principal = Principal(
        user_id=TEST_DOCTOR_ID,
        tenant_id=TEST_TENANT,
        roles=frozenset({"doctor"}),
        permissions=frozenset({"doctor:appointment:read", "doctor:appointment:write"}),
    )
    res = await dashboard(principal=principal)
    assert res["completed"] == 1
    assert res["today"] == 1
    assert res["upcoming"] == (2 if (today_future_local.astimezone(UTC) + timedelta(minutes=30)) > now_utc else 1)
    assert res["expired_checked_in_count"] == 1
    assert res["pending_notes"] == 1
    assert res["doctor_name"] == "Dr. Ananya Hegde"
    assert res["timezone"] == tz_name
    assert res["avg_rating"] == 5.0
    assert res["ratings_count"] == 1

    admin_principal = MongoPrincipal(
        user_id=TEST_ADMIN_ID,
        tenant_id=TEST_TENANT,
        role="clinic_admin",
    )
    report = await reports(principal=admin_principal)
    assert report["total"] == 4
    assert report["by_status"]["confirmed"] == 2
    assert report["by_status"]["completed"] == 1
    assert report["by_status"]["checked_in"] == 1
    assert len(report["doctor_utilization"]) == 1
    assert report["doctor_utilization"][0]["appointments"] == 4
    assert report["doctor_utilization"][0]["completed"] == 1

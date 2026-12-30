"""Unit tests for Platform Admin Services & Fees rules, validation, conflict prevention, and effective date filtering."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException

from teleconsult.kernel.authz.policy import Principal
from teleconsult.modules.admin import routes as admin_routes
from teleconsult.modules.patient_portal import routes as patient_routes


class ServiceFakeDb:
    def __init__(self):
        self.services: list[dict[str, Any]] = []

    def __getitem__(self, name: str):
        if name == "services":
            return self
        return self

    async def find_one(self, query: dict) -> dict[str, Any] | None:
        for s in self.services:
            if query.get("tenant_id") and s.get("tenant_id") != query["tenant_id"]:
                continue
            if "$ne" in query.get("id", {}) and s.get("id") == query["id"]["$ne"]:
                continue
            if query.get("active") is True and s.get("active") is not True:
                continue
            if query.get("effective_date") and s.get("effective_date") != query["effective_date"]:
                continue
            if "$in" in query.get("assigned_doctors", {}):
                target_docs = set(query["assigned_doctors"]["$in"])
                srv_docs = set(s.get("assigned_doctors", []))
                if not (target_docs & srv_docs):
                    continue
            if "$in" in query.get("appointment_types", {}):
                target_types = set(query["appointment_types"]["$in"])
                srv_types = set(s.get("appointment_types", []))
                if not (target_types & srv_types):
                    continue
            return s
        return None

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        new_data = update.get("$set", {})
        for idx, s in enumerate(self.services):
            if s.get("id") == query.get("id"):
                self.services[idx].update(new_data)
                return
        self.services.append(new_data)

    async def insert_one(self, doc: dict):
        return type("Result", (), {"inserted_id": doc.get("id")})()

    def find(self, query: dict):
        matched = []
        for s in self.services:
            if query.get("tenant_id") and s.get("tenant_id") != query["tenant_id"]:
                continue
            if query.get("active") is True and s.get("active") is not True:
                continue
            matched.append(s)

        class Cursor:
            def __init__(self, data):
                self.data = data

            async def to_list(self, limit: int = 200):
                return self.data[:limit]

        return Cursor(matched)


@pytest.mark.asyncio
async def test_save_service_validations_and_conflict_prevention(monkeypatch):
    async def mock_verify(req):
        return Principal(user_id="admin-1", tenant_id="00000000-0000-0000-0000-000000000001", roles=frozenset({"clinic_admin"}), permissions=frozenset({"clinic:admin"}))

    fake_db = ServiceFakeDb()
    monkeypatch.setattr(admin_routes, "mongo_database", type("MDB", (), {"enabled": True, "database": lambda *args, **kwargs: fake_db})())
    monkeypatch.setattr(admin_routes, "_verify_admin", mock_verify)

    # 1. Reject empty service name
    with pytest.raises(HTTPException) as exc1:
        await admin_routes.save_service(
            admin_routes.ServiceSavePayload(
                name="  ",
                specialty="Cardiology",
                duration_minutes=30,
                base_fee=500,
                platform_fee=50,
                assigned_doctors=["doc-1"],
                appointment_types=["Initial Consultation"],
            ),
            request=None,  # type: ignore
        )
    assert exc1.value.status_code == 422

    # 2. Reject negative fees via Pydantic or FastAPI validation
    with pytest.raises((HTTPException, Exception)):
        await admin_routes.save_service(
            admin_routes.ServiceSavePayload(
                name="Cardiology Consult",
                specialty="Cardiology",
                duration_minutes=30,
                base_fee=-100,
                platform_fee=50,
                assigned_doctors=["doc-1"],
                appointment_types=["Initial Consultation"],
            ),
            request=None,  # type: ignore
        )

    # 3. Reject invalid currency
    with pytest.raises(HTTPException) as exc3:
        await admin_routes.save_service(
            admin_routes.ServiceSavePayload(
                name="Cardiology Consult",
                specialty="Cardiology",
                duration_minutes=30,
                currency="USD",
                base_fee=500,
                platform_fee=50,
                assigned_doctors=["doc-1"],
                appointment_types=["Initial Consultation"],
            ),
            request=None,  # type: ignore
        )
    assert exc3.value.status_code == 422

    # 4. Save initial active service
    res1 = await admin_routes.save_service(
        admin_routes.ServiceSavePayload(
            id="srv-cardio-1",
            name="Cardiology Consult",
            specialty="Cardiology",
            duration_minutes=30,
            base_fee=1000,
            platform_fee=100,
            active=True,
            effective_date="2026-01-01",
            assigned_doctors=["doc-cardio-1"],
            appointment_types=["Initial Consultation"],
        ),
        request=None,  # type: ignore
    )
    assert res1["id"] == "srv-cardio-1"

    # 5. Prevent duplicate / conflicting service for same doctor and appointment type on same date
    with pytest.raises(HTTPException) as exc_conflict:
        await admin_routes.save_service(
            admin_routes.ServiceSavePayload(
                id="srv-cardio-dup",
                name="Duplicate Cardiology Consult",
                specialty="Cardiology",
                duration_minutes=30,
                base_fee=1200,
                platform_fee=100,
                active=True,
                effective_date="2026-01-01",
                assigned_doctors=["doc-cardio-1"],
                appointment_types=["Initial Consultation"],
            ),
            request=None,  # type: ignore
        )
    assert exc_conflict.value.status_code == 400
    assert "Conflicting active service" in exc_conflict.value.detail


@pytest.mark.asyncio
async def test_future_effective_and_inactive_services_filtered_from_patient_bookings(monkeypatch):
    today_str = datetime.now(UTC).strftime("%Y-%m-%d")
    future_str = (datetime.now(UTC) + timedelta(days=30)).strftime("%Y-%m-%d")

    fake_db = ServiceFakeDb()
    fake_db.services = [
        # Active & Effective today
        {
            "id": "srv-active-today",
            "name": "General Consult",
            "active": True,
            "effective_date": today_str,
            "base_fee": 500,
            "platform_fee": 50,
            "tenant_id": "00000000-0000-0000-0000-000000000001",
        },
        # Inactive
        {
            "id": "srv-inactive",
            "name": "Old Consult",
            "active": False,
            "effective_date": "2025-01-01",
            "base_fee": 300,
            "platform_fee": 30,
            "tenant_id": "00000000-0000-0000-0000-000000000001",
        },
        # Future effective (Unavailable for booking today)
        {
            "id": "srv-future-price",
            "name": "Future Revised Consult",
            "active": True,
            "effective_date": future_str,
            "base_fee": 1500,
            "platform_fee": 150,
            "tenant_id": "00000000-0000-0000-0000-000000000001",
        },
    ]

    active_cached = await patient_routes._get_cached_active_services(fake_db, "00000000-0000-0000-0000-000000000001")
    active_ids = [s["id"] for s in active_cached]

    assert "srv-active-today" in active_ids
    assert "srv-inactive" not in active_ids
    assert "srv-future-price" not in active_ids

from datetime import UTC, datetime, timedelta
import pytest
from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal
from teleconsult.modules.admin.routes import get_reports


class MockMongoCollection:
    def __init__(self, data=None):
        self._data = data or []

    async def count_documents(self, query):
        count = 0
        for doc in self._data:
            match = True
            for k, v in query.items():
                if isinstance(v, dict) and "$in" in v:
                    if doc.get(k) not in v["$in"]:
                        match = False
                        break
                elif doc.get(k) != v:
                    match = False
                    break
            if match:
                count += 1
        return count

    def find(self, query):
        filtered = []
        for doc in self._data:
            match = True
            for k, v in query.items():
                if isinstance(v, dict) and "$in" in v:
                    if doc.get(k) not in v["$in"]:
                        match = False
                        break
                elif doc.get(k) != v:
                    match = False
                    break
            if match:
                filtered.append(doc)

        class Cursor:
            def __init__(self, items):
                self.items = items

            def sort(self, key, order):
                return self

            def limit(self, lim):
                return self

            async def to_list(self, limit):
                return self.items[:limit]

            def __aiter__(self):
                self._iter = iter(self.items)
                return self

            async def __anext__(self):
                try:
                    return next(self._iter)
                except StopIteration:
                    raise StopAsyncIteration

        return Cursor(filtered)


class MockDatabase:
    def __init__(self, collections=None):
        self._collections = collections or {}

    def __getitem__(self, name):
        if name not in self._collections:
            self._collections[name] = MockMongoCollection()
        return self._collections[name]


class MockRequest:
    def __init__(self):
        self.cookies = {"teleconsult_session": "test_session"}


@pytest.mark.asyncio
async def test_operational_analytics_filtering_and_net_revenue(monkeypatch):
    tenant_id = get_settings().default_tenant_id
    admin_id = "admin-user"
    now = datetime.now(UTC)

    doctors_col = MockMongoCollection([
        {"id": "doc-1", "tenant_id": tenant_id, "specialty": "Dermatology"},
        {"id": "doc-2", "tenant_id": tenant_id, "specialty": "Cardiology"},
    ])

    # 2 appointments in the last 7 days
    appointments_col = MockMongoCollection([
        {
            "id": "apt-1",
            "tenant_id": tenant_id,
            "doctor_id": "doc-1",
            "starts_at": (now - timedelta(days=2)).isoformat(),
            "ends_at": (now - timedelta(days=2) + timedelta(minutes=45)).isoformat(),
            "status": "completed",
            "total_payable_paise": 50000,
        },
        {
            "id": "apt-2",
            "tenant_id": tenant_id,
            "doctor_id": "doc-2",
            "starts_at": (now - timedelta(days=5)).isoformat(),
            "ends_at": (now - timedelta(days=5) + timedelta(minutes=30)).isoformat(),
            "status": "confirmed",
            "total_payable_paise": 40000,
        },
    ])

    # 2 captured payments (₹500 + ₹400 = ₹900) & 1 refund (₹400) -> Net Revenue = ₹500
    payments_col = MockMongoCollection([
        {"id": "pay-1", "tenant_id": tenant_id, "appointment_id": "apt-1", "amount_paise": 50000, "status": "captured", "created_at": (now - timedelta(days=2)).isoformat()},
        {"id": "pay-2", "tenant_id": tenant_id, "appointment_id": "apt-2", "amount_paise": 40000, "status": "captured", "created_at": (now - timedelta(days=5)).isoformat()},
        {"id": "pay-3", "tenant_id": tenant_id, "appointment_id": "apt-2", "amount_paise": 40000, "status": "refunded", "refunded_at": (now - timedelta(days=1)).isoformat()},
    ])

    db = MockDatabase({
        "doctors": doctors_col,
        "appointments": appointments_col,
        "payments": payments_col,
        "doctor_availability": MockMongoCollection([{"id": "slot-1"}]),
    })

    import teleconsult.kernel.mongodb.client as mongo_client
    import teleconsult.modules.admin.routes as admin_routes_mod

    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: db)

    async def mock_verify_admin(request):
        return Principal(
            user_id=admin_id,
            tenant_id=tenant_id,
            roles=frozenset({"clinic_admin"}),
            permissions=frozenset({"clinic:admin"}),
        )

    monkeypatch.setattr(admin_routes_mod, "_verify_admin", mock_verify_admin)

    req = MockRequest()
    res = await get_reports(request=req, time_range="7d", session=None)

    assert res["summary"]["total_consultations"] == 2
    assert res["summary"]["completed_consultations"] == 1
    assert res["summary"]["completion_rate"] == "50.0%"
    assert res["summary"]["net_revenue"] == 500.0
    assert res["summary"]["patient_satisfaction"] == "No ratings yet"
    assert res["summary"]["patient_ratings_count"] == 0
    assert len(res["by_specialty"]) > 0
    assert sum(item["revenue"] for item in res["by_specialty"]) == 500.0
    assert sum(item["revenue"] for item in res["monthly_revenue"]) == 500.0


@pytest.mark.asyncio
async def test_overview_and_reports_discrepancy_resolution_and_date_filters(monkeypatch):
    """Verify ₹2,200 vs ₹1,650 and 1 completed vs 100% completion discrepancies are resolved across all date filters."""
    from teleconsult.modules.admin.routes import get_overview

    tenant_id = get_settings().default_tenant_id
    now = datetime.now(UTC)

    doctors_col = MockMongoCollection([
        {"id": "doc-cardio", "tenant_id": tenant_id, "specialty": "Cardiology", "approval_status": "approved", "active": True},
        {"id": "doc-derm", "tenant_id": tenant_id, "specialty": "Dermatology", "approval_status": "approved", "active": True},
    ])

    # Exact ₹2,200 / 1 completed visit scenario within 30d:
    # 1. apt-1 (2d ago): completed, ₹550 captured
    # 2. apt-2 (5d ago): confirmed, ₹550 captured
    # 3. apt-3 (10d ago): confirmed, ₹550 captured
    # 4. apt-4 (scheduled tomorrow, booked & paid today): confirmed, ₹550 captured
    # Plus 1 in-place refunded appointment (cancelled + refunded): must yield ₹0 (no double-subtraction!)
    # Plus 1 older appointment (45d ago): completed, ₹550 captured -> only in 90d & all (and ytd if same year)
    # Plus 1 no_show (4d ago): no_show, ₹0
    appointments_col = MockMongoCollection([
        {
            "id": "apt-1",
            "tenant_id": tenant_id,
            "doctor_id": "doc-cardio",
            "starts_at": (now - timedelta(days=2)).isoformat(),
            "ends_at": (now - timedelta(days=2) + timedelta(minutes=30)).isoformat(),
            "status": "completed",
            "created_at": (now - timedelta(days=3)).isoformat(),
        },
        {
            "id": "apt-2",
            "tenant_id": tenant_id,
            "doctor_id": "doc-cardio",
            "starts_at": (now - timedelta(days=5)).isoformat(),
            "ends_at": (now - timedelta(days=5) + timedelta(minutes=30)).isoformat(),
            "status": "confirmed",
            "created_at": (now - timedelta(days=6)).isoformat(),
        },
        {
            "id": "apt-3",
            "tenant_id": tenant_id,
            "doctor_id": "doc-derm",
            "starts_at": (now - timedelta(days=10)).isoformat(),
            "ends_at": (now - timedelta(days=10) + timedelta(minutes=30)).isoformat(),
            "status": "confirmed",
            "created_at": (now - timedelta(days=11)).isoformat(),
        },
        {
            "id": "apt-4-future",
            "tenant_id": tenant_id,
            "doctor_id": "doc-derm",
            "starts_at": (now + timedelta(days=1)).isoformat(),
            "ends_at": (now + timedelta(days=1, minutes=30)).isoformat(),
            "status": "confirmed",
            "created_at": now.isoformat(),
        },
        {
            "id": "apt-5-refunded",
            "tenant_id": tenant_id,
            "doctor_id": "doc-cardio",
            "starts_at": (now - timedelta(days=3)).isoformat(),
            "ends_at": (now - timedelta(days=3) + timedelta(minutes=30)).isoformat(),
            "status": "cancelled",
            "payment_status": "refunded",
            "total_payable_paise": 55000,
            "created_at": (now - timedelta(days=4)).isoformat(),
        },
        {
            "id": "apt-6-noshow",
            "tenant_id": tenant_id,
            "doctor_id": "doc-derm",
            "starts_at": (now - timedelta(days=4)).isoformat(),
            "ends_at": (now - timedelta(days=4) + timedelta(minutes=30)).isoformat(),
            "status": "no_show",
            "created_at": (now - timedelta(days=4)).isoformat(),
        },
        {
            "id": "apt-7-old",
            "tenant_id": tenant_id,
            "doctor_id": "doc-cardio",
            "starts_at": (now - timedelta(days=45)).isoformat(),
            "ends_at": (now - timedelta(days=45) + timedelta(minutes=40)).isoformat(),
            "status": "completed",
            "created_at": (now - timedelta(days=46)).isoformat(),
        },
    ])

    payments_col = MockMongoCollection([
        {"id": "pay-1", "tenant_id": tenant_id, "appointment_id": "apt-1", "amount_paise": 55000, "status": "captured", "created_at": (now - timedelta(days=3)).isoformat()},
        {"id": "pay-2", "tenant_id": tenant_id, "appointment_id": "apt-2", "amount_paise": 55000, "status": "captured", "created_at": (now - timedelta(days=6)).isoformat()},
        {"id": "pay-3", "tenant_id": tenant_id, "appointment_id": "apt-3", "amount_paise": 55000, "status": "captured", "created_at": (now - timedelta(days=11)).isoformat()},
        {"id": "pay-4", "tenant_id": tenant_id, "appointment_id": "apt-4-future", "amount_paise": 55000, "status": "captured", "created_at": now.isoformat()},
        # Single in-place refunded payment (status updated from captured -> refunded)
        {"id": "pay-5", "tenant_id": tenant_id, "appointment_id": "apt-5-refunded", "amount_paise": 55000, "status": "refunded", "created_at": (now - timedelta(days=4)).isoformat(), "refunded_at": (now - timedelta(days=3)).isoformat()},
        {"id": "pay-7", "tenant_id": tenant_id, "appointment_id": "apt-7-old", "amount_paise": 55000, "status": "captured", "created_at": (now - timedelta(days=46)).isoformat()},
    ])

    # Slots across ranges + 1 blocked slot that should be excluded from capacity
    slots_col = MockMongoCollection([
        {"id": "s1", "tenant_id": tenant_id, "doctor_id": "doc-cardio", "starts_at": (now - timedelta(days=2)).isoformat(), "status": "booked"},
        {"id": "s2", "tenant_id": tenant_id, "doctor_id": "doc-cardio", "starts_at": (now - timedelta(days=5)).isoformat(), "status": "booked"},
        {"id": "s3", "tenant_id": tenant_id, "doctor_id": "doc-derm", "starts_at": (now - timedelta(days=10)).isoformat(), "status": "booked"},
        {"id": "s4", "tenant_id": tenant_id, "doctor_id": "doc-derm", "starts_at": (now + timedelta(days=1)).isoformat(), "status": "booked"},
        {"id": "s5", "tenant_id": tenant_id, "doctor_id": "doc-cardio", "starts_at": (now - timedelta(days=1)).isoformat(), "status": "available"},
        {"id": "s6", "tenant_id": tenant_id, "doctor_id": "doc-cardio", "starts_at": (now - timedelta(days=20)).isoformat(), "status": "available"},
        {"id": "s7-blocked", "tenant_id": tenant_id, "doctor_id": "doc-cardio", "starts_at": (now - timedelta(days=2)).isoformat(), "status": "blocked"},
        {"id": "s8-old", "tenant_id": tenant_id, "doctor_id": "doc-cardio", "starts_at": (now - timedelta(days=45)).isoformat(), "status": "booked"},
    ])

    db = MockDatabase({
        "doctors": doctors_col,
        "appointments": appointments_col,
        "payments": payments_col,
        "doctor_availability": slots_col,
        "audit_logs": MockMongoCollection([]),
        "support_tickets": MockMongoCollection([]),
    })

    import teleconsult.kernel.mongodb.client as mongo_client
    import teleconsult.modules.admin.routes as admin_routes_mod

    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: db)

    async def mock_verify_admin(request):
        return Principal(
            user_id="admin-user",
            tenant_id=tenant_id,
            roles=frozenset({"clinic_admin"}),
            permissions=frozenset({"clinic:admin"}),
        )

    monkeypatch.setattr(admin_routes_mod, "_verify_admin", mock_verify_admin)
    req = MockRequest()

    # Check 30d: includes apt-1, apt-2, apt-3, apt-4-future, apt-5-refunded, apt-6-noshow (6 appointments)
    # Paid: apt-1, apt-2, apt-3, apt-4-future = 4 × ₹550 = ₹2,200.0 (apt-5 refunded in-place = ₹0)
    # Completed: ONLY apt-1 (1 / 6 = 16.7%)
    ov_30 = await get_overview(request=req, time_range="30d", session=None)
    rp_30 = await get_reports(request=req, time_range="30d", session=None)

    assert ov_30["kpis"]["total_revenue"] == 2200.0
    assert rp_30["summary"]["net_revenue"] == 2200.0
    assert ov_30["kpis"]["completed_consultations"] == 1
    assert rp_30["summary"]["completed_consultations"] == 1
    assert ov_30["kpis"]["total_appointments"] == rp_30["summary"]["total_consultations"] == 6
    assert rp_30["summary"]["completion_rate"] == "16.7%"
    assert rp_30["summary"]["cancellation_rate"] == "16.7%"
    assert rp_30["summary"]["no_show_rate"] == "16.7%"
    # Booked active in 30d: apt-1, apt-2, apt-3, apt-4-future = 4; eligible slots in 30d: s1..s6 = 6 -> 4/6 = 66.7%
    assert rp_30["summary"]["doctor_utilization_rate"] == "66.7%"
    assert rp_30["summary"]["avg_consultation_duration"] == "30 mins"
    assert rp_30["summary"]["patient_satisfaction"] == "No ratings yet"
    assert sum(item["revenue"] for item in rp_30["by_specialty"]) == 2200.0
    assert sum(item["revenue"] for item in rp_30["monthly_revenue"]) == 2200.0

    # Check 7d: excludes apt-3 (10d ago) & apt-7-old (45d ago) -> apt-1, apt-2, apt-4-future = 3 × ₹550 = ₹1,650.0
    ov_7 = await get_overview(request=req, time_range="7d", session=None)
    rp_7 = await get_reports(request=req, time_range="7d", session=None)
    assert ov_7["kpis"]["total_revenue"] == rp_7["summary"]["net_revenue"] == 1650.0
    assert rp_7["summary"]["total_consultations"] == 5
    assert rp_7["summary"]["completion_rate"] == "20.0%"  # 1 / 5

    # Check 90d & all: includes apt-7-old too -> 5 × ₹550 = ₹2,750.0, completed = 2 / 7 = 28.6%
    ov_90 = await get_overview(request=req, time_range="90d", session=None)
    rp_90 = await get_reports(request=req, time_range="90d", session=None)
    ov_all = await get_overview(request=req, time_range="all", session=None)
    rp_all = await get_reports(request=req, time_range="all", session=None)

    assert ov_90["kpis"]["total_revenue"] == rp_90["summary"]["net_revenue"] == 2750.0
    assert ov_all["kpis"]["total_revenue"] == rp_all["summary"]["net_revenue"] == 2750.0
    assert rp_all["summary"]["completed_consultations"] == 2
    assert rp_all["summary"]["completion_rate"] == "28.6%"
    assert rp_all["summary"]["avg_consultation_duration"] == "35 mins"  # (30 + 40) / 2

    # Check ytd: includes records from Jan 1 of current year
    rp_ytd = await get_reports(request=req, time_range="ytd", session=None)
    assert rp_ytd["time_range"] == "ytd"
    assert rp_ytd["summary"]["net_revenue"] == sum(item["revenue"] for item in rp_ytd["by_specialty"])

    # Now add real patient ratings and verify dynamic patient_satisfaction calculation
    db["consultation_feedback"]._data.extend([
        {"id": "fb-1", "tenant_id": tenant_id, "appointment_id": "apt-1", "rating": 4.0, "created_at": (now - timedelta(days=2)).isoformat()},
        {"id": "fb-2", "tenant_id": tenant_id, "appointment_id": "apt-2", "rating": 5.0, "created_at": (now - timedelta(days=5)).isoformat()},
        {"id": "fb-old", "tenant_id": tenant_id, "appointment_id": "apt-7-old", "rating": 2.0, "created_at": (now - timedelta(days=45)).isoformat()},
    ])

    rp_30_rated = await get_reports(request=req, time_range="30d", session=None)
    assert rp_30_rated["summary"]["patient_ratings_count"] == 2
    assert rp_30_rated["summary"]["patient_satisfaction_score"] == 4.5
    assert rp_30_rated["summary"]["patient_satisfaction"] == "4.5 ⭐"

    rp_90_rated = await get_reports(request=req, time_range="90d", session=None)
    assert rp_90_rated["summary"]["patient_ratings_count"] == 3
    assert rp_90_rated["summary"]["patient_satisfaction_score"] == 3.7  # (4+5+2)/3 = 3.666 -> 3.7
    assert rp_90_rated["summary"]["patient_satisfaction"] == "3.7 ⭐"


@pytest.mark.asyncio
async def test_admin_overview_and_reports_http_isolated_in_memory(monkeypatch):
    """Verify HTTP routes /admin/overview and /admin/reports against an isolated InMemoryDatabase."""
    from httpx import ASGITransport, AsyncClient
    from teleconsult.kernel.mongodb.in_memory import InMemoryDatabase
    from teleconsult.main import create_app

    tenant_id = get_settings().default_tenant_id
    now = datetime.now(UTC)
    iso_db = InMemoryDatabase()

    await iso_db["doctors"].insert_one({
        "id": "doc-iso-1",
        "user_id": "doc-iso-1",
        "tenant_id": tenant_id,
        "full_name": "Dr. Isolated Test",
        "specialty": "General Medicine",
        "approval_status": "approved",
        "active": True,
    })

    # 4 paid appointments at ₹550 = ₹2,200 (1 completed + 3 confirmed, one scheduled tomorrow)
    for idx, (delta_days, status_val) in enumerate([
        (-2, "completed"),
        (-4, "confirmed"),
        (-8, "confirmed"),
        (1, "confirmed"),
    ]):
        apt_id = f"apt-iso-{idx}"
        await iso_db["appointments"].insert_one({
            "id": apt_id,
            "tenant_id": tenant_id,
            "doctor_id": "doc-iso-1",
            "starts_at": (now + timedelta(days=delta_days)).isoformat(),
            "ends_at": (now + timedelta(days=delta_days, minutes=30)).isoformat(),
            "status": status_val,
            "created_at": now.isoformat() if delta_days > 0 else (now + timedelta(days=delta_days - 1)).isoformat(),
        })
        await iso_db["payments"].insert_one({
            "id": f"pay-iso-{idx}",
            "tenant_id": tenant_id,
            "appointment_id": apt_id,
            "doctor_id": "doc-iso-1",
            "amount_paise": 55000,
            "status": "captured",
            "created_at": now.isoformat() if delta_days > 0 else (now + timedelta(days=delta_days - 1)).isoformat(),
        })

    # Add 1 refunded booking (in-place update to refunded) -> net ₹0 contribution
    await iso_db["appointments"].insert_one({
        "id": "apt-iso-refund",
        "tenant_id": tenant_id,
        "doctor_id": "doc-iso-1",
        "starts_at": (now - timedelta(days=1)).isoformat(),
        "ends_at": (now - timedelta(days=1) + timedelta(minutes=30)).isoformat(),
        "status": "cancelled",
        "payment_status": "refunded",
        "created_at": (now - timedelta(days=2)).isoformat(),
    })
    await iso_db["payments"].insert_one({
        "id": "pay-iso-refund",
        "tenant_id": tenant_id,
        "appointment_id": "apt-iso-refund",
        "doctor_id": "doc-iso-1",
        "amount_paise": 55000,
        "status": "refunded",
        "created_at": (now - timedelta(days=2)).isoformat(),
        "refunded_at": (now - timedelta(days=1)).isoformat(),
    })

    import teleconsult.kernel.mongodb.client as mongo_client

    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: iso_db)

    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = {"X-Dev-Admin-Id": "admin-iso", "X-Dev-Tenant-Id": tenant_id}

        ov_res = await client.get("/admin/overview?time_range=30d", headers=headers)
        assert ov_res.status_code == 200, ov_res.text
        ov_kpis = ov_res.json()["kpis"]

        rp_res = await client.get("/admin/reports?time_range=30d", headers=headers)
        assert rp_res.status_code == 200, rp_res.text
        rp_data = rp_res.json()

        assert ov_kpis["total_revenue"] == rp_data["summary"]["net_revenue"] == 2200.0
        assert ov_kpis["completed_consultations"] == rp_data["summary"]["completed_consultations"] == 1
        assert ov_kpis["total_appointments"] == rp_data["summary"]["total_consultations"] == 5
        assert ov_kpis["completion_rate"] == rp_data["summary"]["completion_rate"] == "20.0%"
        assert rp_data["summary"]["cancellation_rate"] == "20.0%"
        assert rp_data["summary"]["patient_satisfaction"] == "No ratings yet"

        # Invalid range returns 422
        bad_res = await client.get("/admin/reports?time_range=invalid", headers=headers)
        assert bad_res.status_code == 422

        # All valid date filters return 200 and reconciled specialty/monthly sums
        for tr in ("7d", "30d", "90d", "ytd", "all"):
            tr_res = await client.get(f"/admin/reports?time_range={tr}", headers=headers)
            assert tr_res.status_code == 200, tr_res.text
            payload = tr_res.json()
            assert payload["time_range"] == tr
            assert payload["summary"]["net_revenue"] == round(
                sum(s["revenue"] for s in payload["by_specialty"]), 2
            )
            assert payload["summary"]["net_revenue"] == round(
                sum(m["revenue"] for m in payload["monthly_revenue"]), 2
            )


@pytest.mark.asyncio
async def test_four_module_reconciliation_appointments_payments_and_550_variance(monkeypatch):
    """Verify Overview, Reports, Appointments, and Payments reconcile ₹2,200 vs ₹1,650 (+₹550) in isolated DB."""
    from httpx import ASGITransport, AsyncClient
    from teleconsult.kernel.mongodb.in_memory import InMemoryDatabase
    from teleconsult.main import create_app
    import teleconsult.kernel.mongodb.client as mongo_client

    tenant_id = get_settings().default_tenant_id
    now = datetime.now(UTC)
    iso_db = InMemoryDatabase()

    await iso_db["doctors"].insert_one({
        "id": "doc-rec-1",
        "user_id": "doc-rec-1",
        "tenant_id": tenant_id,
        "full_name": "Dr. Rekha Rao",
        "specialty": "Cardiology",
        "approval_status": "approved",
        "active": True,
    })
    await iso_db["patients"].insert_one({
        "id": "pat-rec-1",
        "user_id": "pat-rec-1",
        "tenant_id": tenant_id,
        "full_name": "Aarav Sharma",
    })

    # 3 completed visits at ₹550 within 30d = ₹1,650.00
    for i, d_days in enumerate([-2, -5, -12], start=1):
        aid = f"apt-comp-{i}"
        await iso_db["appointments"].insert_one({
            "id": aid,
            "tenant_id": tenant_id,
            "doctor_id": "doc-rec-1",
            "patient_id": "pat-rec-1",
            "starts_at": (now + timedelta(days=d_days)).isoformat(),
            "ends_at": (now + timedelta(days=d_days, minutes=30)).isoformat(),
            "status": "completed",
            "total_payable_paise": 55000,
            "created_at": (now + timedelta(days=d_days - 1)).isoformat(),
        })
        await iso_db["payments"].insert_one({
            "id": f"pay-comp-{i}",
            "tenant_id": tenant_id,
            "appointment_id": aid,
            "patient_id": "pat-rec-1",
            "doctor_id": "doc-rec-1",
            # Intentionally omit "amount" on pay-comp-3 to verify amount_paise fallback
            **({"amount": 55000} if i < 3 else {}),
            "amount_paise": 55000,
            "status": "captured" if i < 3 else "success",
            "created_at": (now + timedelta(days=d_days - 1)).isoformat(),
        })

    # 4th captured payment (+₹550) captured 45 days ago -> ₹1,650 in 30d vs ₹2,200 all-time
    await iso_db["appointments"].insert_one({
        "id": "apt-older-550",
        "tenant_id": tenant_id,
        "doctor_id": "doc-rec-1",
        "patient_id": "pat-rec-1",
        "starts_at": (now - timedelta(days=45)).isoformat(),
        "ends_at": (now - timedelta(days=45) + timedelta(minutes=30)).isoformat(),
        "status": "checked_in",
        "fee_paise": 55000,
        "created_at": (now - timedelta(days=45)).isoformat(),
    })
    await iso_db["payments"].insert_one({
        "id": "pay-older-550",
        "tenant_id": tenant_id,
        "appointment_id": "apt-older-550",
        "patient_id": "pat-rec-1",
        "doctor_id": "doc-rec-1",
        "amount_paise": 55000,
        "status": "paid",
        "created_at": (now - timedelta(days=45)).isoformat(),
    })

    # Add 5 availability slots (4 booked + 1 available, plus 1 blocked excluded)
    for idx, d_days in enumerate([-2, -5, -12, -45]):
        await iso_db["doctor_availability"].insert_one({
            "id": f"slot-rec-{idx}",
            "tenant_id": tenant_id,
            "doctor_id": "doc-rec-1",
            "starts_at": (now + timedelta(days=d_days)).isoformat(),
            "status": "booked",
        })
    await iso_db["doctor_availability"].insert_one({
        "id": "slot-rec-open",
        "tenant_id": tenant_id,
        "doctor_id": "doc-rec-1",
        "starts_at": (now - timedelta(days=1)).isoformat(),
        "status": "available",
    })
    await iso_db["doctor_availability"].insert_one({
        "id": "slot-rec-blocked",
        "tenant_id": tenant_id,
        "doctor_id": "doc-rec-1",
        "starts_at": (now - timedelta(days=3)).isoformat(),
        "status": "blocked",
    })

    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: iso_db)
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = {"X-Dev-Admin-Id": "admin-rec", "X-Dev-Tenant-Id": tenant_id}

        # 30d window: 3 completed visits = ₹1,650, while All Time = ₹2,200 (+₹550 outside 30d)
        rp_30 = (await client.get("/admin/reports?time_range=30d", headers=headers)).json()
        ov_30 = (await client.get("/admin/overview?time_range=30d", headers=headers)).json()
        rec_30 = (await client.get("/admin/payments/reconciliation?time_range=30d", headers=headers)).json()
        apts_30 = (await client.get("/admin/appointments?time_range=30d", headers=headers)).json()
        pays_30 = (await client.get("/admin/payments?status_filter=captured&time_range=30d", headers=headers)).json()

        assert ov_30["kpis"]["net_revenue"] == rp_30["summary"]["net_revenue"] == rec_30["net_revenue"] == 1650.0
        assert rec_30["all_time_captured_payments_total"] == 2200.0
        assert rec_30["outside_selected_period_captured_revenue"] == 550.0
        assert any(
            d["payment_id"] == "pay-older-550" and d["category"] == "outside_selected_period" and d["amount_inr"] == 550.0
            for d in rec_30["discrepancy_items"]
        )
        assert len(apts_30) == 3
        assert all(a["fee"] == 550.0 and a["paid_amount"] == 550.0 for a in apts_30)
        assert len(pays_30) == 3
        assert round(sum(p["amount"] for p in pays_30), 2) == 1650.0
        assert rp_30["summary"]["doctor_utilization_rate"] == "75.0%"  # 3 booked / 4 eligible slots in 30d
        assert rp_30["summary"]["completion_rate"] == "100.0%"  # 3 completed / 3 in 30d

        # All-Time window: all 4 payments = ₹2,200 (₹1,650 completed + ₹550 checked_in active)
        rp_all = (await client.get("/admin/reports?time_range=all", headers=headers)).json()
        ov_all = (await client.get("/admin/overview?time_range=all", headers=headers)).json()
        rec_all = (await client.get("/admin/payments/reconciliation?time_range=all", headers=headers)).json()
        apts_all = (await client.get("/admin/appointments?time_range=all", headers=headers)).json()
        pays_all = (await client.get("/admin/payments?status_filter=captured&time_range=all", headers=headers)).json()

        assert ov_all["kpis"]["net_revenue"] == rp_all["summary"]["net_revenue"] == rec_all["net_revenue"] == 2200.0
        assert rec_all["captured_payments_total"] == 2200.0
        assert rec_all["completed_consultations_revenue"] == 1650.0
        assert rec_all["upcoming_or_active_consultations_revenue"] == 550.0
        assert any(
            d["payment_id"] == "pay-older-550" and d["category"] == "upcoming_or_active_booking" and d["appointment_status"] == "checked_in"
            for d in rec_all["discrepancy_items"]
        )
        assert len(apts_all) == 4
        assert all(a["fee"] == 550.0 for a in apts_all)
        assert len(pays_all) == 4
        assert round(sum(p["amount"] for p in pays_all), 2) == 2200.0
        assert rp_all["summary"]["completion_rate"] == "75.0%"  # 3 completed / 4 total
        assert rp_all["summary"]["doctor_utilization_rate"] == "80.0%"  # 4 booked / 5 eligible slots (blocked excluded)


@pytest.mark.asyncio
async def test_checked_in_appointments_in_clinical_sla_waiting_queue(monkeypatch):
    """Verify checked_in appointments appear in /admin/sla/monitor and support reassignment/nudge."""
    from httpx import ASGITransport, AsyncClient
    from teleconsult.kernel.mongodb.in_memory import InMemoryDatabase
    from teleconsult.main import create_app
    import teleconsult.kernel.mongodb.client as mongo_client

    tenant_id = get_settings().default_tenant_id
    now = datetime.now(UTC)
    iso_db = InMemoryDatabase()

    # Active approved doctors (none on urgent_care_duty -> available_doctors_count must be 0, NOT hardcoded 1)
    await iso_db["doctors"].insert_one({
        "id": "doc-sla-1",
        "user_id": "doc-sla-1",
        "tenant_id": tenant_id,
        "full_name": "Dr. Primary Clinician",
        "specialty": "General Medicine",
        "approval_status": "approved",
        "active": True,
        "urgent_care_duty": False,
    })
    await iso_db["doctors"].insert_one({
        "id": "doc-sla-2",
        "user_id": "doc-sla-2",
        "tenant_id": tenant_id,
        "full_name": "Dr. Backup Clinician",
        "specialty": "General Medicine",
        "approval_status": "approved",
        "active": True,
        "urgent_care_duty": False,
    })
    await iso_db["patients"].insert_one({
        "id": "pat-sla-1",
        "user_id": "pat-sla-1",
        "tenant_id": tenant_id,
        "full_name": "Meera Nair",
    })

    # 1. Checked-in appointment with checked_in_at 22 minutes ago -> breached SLA
    await iso_db["appointments"].insert_one({
        "id": "apt-chk-breach",
        "tenant_id": tenant_id,
        "patient_id": "pat-sla-1",
        "doctor_id": "doc-sla-1",
        "status": "checked_in",
        "checked_in_at": (now - timedelta(minutes=22)).isoformat(),
        "starts_at": (now - timedelta(minutes=20)).isoformat(),
        "visit_reason": "Persistent chest discomfort",
    })

    # 2. Checked-in appointment without checked_in_at (legacy row) whose video_session started 12 minutes ago -> warning SLA
    await iso_db["appointments"].insert_one({
        "id": "apt-chk-warn",
        "tenant_id": tenant_id,
        "patient_id": "pat-sla-1",
        "doctor_id": "doc-sla-1",
        "status": "checked_in",
        "starts_at": (now - timedelta(minutes=15)).isoformat(),
    })
    await iso_db["video_sessions"].insert_one({
        "id": "vses-chk-warn",
        "tenant_id": tenant_id,
        "appointment_id": "apt-chk-warn",
        "status": "waiting",
        "created_at": (now - timedelta(minutes=12)).isoformat(),
    })

    # 3. Urgent care queue ticket waiting 5 minutes -> normal SLA
    await iso_db["urgent_care_queue"].insert_one({
        "id": "ucq-norm-1",
        "tenant_id": tenant_id,
        "patient_id": "pat-sla-1",
        "patient_name": "Meera Nair",
        "chief_complaint": "Urgent sore throat",
        "status": "waiting",
        "created_at": (now - timedelta(minutes=5)).isoformat(),
    })

    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: iso_db)
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = {"X-Dev-Admin-Id": "admin-sla", "X-Dev-Tenant-Id": tenant_id}

        sla_res = await client.get("/admin/sla/monitor", headers=headers)
        assert sla_res.status_code == 200, sla_res.text
        sla = sla_res.json()

        assert sla["summary"]["total_waiting"] == 3
        assert sla["summary"]["checked_in_waiting_count"] == 2
        assert sla["summary"]["urgent_care_waiting_count"] == 1
        assert sla["summary"]["breached_count"] == 1
        assert sla["summary"]["warning_count"] == 1
        assert sla["summary"]["normal_count"] == 1
        assert sla["summary"]["available_doctors_count"] == 0
        assert sla["summary"]["active_clinicians_count"] == 2

        by_id = {t["ticket_id"]: t for t in sla["tickets"]}
        assert by_id["apt-chk-breach"]["source_type"] == "checked_in_appointment"
        assert by_id["apt-chk-breach"]["sla_status"] == "breached"
        assert by_id["apt-chk-breach"]["patient_name"] == "Meera Nair"
        assert by_id["apt-chk-breach"]["assigned_doctor_name"] == "Dr. Primary Clinician"
        assert by_id["apt-chk-warn"]["source_type"] == "checked_in_appointment"
        assert by_id["apt-chk-warn"]["sla_status"] == "warning"
        assert by_id["ucq-norm-1"]["source_type"] == "urgent_care_queue"
        assert by_id["ucq-norm-1"]["sla_status"] == "normal"

        # Reassign breached checked-in appointment through SLA endpoint
        re_res = await client.post(
            "/admin/sla/reassign-ticket",
            headers=headers,
            json={
                "ticket_id": "apt-chk-breach",
                "target_doctor_id": "doc-sla-2",
                "reason": "Checked-in SLA breach mitigation",
            },
        )
        assert re_res.status_code == 200, re_res.text
        assert re_res.json()["source_type"] == "checked_in_appointment"
        assert re_res.json()["assigned_to"] == "Dr. Backup Clinician"

        updated_apt = await iso_db["appointments"].find_one({"id": "apt-chk-breach"})
        assert updated_apt["doctor_id"] == "doc-sla-2"




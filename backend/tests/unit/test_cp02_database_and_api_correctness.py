"""CP02 unit tests: Medical intake, follow-up persistence, zero fabricated vitals, UUID determinism, UTC normalization."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.kernel.mongodb.in_memory import InMemoryDatabase
from teleconsult.main import app
from teleconsult.modules.consultation import video_routes
from teleconsult.modules.identity.auth_routes import password_hash, token_hash
from teleconsult.modules.support_access import patient_routes as support_patient_routes


async def _seed_user_and_session(
    db: InMemoryDatabase,
    *,
    tenant_id: str,
    user_id: str,
    email: str,
    role: str = "patient",
    bearer_value: str,
) -> None:
    now = datetime.now(UTC)
    await db["users"].insert_one({
        "id": user_id,
        "user_id": user_id,
        "tenant_id": tenant_id,
        "full_name": f"User {user_id}",
        "email": email,
        "password_hash": password_hash("StrongPass#2026"),
        "role": role,
        "active": True,
        "verified_at": now,
    })
    if role == "patient":
        await db["patients"].insert_one({
            "id": user_id,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "full_name": f"Patient {user_id}",
            "email": email,
        })
    await db["user_sessions"].insert_one({
        "id": f"sess-{user_id}",
        "tenant_id": tenant_id,
        "user_id": user_id,
        "token_hash": token_hash(bearer_value),
        "mfa_verified": True,
        "expires_at": datetime(2030, 1, 1, tzinfo=UTC),
        "created_at": now,
    })


@pytest.mark.asyncio
async def test_medical_intake_string_tenant_id_validation_idempotency_and_isolation(monkeypatch) -> None:
    db = InMemoryDatabase()
    await _seed_user_and_session(db, tenant_id="1", user_id="pat-str-1", email="pat1@example.test", bearer_value="tok-pat-1")
    await _seed_user_and_session(db, tenant_id="1", user_id="pat-str-2", email="pat2@example.test", bearer_value="tok-pat-2")
    await _seed_user_and_session(db, tenant_id="2", user_id="pat-t2", email="pat3@example.test", bearer_value="tok-pat-3")
    await db["appointments"].insert_one({
        "id": "apt-pat2",
        "tenant_id": "1",
        "patient_id": "pat-str-2",
        "doctor_id": "doc-legacy-1",
        "starts_at": datetime.now(UTC).isoformat(),
        "status": "confirmed",
    })

    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "dev")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "1")
    monkeypatch.setenv("RATE_LIMITING_ENABLED", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    valid_payload = {
        "reason": "Persistent headache",
        "symptoms": "Throbbing pain on temples",
        "symptom_duration": "3 days",
        "allergies": "Penicillin",
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        # 1. Invalid payload leaves zero orphan records
        bad = await client.post(
            "/api/v1/patient/intake",
            headers={"Authorization": "Bearer tok-pat-1"},
            json={"reason": "x", "symptoms": "y", "symptom_duration": ""},
        )
        assert bad.status_code == 422
        assert await db["medical_intakes"].count_documents({}) == 0

        # 2. Cross-patient appointment reference rejected before insert
        cross_apt = await client.post(
            "/api/v1/patient/intake",
            headers={"Authorization": "Bearer tok-pat-1"},
            json={**valid_payload, "appointment_id": "apt-pat2"},
        )
        assert cross_apt.status_code == 404
        assert await db["medical_intakes"].count_documents({}) == 0

        # 3. Valid submission succeeds with non-UUID tenant_id="1" and user_id="pat-str-1"
        res1 = await client.post(
            "/api/v1/patient/intake",
            headers={"Authorization": "Bearer tok-pat-1", "Idempotency-Key": "intake-key-1"},
            json=valid_payload,
        )
        assert res1.status_code == 201, res1.text
        body1 = res1.json()
        assert body1["tenant_id"] == "1"
        assert body1["patient_id"] == "pat-str-1"
        assert body1["submitted_at"] is not None
        assert body1["created_at"] is not None

        # 4. Idempotent retry returns exact same record without duplicating
        res2 = await client.post(
            "/api/v1/patient/intake",
            headers={"Authorization": "Bearer tok-pat-1", "Idempotency-Key": "intake-key-1"},
            json=valid_payload,
        )
        assert res2.status_code == 201
        assert res2.json()["id"] == body1["id"]
        assert await db["medical_intakes"].count_documents({}) == 1

        # 5. Another patient reusing the same idempotency key gets 409 conflict
        conflict = await client.post(
            "/api/v1/patient/intake",
            headers={"Authorization": "Bearer tok-pat-2", "Idempotency-Key": "intake-key-1"},
            json=valid_payload,
        )
        assert conflict.status_code == 409

        # 6. GET /patient/intake enforces patient ownership and tenant isolation
        list_p1 = await client.get("/api/v1/patient/intake", headers={"Authorization": "Bearer tok-pat-1"})
        list_p2 = await client.get("/api/v1/patient/intake", headers={"Authorization": "Bearer tok-pat-2"})
        list_t2 = await client.get("/api/v1/patient/intake", headers={"Authorization": "Bearer tok-pat-3"})
        assert list_p1.status_code == 200 and len(list_p1.json()) == 1
        assert list_p2.status_code == 200 and list_p2.json() == []
        assert list_t2.status_code == 200 and list_t2.json() == []

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_health_timeline_has_no_fabricated_vitals_and_reads_medical_records_and_bp(monkeypatch) -> None:
    db = InMemoryDatabase()
    await _seed_user_and_session(db, tenant_id="1", user_id="pat-clean", email="clean@example.test", bearer_value="tok-clean")
    await _seed_user_and_session(db, tenant_id="1", user_id="pat-real", email="real@example.test", bearer_value="tok-real")

    # Seed real medical_records (not legacy "records") + real vitals_blood_pressure + real intake values
    await db["medical_records"].insert_one({
        "id": "med-rec-1",
        "tenant_id": "1",
        "patient_id": "pat-real",
        "title": "Complete Blood Count",
        "created_at": "2026-12-01T10:00:00+00:00",
    })
    await db["vitals_blood_pressure"].insert_one({
        "id": "bp-real-1",
        "tenant_id": "1",
        "patient_id": "pat-real",
        "systolic": 132,
        "diastolic": 86,
        "pulse": 81,
        "reading_at": "2026-12-02T09:00:00+00:00",
    })
    await db["medical_intakes"].insert_one({
        "id": "intake-real-1",
        "tenant_id": "1",
        "patient_id": "pat-real",
        "glucose": 112.5,
        "weight": 67.2,
        "submitted_at": "2026-12-03T08:00:00+00:00",
    })

    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "dev")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "1")
    monkeypatch.setenv("RATE_LIMITING_ENABLED", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        # Patient with NO data MUST receive empty arrays (no fake vitals!)
        clean_res = await client.get("/api/v1/patient/health-timeline", headers={"Authorization": "Bearer tok-clean"})
        assert clean_res.status_code == 200
        clean_vitals = clean_res.json()["vital_trends"]
        assert clean_vitals["blood_pressure"] == []
        assert clean_vitals["glucose"] == []
        assert clean_vitals["pulse"] == []
        assert clean_vitals["weight"] == []

        # Patient with real data gets exact medical_records, exact BP/pulse, and exact glucose/weight
        real_res = await client.get("/api/v1/patient/health-timeline", headers={"Authorization": "Bearer tok-real"})
        assert real_res.status_code == 200
        real_body = real_res.json()
        assert any(e["event_type"] == "record" and e["details"]["record_id"] == "med-rec-1" for e in real_body["events"])
        vt = real_body["vital_trends"]
        assert vt["blood_pressure"][0]["systolic"] == 132
        assert vt["blood_pressure"][0]["diastolic"] == 86
        assert vt["pulse"][0]["value"] == 81.0
        assert vt["glucose"][0]["value"] == 112.5  # NOT hardcoded 98.0
        assert vt["weight"][0]["value"] == 67.2

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_follow_up_checklist_persistence_bp_utc_and_isolation(monkeypatch) -> None:
    db = InMemoryDatabase()
    await _seed_user_and_session(db, tenant_id="1", user_id="pat-fu-1", email="fu1@example.test", bearer_value="tok-fu-1")
    await _seed_user_and_session(db, tenant_id="1", user_id="pat-fu-2", email="fu2@example.test", bearer_value="tok-fu-2")
    await _seed_user_and_session(db, tenant_id="2", user_id="pat-fu-t2", email="fut2@example.test", bearer_value="tok-fu-t2")

    await db["follow_up_plans"].insert_one({
        "id": "plan-1",
        "tenant_id": "1",
        "patient_id": "pat-fu-1",
        "appointment_id": "apt-1",
        "advice": "Monitor morning blood pressure daily",
        "status": "pending",
        "created_at": "2026-12-01T10:00:00+00:00",
    })

    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "dev")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "1")
    monkeypatch.setenv("RATE_LIMITING_ENABLED", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        # Cross-patient and cross-tenant writes are blocked (404)
        assert (await client.patch("/api/v1/patient/follow-up/plan-1", headers={"Authorization": "Bearer tok-fu-2"}, json={"status": "completed"})).status_code == 404
        assert (await client.patch("/api/v1/patient/follow-up/plan-1", headers={"Authorization": "Bearer tok-fu-t2"}, json={"status": "completed"})).status_code == 404

        # Invalid status rejected
        assert (await client.patch("/api/v1/patient/follow-up/plan-1", headers={"Authorization": "Bearer tok-fu-1"}, json={"status": "bogus"})).status_code == 422

        # Owner completes task -> persisted in DB and returned on GET
        done = await client.patch(
            "/api/v1/patient/follow-up/plan-1",
            headers={"Authorization": "Bearer tok-fu-1"},
            json={"status": "completed"},
        )
        assert done.status_code == 200
        assert done.json()["status"] == "completed"
        assert done.json()["completed_at"] is not None

        listed = await client.get("/api/v1/patient/follow-up", headers={"Authorization": "Bearer tok-fu-1"})
        assert listed.status_code == 200
        assert listed.json()[0]["status"] == "completed"

        # Toggle back to pending clears completed_at
        reopened = await client.patch(
            "/api/v1/patient/follow-up/plan-1",
            headers={"Authorization": "Bearer tok-fu-1"},
            json={"completed": False},
        )
        assert reopened.status_code == 200
        assert reopened.json()["status"] == "pending"
        assert reopened.json()["completed_at"] is None

        # BP reading normalizes +05:30 offset to UTC
        bp_bad = await client.post(
            "/api/v1/patient/vitals/blood-pressure",
            headers={"Authorization": "Bearer tok-fu-1"},
            json={"systolic": 120, "diastolic": 80, "reading_at": "not-a-timestamp"},
        )
        assert bp_bad.status_code == 422

        bp_ok = await client.post(
            "/api/v1/patient/vitals/blood-pressure",
            headers={"Authorization": "Bearer tok-fu-1"},
            json={"systolic": 122, "diastolic": 78, "pulse": 70, "reading_at": "2026-12-10T15:30:00+05:30"},
        )
        assert bp_ok.status_code == 201
        stored_bp = await db["vitals_blood_pressure"].find_one({"id": bp_ok.json()["id"]})
        assert stored_bp["reading_at"].startswith("2026-12-10T10:00:00")

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_deterministic_uuid_helpers_and_concurrent_intake_idempotency(monkeypatch) -> None:
    assert video_routes._to_uuid("legacy-session-42") == support_patient_routes._to_uuid("legacy-session-42")

    db = InMemoryDatabase()
    await _seed_user_and_session(db, tenant_id="1", user_id="pat-conc", email="conc@example.test", bearer_value="tok-conc")
    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "dev")
    monkeypatch.setenv("TELECONSULT_DEFAULT_TENANT_ID", "1")
    monkeypatch.setenv("RATE_LIMITING_ENABLED", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(type(mongo_database), "enabled", property(lambda _s: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)

    payload = {"reason": "Fever", "symptoms": "High temperature", "symptom_duration": "2 days"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        responses = await asyncio.gather(*[
            client.post(
                "/api/v1/patient/intake",
                headers={"Authorization": "Bearer tok-conc", "Idempotency-Key": "same-key-99"},
                json=payload,
            )
            for _ in range(5)
        ])
    assert all(r.status_code == 201 for r in responses)
    assert len({r.json()["id"] for r in responses}) == 1
    assert await db["medical_intakes"].count_documents({}) == 1

    get_settings.cache_clear()

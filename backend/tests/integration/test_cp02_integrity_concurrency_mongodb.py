"""CP02 MongoDB integration tests: schema indexes, concurrent intake idempotency, follow-up persistence & UTC."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.schema import ensure_clinic_seeded, ensure_schema
from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import password_hash, token_hash

pytestmark = pytest.mark.mongodb_integration


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_cp02_mongodb_indexes_intake_concurrency_and_followup_persistence(
    mongodb_test_database,
) -> None:
    db = mongodb_test_database
    tenant_id = get_settings().default_tenant_id or "1"

    await ensure_schema(db)

    # Verify newly added CP02 collection indexes exist on real MongoDB
    intake_idxs = await db["medical_intakes"].index_information()
    assert "uq_medical_intakes_idempotency" in intake_idxs
    assert "uq_medical_intakes_tenant_id" in intake_idxs
    bp_idxs = await db["vitals_blood_pressure"].index_information()
    assert "idx_vitals_bp_patient_reading" in bp_idxs
    fu_idxs = await db["follow_up_plans"].index_information()
    assert "uq_followups_tenant_id" in fu_idxs
    fc_idxs = await db["followup_chats"].index_information()
    assert "idx_followup_chats_apt_created" in fc_idxs
    mr_idxs = await db["medical_records"].index_information()
    assert "idx_medical_records_appointment" in mr_idxs

    # Seed synthetic patient + session + follow-up plan
    now = datetime.now(UTC)
    patient_id = "cp02-mongo-patient"
    raw_tok = "cp02-mongo-session-token"
    await db["users"].insert_one({
        "id": patient_id,
        "user_id": patient_id,
        "tenant_id": tenant_id,
        "full_name": "CP02 Test Patient",
        "email": "cp02-patient@example.test",
        "password_hash": password_hash("StrongPass#2026"),
        "role": "patient",
        "active": True,
        "verified_at": now,
    })
    await db["patients"].insert_one({
        "id": patient_id,
        "user_id": patient_id,
        "tenant_id": tenant_id,
        "full_name": "CP02 Test Patient",
        "email": "cp02-patient@example.test",
    })
    await db["user_sessions"].insert_one({
        "id": "cp02-sess",
        "tenant_id": tenant_id,
        "user_id": patient_id,
        "token_hash": token_hash(raw_tok),
        "mfa_verified": True,
        "expires_at": datetime(2030, 1, 1, tzinfo=UTC),
        "created_at": now,
    })
    await db["follow_up_plans"].insert_one({
        "id": "cp02-plan-1",
        "tenant_id": tenant_id,
        "patient_id": patient_id,
        "appointment_id": "cp02-apt-1",
        "advice": "Log morning BP",
        "status": "pending",
        "created_at": now.isoformat(),
    })

    headers = {"Authorization": f"Bearer {raw_tok}", "Idempotency-Key": "cp02-idem-1"}
    payload = {
        "reason": "Routine follow-up",
        "symptoms": "Mild fatigue",
        "symptom_duration": "2 days",
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        # 5 concurrent intake submissions with same idempotency key -> exactly 1 DB document
        results = await asyncio.gather(*[
            client.post("/api/v1/patient/intake", headers=headers, json=payload)
            for _ in range(5)
        ])
        assert all(r.status_code == 201 for r in results)
        assert len({r.json()["id"] for r in results}) == 1
        assert await db["medical_intakes"].count_documents({"tenant_id": tenant_id, "patient_id": patient_id}) == 1

        # Update follow-up plan status
        upd = await client.patch(
            "/api/v1/patient/follow-up/cp02-plan-1",
            headers={"Authorization": f"Bearer {raw_tok}"},
            json={"status": "completed"},
        )
        assert upd.status_code == 200
        assert upd.json()["status"] == "completed"

        # Simulate restart and verify persistence
        await ensure_schema(db)
        await ensure_clinic_seeded(db)
        after = await client.get(
            "/api/v1/patient/follow-up",
            headers={"Authorization": f"Bearer {raw_tok}"},
        )
        assert after.status_code == 200
        assert after.json()[0]["status"] == "completed"
        assert after.json()[0]["completed_at"] is not None

        # Verify empty timeline has zero fabricated vitals
        tl = await client.get(
            "/api/v1/patient/health-timeline",
            headers={"Authorization": f"Bearer {raw_tok}"},
        )
        assert tl.status_code == 200
        assert tl.json()["vital_trends"]["blood_pressure"] == []
        assert tl.json()["vital_trends"]["glucose"] == []
        assert tl.json()["vital_trends"]["pulse"] == []
        assert tl.json()["vital_trends"]["weight"] == []

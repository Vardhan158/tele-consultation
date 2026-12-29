"""CP01 MongoDB integration test: real database restart persistence for credentials & clinic settings."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.schema import ensure_clinic_seeded, ensure_schema
from teleconsult.modules.identity.auth_routes import password_hash, password_matches

pytestmark = pytest.mark.mongodb_integration


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_mongodb_restart_persistence_preserves_admin_credentials_and_clinic_settings(
    mongodb_test_database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = mongodb_test_database
    tenant_id = get_settings().default_tenant_id or "1"

    monkeypatch.setenv("TELECONSULT_ENVIRONMENT", "dev")
    monkeypatch.setenv("CLINIC_ADMIN_EMAIL", "clinic-admin@teleconsult.local")
    monkeypatch.setenv("CLINIC_ADMIN_PASSWORD", "AdminPassword123!")
    monkeypatch.setenv("PLATFORM_ADMIN_EMAIL", "platform-admin@teleconsult.local")
    monkeypatch.setenv("PLATFORM_ADMIN_PASSWORD", "PlatformBootstrap#2026")
    get_settings.cache_clear()

    # Rotate clinic_admin password & customize verified_at/full_name, plus update clinic_settings and clinics
    rotated_hash = password_hash("RotatedRealMongo#2027")
    custom_verified = datetime(2025, 6, 1, 8, 30, tzinfo=UTC)
    await db["users"].update_one(
        {"tenant_id": tenant_id, "email": "clinic-admin@teleconsult.local"},
        {"$set": {"password_hash": rotated_hash, "full_name": "Persisted Clinic Admin", "verified_at": custom_verified}},
    )
    await db["clinic_settings"].update_one(
        {"tenant_id": tenant_id},
        {"$set": {"clinic_name": "Persisted Clinic Name", "timezone": "Europe/London", "cancellation_deadline_hours": 12}},
        upsert=True,
    )
    await db["clinics"].update_one(
        {"tenant_id": tenant_id},
        {"$set": {"id": "clinic-custom", "clinic_id": "clinic-custom", "name": "Persisted Clinic Name", "clinic_name": "Persisted Clinic Name"}},
        upsert=True,
    )

    # Simulate 3 consecutive server startups (ensure_schema -> ensure_clinic_seeded)
    for _ in range(3):
        await ensure_schema(db)
        await ensure_clinic_seeded(db)

    admin_after = await db["users"].find_one({"tenant_id": tenant_id, "email": "clinic-admin@teleconsult.local"})
    platform_after = await db["users"].find_one({"tenant_id": tenant_id, "email": "platform-admin@teleconsult.local"})
    settings_after = await db["clinic_settings"].find_one({"tenant_id": tenant_id})
    clinic_after = await db["clinics"].find_one({"tenant_id": tenant_id})

    assert admin_after is not None
    assert admin_after["id"] == "test-clinic-admin"
    assert admin_after["full_name"] == "Persisted Clinic Admin"
    assert password_matches("RotatedRealMongo#2027", admin_after["password_hash"])
    assert not password_matches("AdminPassword123!", admin_after["password_hash"])

    assert platform_after is not None
    assert password_matches("PlatformBootstrap#2026", platform_after["password_hash"])

    assert settings_after["clinic_name"] == "Persisted Clinic Name"
    assert settings_after["timezone"] == "Europe/London"
    assert settings_after["cancellation_deadline_hours"] == 12
    assert clinic_after["clinic_name"] == "Persisted Clinic Name"
    assert clinic_after["clinic_id"] == "clinic-custom"

    get_settings.cache_clear()

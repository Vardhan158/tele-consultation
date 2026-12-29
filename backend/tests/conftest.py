"""Fixtures for tests that require an isolated MongoDB instance."""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from dotenv import load_dotenv

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.kernel.mongodb.schema import ensure_schema
from teleconsult.modules.identity.auth_routes import password_hash

# Load the repository test configuration before deriving synthetic identity
# constants.  Otherwise the first settings access can cache the fallback
# tenant ("1") before .env supplies the isolated test tenant UUID.
load_dotenv()
get_settings.cache_clear()
TEST_TENANT = get_settings().default_tenant_id or "1"
TEST_ADMIN_ID = "test-clinic-admin"
TEST_DOCTOR_ID = "51ae2a4f-3fe9-4ca0-a106-3266454e4171"
_SCHEMA_ENSURED_FOR_DB: str | None = None


@pytest_asyncio.fixture
async def mongodb_test_database(request: pytest.FixtureRequest) -> AsyncIterator[object]:
    """Provide a clean, synthetic database for explicitly marked Mongo tests."""
    global _SCHEMA_ENSURED_FOR_DB
    if request.node.get_closest_marker("mongodb_integration") is None:
        yield None
        return

    from dotenv import load_dotenv
    load_dotenv()

    test_database = os.getenv("MONGODB_TEST_DATABASE", "teleconsult_test")
    if test_database != "teleconsult_test":
        pytest.skip("MongoDB integration tests are restricted to the teleconsult_test database")
    if not os.getenv("MONGODB_TEST_URI"):
        pytest.skip("MONGODB_TEST_URI must point to an isolated test replica set")

    os.environ["MONGODB_ENABLED"] = "true"
    os.environ["MONGODB_REPOSITORIES_ENABLED"] = "true"
    os.environ["MONGODB_URI"] = os.environ["MONGODB_TEST_URI"]
    os.environ["MONGODB_DATABASE"] = test_database
    get_settings.cache_clear()
    if get_settings().mongodb_database != "teleconsult_test":
        pytest.skip("MongoDB integration tests are restricted to the teleconsult_test database")

    await mongo_database.connect()
    database = mongo_database.database()
    if _SCHEMA_ENSURED_FOR_DB != test_database:
        await ensure_schema(database)
        _SCHEMA_ENSURED_FOR_DB = test_database

    collection_names = [
        name for name in await database.list_collection_names()
        if not name.startswith("system.")
    ]
    clean_sem = asyncio.Semaphore(8)

    async def _clear_collection(name: str) -> None:
        async with clean_sem:
            await database[name].delete_many({})

    await asyncio.gather(*(_clear_collection(name) for name in collection_names))

    now = datetime.now(UTC)
    await database["users"].update_one(
        {"tenant_id": TEST_TENANT, "email": "clinic-admin@teleconsult.local"},
        {"$set": {
            "id": TEST_ADMIN_ID,
            "tenant_id": TEST_TENANT,
            "full_name": "Synthetic Clinic Administrator",
            "email": "clinic-admin@teleconsult.local",
            "mobile_number": "+910000000000",
            "password_hash": password_hash("AdminPassword123!"),
            "role": "clinic_admin",
            "verified_at": now,
            "mfa_enabled": False,
            "created_at": now,
        }},
        upsert=True,
    )
    await database["doctors"].insert_one({
        "id": TEST_DOCTOR_ID,
        "user_id": "test-doctor",
        "tenant_id": TEST_TENANT,
        "full_name": "Synthetic Doctor",
        "specialty": "General Medicine",
        "active": True,
        "approval_status": "approved",
        "approved_for_consultation": True,
    })
    await database["services"].insert_one({
        "id": "test-service",
        "tenant_id": TEST_TENANT,
        "name": "Follow-up Consultation",
        "appointment_types": ["Follow-up Consultation"],
        "assigned_doctors": [TEST_DOCTOR_ID],
        "base_fee": 400,
        "platform_fee": 75,
        "currency": "INR",
        "duration_minutes": 30,
        "active": True,
    })
    await database["clinic_settings"].insert_one({
        "tenant_id": TEST_TENANT,
        "timezone": "UTC",
        "appointment_types": ["Follow-up Consultation"],
        "visit_formats": ["Video consultation"],
    })
    try:
        yield database
    finally:
        await database["user_sessions"].delete_many({})
        await database["blocked_dates"].delete_many({})
        await database["appointments"].delete_many({})
        await database["payments"].delete_many({})
        await mongo_database.close()
        get_settings.cache_clear()



async def grant_support_access(
    database: object,
    tenant_id: str,
    user_id: str,
    *,
    role: str = "support_supervisor",
    department_keys: tuple[str, ...] | None = None,
) -> list[str]:
    """Give a synthetic support user a Checkpoint 7 role and department membership."""
    from teleconsult.services.support_rbac import ensure_default_departments

    await ensure_default_departments(database, tenant_id)
    query: dict = {"tenant_id": tenant_id}
    if department_keys is not None:
        query["key"] = {"$in": list(department_keys)}
    department_ids = await database["support_departments"].distinct("id", query)
    await database["users"].update_one(
        {"tenant_id": tenant_id, "id": user_id},
        {"$set": {"role": role, "department_ids": sorted(department_ids)}},
    )
    return sorted(department_ids)

"""Unit tests for disabled Cloudinary sanitization and MongoDB avatar fallback storage."""
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

import teleconsult.kernel.mongodb.client as mc
from teleconsult.config.settings import get_settings
from teleconsult.main import create_app
from teleconsult.modules.patient_portal.avatar_storage import (
    is_disabled_cloudinary_cloud,
    sanitize_avatar_url,
)


class _InMemoryCollection:
    def __init__(self):
        self.docs: list[dict] = []

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for k, v in query.items():
            if k == "$or":
                if not any(_InMemoryCollection._matches(doc, sub) for sub in v):
                    return False
            elif doc.get(k) != v:
                return False
        return True

    async def find_one(self, query: dict):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    def find(self, query: dict):
        matched = [dict(doc) for doc in self.docs if self._matches(doc, query)]

        class _Cursor:
            async def to_list(self, _limit=None):
                return matched

        return _Cursor()

    async def insert_one(self, doc: dict):
        d = dict(doc)
        d.setdefault("_id", f"oid-{len(self.docs) + 1}")
        self.docs.append(d)

    async def delete_many(self, query: dict):
        self.docs = [d for d in self.docs if not self._matches(d, query)]

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(update["$set"])
                return
        if upsert:
            new_doc = {}
            new_doc.update(update.get("$setOnInsert", {}))
            new_doc.update(update.get("$set", {}))
            new_doc.setdefault("_id", f"oid-{len(self.docs) + 1}")
            self.docs.append(new_doc)


class _InMemoryDb:
    def __init__(self):
        self.collections: dict[str, _InMemoryCollection] = {}

    def __getitem__(self, name: str) -> _InMemoryCollection:
        if name not in self.collections:
            self.collections[name] = _InMemoryCollection()
        return self.collections[name]


def test_sanitize_avatar_url():
    assert is_disabled_cloudinary_cloud("dujdjt4l7") is True
    assert is_disabled_cloudinary_cloud("DUJDJT4L7") is True
    assert is_disabled_cloudinary_cloud("active-cloud") is False

    disabled = "https://res.cloudinary.com/dujdjt4l7/image/upload/v1796229036/patient_profiles/jyyxahloonowqt8pnsuf.jpg"
    assert sanitize_avatar_url(disabled) is None

    valid_cld = "https://res.cloudinary.com/othercloud/image/upload/v1/avatar.jpg"
    assert sanitize_avatar_url(valid_cld) == valid_cld

    local_path = "/patient/profile/photo/av-0123456789abcdef0123456789abcdef"
    assert sanitize_avatar_url(local_path) == local_path
    assert sanitize_avatar_url(None) is None
    assert sanitize_avatar_url("   ") is None


@pytest.mark.asyncio
async def test_profile_photo_falls_back_to_mongo_and_serves_bytes(monkeypatch):
    db = _InMemoryDb()
    settings = get_settings()
    monkeypatch.setattr(type(mc.mongo_database), "enabled", property(lambda self: True))
    monkeypatch.setattr(mc.mongo_database, "database", lambda: db)
    monkeypatch.setattr(settings, "mongodb_enabled", True)
    monkeypatch.setattr(settings, "environment", "dev")

    user_id = "patient-avatar-1"
    tenant_id = "1"
    await db["patients"].insert_one({
        "id": user_id,
        "user_id": user_id,
        "tenant_id": tenant_id,
        "full_name": "Test Patient",
        "avatar_url": "https://res.cloudinary.com/dujdjt4l7/image/upload/v1796229036/patient_profiles/old.jpg",
    })
    await db["users"].insert_one({
        "id": user_id,
        "tenant_id": tenant_id,
        "role": "patient",
        "full_name": "Test Patient",
        "avatar_url": "https://res.cloudinary.com/dujdjt4l7/image/upload/v1796229036/patient_profiles/old.jpg",
    })

    app = create_app()
    headers = {"X-Dev-Patient-Id": user_id, "X-Dev-Tenant-Id": tenant_id}
    fake_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Existing disabled Cloudinary URL is sanitized to None on profile fetch
        prof_res = await client.get("/patient/profile", headers=headers)
        assert prof_res.status_code == 200
        assert prof_res.json()["avatar_url"] is None

        # 2. Uploading a photo falls back to MongoDB when Cloudinary is disabled
        with patch.object(
            type(settings),
            "get_cloudinary_credentials",
            return_value=("dujdjt4l7", "key", "secret"),
        ):
            upload_res = await client.post(
                "/patient/profile/photo",
                headers=headers,
                files={"file": ("avatar.jpg", fake_jpeg, "image/jpeg")},
            )
        assert upload_res.status_code == 200
        avatar_url = upload_res.json()["avatar_url"]
        assert avatar_url.startswith("/patient/profile/photo/av-")

        # 3. Unauthenticated request is rejected (fail-closed)
        unauth_res = await client.get(avatar_url)
        assert unauth_res.status_code == 401

        # 4. Cross-patient request in the same tenant is rejected with 403
        other_patient_headers = {"X-Dev-Patient-Id": "other-patient-2", "X-Dev-Tenant-Id": tenant_id}
        cross_patient_res = await client.get(avatar_url, headers=other_patient_headers)
        assert cross_patient_res.status_code == 403

        # 5. Cross-tenant request does not leak photo existence (404)
        cross_tenant_headers = {"X-Dev-Patient-Id": user_id, "X-Dev-Tenant-Id": "other-tenant"}
        cross_tenant_res = await client.get(avatar_url, headers=cross_tenant_headers)
        assert cross_tenant_res.status_code == 404

        # 6. Authenticated owner receives exact bytes with private cache headers
        img_res = await client.get(avatar_url, headers=headers)
        assert img_res.status_code == 200
        assert img_res.content == fake_jpeg
        assert img_res.headers["content-type"] == "image/jpeg"
        assert "private" in img_res.headers["cache-control"]
        assert "max-age=86400" in img_res.headers["cache-control"]

        # 7. Invalid / missing photo IDs return 404 for authenticated user
        bad_res = await client.get("/patient/profile/photo/not-a-valid-id", headers=headers)
        assert bad_res.status_code == 404
        missing_res = await client.get(
            "/patient/profile/photo/av-00000000000000000000000000000000",
            headers=headers,
        )
        assert missing_res.status_code == 404

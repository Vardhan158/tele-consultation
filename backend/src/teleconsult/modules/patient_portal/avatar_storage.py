from __future__ import annotations

import os
import re
import secrets
from datetime import UTC, datetime
from typing import Any

# Cloudinary clouds known to be disabled/suspended (return 401 on delivery).
# Can be extended via comma-separated DISABLED_CLOUDINARY_CLOUDS env var.
_DEFAULT_DISABLED_CLOUDS = frozenset({"dujdjt4l7"})
_CLOUDINARY_URL_PATTERN = re.compile(
    r"^https?://res\.cloudinary\.com/([^/?#]+)/", re.IGNORECASE
)
PHOTO_ID_PATTERN = re.compile(r"^av-[a-f0-9]{16,64}$")


def get_disabled_cloudinary_clouds() -> frozenset[str]:
    extra = os.environ.get("DISABLED_CLOUDINARY_CLOUDS", "")
    parsed = {part.strip().lower() for part in extra.split(",") if part.strip()}
    return _DEFAULT_DISABLED_CLOUDS | parsed


def is_disabled_cloudinary_cloud(cloud_name: str | None) -> bool:
    if not cloud_name:
        return False
    return cloud_name.strip().lower() in get_disabled_cloudinary_clouds()


def sanitize_avatar_url(url: str | None) -> str | None:
    """Drop avatar URLs pointing to disabled Cloudinary clouds so browsers do not hit 401s."""
    if not url:
        return None
    cleaned = str(url).strip()
    if not cleaned:
        return None
    match = _CLOUDINARY_URL_PATTERN.match(cleaned)
    if match and is_disabled_cloudinary_cloud(match.group(1)):
        return None
    return cleaned


async def store_avatar_in_mongo(
    db: Any,
    *,
    user_id: str,
    tenant_id: str,
    file_bytes: bytes,
    content_type: str,
    filename: str,
) -> str:
    """Persist profile avatar bytes in MongoDB and return a relative API path."""
    photo_id = f"av-{secrets.token_hex(16)}"
    await db["profile_avatars"].delete_many({"user_id": user_id})
    await db["profile_avatars"].insert_one(
        {
            "id": photo_id,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "content_type": content_type,
            "filename": filename,
            "data": bytes(file_bytes),
            "size_bytes": len(file_bytes),
            "created_at": datetime.now(UTC).isoformat(),
        }
    )
    return f"/patient/profile/photo/{photo_id}"

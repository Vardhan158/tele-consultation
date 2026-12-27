"""Distributed worker lease coordination using atomic MongoDB TTL documents.

Ensures periodic background jobs (SLA sweeps, outbox retries, outage detection,
missed-consultation reconciliation) execute on only one worker at a time even
when running multiple uvicorn worker processes or dedicated worker containers.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

logger = logging.getLogger("teleconsult.workers.leases")

_PROCESS_OWNER_ID = f"pid-{os.getpid()}-{uuid4().hex[:8]}"


def process_worker_owner_id() -> str:
    """Return a unique owner identifier for this worker process."""
    return _PROCESS_OWNER_ID


async def acquire_worker_lease(
    db: Any,
    lease_key: str,
    ttl_seconds: float,
    owner_id: str | None = None,
) -> bool:
    """Attempt to atomically acquire or renew a short-lived lease in ``worker_leases``.

    Returns True only for the single worker that won the lease for this interval.
    Fails open for mock in-memory dict DBs that lack ``find_one_and_update``.
    """
    if db is None:
        return False
    col = db["worker_leases"]
    if not hasattr(col, "find_one_and_update"):
        return True

    holder = owner_id or _PROCESS_OWNER_ID
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=max(1.0, float(ttl_seconds)))

    try:
        doc = await col.find_one_and_update(
            {
                "key": lease_key,
                "$or": [
                    {"expires_at": {"$lte": now}},
                    {"owner_id": holder},
                ],
            },
            {
                "$set": {
                    "key": lease_key,
                    "owner_id": holder,
                    "expires_at": expires_at,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
            return_document=True,
        )
        return bool(doc and doc.get("owner_id") == holder)
    except DuplicateKeyError:
        return False
    except Exception as exc:
        logger.debug("Worker lease check for '%s' skipped: %s", lease_key, exc)
        return False

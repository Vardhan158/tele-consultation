"""Background Outage Detector Worker Loop (Checkpoint 18).

Runs automatically in FastAPI lifespan task.
Measures application telemetry and detects service health disruptions.
"""

import asyncio
import logging

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import outage_detector

logger = logging.getLogger("teleconsult.workers.outage")


async def start_outage_detector_worker(poll_interval_seconds: float = 10.0) -> None:
    """Background worker loop executing outage detection."""
    from teleconsult.workers.leases import acquire_worker_lease

    logger.info("Starting background outage detector worker loop (poll_interval=%.1fs)", poll_interval_seconds)
    while True:
        try:
            await asyncio.sleep(poll_interval_seconds)
            if mongo_database.enabled:
                db = mongo_database.database()
                if await acquire_worker_lease(db, "worker:outage_detector", max(8.0, poll_interval_seconds * 1.5)):
                    tenant_id = str(get_settings().default_tenant_id)
                    await outage_detector.detect_and_correlate_incidents(db, tenant_id)
        except asyncio.CancelledError:
            logger.info("Outage detector worker loop cancelled; shutting down gracefully.")
            break
        except Exception as exc:
            logger.error("Outage detector worker iteration error: %s", exc)

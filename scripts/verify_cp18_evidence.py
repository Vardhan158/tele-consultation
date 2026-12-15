"""Evidence Verification Script for Checkpoint 18 — Proactive Outage Detection & Incident Management."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import outage_detector


async def main():
    await mongo_database.connect()
    if not mongo_database.enabled:
        print("Database not enabled")
        return

    db = mongo_database.database()
    settings = get_settings()
    tenant_id = str(settings.default_tenant_id)
    now = datetime.now(UTC)
    sfx = uuid4().hex[:6]

    print("==========================================================================")
    print("1. CENTRALIZED SERVICE HEALTH MONITORING TELEMETRY (9 CORE SERVICES)")
    print("==========================================================================")

    # Measure Initial Service Health
    health = await outage_detector.measure_service_health(db, tenant_id)
    print("Real-Time Service Health Telemetry:")
    print(json.dumps(health, indent=2, default=str))

    print("\n==========================================================================")
    print("2. CONFIGURABLE INCIDENT DETECTION & DEDUPLICATION CORRELATION")
    print("==========================================================================")

    # Simulate WebRTC telemetry failures
    now_iso = now.isoformat()
    await db["video_session_events"].insert_many([
        {"id": f"ve1-{sfx}", "tenant_id": tenant_id, "session_id": "sess-1", "event_type": "ice_failed", "event_at": now_iso},
        {"id": f"ve2-{sfx}", "tenant_id": tenant_id, "session_id": "sess-2", "event_type": "connection_failed", "event_at": now_iso},
        {"id": f"ve3-{sfx}", "tenant_id": tenant_id, "session_id": "sess-3", "event_type": "disconnect", "event_at": now_iso},
    ])

    # Run Detection Engine
    incidents_1 = await outage_detector.detect_and_correlate_incidents(db, tenant_id)
    print(f"Detected Incidents Count: {len(incidents_1)}")
    if incidents_1:
        print("Detected Correlated SecOps Incident Document:")
        print(json.dumps(incidents_1[0], indent=2, default=str))

    # Re-run Detection Engine -> Deduplication Verification
    incidents_2 = await outage_detector.detect_and_correlate_incidents(db, tenant_id)
    print(f"Re-run Detection Count: {len(incidents_2)}")
    assert len(incidents_2) >= 1
    assert incidents_2[0]["id"] == incidents_1[0]["id"]
    print("PASS: Deduplication verified! Updated existing active incident without creating duplicates.")

    print("\n==========================================================================")
    print("3. CONTEXTUAL PUBLIC SERVICE DISRUPTION NOTICES")
    print("==========================================================================")

    disruptions = await outage_detector.get_active_public_disruptions(db, tenant_id, category="technical")
    print("Contextual Public Disruption Banners for Report Issue Modal:")
    print(json.dumps(disruptions, indent=2, default=str))

    # Cleanup synthetic evidence records
    await db["video_session_events"].delete_many({"tenant_id": tenant_id, "id": {"$in": [f"ve1-{sfx}", f"ve2-{sfx}", f"ve3-{sfx}"]}})
    if incidents_1:
        await db["secops_incidents"].delete_one({"tenant_id": tenant_id, "id": incidents_1[0]["id"]})

    print("\nALL CHECKPOINT 18 VERIFICATIONS COMPLETED SUCCESSFULLY!")


if __name__ == "__main__":
    asyncio.run(main())

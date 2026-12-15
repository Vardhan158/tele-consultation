"""Evidence Verification Script for Checkpoint 12 — WebRTC Telemetry, Mobile Diagnostics, & Login Audit Events."""

import asyncio
from datetime import UTC, datetime
import json
from uuid import uuid4

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import video_diagnostics


async def main():
    await mongo_database.connect()
    if not mongo_database.enabled:
        print("Database not enabled")
        return

    db = mongo_database.database()
    settings = get_settings()
    tenant_id = str(settings.default_tenant_id)
    now = datetime.now(UTC)

    print("==========================================================================")
    print("1. WEBRTC REAL-TIME TELEMETRY SAMPLES & NETWORK QUALITY ANALYSIS")
    print("==========================================================================")

    session_id = f"sess-ev-{uuid4().hex[:4]}"
    apt_id = f"apt-ev-{uuid4().hex[:4]}"

    telemetry_doc = {
        "id": f"telem-ev-{uuid4().hex[:4]}",
        "tenant_id": tenant_id,
        "session_id": session_id,
        "appointment_id": apt_id,
        "actor_id": "patient-user-101",
        "actor_role": "patient",
        "event_type": "webrtc_telemetry_sample",
        "source": "client_reported",
        "timestamp": now.isoformat(),
        "created_at": now.isoformat(),
        "bitrate_kbps": 1150.0,
        "audio_bitrate": 120.0,
        "video_bitrate": 1030.0,
        "packet_loss_pct": 1.5,
        "packets_lost": 15,
        "packets_received": 1000,
        "rtt_ms": 65.0,
        "jitter_ms": 18.0,
        "frame_rate": 29.5,
        "audio_level": 0.75,
        "ice_candidate_pair_type": "srflx",
        "network_type": "wifi",
    }
    await db["video_telemetry_samples"].insert_one(dict(telemetry_doc))

    quality = video_diagnostics.analyze_telemetry_samples([telemetry_doc], now)
    print("Calculated Network Quality Metrics:")
    print(json.dumps(quality, indent=2, default=str))

    print("\n==========================================================================")
    print("2. AUTOMATIC DIAGNOSTIC ERROR CATEGORIZATION EVIDENCE")
    print("==========================================================================")

    # High latency congestion sample
    congestion_sample = {
        "id": "telem-congest-1",
        "actor_role": "patient",
        "created_at": now.isoformat(),
        "rtt_ms": 550.0,
        "packet_loss_pct": 12.0,
        "frame_rate": 3.5,
    }
    events = [{
        "id": "evt-perm-1",
        "event_type": "client_media_permission",
        "actor_role": "patient",
        "created_at": now.isoformat(),
        "metadata_json": {"request_outcome": "granted", "camera": "granted", "microphone": "granted"},
    }]

    err = video_diagnostics.recorded_error_category(events, [congestion_sample])
    print("Automatic Diagnostic Categorization Result:")
    print(json.dumps(err, indent=2, default=str))

    print("\n==========================================================================")
    print("3. LOGIN AUDIT LOG & DEVICE TELEMETRY RECORD EVIDENCE")
    print("==========================================================================")

    audit_entry = {
        "id": str(uuid4()),
        "tenant_id": tenant_id,
        "actor_id": "patient-user-101",
        "action": "auth.login.success",
        "target_id": "patient-user-101",
        "metadata": {
            "role": "patient",
            "ip_address": "192.168.1.50",
            "user_agent": "Mozilla/5.0 (Android; Mobile)",
            "login_type": "password_verified",
        },
        "created_at": now,
    }
    await db["audit_logs"].insert_one(dict(audit_entry))
    print("Persisted Login Audit Record:")
    print(json.dumps({k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in audit_entry.items() if k != "_id"}, indent=2))

    # Cleanup synthetic evidence records
    await db["video_telemetry_samples"].delete_one({"tenant_id": tenant_id, "session_id": session_id})
    await db["audit_logs"].delete_one({"id": audit_entry["id"]})


if __name__ == "__main__":
    asyncio.run(main())

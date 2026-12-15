from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from teleconsult.modules.consultation import signaling
from teleconsult.modules.consultation.signaling import _load_context, sio


def test_socketio_signaling_contract_is_registered():
    assert {"connect", "join_room", "offer", "answer", "ice_candidate", "admit_patient", "leave_room", "end_consultation"}.issubset(sio.handlers["/"].keys())


def test_media_is_not_recorded_by_signaling_server():
    # Signaling relays SDP/ICE only; no media or recording event is registered.
    assert "record" not in sio.handlers["/"]


@pytest.mark.asyncio
async def test_missing_consultation_token_is_rejected_before_database_access() -> None:
    with pytest.raises(ValueError, match="Consultation token is required"):
        await _load_context({}, {})


@pytest.mark.asyncio
async def test_mobile_room_credential_is_scoped_to_an_admitted_appointment(monkeypatch):
    token = "a" * 43
    video = {
        "id": "room-1",
        "appointment_id": "visit-1",
        "tenant_id": "tenant-1",
        "patient_id": "patient-account-1",
        "mobile_room_appointment_patient_id": "patient-profile-1",
        "mobile_room_token_hash": sha256(token.encode()).hexdigest(),
        "mobile_room_token_expires_at": (datetime.now(UTC) + timedelta(minutes=1)).isoformat(),
        "status": "in_progress",
    }

    async def find_room(query):
        expiry = query.pop("mobile_room_token_expires_at")
        if all(video[key] == value for key, value in query.items()) and video["mobile_room_token_expires_at"] > expiry["$gt"]:
            return video
        return None

    patient_user = {
        "id": "patient-account-1",
        "tenant_id": "tenant-1",
        "role": "patient",
        "active": True,
    }

    async def find_user(query):
        if patient_user and query == {"tenant_id": patient_user["tenant_id"], "id": patient_user["id"]}:
            return patient_user
        return None

    appointments = AsyncMock()
    appointments.find_one.return_value = {"status": "checked_in"}
    db = {
        "video_sessions": SimpleNamespace(find_one=find_room),
        "users": SimpleNamespace(find_one=find_user),
        "appointments": appointments,
    }
    monkeypatch.setattr(signaling, "mongo_database", SimpleNamespace(enabled=True, database=lambda: db))
    session, _, role, user_id = await _load_context({}, {
        "mobileRoomToken": token, "appointmentId": "visit-1",
    })
    assert (session.id, role, user_id) == ("room-1", "patient", "patient-account-1")
    assert appointments.find_one.call_args.args[0]["patient_id"] == "patient-profile-1"

    with pytest.raises(ValueError, match="invalid or expired"):
        await _load_context({}, {"mobileRoomToken": token, "appointmentId": "visit-2"})

    # The account behind a mobile credential must exist and be in good standing.
    patient_user["active"] = False
    with pytest.raises(ValueError, match="deactivated or restricted"):
        await _load_context({}, {"mobileRoomToken": token, "appointmentId": "visit-1"})
    patient_user["active"] = True
    patient_user["restricted_until"] = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    with pytest.raises(ValueError, match="deactivated or restricted"):
        await _load_context({}, {"mobileRoomToken": token, "appointmentId": "visit-1"})
    patient_user.pop("restricted_until")
    patient_user["id"] = "someone-else"
    with pytest.raises(ValueError, match="user was not found"):
        await _load_context({}, {"mobileRoomToken": token, "appointmentId": "visit-1"})
    patient_user["id"] = "patient-account-1"

    video["mobile_room_token_expires_at"] = datetime.now(UTC).isoformat()
    with pytest.raises(ValueError, match="invalid or expired"):
        await _load_context({}, {"mobileRoomToken": token, "appointmentId": "visit-1"})

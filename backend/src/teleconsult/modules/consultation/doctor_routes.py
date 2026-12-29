from __future__ import annotations

import asyncio
import hashlib
import inspect
import math
import re
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal, require
from teleconsult.kernel.mongodb.client import (
    find_one_with_projection,
    find_with_projection,
    mongo_database,
)
from teleconsult.kernel.timezone import DEFAULT_CLINIC_TIMEZONE, get_safe_timezone, to_utc_datetime
from teleconsult.modules.patient_portal.appointment_access import (
    appointment_times,
    expire_pending_payment,
)
from teleconsult.services.encryption import decrypt_clinical_text, encrypt_clinical_text

router = APIRouter(prefix="/doctor", tags=["doctor-portal"])


async def _get_doctor_identity(db, principal: Principal) -> dict | None:
    """Read-only lookup of the doctor record for the current principal.

    Never creates, activates, or auto-approves a doctor record.
    """
    tenant_id_str = str(principal.tenant_id)
    user_id_str = str(principal.user_id)

    query = {
        "tenant_id": tenant_id_str,
        "$or": [
            {"id": user_id_str},
            {"user_id": user_id_str},
            {"user_account_id": user_id_str},
        ],
    }
    return await db["doctors"].find_one(query)


def _is_doctor_consultation_eligible(doctor: dict | None) -> bool:
    """Return True only for explicitly approved, active, non-suspended clinicians."""
    if not doctor:
        return False
    return (
        str(doctor.get("approval_status") or "").strip().lower() == "approved"
        and bool(doctor.get("active", False))
        and doctor.get("approved_for_consultation") is True
        and not bool(doctor.get("suspended", False))
    )


async def _require_approved_doctor(
    db,
    principal: Principal,
    *,
    detail: str = "Approved and active doctor access is required",
) -> dict:
    """Verify the principal maps to an approved, active, non-suspended doctor."""
    doctor = await _get_doctor_identity(db, principal)
    if not _is_doctor_consultation_eligible(doctor):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
    return doctor


@router.post("/consultations/{appointment_id}/join")
async def doctor_join_consultation(appointment_id: str, principal: Principal = Depends(require("consultation:admit"))):
    db = mongo_database.database()
    await expire_pending_payment(db, tenant_id=principal.tenant_id)
    doctor_doc = await _require_approved_doctor(db, principal)

    appointment = await db["appointments"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": appointment_id}, {"id": appointment_id.lower()}, {"id": appointment_id.upper()}],
        "doctor_id": doctor_doc.get("id"),
        "status": {"$in": ["confirmed", "checked_in", "in_progress"]},
    })
    if appointment is None:
        raise HTTPException(status_code=404, detail="Eligible consultation not found")
    if str(appointment.get("payment_status", "")).lower() not in {"captured", "success", "not_required", "no_payment_required", "not_needed"}:
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail="Payment is required before joining the consultation room.")

    now = datetime.now(UTC)
    now_iso = now.isoformat()
    expires_at = (now + timedelta(minutes=15)).isoformat()
    raw_token = secrets.token_urlsafe(48)
    new_token_hash = hashlib.sha256(raw_token.encode()).hexdigest()

    video = await db["video_sessions"].find_one({"tenant_id": principal.tenant_id, "appointment_id": appointment_id})
    if not video:
        video = {
            "id": f"vses-{secrets.token_hex(6)}",
            "tenant_id": principal.tenant_id,
            "appointment_id": appointment_id,
            "patient_id": appointment.get("patient_id"),
            "room_id": f"teleconsult-{appointment_id}",
            "provider": "webrtc",
            "status": "waiting",
            "doctor_token_hash": new_token_hash,
            "doctor_token_expires_at": expires_at,
            "token_expires_at": expires_at,
            "created_at": now_iso,
        }
        try:
            await db["video_sessions"].insert_one(dict(video))
        except DuplicateKeyError:
            video = await db["video_sessions"].find_one({"tenant_id": principal.tenant_id, "appointment_id": appointment_id})
            if not video:
                raise

    if str(video.get("status") or "").lower() in {"completed", "ended", "cancelled"}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Consultation session has already ended.")

    update_fields: dict[str, Any] = {
        "doctor_token_hash": new_token_hash,
        "doctor_token_expires_at": expires_at,
        "token_expires_at": expires_at,
        "status": video.get("status", "waiting"),
    }
    prev_hash = video.get("doctor_token_hash")
    if prev_hash and prev_hash != new_token_hash:
        prev_grace = min(now + timedelta(minutes=15), now + timedelta(seconds=60)).isoformat()
        raw_prev_exp = video.get("doctor_token_expires_at") or video.get("token_expires_at")
        if raw_prev_exp:
            try:
                parsed_prev = datetime.fromisoformat(str(raw_prev_exp).replace("Z", "+00:00"))
                if parsed_prev.tzinfo is None:
                    parsed_prev = parsed_prev.replace(tzinfo=UTC)
                if parsed_prev > now:
                    update_fields["doctor_prev_token_hash"] = prev_hash
                    update_fields["doctor_prev_token_expires_at"] = min(parsed_prev, now + timedelta(seconds=60)).isoformat()
            except ValueError:
                pass
        else:
            update_fields["doctor_prev_token_hash"] = prev_hash
            update_fields["doctor_prev_token_expires_at"] = prev_grace

    await db["video_sessions"].update_one({"id": video["id"], "tenant_id": principal.tenant_id}, {"$set": update_fields})
    from teleconsult.services.missed_consultation import record_attendance_event
    await record_attendance_event(
        db,
        tenant_id=str(principal.tenant_id),
        appointment_id=str(appointment.get("id") or appointment_id),
        role="doctor",
        actor_id=str(principal.user_id),
        event_type="joined",
        session_id=str(video["id"]),
        source="doctor_routes",
        now=now,
    )
    raw_vid = str(video["id"])
    if len(raw_vid) == 36:
        try:
            session_uuid = UUID(raw_vid)
        except ValueError:
            session_uuid = UUID(bytes=hashlib.md5(raw_vid.encode(), usedforsecurity=False).digest())
    else:
        session_uuid = UUID(bytes=hashlib.md5(raw_vid.encode(), usedforsecurity=False).digest())
    return {"session_id": session_uuid, "room_id": video.get("room_id", f"teleconsult-{appointment_id}"), "room_url": None, "token": raw_token, "status": video.get("status", "waiting")}


class DoctorSlot(BaseModel):
    starts_at: datetime
    ends_at: datetime


class NotePayload(BaseModel):
    content_reference: str
    reason: str = ""


@router.get("/dashboard")
async def dashboard(principal: Principal = Depends(require("doctor:appointment:read"))):
    try:
        if get_settings().mongodb_enabled:
            db = mongo_database.database()
            doctor = await _require_approved_doctor(db, principal)
            doc_id = doctor.get("id")
            tenant_id = principal.tenant_id

            clinic_settings = await db["clinic_settings"].find_one({"tenant_id": tenant_id})
            tz_name = (
                doctor.get("timezone")
                or (clinic_settings or {}).get("timezone")
                or DEFAULT_CLINIC_TIMEZONE
            )
            tz = get_safe_timezone(tz_name)

            now_utc = datetime.now(UTC)
            now_tz = now_utc.astimezone(tz)
            today_iso = now_tz.strftime("%Y-%m-%d")
            today_date = now_tz.date()
            next_date = today_date + timedelta(days=1)
            today_start_utc = datetime(today_date.year, today_date.month, today_date.day, 0, 0, 0, tzinfo=tz).astimezone(UTC)
            today_end_utc = datetime(next_date.year, next_date.month, next_date.day, 0, 0, 0, tzinfo=tz).astimezone(UTC)

            excluded_today_statuses = {"cancelled", "expired", "no_show"}
            active_upcoming_statuses = {
                "confirmed",
                "requested",
                "pending_payment",
                "checked_in",
                "in_progress",
                "rescheduled",
            }

            today_count = 0
            upcoming_count = 0
            completed_count = 0
            expired_checked_in_count = 0
            inline_rated_apts: list[dict[str, Any]] = []

            appointments_col = db["appointments"]
            aggregate_fn = getattr(appointments_col, "aggregate", None)
            if callable(aggregate_fn):
                pipeline = [
                    {"$match": {"tenant_id": tenant_id, "doctor_id": doc_id}},
                    {
                        "$addFields": {
                            "_status_norm": {"$toLower": {"$trim": {"input": {"$ifNull": ["$status", ""]}}}},
                            "_starts_dt": {
                                "$convert": {"input": "$starts_at", "to": "date", "onError": None, "onNull": None}
                            },
                            "_ends_dt_raw": {
                                "$convert": {"input": "$ends_at", "to": "date", "onError": None, "onNull": None}
                            },
                            "_duration_min": {
                                "$convert": {
                                    "input": {"$ifNull": ["$duration_minutes", 30]},
                                    "to": "double",
                                    "onError": 30,
                                    "onNull": 30,
                                }
                            },
                        }
                    },
                    {
                        "$addFields": {
                            "_ends_dt": {
                                "$ifNull": [
                                    "$_ends_dt_raw",
                                    {
                                        "$cond": [
                                            {"$ne": ["$_starts_dt", None]},
                                            {"$add": ["$_starts_dt", {"$multiply": ["$_duration_min", 60000]}]},
                                            None,
                                        ]
                                    },
                                ]
                            }
                        }
                    },
                    {
                        "$facet": {
                            "today": [
                                {
                                    "$match": {
                                        "_starts_dt": {"$gte": today_start_utc, "$lt": today_end_utc},
                                        "_status_norm": {"$nin": sorted(excluded_today_statuses)},
                                    }
                                },
                                {"$count": "count"},
                            ],
                            "upcoming": [
                                {
                                    "$match": {
                                        "_starts_dt": {"$ne": None},
                                        "_ends_dt": {"$gt": now_utc},
                                        "_status_norm": {"$in": sorted(active_upcoming_statuses)},
                                    }
                                },
                                {"$count": "count"},
                            ],
                            "completed": [
                                {"$match": {"_status_norm": "completed"}},
                                {"$count": "count"},
                            ],
                            "expired_checked_in": [
                                {
                                    "$match": {
                                        "_starts_dt": {"$ne": None},
                                        "_ends_dt": {"$lte": now_utc},
                                        "_status_norm": "checked_in",
                                    }
                                },
                                {"$count": "count"},
                            ],
                        }
                    },
                ]
                agg_cursor = aggregate_fn(pipeline)
                if inspect.isawaitable(agg_cursor):
                    agg_cursor = await agg_cursor
                agg_rows = []
                async for row in agg_cursor:
                    agg_rows.append(row)
                facet = agg_rows[0] if agg_rows else {}

                def _facet_count(key: str) -> int:
                    bucket = facet.get(key) or []
                    return int(bucket[0].get("count", 0)) if bucket else 0

                today_count = _facet_count("today")
                upcoming_count = _facet_count("upcoming")
                completed_count = _facet_count("completed")
                expired_checked_in_count = _facet_count("expired_checked_in")

                # Fetch only appointments carrying an inline rating field (avoid full scan).
                async for rated_item in appointments_col.find({
                    "tenant_id": tenant_id,
                    "doctor_id": doc_id,
                    "$or": [
                        {"patient_rating": {"$exists": True, "$ne": None}},
                        {"rating": {"$exists": True, "$ne": None}},
                        {"satisfaction_rating": {"$exists": True, "$ne": None}},
                        {"feedback_rating": {"$exists": True, "$ne": None}},
                    ],
                }):
                    inline_rated_apts.append(rated_item)
            else:
                # Unbounded streaming scan fallback for in-memory test fakes without .aggregate()
                async for item in appointments_col.find({
                    "tenant_id": tenant_id,
                    "doctor_id": doc_id,
                }):
                    try:
                        raw_status = str(item.get("status") or "").strip().lower()
                        if raw_status == "completed":
                            completed_count += 1
                            if any(
                                item.get(k) is not None
                                for k in ("patient_rating", "rating", "satisfaction_rating", "feedback_rating")
                            ):
                                inline_rated_apts.append(item)

                        starts_raw = item.get("starts_at")
                        if not starts_raw:
                            continue

                        try:
                            starts_utc, ends_utc = appointment_times(item)
                        except (ValueError, TypeError, KeyError):
                            continue

                        starts_local = starts_utc.astimezone(tz)
                        item_date_str = starts_local.strftime("%Y-%m-%d")

                        if item_date_str == today_iso and raw_status not in excluded_today_statuses:
                            today_count += 1

                        if raw_status in active_upcoming_statuses and ends_utc > now_utc:
                            upcoming_count += 1

                        if raw_status == "checked_in" and ends_utc <= now_utc:
                            expired_checked_in_count += 1
                    except Exception as item_exc:
                        import logging
                        logging.getLogger("teleconsult.consultation").warning(f"Error processing appointment item in dashboard: {item_exc}")

            pending_notes = await db["clinical_notes"].count_documents({
                "tenant_id": tenant_id,
                "doctor_id": doc_id,
                "status": "draft",
            })

            from teleconsult.modules.admin.routes import _collect_real_ratings
            real_ratings = await _collect_real_ratings(
                db,
                str(tenant_id),
                inline_rated_apts,
                None,
                None,
                doctor_id=str(doc_id) if doc_id is not None else None,
            )
            if real_ratings:
                avg_rating: float | None = round(sum(real_ratings) / len(real_ratings), 1)
                ratings_count = len(real_ratings)
            elif doctor.get("avg_rating") is not None:
                try:
                    avg_rating = round(float(doctor["avg_rating"]), 1)
                    ratings_count = int(doctor.get("ratings_count") or 0)
                except (TypeError, ValueError):
                    avg_rating = None
                    ratings_count = 0
            else:
                avg_rating = None
                ratings_count = 0

            raw_punctuality = doctor.get("punctuality_rate")
            on_time_rate: float | None = None
            if raw_punctuality is not None:
                try:
                    p_val = float(raw_punctuality)
                    on_time_rate = round(p_val * 100, 1) if p_val <= 1.0 else round(p_val, 1)
                except (TypeError, ValueError):
                    on_time_rate = None

            return {
                "today": today_count,
                "upcoming": upcoming_count,
                "completed": completed_count,
                "pending_notes": pending_notes,
                "expired_checked_in_count": expired_checked_in_count,
                "timezone": tz_name,
                "doctor_name": doctor.get("full_name") or "",
                "avatar_url": doctor.get("avatar_url"),
                "approval_status": doctor.get("approval_status"),
                "urgent_care_duty": bool(doctor.get("urgent_care_duty", False)),
                "urgent_care_eligible": _is_doctor_consultation_eligible(doctor),
                "avg_rating": avg_rating,
                "ratings_count": ratings_count,
                "on_time_rate": on_time_rate,
            }
        return {}
    except HTTPException:
        raise
    except Exception as exc:
        import logging
        import traceback
        logging.getLogger("teleconsult.consultation").error(f"Error in dashboard endpoint: {exc}\n{traceback.format_exc()}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load doctor dashboard: {str(exc)}"
        ) from exc


@router.get("/appointments")
async def doctor_appointments(session: Any | None = None, principal: Principal = Depends(require("doctor:appointment:read"))):
    try:
        if get_settings().mongodb_enabled:
            db = mongo_database.database()
            doctor = await _require_approved_doctor(db, principal)
            clinic_settings, result = await asyncio.gather(
                find_one_with_projection(
                    db["clinic_settings"],
                    {"tenant_id": principal.tenant_id},
                    projection={"_id": 0, "timezone": 1},
                ),
                db["appointments"].find({
                    "tenant_id": principal.tenant_id, "doctor_id": doctor.get("id"),
                }).sort("starts_at", -1).to_list(200),
            )
            tz_name = (
                doctor.get("timezone")
                or (clinic_settings or {}).get("timezone")
                or DEFAULT_CLINIC_TIMEZONE
            )
            now_utc = datetime.now(UTC)

            pat_ids = list({str(item["patient_id"]) for item in result if item.get("patient_id")})
            apt_ids = list({str(item.get("id") or item.get("_id")) for item in result if (item.get("id") or item.get("_id"))})

            patients_task = (
                find_with_projection(
                    db["patients"],
                    {
                        "tenant_id": principal.tenant_id,
                        "$or": [{"id": {"$in": pat_ids}}, {"user_id": {"$in": pat_ids}}],
                    },
                    projection={"_id": 0, "id": 1, "user_id": 1, "full_name": 1},
                ).to_list(len(pat_ids) * 2)
                if pat_ids
                else asyncio.sleep(0, result=[])
            )
            payments_task = (
                find_with_projection(
                    db["payments"],
                    {"tenant_id": principal.tenant_id, "appointment_id": {"$in": apt_ids}},
                    projection={"_id": 0, "appointment_id": 1, "status": 1, "created_at": 1},
                ).sort("created_at", -1).to_list(len(apt_ids) * 3)
                if apt_ids
                else asyncio.sleep(0, result=[])
            )
            patient_docs, payment_docs = await asyncio.gather(patients_task, payments_task)

            patients_by_id: dict[str, str] = {}
            for p_doc in patient_docs:
                name = p_doc.get("full_name")
                if name:
                    if p_doc.get("id"):
                        patients_by_id[str(p_doc["id"])] = name
                    if p_doc.get("user_id"):
                        patients_by_id[str(p_doc["user_id"])] = name

            latest_payments_by_apt: dict[str, dict[str, Any]] = {}
            for p_doc in payment_docs:
                a_id = str(p_doc.get("appointment_id") or "")
                if a_id and a_id not in latest_payments_by_apt:
                    latest_payments_by_apt[a_id] = p_doc

            output = []
            for item in result:
                try:
                    pat_id = item.get("patient_id")
                    patient_name = (patients_by_id.get(str(pat_id)) if pat_id else None) or item.get("patient_name") or "Patient"

                    apt_key = str(item.get("id") or item.get("_id") or "")
                    payment = latest_payments_by_apt.get(apt_key)
                    raw_pay = str((payment or {}).get("status") or item.get("payment_status") or "pending").lower()

                    is_session_ended = False
                    try:
                        starts_at, ends_at = appointment_times(item)
                        is_session_ended = ends_at <= now_utc
                    except Exception:
                        starts_at = item.get("starts_at")
                        ends_at = item.get("ends_at")

                    expired_unpaid = item.get("status") == "expired" and raw_pay == "expired"
                    pay_label = (
                        "Payment Expired" if expired_unpaid
                        else "Paid" if raw_pay in {"captured", "success", "paid"}
                        else "No Payment Required" if raw_pay in {"not_required", "no_payment_required"}
                        else "Payment Failed" if raw_pay == "failed"
                        else "Refunded" if raw_pay == "refunded"
                        else "Payment Pending"
                    )

                    output.append({
                        "id": item.get("id") or str(item.get("_id")),
                        "patient_id": pat_id,
                        "patient_name": patient_name,
                        "starts_at": starts_at,
                        "ends_at": ends_at,
                        "status": item.get("status", "confirmed"),
                        "payment_status": pay_label,
                        "raw_payment_status": raw_pay,
                        "type": item.get("type") or "Consultation",
                        "fee_paise": item.get("fee_paise") or item.get("total_payable_paise"),
                        "timezone": tz_name,
                        "is_session_ended": is_session_ended,
                        "checked_in_at": item.get("checked_in_at"),
                        "completed_at": item.get("completed_at"),
                    })
                except Exception as item_exc:
                    import logging
                    logging.getLogger("teleconsult.consultation").warning(f"Error processing appointment item in doctor_appointments: {item_exc}")
            return output
        return []
    except HTTPException:
        raise
    except Exception as exc:
        import logging
        import traceback
        logging.getLogger("teleconsult.consultation").error(f"Error in doctor_appointments endpoint: {exc}\n{traceback.format_exc()}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load doctor appointments: {str(exc)}"
        ) from exc


_AVAILABILITY_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]] = WeakKeyDictionary()
_ACTIVE_AVAILABILITY_STATUSES = ["available", "reserved", "booked"]
_ACTIVE_APPOINTMENT_STATUSES = ["requested", "pending_payment", "confirmed", "checked_in", "in_progress", "rescheduled"]
_DEFAULT_ALLOWED_DURATIONS = [15, 30, 45, 60]
_DEFAULT_MAX_RECURRING_DAYS = 112  # 16 weeks


def _get_availability_lock(tenant_id: str, doctor_id: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    loop_locks = _AVAILABILITY_LOCKS.setdefault(loop, {})
    key = (str(tenant_id), str(doctor_id))
    lock = loop_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        loop_locks[key] = lock
    return lock


@asynccontextmanager
async def _acquire_doctor_availability_lock(
    db: Any,
    tenant_id: str,
    doctor_id: str,
    *,
    lease_seconds: float = 30.0,
    timeout_seconds: float = 15.0,
):
    """Serialize availability mutations per doctor across both coroutines and backend processes.

    Uses an in-process asyncio.Lock plus a durable MongoDB lease document in
    `doctor_availability_locks` (unique `_id = "{tenant_id}:{doctor_id}"`) when backed
    by Motor/PyMongo. Owner-checked release guarantees a stalled worker can never release
    another worker's lease.
    """
    local_lock = _get_availability_lock(tenant_id, doctor_id)
    async with local_lock:
        if not _is_motor_collection(db["doctor_availability"]):
            yield
            return

        lock_col = db["doctor_availability_locks"]
        lock_id = f"{tenant_id}:{doctor_id}"
        owner = str(uuid4())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        acquired = False

        while True:
            now_dt = datetime.now(UTC)
            expires_at = now_dt + timedelta(seconds=lease_seconds)
            try:
                await lock_col.insert_one({
                    "_id": lock_id,
                    "tenant_id": str(tenant_id),
                    "doctor_id": str(doctor_id),
                    "owner": owner,
                    "acquired_at": now_dt,
                    "expires_at": expires_at,
                })
                acquired = True
                break
            except DuplicateKeyError:
                stolen = await lock_col.find_one_and_update(
                    {"_id": lock_id, "expires_at": {"$lte": now_dt}},
                    {"$set": {"owner": owner, "acquired_at": now_dt, "expires_at": expires_at}},
                )
                if stolen is not None:
                    acquired = True
                    break

            if loop.time() >= deadline:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Another availability update is currently in progress. Please retry.",
                )
            await asyncio.sleep(0.015 + (secrets.randbelow(31) / 1000.0))

        try:
            yield
        finally:
            if acquired:
                try:
                    await lock_col.delete_one({"_id": lock_id, "owner": owner})
                except Exception:
                    pass


async def _safe_rollback_unbooked_slot(
    db: Any,
    tenant_id: str,
    doctor_id: str,
    slot_id: str,
) -> bool:
    """Delete a newly inserted slot ONLY if it is still unbooked/available.

    Returns True if rolled back, False if the slot was already booked, reserved,
    or otherwise modified (in which case it must NEVER be deleted or invalidated).
    """
    col = db["doctor_availability"]
    if not hasattr(col, "delete_one"):
        return False
    res = await col.delete_one({
        "tenant_id": str(tenant_id),
        "doctor_id": str(doctor_id),
        "id": str(slot_id),
        "status": "available",
        "booked": {"$ne": True},
        "is_booked": {"$ne": True},
    })
    return bool(getattr(res, "deleted_count", 0) == 1)


def _resolve_doctor_timezone_name(doctor_doc: dict | None, clinic_settings: dict | None) -> str:
    return (
        (doctor_doc or {}).get("timezone")
        or (clinic_settings or {}).get("timezone")
        or DEFAULT_CLINIC_TIMEZONE
    )


def _resolve_duration_rules(clinic_settings: dict | None, doctor_doc: dict | None = None) -> tuple[list[int], int]:
    raw_allowed = (
        (doctor_doc or {}).get("allowed_slot_durations")
        or (clinic_settings or {}).get("allowed_slot_durations")
    )
    allowed: list[int] = []
    if isinstance(raw_allowed, list):
        for val in raw_allowed:
            try:
                ival = int(val)
                if 5 <= ival <= 240 and ival not in allowed:
                    allowed.append(ival)
            except (TypeError, ValueError):
                continue
    if not allowed:
        allowed = list(_DEFAULT_ALLOWED_DURATIONS)
    allowed.sort()

    raw_default = (
        (doctor_doc or {}).get("default_slot_duration_minutes")
        or (clinic_settings or {}).get("slot_duration_minutes")
        or (clinic_settings or {}).get("default_slot_duration_minutes")
    )
    try:
        default_dur = int(raw_default) if raw_default is not None else 30
    except (TypeError, ValueError):
        default_dur = 30
    if default_dur not in allowed:
        default_dur = 30 if 30 in allowed else allowed[0]
    return allowed, default_dur


def _validate_slot_duration(starts_utc: datetime, ends_utc: datetime, allowed_durations: list[int]) -> int:
    total_seconds = (ends_utc - starts_utc).total_seconds()
    if total_seconds <= 0:
        raise HTTPException(status_code=422, detail="Slot end must be after slot start")
    if total_seconds % 60 != 0:
        raise HTTPException(
            status_code=422,
            detail=f"Slot duration must be a whole number of minutes ({', '.join(str(d) for d in allowed_durations)} min).",
        )
    duration_minutes = int(total_seconds // 60)
    if duration_minutes not in allowed_durations:
        allowed_label = ", ".join(f"{d}" for d in allowed_durations)
        raise HTTPException(
            status_code=422,
            detail=f"Invalid slot duration ({duration_minutes} min). Allowed durations: {allowed_label} minutes.",
        )
    return duration_minutes


def _is_motor_collection(collection: Any) -> bool:
    return type(collection).__module__.startswith(("motor", "pymongo"))


async def _fetch_active_slots_in_window(
    db: Any,
    tenant_id: str,
    doctor_id: str,
    window_start_utc: datetime,
    window_end_utc: datetime,
    *,
    exclude_id: str | None = None,
) -> list[tuple[str, datetime, datetime, dict[str, Any]]]:
    """Fetch all active doctor_availability records overlapping the UTC window without any row cap.

    Uses a ±15h padded ISO string range query (covers all UTC offsets -12:00..+14:00)
    and, on real MongoDB, also checks BSON Date fields so mixed legacy formats cannot slip through.
    """
    padded_start = (window_start_utc - timedelta(hours=15)).isoformat()
    padded_end = (window_end_utc + timedelta(hours=15)).isoformat()
    col = db["doctor_availability"]

    base_query: dict[str, Any] = {
        "tenant_id": str(tenant_id),
        "doctor_id": str(doctor_id),
        "status": {"$in": _ACTIVE_AVAILABILITY_STATUSES},
        "starts_at": {"$lt": padded_end},
        "ends_at": {"$gt": padded_start},
    }

    seen_ids: set[str] = set()
    records: list[tuple[str, datetime, datetime, dict[str, Any]]] = []

    async def _consume(cursor: Any) -> None:
        async for doc in cursor:
            doc_id = str(doc.get("id", doc.get("_id", "")))
            if exclude_id is not None and doc_id == str(exclude_id):
                continue
            if doc_id in seen_ids:
                continue
            raw_start = doc.get("starts_at")
            raw_end = doc.get("ends_at")
            if not raw_start or not raw_end:
                continue
            try:
                s_utc = to_utc_datetime(raw_start, default_tz=UTC)
                e_utc = to_utc_datetime(raw_end, default_tz=UTC)
            except (ValueError, TypeError):
                continue
            if s_utc < window_end_utc and e_utc > window_start_utc:
                seen_ids.add(doc_id)
                records.append((doc_id, s_utc, e_utc, doc))

    await _consume(col.find(base_query))

    if _is_motor_collection(col):
        await _consume(col.find({
            "tenant_id": str(tenant_id),
            "doctor_id": str(doctor_id),
            "status": {"$in": _ACTIVE_AVAILABILITY_STATUSES},
            "starts_at": {"$type": "date", "$lt": window_end_utc},
            "ends_at": {"$type": "date", "$gt": window_start_utc},
        }))

    return records


async def _fetch_active_appointments_in_window(
    db: Any,
    tenant_id: str,
    doctor_id: str,
    window_start_utc: datetime | None = None,
    window_end_utc: datetime | None = None,
) -> list[tuple[str, datetime, datetime, dict[str, Any]]]:
    """Fetch active appointments for the doctor without an artificial row cap."""
    col = db["appointments"]
    query: dict[str, Any] = {
        "tenant_id": str(tenant_id),
        "doctor_id": str(doctor_id),
        "status": {"$in": _ACTIVE_APPOINTMENT_STATUSES},
    }
    if window_start_utc is not None and window_end_utc is not None:
        query["starts_at"] = {"$lt": (window_end_utc + timedelta(hours=15)).isoformat()}
        query["ends_at"] = {"$gt": (window_start_utc - timedelta(hours=15)).isoformat()}

    seen_ids: set[str] = set()
    records: list[tuple[str, datetime, datetime, dict[str, Any]]] = []

    async def _consume(cursor: Any) -> None:
        async for doc in cursor:
            doc_id = str(doc.get("id", doc.get("_id", "")))
            if doc_id in seen_ids:
                continue
            raw_start = doc.get("starts_at")
            raw_end = doc.get("ends_at")
            if not raw_start or not raw_end:
                continue
            try:
                s_utc = to_utc_datetime(raw_start, default_tz=UTC)
                e_utc = to_utc_datetime(raw_end, default_tz=UTC)
            except (ValueError, TypeError):
                continue
            if window_start_utc is not None and window_end_utc is not None:
                if not (s_utc < window_end_utc and e_utc > window_start_utc):
                    continue
            seen_ids.add(doc_id)
            records.append((doc_id, s_utc, e_utc, doc))

    await _consume(col.find(query))

    if window_start_utc is not None and window_end_utc is not None and _is_motor_collection(col):
        await _consume(col.find({
            "tenant_id": str(tenant_id),
            "doctor_id": str(doctor_id),
            "status": {"$in": _ACTIVE_APPOINTMENT_STATUSES},
            "starts_at": {"$type": "date", "$lt": window_end_utc},
            "ends_at": {"$type": "date", "$gt": window_start_utc},
        }))

    return records


def _parse_hhmm(raw: str, field_label: str) -> int:
    match = re.fullmatch(r"(\d{2}):(\d{2})", (raw or "").strip())
    if not match:
        raise HTTPException(status_code=422, detail=f"{field_label} must be in HH:MM format")
    hour = int(match.group(1))
    minute = int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise HTTPException(status_code=422, detail=f"{field_label} is not a valid time of day")
    return hour * 60 + minute


def _parse_iso_date(raw: str, field_label: str) -> date:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"{field_label} must be in YYYY-MM-DD format") from exc


@router.get("/availability")
async def doctor_availability(
    principal: Principal = Depends(require("doctor:availability:read")),
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 10,
    include_meta: Annotated[bool, Query()] = False,
):
    if get_settings().mongodb_enabled and mongo_database.enabled:
        db = mongo_database.database()
        doctor_doc = await _require_approved_doctor(db, principal)

        tenant_id = str(principal.tenant_id)
        doctor_id = str(doctor_doc.get("id"))
        clinic_settings = await db["clinic_settings"].find_one({"tenant_id": tenant_id})
        clinic_timezone = _resolve_doctor_timezone_name(doctor_doc, clinic_settings)
        allowed_durations, default_duration = _resolve_duration_rules(clinic_settings, doctor_doc)
        now_utc = datetime.now(UTC)

        active_appointments = await _fetch_active_appointments_in_window(db, tenant_id, doctor_id)

        cursor = db["doctor_availability"].find({
            "tenant_id": tenant_id,
            "doctor_id": doctor_id,
            "status": {"$ne": "deleted"},
        }).sort("starts_at", 1)

        all_slots: list[dict[str, Any]] = []
        counts = {"all": 0, "available": 0, "booked": 0, "expired": 0, "blocked": 0}
        async for doc in cursor:
            raw_start = doc.get("starts_at")
            raw_end = doc.get("ends_at")
            if not raw_start or not raw_end:
                continue
            try:
                starts_at = to_utc_datetime(raw_start, default_tz=UTC)
                ends_at = to_utc_datetime(raw_end, default_tz=UTC)
            except (ValueError, TypeError):
                continue

            doc_status = str(doc.get("status") or "available").strip().lower()
            occupied = bool(doc.get("booked")) or bool(doc.get("is_booked")) or any(
                a_start < ends_at and a_end > starts_at
                for _, a_start, a_end, _ in active_appointments
            )
            if ends_at <= now_utc:
                status_value = "expired"
            elif occupied or doc_status in {"reserved", "booked"}:
                status_value = "booked"
            elif doc_status == "blocked":
                status_value = "blocked"
            else:
                status_value = "available"

            duration_minutes = max(0, int(round((ends_at - starts_at).total_seconds() / 60)))
            counts["all"] += 1
            counts[status_value] = counts.get(status_value, 0) + 1

            all_slots.append({
                "id": str(doc.get("id", doc.get("_id"))),
                "doctor_id": doc.get("doctor_id"),
                "starts_at": starts_at.isoformat(),
                "ends_at": ends_at.isoformat(),
                "status": status_value,
                "booked": status_value == "booked",
                "duration_minutes": duration_minutes,
                "timezone": clinic_timezone,
                "_sort_ts": starts_at.timestamp(),
            })

        norm_filter = str(status_filter or "all").strip().lower()
        if norm_filter not in {"all", "available", "booked", "expired", "blocked"}:
            norm_filter = "all"

        if norm_filter == "all":
            upcoming = [s for s in all_slots if s["status"] != "expired"]
            expired = [s for s in all_slots if s["status"] == "expired"]
            upcoming.sort(key=lambda s: s["_sort_ts"])
            expired.sort(key=lambda s: s["_sort_ts"], reverse=True)
            filtered = upcoming + expired
        elif norm_filter == "expired":
            filtered = [s for s in all_slots if s["status"] == "expired"]
            filtered.sort(key=lambda s: s["_sort_ts"], reverse=True)
        else:
            filtered = [s for s in all_slots if s["status"] == norm_filter]
            filtered.sort(key=lambda s: s["_sort_ts"])

        for s in filtered:
            s.pop("_sort_ts", None)

        if not include_meta:
            return filtered

        total = len(filtered)
        total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
        safe_page = min(page, total_pages)
        start_idx = (safe_page - 1) * page_size
        page_items = filtered[start_idx : start_idx + page_size]

        return {
            "items": page_items,
            "total": total,
            "page": safe_page,
            "page_size": page_size,
            "total_pages": total_pages,
            "counts": counts,
            "timezone": clinic_timezone,
            "allowed_durations": allowed_durations,
            "default_duration_minutes": default_duration,
        }

    if include_meta:
        return {
            "items": [],
            "total": 0,
            "page": 1,
            "page_size": page_size,
            "total_pages": 1,
            "counts": {"all": 0, "available": 0, "booked": 0, "expired": 0, "blocked": 0},
            "timezone": DEFAULT_CLINIC_TIMEZONE,
            "allowed_durations": list(_DEFAULT_ALLOWED_DURATIONS),
            "default_duration_minutes": 30,
        }
    return []


@router.post("/availability", status_code=201)
async def create_availability(
    payload: DoctorSlot,
    principal: Principal = Depends(require("doctor:availability:write")),
):
    if payload.ends_at <= payload.starts_at:
        raise HTTPException(status_code=422, detail="Slot end must be after slot start")

    if get_settings().mongodb_enabled and mongo_database.enabled:
        db = mongo_database.database()
        doctor_doc = await _require_approved_doctor(db, principal)

        tenant_id = str(principal.tenant_id)
        doctor_id = str(doctor_doc.get("id"))
        clinic_settings = await db["clinic_settings"].find_one({"tenant_id": tenant_id})
        clinic_timezone = _resolve_doctor_timezone_name(doctor_doc, clinic_settings)
        clinic_zone = get_safe_timezone(clinic_timezone)
        allowed_durations, _ = _resolve_duration_rules(clinic_settings, doctor_doc)

        starts_utc = to_utc_datetime(payload.starts_at, default_tz=clinic_zone)
        ends_utc = to_utc_datetime(payload.ends_at, default_tz=clinic_zone)
        now_utc = datetime.now(UTC)

        if ends_utc <= starts_utc:
            raise HTTPException(status_code=422, detail="Slot end must be after slot start")
        if starts_utc <= now_utc:
            raise HTTPException(status_code=422, detail="Slot start time cannot be in the past")
        duration_minutes = _validate_slot_duration(starts_utc, ends_utc, allowed_durations)

        starts_iso = starts_utc.isoformat()
        ends_iso = ends_utc.isoformat()

        async with _acquire_doctor_availability_lock(db, tenant_id, doctor_id):
            overlapping_slots = await _fetch_active_slots_in_window(
                db, tenant_id, doctor_id, starts_utc, ends_utc
            )
            if overlapping_slots:
                exact_dup = any(s_utc == starts_utc and e_utc == ends_utc for _, s_utc, e_utc, _ in overlapping_slots)
                raise HTTPException(
                    status_code=409,
                    detail="An identical availability slot already exists" if exact_dup else "Availability overlaps an existing slot",
                )

            overlapping_apts = await _fetch_active_appointments_in_window(
                db, tenant_id, doctor_id, starts_utc, ends_utc
            )
            if overlapping_apts:
                raise HTTPException(
                    status_code=409,
                    detail="Availability overlaps an existing booked appointment",
                )

            slot_id = str(uuid4())
            created_at_iso = datetime.now(UTC).isoformat()
            slot_doc = {
                "id": slot_id,
                "tenant_id": tenant_id,
                "doctor_id": doctor_id,
                "starts_at": starts_iso,
                "ends_at": ends_iso,
                "duration_minutes": duration_minutes,
                "status": "available",
                "booked": False,
                "created_at": created_at_iso,
            }
            try:
                await db["doctor_availability"].insert_one(slot_doc)
            except DuplicateKeyError as exc:
                raise HTTPException(
                    status_code=409,
                    detail="An identical availability slot already exists",
                ) from exc

            # Defense-in-depth post-insert verification: only the strictly losing
            # writer rolls back, and NEVER deletes a slot that is already booked/reserved.
            post_check = await _fetch_active_slots_in_window(
                db, tenant_id, doctor_id, starts_utc, ends_utc, exclude_id=slot_id
            )
            if post_check:
                my_key = (created_at_iso, slot_id)
                other_booked = any(
                    bool(doc.get("booked"))
                    or bool(doc.get("is_booked"))
                    or str(doc.get("status") or "").lower() in {"booked", "reserved"}
                    for _, _, _, doc in post_check
                )
                lost_race = other_booked or any(
                    (str(doc.get("created_at") or ""), other_id) < my_key
                    for other_id, _, _, doc in post_check
                )
                if lost_race:
                    rolled_back = await _safe_rollback_unbooked_slot(db, tenant_id, doctor_id, slot_id)
                    if rolled_back:
                        raise HTTPException(
                            status_code=409,
                            detail="Availability overlaps an existing slot",
                        )

        return {
            "id": slot_id,
            "doctor_id": doctor_id,
            "starts_at": starts_iso,
            "ends_at": ends_iso,
            "duration_minutes": duration_minutes,
            "status": "available",
            "booked": False,
            "timezone": clinic_timezone,
        }
    return {}


@router.delete("/availability/{slot_id}")
async def delete_availability(
    slot_id: str,
    principal: Principal = Depends(require("doctor:availability:write")),
):
    if get_settings().mongodb_enabled and mongo_database.enabled:
        db = mongo_database.database()
        doctor_doc = await _require_approved_doctor(db, principal)

        tenant_id = str(principal.tenant_id)
        doctor_id = str(doctor_doc.get("id"))
        async with _acquire_doctor_availability_lock(db, tenant_id, doctor_id):
            slot = await db["doctor_availability"].find_one({
                "tenant_id": tenant_id,
                "doctor_id": doctor_id,
                "id": slot_id,
            })
            if slot is None:
                raise HTTPException(status_code=404, detail="Availability slot not found")

            # Protect booked / reserved availability slots against deletion
            if slot.get("booked") is True or slot.get("is_booked") is True or str(slot.get("status", "")).lower() in {"booked", "reserved"}:
                raise HTTPException(status_code=409, detail="Cannot delete an availability slot that is already booked or reserved")

            now_utc = datetime.now(UTC)
            slot_start_utc = to_utc_datetime(slot["starts_at"], default_tz=UTC) if slot.get("starts_at") else None
            slot_end_utc = to_utc_datetime(slot["ends_at"], default_tz=UTC) if slot.get("ends_at") else None
            if slot_end_utc is not None and slot_end_utc <= now_utc:
                raise HTTPException(status_code=409, detail="Cannot delete an expired historical availability slot")

            active_apts = await _fetch_active_appointments_in_window(db, tenant_id, doctor_id)
            active_apt = next(
                (
                    doc for _, a_start, a_end, doc in active_apts
                    if doc.get("slot_id") == slot_id
                    or (
                        slot_start_utc is not None
                        and slot_end_utc is not None
                        and a_start < slot_end_utc
                        and a_end > slot_start_utc
                    )
                ),
                None,
            )
            if active_apt:
                raise HTTPException(status_code=409, detail="Cannot delete an availability slot with an active appointment")

            # Atomic conditional delete prevents TOCTOU race with concurrent book_appointment()
            result = await db["doctor_availability"].delete_one({
                "tenant_id": tenant_id,
                "doctor_id": doctor_id,
                "id": slot_id,
                "status": "available",
                "booked": {"$ne": True},
                "is_booked": {"$ne": True},
            })
            if result.deleted_count == 0:
                current = await db["doctor_availability"].find_one({
                    "tenant_id": tenant_id,
                    "doctor_id": doctor_id,
                    "id": slot_id,
                })
                if current is None:
                    raise HTTPException(status_code=404, detail="Availability slot not found")
                raise HTTPException(
                    status_code=409,
                    detail="Cannot delete an availability slot that is already booked or reserved",
                )
        return {"status": "deleted", "slot_id": slot_id}
    return {}


@router.post("/appointments/{appointment_id}/notes", status_code=201)
async def save_note(appointment_id: str, payload: NotePayload, session: Any | None = None, principal: Principal = Depends(require("clinical:write"))):
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        doctor = await _require_approved_doctor(db, principal)
        doc_id = str(doctor.get("id") or doctor.get("user_id") or principal.user_id)
        appointment = await db["appointments"].find_one({
            "tenant_id": str(principal.tenant_id),
            "$or": [
                {"id": str(appointment_id)},
                {"id": str(appointment_id).lower()},
                {"id": str(appointment_id).upper()},
            ],
        })
        if appointment is None:
            raise HTTPException(status_code=404, detail="Authorized clinical encounter not found")
        note = {
            "id": f"note-{secrets.token_hex(8)}",
            "tenant_id": str(principal.tenant_id),
            "consultation_id": str(appointment_id),
            "appointment_id": str(appointment_id),
            "doctor_id": doc_id,
            "author_id": str(principal.user_id),
            "content_reference": encrypt_clinical_text(payload.content_reference),
            "status": "draft",
            "created_at": datetime.now(UTC).isoformat(),
        }
        await db["clinical_notes"].insert_one(note)
        return {"id": note["id"], "status": note["status"]}
    return {}


@router.get("/appointments/{appointment_id}/notes")
async def appointment_notes(appointment_id: str, session: Any | None = None, principal: Principal = Depends(require("clinical:read"))):
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        doctor = await _require_approved_doctor(db, principal)

        doc_id = str(doctor.get("id") or doctor.get("user_id") or principal.user_id)
        appointment = await db["appointments"].find_one({
            "tenant_id": str(principal.tenant_id),
            "$or": [
                {"id": str(appointment_id)},
                {"id": str(appointment_id).lower()},
                {"id": str(appointment_id).upper()},
            ],
        })
        if appointment is None:
            raise HTTPException(status_code=404, detail="Authorized clinical encounter not found")

        notes = await db["clinical_notes"].find({
            "tenant_id": str(principal.tenant_id),
            "$or": [
                {"consultation_id": str(appointment_id)},
                {"appointment_id": str(appointment_id)},
            ],
        }).sort("created_at", -1).to_list(100)
        return [
            {
                "id": item.get("id") or str(item.get("_id")),
                "status": item.get("status", "draft"),
                "content_reference": decrypt_clinical_text(item.get("content_reference") or item.get("content", "")),
                "created_at": item.get("created_at"),
            }
            for item in notes
        ]
    return []


@router.patch("/notes/{note_id}")
async def update_draft_note(note_id: str, payload: NotePayload, session: Any | None = None, principal: Principal = Depends(require("clinical:write"))):
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        doctor = await _require_approved_doctor(db, principal)
        note = await db["clinical_notes"].find_one({"tenant_id": str(principal.tenant_id), "doctor_id": str(doctor.get("id")), "id": str(note_id)})
        if note is None:
            raise HTTPException(status_code=404, detail="Clinical note not found")
        if note.get("status") != "draft":
            raise HTTPException(status_code=409, detail="Finalized notes cannot be edited; create an amendment")
        await db["clinical_notes"].update_one(
            {"tenant_id": str(principal.tenant_id), "id": str(note_id)},
            {"$set": {"content_reference": encrypt_clinical_text(payload.content_reference)}},
        )
        return {"id": str(note_id), "status": "draft"}
    return {}


@router.get("/patients")
async def doctor_patients(principal: Principal = Depends(require("clinical:read"))):
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        doctor = await _require_approved_doctor(db, principal)

        appointments = await db["appointments"].find({
            "tenant_id": principal.tenant_id,
            "doctor_id": doctor.get("id"),
        }).to_list(500)

        patient_ids = list(set(a.get("patient_id") for a in appointments if a.get("patient_id")))

        patients = []
        if patient_ids:
            patient_docs = await db["patients"].find({
                "tenant_id": principal.tenant_id,
                "$or": [{"id": {"$in": patient_ids}}, {"user_id": {"$in": patient_ids}}],
            }).to_list(200)

            for p in patient_docs:
                patients.append({
                    "id": p.get("id") or str(p.get("user_id")),
                    "full_name": p.get("full_name") or "Patient",
                    "email": p.get("email", ""),
                    "phone": p.get("phone", ""),
                    "preferred_language": p.get("preferred_language", "English"),
                })

        return patients
    return []


@router.get("/patients/{patient_id}")
async def doctor_patient_detail(patient_id: str, session: Any | None = None, principal: Principal = Depends(require("clinical:read"))):
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        doctor = await _require_approved_doctor(db, principal)

        appointments = await db["appointments"].find({
            "tenant_id": principal.tenant_id,
            "doctor_id": doctor.get("id"),
            "$or": [{"patient_id": str(patient_id)}, {"patient_id": str(patient_id).lower()}],
        }).sort("starts_at", -1).to_list(100)

        patient = await db["patients"].find_one({
            "tenant_id": principal.tenant_id,
            "$or": [{"id": str(patient_id)}, {"user_id": str(patient_id)}],
        })
        p_name = (patient.get("full_name") if patient else None) or "Patient"

        appointment_ids = [str(item.get("id") or item.get("_id")) for item in appointments]
        notes = await db["clinical_notes"].find({
            "tenant_id": str(principal.tenant_id),
            "doctor_id": str(doctor.get("id")),
            "$or": [
                {"appointment_id": {"$in": appointment_ids}},
                {"consultation_id": {"$in": appointment_ids}},
            ],
        }).sort("created_at", -1).to_list(100)
        appointment_map = {str(item.get("id") or item.get("_id")): item for item in appointments}

        return {
            "patient": {
                "id": str(patient_id),
                "full_name": p_name,
                "email": (patient.get("email") if patient else None) or "",
                "preferred_language": (patient.get("preferred_language") if patient else None) or "English",
            },
            "appointments": [
                {
                    "id": item.get("id") or str(item.get("_id")),
                    "starts_at": item.get("starts_at"),
                    "ends_at": item.get("ends_at"),
                    "status": item.get("status", "confirmed"),
                    "reason": item.get("type") or item.get("reason", "Consultation"),
                }
                for item in appointments
            ],
            "notes": [
                {
                    "id": item.get("id") or str(item.get("_id")),
                    "appointment_id": str(item.get("appointment_id") or item.get("consultation_id")),
                    "appointment_date": (appointment_map.get(str(item.get("appointment_id") or item.get("consultation_id"))) or {}).get("starts_at"),
                    "appointment_status": (appointment_map.get(str(item.get("appointment_id") or item.get("consultation_id"))) or {}).get("status"),
                    "status": item.get("status", "draft"),
                    "content_reference": decrypt_clinical_text(item.get("content_reference") or item.get("content", "")),
                    "created_at": item.get("created_at"),
                    "amendments": [
                        {
                            "id": amendment.get("id") or str(amendment.get("_id")),
                            "version": amendment.get("version", 1),
                            "content_reference": decrypt_clinical_text(amendment.get("content_reference", "")),
                            "created_at": amendment.get("created_at"),
                        }
                        for amendment in await db["clinical_note_amendments"].find({"tenant_id": str(principal.tenant_id), "note_id": str(item.get("id") or item.get("_id"))}).sort("version", 1).to_list(100)
                    ],
                }
                for item in notes
            ],
        }
    return {}


class FinalizeNotePayload(BaseModel):
    prescription_required: bool | None = None


@router.post("/appointments/{appointment_id}/notes/{note_id}/finalize")
async def finalize_note(
    appointment_id: str,
    note_id: str,
    payload: FinalizeNotePayload | None = None,
    session: Any | None = None,
    principal: Principal = Depends(require("clinical:write")),
):
    if isinstance(session, Principal):
        # Handle positional parameter alignment from legacy unit test callers
        principal = session
        session = None
        if not isinstance(payload, FinalizeNotePayload):
            payload = None
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        doctor = await _require_approved_doctor(db, principal)
        doc_id = str(doctor.get("id") or doctor.get("user_id") or principal.user_id)
        appointment = await db["appointments"].find_one({
            "tenant_id": str(principal.tenant_id),
            "$or": [
                {"id": str(appointment_id)},
                {"id": str(appointment_id).lower()},
                {"id": str(appointment_id).upper()},
            ],
        })
        if appointment is None:
            raise HTTPException(status_code=404, detail="Authorized clinical encounter not found")

        # Verify doctor ownership: doctor_id MUST match treating doctor
        apt_doc_id = str(appointment.get("doctor_id") or "")
        if apt_doc_id and apt_doc_id != doc_id and apt_doc_id != str(principal.user_id):
            raise HTTPException(status_code=403, detail="Unauthorized to finalize clinical encounter for another clinician")

        # Safeguard 1 & 2: Verify encounter actually occurred and prevent completing cancelled/unattended appointments
        apt_status = str(appointment.get("status", "")).lower()
        if apt_status in {"cancelled", "no_show"}:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot finalize an appointment with status '{apt_status}'. Only active encounters can be finalized."
            )

        has_encounter_evidence = (
            apt_status in {"checked_in", "in_progress", "completed"}
            or bool(appointment.get("checked_in_at"))
            or bool(appointment.get("started_at"))
            or bool(appointment.get("has_active_session"))
        )
        if not has_encounter_evidence:
            raise HTTPException(
                status_code=400,
                detail="Encounter check-in evidence is required before finalization. Patient must be checked in or consultation started."
            )

        note = await db["clinical_notes"].find_one({
            "tenant_id": str(principal.tenant_id),
            "id": str(note_id),
            "$or": [
                {"consultation_id": str(appointment_id)},
                {"appointment_id": str(appointment_id)},
            ],
        })
        if note is None:
            raise HTTPException(status_code=404, detail="Clinical note not found")
        if note.get("status") == "finalized":
            raise HTTPException(status_code=409, detail="Clinical note is already finalized")

        now_iso = datetime.now(UTC).isoformat()
        rx_required = payload.prescription_required if (payload and payload.prescription_required is not None) else appointment.get("prescription_required")
        if rx_required is None:
            raise HTTPException(
                status_code=400,
                detail="An explicit prescription decision (required or medically not required) is required before finalization."
            )

        # 1. Update clinical note status to finalized
        await db["clinical_notes"].update_one(
            {"tenant_id": str(principal.tenant_id), "id": str(note_id)},
            {"$set": {"status": "finalized", "finalized_at": now_iso, "prescription_required": rx_required}},
        )

        # 2. Update appointment status to "completed" atomically
        await db["appointments"].update_one(
            {"tenant_id": str(principal.tenant_id), "id": appointment["id"]},
            {"$set": {"status": "completed", "completed_at": now_iso, "prescription_required": rx_required, "updated_at": now_iso}},
        )

        # 3. Create or update consultation_summaries for Patient Portal & Insurance Claims
        sum_doc = {
            "id": f"sum-{secrets.token_hex(8)}",
            "tenant_id": str(principal.tenant_id),
            "appointment_id": str(appointment["id"]),
            "doctor_id": doc_id,
            "patient_id": str(appointment.get("patient_id")),
            "status": "finalized",
            "clinical_notes": note.get("content_reference"),
            "prescription_required": rx_required,
            "created_at": now_iso,
            "released_at": now_iso,
        }
        if not isinstance(db, dict) or "consultation_summaries" in db:
            await db["consultation_summaries"].update_one(
                {"tenant_id": str(principal.tenant_id), "appointment_id": str(appointment["id"])},
                {"$set": sum_doc},
                upsert=True,
            )

        return {"id": str(note_id), "status": "finalized", "appointment_status": "completed", "prescription_required": rx_required}
    return {}


@router.get("/notes/{note_id}/amendments")
async def note_amendments(note_id: str, principal: Principal = Depends(require("clinical:read"))):
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        doctor = await _require_approved_doctor(db, principal)
        note = await db["clinical_notes"].find_one({"tenant_id": str(principal.tenant_id), "doctor_id": str(doctor.get("id")), "id": str(note_id)})
        if note is None:
            raise HTTPException(status_code=404, detail="Clinical note not found")
        rows = await db["clinical_note_amendments"].find({"tenant_id": str(principal.tenant_id), "note_id": str(note_id)}).sort("version", 1).to_list(100)
        return [
            {
                "id": row.get("id") or str(row.get("_id")),
                "version": row.get("version", 1),
                "content_reference": decrypt_clinical_text(row.get("content_reference", "")),
                "created_at": row.get("created_at"),
            }
            for row in rows
        ]
    return []


@router.post("/notes/{note_id}/amend", status_code=201)
async def amend_note(note_id: str, payload: NotePayload, session: Any | None = None, principal: Principal = Depends(require("clinical:write"))):
    if get_settings().mongodb_enabled:
        db = mongo_database.database()
        doctor = await _require_approved_doctor(db, principal)
        note = await db["clinical_notes"].find_one({"tenant_id": str(principal.tenant_id), "doctor_id": str(doctor.get("id")), "id": str(note_id)})
        if note is None or note.get("status") != "finalized":
            raise HTTPException(status_code=409, detail="Only finalized notes can be amended")
        latest = await db["clinical_note_amendments"].find({"tenant_id": str(principal.tenant_id), "note_id": str(note_id)}).sort("version", -1).to_list(1)
        version = int(latest[0].get("version", 0)) + 1 if latest else 1
        raw_amendment = f"Reason:\n{payload.reason.strip()}\n\nChanged information:\n{payload.content_reference}"
        amendment = {
            "id": f"amend-{secrets.token_hex(8)}",
            "tenant_id": str(principal.tenant_id),
            "note_id": str(note_id),
            "author_id": str(principal.user_id),
            "version": version,
            "content_reference": encrypt_clinical_text(raw_amendment),
            "created_at": datetime.now(UTC).isoformat(),
        }
        await db["clinical_note_amendments"].insert_one(amendment)
        return {"id": amendment["id"], "version": version}
    return {}


# =============================================================================
# ON-DEMAND URGENT CARE QUEUE (Phase 3.3)
# =============================================================================

class UrgentCareToggle(BaseModel):
    active: bool


async def _get_urgent_care_doctor(db, principal: Principal, *, require_eligible: bool = False) -> dict:
    """Locate the doctor record without auto-approving ineligible clinicians."""
    if require_eligible:
        return await _require_approved_doctor(
            db,
            principal,
            detail="Only approved and active clinicians can access Express Urgent Care",
        )
    doctor = await _get_doctor_identity(db, principal)
    if doctor is None:
        raise HTTPException(status_code=403, detail="Approved clinician profile is required for Express Urgent Care")
    return doctor


def _is_urgent_care_eligible(doctor: dict) -> bool:
    return _is_doctor_consultation_eligible(doctor)


@router.post("/urgent-care/toggle")
async def toggle_urgent_care(
    payload: UrgentCareToggle,
    principal: Principal = Depends(require("doctor:appointment:write")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _get_urgent_care_doctor(db, principal, require_eligible=payload.active)

    await db["doctors"].update_one(
        {"tenant_id": str(principal.tenant_id), "id": str(doctor["id"])},
        {"$set": {"urgent_care_duty": payload.active, "urgent_care_updated_at": datetime.now(UTC).isoformat()}},
    )
    return {
        "urgent_care_duty": payload.active,
        "urgent_care_eligible": _is_urgent_care_eligible(doctor),
        "doctor_id": str(doctor["id"]),
    }


@router.get("/urgent-care/queue")
async def get_urgent_care_queue(
    principal: Principal = Depends(require("doctor:appointment:read")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _require_approved_doctor(
        db,
        principal,
        detail="Approved and active clinician access is required to view the Express Urgent Care queue",
    )
    eligible = _is_urgent_care_eligible(doctor)

    cursor = db["urgent_care_queue"].find({
        "tenant_id": str(principal.tenant_id),
        "status": "waiting",
    }).sort("created_at", 1)

    items = []
    idx = 1
    async for doc in cursor:
        items.append({
            "ticket_id": doc["id"],
            "patient_id": doc["patient_id"],
            "patient_name": doc.get("patient_name", "Patient"),
            "chief_complaint": doc.get("chief_complaint", "Urgent Care Consult"),
            "urgency_level": doc.get("urgency_level", "moderate"),
            "contact_phone": doc.get("contact_phone", ""),
            "queue_position": idx,
            "created_at": doc.get("created_at"),
        })
        idx += 1

    return {
        "doctor_on_duty": bool(doctor.get("urgent_care_duty", False)) if eligible else False,
        "urgent_care_eligible": eligible,
        "waiting_patients": items,
        "queue_count": len(items),
    }


@router.post("/urgent-care/{ticket_id}/claim")
async def claim_urgent_care_ticket(
    ticket_id: str,
    principal: Principal = Depends(require("doctor:appointment:write")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _get_urgent_care_doctor(db, principal, require_eligible=True)

    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    end_iso = (now_dt + timedelta(minutes=15)).isoformat()
    appointment_id = str(uuid4())

    claimed = await db["urgent_care_queue"].find_one_and_update(
        {
            "tenant_id": str(principal.tenant_id),
            "id": str(ticket_id),
            "status": "waiting",
        },
        {
            "$set": {
                "status": "claimed",
                "doctor_id": str(doctor["id"]),
                "doctor_name": str(doctor.get("full_name") or "Clinician"),
                "appointment_id": appointment_id,
                "claimed_at": now_iso,
            }
        },
        return_document=True,
    )
    if not claimed:
        raise HTTPException(status_code=409, detail="Ticket has already been claimed or cancelled")

    appointment_doc = {
        "id": appointment_id,
        "tenant_id": str(principal.tenant_id),
        "patient_id": str(claimed["patient_id"]),
        "doctor_id": str(doctor["id"]),
        "starts_at": now_iso,
        "ends_at": end_iso,
        "status": "confirmed",
        "payment_status": "captured",
        "type": "urgent_care",
        "chief_complaint": claimed.get("chief_complaint"),
        "created_at": now_iso,
    }
    await db["appointments"].insert_one(appointment_doc)

    return {
        "ticket_id": ticket_id,
        "status": "claimed",
        "appointment_id": appointment_id,
        "doctor_name": str(doctor.get("full_name") or "Clinician"),
        "patient_name": claimed.get("patient_name"),
        "chief_complaint": claimed.get("chief_complaint"),
    }


# =============================================================================
# DOCTOR 72-HOUR POST-CONSULTATION FOLLOW-UP (Phase 1.3)
# =============================================================================

class FollowUpReply(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


@router.get("/appointments/{appointment_id}/follow-up")
async def doctor_get_follow_up(
    appointment_id: str,
    principal: Principal = Depends(require("doctor:appointment:read")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _require_approved_doctor(db, principal)

    appointment = await db["appointments"].find_one({
        "tenant_id": str(principal.tenant_id),
        "doctor_id": str(doctor["id"]),
        "$or": [{"id": str(appointment_id)}, {"id": str(appointment_id).lower()}],
    })
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found")

    chat_docs = await db["followup_chats"].find({
        "tenant_id": str(principal.tenant_id),
        "appointment_id": str(appointment["id"]),
    }).sort("created_at", 1).to_list(100)

    messages = [
        {
            "id": doc.get("id", str(doc.get("_id"))),
            "sender_role": doc.get("sender_role"),
            "sender_name": doc.get("sender_name"),
            "message": doc.get("message"),
            "created_at": doc.get("created_at"),
        }
        for doc in chat_docs
    ]

    return {
        "appointment_id": str(appointment["id"]),
        "patient_id": str(appointment.get("patient_id")),
        "messages": messages,
    }


@router.post("/appointments/{appointment_id}/follow-up", status_code=201)
async def doctor_reply_follow_up(
    appointment_id: str,
    payload: FollowUpReply,
    principal: Principal = Depends(require("doctor:appointment:write")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _require_approved_doctor(db, principal)

    appointment = await db["appointments"].find_one({
        "tenant_id": str(principal.tenant_id),
        "doctor_id": str(doctor["id"]),
        "$or": [{"id": str(appointment_id)}, {"id": str(appointment_id).lower()}],
    })
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found")

    msg_id = f"msg-{secrets.token_hex(6)}"
    now_iso = datetime.now(UTC).isoformat()
    chat_doc = {
        "id": msg_id,
        "tenant_id": str(principal.tenant_id),
        "appointment_id": str(appointment["id"]),
        "sender_id": str(doctor["id"]),
        "sender_role": "doctor",
        "sender_name": str(doctor.get("full_name") or "Clinician"),
        "message": payload.message.strip(),
        "created_at": now_iso,
    }
    await db["followup_chats"].insert_one(chat_doc)
    return chat_doc


# =============================================================================
# RECURRING AVAILABILITY & SHIFT TEMPLATES (Phase 2.1)
# =============================================================================

class RecurringAvailabilityPayload(BaseModel):
    days_of_week: list[int]  # 0=Monday, 6=Sunday
    start_time: str  # "HH:MM" e.g. "09:00"
    end_time: str  # "HH:MM" e.g. "17:00"
    slot_duration_minutes: int = 30
    weeks_ahead: int = 4
    start_date: str | None = None  # "YYYY-MM-DD" in doctor's timezone
    end_date: str | None = None  # "YYYY-MM-DD" inclusive in doctor's timezone
    dry_run: bool = False


async def _plan_recurring_slots(
    db: Any,
    tenant_id: str,
    doctor_doc: dict[str, Any],
    payload: RecurringAvailabilityPayload,
) -> dict[str, Any]:
    doctor_id = str(doctor_doc["id"])

    if not payload.days_of_week:
        raise HTTPException(status_code=422, detail="Please select at least one day of the week")
    invalid_days = [d for d in payload.days_of_week if not isinstance(d, int) or isinstance(d, bool) or d < 0 or d > 6]
    if invalid_days:
        raise HTTPException(status_code=422, detail="days_of_week values must be integers from 0 (Monday) to 6 (Sunday)")
    unique_days = set(payload.days_of_week)

    start_minute = _parse_hhmm(payload.start_time, "Start time")
    end_minute = _parse_hhmm(payload.end_time, "End time")
    if start_minute == end_minute:
        raise HTTPException(status_code=422, detail="End time must be after start time")
    is_overnight = end_minute < start_minute

    clinic_settings = await db["clinic_settings"].find_one({"tenant_id": tenant_id})
    clinic_timezone = _resolve_doctor_timezone_name(doctor_doc, clinic_settings)
    clinic_zone = get_safe_timezone(clinic_timezone)
    allowed_durations, _ = _resolve_duration_rules(clinic_settings, doctor_doc)

    if payload.slot_duration_minutes not in allowed_durations:
        allowed_label = ", ".join(str(d) for d in allowed_durations)
        raise HTTPException(
            status_code=422,
            detail=f"Invalid slot duration ({payload.slot_duration_minutes} min). Allowed durations: {allowed_label} minutes.",
        )

    total_shift_minutes = (24 * 60 + end_minute - start_minute) if is_overnight else (end_minute - start_minute)
    if total_shift_minutes < payload.slot_duration_minutes:
        raise HTTPException(
            status_code=422,
            detail=f"Shift window ({total_shift_minutes} min) is shorter than the selected slot duration ({payload.slot_duration_minutes} min).",
        )

    now_utc = datetime.now(UTC)
    now_local = now_utc.astimezone(clinic_zone)
    today = now_local.date()

    if payload.start_date is not None or payload.end_date is not None:
        start_d = _parse_iso_date(payload.start_date, "Start date") if payload.start_date else today
        if payload.end_date:
            end_d = _parse_iso_date(payload.end_date, "End date")
        else:
            if not (1 <= payload.weeks_ahead <= 16):
                raise HTTPException(status_code=422, detail="weeks_ahead must be between 1 and 16")
            end_d = start_d + timedelta(days=payload.weeks_ahead * 7 - 1)
        if end_d < start_d:
            raise HTTPException(status_code=422, detail="End date must be on or after start date")
        if end_d < today:
            raise HTTPException(status_code=422, detail="End date cannot be in the past")
        span_days = (end_d - start_d).days + 1
        if span_days > _DEFAULT_MAX_RECURRING_DAYS:
            raise HTTPException(
                status_code=422,
                detail=f"Recurring shift range cannot exceed {_DEFAULT_MAX_RECURRING_DAYS} days (16 weeks)",
            )
    else:
        if not (1 <= payload.weeks_ahead <= 16):
            raise HTTPException(status_code=422, detail="weeks_ahead must be between 1 and 16")
        start_d = today
        end_d = today + timedelta(days=payload.weeks_ahead * 7 - 1)
        span_days = (end_d - start_d).days + 1

    # Generate candidate future slots with timezone/DST safety
    candidates: list[tuple[datetime, datetime]] = []
    skipped_past_count = 0
    seen_candidate_starts: set[datetime] = set()

    for day_offset in range(span_days):
        target_date = start_d + timedelta(days=day_offset)
        if target_date.weekday() not in unique_days:
            continue
        total_end_minute = (24 * 60 + end_minute) if is_overnight else end_minute
        current_m = start_minute
        while current_m + payload.slot_duration_minutes <= total_end_minute:
            d = target_date
            m = current_m
            if m >= 24 * 60:
                d = target_date + timedelta(days=1)
                m -= 24 * 60
            hour, minute = m // 60, m % 60
            slot_start_local = datetime(d.year, d.month, d.day, hour, minute, tzinfo=clinic_zone)
            slot_start_utc = slot_start_local.astimezone(UTC)
            # Detect DST spring-forward non-existent local wall time
            round_trip = slot_start_utc.astimezone(clinic_zone)
            if (round_trip.year, round_trip.month, round_trip.day, round_trip.hour, round_trip.minute) != (d.year, d.month, d.day, hour, minute):
                current_m += payload.slot_duration_minutes
                continue

            slot_end_utc = slot_start_utc + timedelta(minutes=payload.slot_duration_minutes)
            if slot_start_utc <= now_utc:
                skipped_past_count += 1
            elif slot_start_utc not in seen_candidate_starts:
                seen_candidate_starts.add(slot_start_utc)
                candidates.append((slot_start_utc, slot_end_utc))
            current_m += payload.slot_duration_minutes

    if not candidates:
        return {
            "timezone": clinic_timezone,
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "slot_duration_minutes": payload.slot_duration_minutes,
            "total_candidates": 0,
            "creatable": [],
            "conflicting_slots": [],
            "skipped_past_count": skipped_past_count,
        }

    window_start = min(s for s, _ in candidates)
    window_end = max(e for _, e in candidates)

    existing_slots = await _fetch_active_slots_in_window(db, tenant_id, doctor_id, window_start, window_end)
    active_appointments = await _fetch_active_appointments_in_window(db, tenant_id, doctor_id, window_start, window_end)

    creatable: list[tuple[datetime, datetime]] = []
    conflicting_slots: list[dict[str, str]] = []

    for s_utc, e_utc in sorted(candidates, key=lambda pair: pair[0]):
        reason: str | None = None
        for _, ex_s, ex_e, _ in existing_slots:
            if ex_s == s_utc and ex_e == e_utc:
                reason = "duplicate_slot"
                break
            if ex_s < e_utc and ex_e > s_utc:
                reason = "overlaps_existing_slot"
                break
        if reason is None:
            for _, ap_s, ap_e, _ in active_appointments:
                if ap_s < e_utc and ap_e > s_utc:
                    reason = "overlaps_booked_appointment"
                    break
        if reason is None:
            for prev_s, prev_e in creatable:
                if prev_s < e_utc and prev_e > s_utc:
                    reason = "overlaps_generated_slot"
                    break

        if reason is not None:
            conflicting_slots.append({
                "starts_at": s_utc.isoformat(),
                "ends_at": e_utc.isoformat(),
                "reason": reason,
            })
        else:
            creatable.append((s_utc, e_utc))

    return {
        "timezone": clinic_timezone,
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "slot_duration_minutes": payload.slot_duration_minutes,
        "total_candidates": len(candidates),
        "creatable": creatable,
        "conflicting_slots": conflicting_slots,
        "skipped_past_count": skipped_past_count,
    }


@router.post("/availability/recurring/preview")
async def preview_recurring_availability(
    payload: RecurringAvailabilityPayload,
    principal: Principal = Depends(require("doctor:availability:write")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _require_approved_doctor(db, principal)
    tenant_id = str(principal.tenant_id)
    plan = await _plan_recurring_slots(db, tenant_id, doctor, payload)
    creatable = [
        {"starts_at": s.isoformat(), "ends_at": e.isoformat(), "duration_minutes": plan["slot_duration_minutes"]}
        for s, e in plan["creatable"]
    ]
    conflicting = plan["conflicting_slots"]
    return {
        "dry_run": True,
        "timezone": plan["timezone"],
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "slot_duration_minutes": plan["slot_duration_minutes"],
        "total_candidates": plan["total_candidates"],
        "slots_to_create_count": len(creatable),
        "conflicting_count": len(conflicting),
        "skipped_past_count": plan["skipped_past_count"],
        "slots_to_create": creatable,
        "conflicting_slots": conflicting,
        "message": (
            f"Preview ready: {len(creatable)} slot(s) will be created, "
            f"{len(conflicting)} conflicting slot(s) will be skipped."
        ),
    }


@router.post("/availability/recurring", status_code=201)
async def create_recurring_availability(
    payload: RecurringAvailabilityPayload,
    principal: Principal = Depends(require("doctor:availability:write")),
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _require_approved_doctor(db, principal)
    tenant_id = str(principal.tenant_id)
    doctor_id = str(doctor["id"])

    if payload.dry_run:
        plan = await _plan_recurring_slots(db, tenant_id, doctor, payload)
        creatable = [
            {"starts_at": s.isoformat(), "ends_at": e.isoformat(), "duration_minutes": plan["slot_duration_minutes"]}
            for s, e in plan["creatable"]
        ]
        conflicting = plan["conflicting_slots"]
        return {
            "dry_run": True,
            "slots_created": 0,
            "slots_to_create_count": len(creatable),
            "conflicting_count": len(conflicting),
            "skipped_count": len(conflicting),
            "skipped_past_count": plan["skipped_past_count"],
            "slots_to_create": creatable,
            "conflicting_slots": conflicting,
            "timezone": plan["timezone"],
            "start_date": plan["start_date"],
            "end_date": plan["end_date"],
            "message": (
                f"Preview ready: {len(creatable)} slot(s) will be created, "
                f"{len(conflicting)} conflicting slot(s) will be skipped."
            ),
        }

    async with _acquire_doctor_availability_lock(db, tenant_id, doctor_id):
        plan = await _plan_recurring_slots(db, tenant_id, doctor, payload)
        conflicting_slots = list(plan["conflicting_slots"])
        created_slots: list[dict[str, Any]] = []
        now_utc_iso = datetime.now(UTC).isoformat()

        for slot_start_utc, slot_end_utc in plan["creatable"]:
            slot_id = f"slot-{secrets.token_hex(6)}"
            slot_doc = {
                "id": slot_id,
                "tenant_id": tenant_id,
                "doctor_id": doctor_id,
                "starts_at": slot_start_utc.isoformat(),
                "ends_at": slot_end_utc.isoformat(),
                "duration_minutes": plan["slot_duration_minutes"],
                "status": "available",
                "booked": False,
                "created_at": now_utc_iso,
            }
            try:
                await db["doctor_availability"].insert_one(slot_doc)
            except DuplicateKeyError:
                conflicting_slots.append({
                    "starts_at": slot_start_utc.isoformat(),
                    "ends_at": slot_end_utc.isoformat(),
                    "reason": "duplicate_slot",
                })
                continue

            # Defense-in-depth race check: only roll back if STILL unbooked/available
            race_hits = await _fetch_active_slots_in_window(
                db, tenant_id, doctor_id, slot_start_utc, slot_end_utc, exclude_id=slot_id
            )
            if race_hits:
                my_key = (now_utc_iso, slot_id)
                other_booked = any(
                    bool(doc.get("booked"))
                    or bool(doc.get("is_booked"))
                    or str(doc.get("status") or "").lower() in {"booked", "reserved"}
                    for _, _, _, doc in race_hits
                )
                lost_race = other_booked or any(
                    (str(doc.get("created_at") or ""), other_id) < my_key
                    for other_id, _, _, doc in race_hits
                )
                if lost_race and await _safe_rollback_unbooked_slot(db, tenant_id, doctor_id, slot_id):
                    conflicting_slots.append({
                        "starts_at": slot_start_utc.isoformat(),
                        "ends_at": slot_end_utc.isoformat(),
                        "reason": "overlaps_existing_slot",
                    })
                    continue

            created_slots.append({
                "id": slot_id,
                "starts_at": slot_start_utc.isoformat(),
                "ends_at": slot_end_utc.isoformat(),
                "duration_minutes": plan["slot_duration_minutes"],
            })

    conflicting_count = len(conflicting_slots)
    summary_suffix = (
        f" ({conflicting_count} conflicting slot{'s' if conflicting_count != 1 else ''} skipped)."
        if conflicting_count > 0
        else "."
    )
    range_desc = (
        f"from {plan['start_date']} to {plan['end_date']}"
        if payload.start_date or payload.end_date
        else f"over {payload.weeks_ahead} week{'s' if payload.weeks_ahead != 1 else ''}"
    )
    return {
        "slots_created": len(created_slots),
        "conflicting_count": conflicting_count,
        "skipped_count": conflicting_count,
        "skipped_past_count": plan["skipped_past_count"],
        "created_slots": created_slots,
        "conflicting_slots": conflicting_slots,
        "timezone": plan["timezone"],
        "start_date": plan["start_date"],
        "end_date": plan["end_date"],
        "message": f"Successfully generated {len(created_slots)} recurring consultation slot{'s' if len(created_slots) != 1 else ''} {range_desc}{summary_suffix}",
    }


# =============================================================================
# DOCTOR PAYOUTS & SECTION 194J 10% TDS (Phase 2.2)
# =============================================================================

@router.get("/payouts")
async def doctor_get_payouts(
    principal: Principal = Depends(require("doctor:appointment:read")),
    financial_year: str | None = None,
    time_range: str = "all",
):
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _require_approved_doctor(db, principal)

    from teleconsult.services.payout_ledger import compute_verified_payout_ledger

    ledger = await compute_verified_payout_ledger(
        db,
        str(principal.tenant_id),
        doctor_id=str(doctor["id"]),
        financial_year=financial_year,
        time_range=time_range,
    )

    return {
        "doctor_id": str(doctor["id"]),
        "doctor_name": str(doctor.get("full_name") or "Clinician"),
        **ledger,
    }


# =============================================================================
# PHASE 3 (F-08): DOCTOR PERFORMANCE-LINKED PAYOUT TIER
# =============================================================================

class DoctorPerformanceTierResponse(BaseModel):
    doctor_id: str
    doctor_name: str
    tier: str  # "Platinum" | "Gold" | "Silver" | "Standard"
    multiplier: float
    bonus_percentage: float
    punctuality_rate: float | None = None
    avg_rating: float | None = None
    completed_consultations: int
    base_net_payout_inr: float
    earned_performance_bonus_inr: float
    total_net_payout_inr: float
    tier_qualifications: dict[str, Any]
    next_tier_progress: dict[str, Any]


@router.get("/payouts/performance-tier", response_model=DoctorPerformanceTierResponse)
async def get_doctor_performance_tier(
    principal: Principal = Depends(require("doctor:appointment:read")),
):
    """Retrieve doctor's dynamic performance multiplier, punctuality KPI, and tier payout calculation."""
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _require_approved_doctor(db, principal)
    doc_id = str(doctor["id"])
    tenant_id = str(principal.tenant_id)

    from teleconsult.modules.admin.routes import _collect_real_ratings, _cursor_to_list
    from teleconsult.services.payout_ledger import compute_verified_payout_ledger

    completed_apts, doc_ledger = await asyncio.gather(
        _cursor_to_list(
            find_with_projection(
                db["appointments"],
                {
                    "tenant_id": tenant_id,
                    "doctor_id": doc_id,
                    "status": "completed",
                },
                projection={
                    "_id": 0,
                    "id": 1,
                    "doctor_id": 1,
                    "starts_at": 1,
                    "created_at": 1,
                    "patient_rating": 1,
                    "rating": 1,
                    "satisfaction_rating": 1,
                    "feedback_rating": 1,
                },
            ),
            1000,
        ),
        compute_verified_payout_ledger(db, tenant_id, doctor_id=doc_id),
    )
    completed_count = len(completed_apts)
    base_net_inr = float(doc_ledger.get("total_net_payable_inr") or 0.0)

    # 3. Dynamic KPI evaluations from real records (no hardcoded fallback ratings)
    raw_punctuality = doctor.get("punctuality_rate")
    punctuality_rate: float | None = float(raw_punctuality) if raw_punctuality is not None else None

    real_ratings = await _collect_real_ratings(db, tenant_id, completed_apts, None, None, doctor_id=doc_id)
    if real_ratings:
        avg_rating: float | None = sum(real_ratings) / len(real_ratings)
    elif doctor.get("avg_rating") is not None:
        avg_rating = float(doctor["avg_rating"])
    else:
        avg_rating = None

    if punctuality_rate is not None and avg_rating is not None and punctuality_rate >= 0.95 and avg_rating >= 4.8:
        tier = "Platinum"
        multiplier = 1.20
        bonus_pct = 20.0
        qualifications = {
            "title": "Platinum Tier Clinical Partner",
            "perks": "Top listing priority, +20% fee multiplier, dedicated priority support",
            "status": "Maximum tier unlocked",
        }
        next_progress = {
            "current_tier": "Platinum",
            "is_max_tier": True,
            "next_tier": None,
            "required_punctuality": None,
            "required_rating": None,
        }
    elif punctuality_rate is not None and avg_rating is not None and punctuality_rate >= 0.88 and avg_rating >= 4.5:
        tier = "Gold"
        multiplier = 1.10
        bonus_pct = 10.0
        qualifications = {
            "title": "Gold Tier Clinical Partner",
            "perks": "Verified badge, +10% fee multiplier, preferred booking slots",
            "status": "Active",
        }
        next_progress = {
            "current_tier": "Gold",
            "is_max_tier": False,
            "next_tier": "Platinum",
            "required_punctuality": "≥ 95% on-time starts",
            "required_rating": "≥ 4.80 / 5.0 patient CSAT",
        }
    elif (punctuality_rate is not None and punctuality_rate >= 0.80) or (avg_rating is not None and avg_rating >= 4.0):
        tier = "Silver"
        multiplier = 1.05
        bonus_pct = 5.0
        qualifications = {
            "title": "Silver Tier Clinical Partner",
            "perks": "+5% fee multiplier",
            "status": "Active",
        }
        next_progress = {
            "current_tier": "Silver",
            "is_max_tier": False,
            "next_tier": "Gold",
            "required_punctuality": "≥ 88% on-time starts",
            "required_rating": "≥ 4.50 / 5.0 patient CSAT",
        }
    else:
        tier = "Standard"
        multiplier = 1.00
        bonus_pct = 0.0
        qualifications = {
            "title": "Standard Practice Tier",
            "perks": "Base statutory fee schedule",
            "status": "Base tier",
        }
        next_progress = {
            "current_tier": "Standard",
            "is_max_tier": False,
            "next_tier": "Silver",
            "required_punctuality": "≥ 80% on-time starts",
            "required_rating": "≥ 4.00 / 5.0 patient CSAT",
        }

    bonus_inr = round(base_net_inr * (bonus_pct / 100.0), 2)
    total_payout_inr = round(base_net_inr + bonus_inr, 2)

    return DoctorPerformanceTierResponse(
        doctor_id=doc_id,
        doctor_name=str(doctor.get("full_name") or "Clinician"),
        tier=tier,
        multiplier=multiplier,
        bonus_percentage=bonus_pct,
        punctuality_rate=round(punctuality_rate * 100, 1) if punctuality_rate is not None else None,
        avg_rating=round(avg_rating, 2) if avg_rating is not None else None,
        completed_consultations=completed_count,
        base_net_payout_inr=round(base_net_inr, 2),
        earned_performance_bonus_inr=bonus_inr,
        total_net_payout_inr=total_payout_inr,
        tier_qualifications=qualifications,
        next_tier_progress=next_progress,
    )


# =============================================================================
# PHASE 3 (F-09): SPECIALTY MULTI-DISCIPLINARY VIRTUAL BOARD
# =============================================================================

class InviteSpecialistRequest(BaseModel):
    specialist_doctor_id: str
    specialty: str
    clinical_rationale: str
    urgency: str = "routine"  # "routine" | "urgent" | "stat"


class VirtualBoardMember(BaseModel):
    id: str
    appointment_id: str
    specialist_doctor_id: str
    specialist_name: str
    specialty: str
    invited_by_doctor_id: str
    clinical_rationale: str
    urgency: str
    status: str  # "invited" | "joined" | "contributed"
    invited_at: str
    joined_at: str | None = None


class BoardNoteCreateRequest(BaseModel):
    clinical_observation: str
    specialty_recommendation: str


class BoardNoteRecord(BaseModel):
    id: str
    appointment_id: str
    author_doctor_id: str
    author_name: str
    author_specialty: str
    clinical_observation: str
    specialty_recommendation: str
    created_at: str


@router.post("/consultations/{appointment_id}/invite-specialist")
async def invite_specialist_to_board(
    appointment_id: str,
    payload: InviteSpecialistRequest,
    principal: Principal = Depends(require("doctor:appointment:write")),
):
    """Invite a consulting specialist (e.g. Oncology, Cardiology, Endocrinology) into the active session."""
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _require_approved_doctor(db, principal)
    tenant_id = str(principal.tenant_id)
    doc_id = str(doctor["id"])

    # Locate target specialist
    specialist = await db["doctors"].find_one({
        "tenant_id": tenant_id,
        "$or": [{"id": payload.specialist_doctor_id}, {"user_id": payload.specialist_doctor_id}],
    })
    specialist_name = (specialist or {}).get("full_name") or f"Dr. {payload.specialist_doctor_id}"

    invite_id = f"board-inv-{secrets.token_hex(6)}"
    now_iso = datetime.now(UTC).isoformat()

    board_doc = {
        "id": invite_id,
        "appointment_id": appointment_id,
        "tenant_id": tenant_id,
        "specialist_doctor_id": payload.specialist_doctor_id,
        "specialist_name": specialist_name,
        "specialty": payload.specialty,
        "invited_by_doctor_id": doc_id,
        "invited_by_doctor_name": str(doctor.get("full_name") or "Attending Clinician"),
        "clinical_rationale": payload.clinical_rationale,
        "urgency": payload.urgency,
        "status": "invited",
        "invited_at": now_iso,
        "joined_at": None,
    }

    await db["consultation_virtual_boards"].insert_one(board_doc)

    # Dispatch notification to invited specialist
    await db["notifications"].insert_one({
        "id": f"notif-{secrets.token_hex(8)}",
        "tenant_id": tenant_id,
        "recipient_id": payload.specialist_doctor_id,
        "recipient_role": "doctor",
        "title": f"Virtual Board Consultation Invite ({payload.urgency.upper()})",
        "message": f"{doctor.get('full_name')} requested a cross-specialty joint consult for visit #{appointment_id[:8]}. Rationale: {payload.clinical_rationale}",
        "priority": "urgent" if payload.urgency in {"urgent", "stat"} else "high",
        "read": False,
        "created_at": now_iso,
    })

    return {
        "status": "invited",
        "invite_id": invite_id,
        "appointment_id": appointment_id,
        "specialist_name": specialist_name,
        "specialty": payload.specialty,
        "urgency": payload.urgency,
    }


@router.get("/consultations/{appointment_id}/board-members", response_model=list[VirtualBoardMember])
async def get_virtual_board_members(
    appointment_id: str,
    principal: Principal = Depends(require("doctor:appointment:read")),
):
    """List consulting specialists invited to and participating in the multidisciplinary board."""
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    await _require_approved_doctor(db, principal)
    tenant_id = str(principal.tenant_id)

    cursor = db["consultation_virtual_boards"].find({
        "tenant_id": tenant_id,
        "appointment_id": appointment_id,
    }).sort("invited_at", 1)

    members: list[VirtualBoardMember] = []
    async for doc in cursor:
        members.append(
            VirtualBoardMember(
                id=str(doc.get("id") or doc.get("_id")),
                appointment_id=str(doc.get("appointment_id")),
                specialist_doctor_id=str(doc.get("specialist_doctor_id")),
                specialist_name=str(doc.get("specialist_name") or "Specialist"),
                specialty=str(doc.get("specialty") or "General Medicine"),
                invited_by_doctor_id=str(doc.get("invited_by_doctor_id")),
                clinical_rationale=str(doc.get("clinical_rationale") or ""),
                urgency=str(doc.get("urgency") or "routine"),
                status=str(doc.get("status") or "invited"),
                invited_at=str(doc.get("invited_at")),
                joined_at=doc.get("joined_at"),
            )
        )
    return members


@router.post("/consultations/{appointment_id}/board-notes", response_model=BoardNoteRecord)
async def add_virtual_board_note(
    appointment_id: str,
    payload: BoardNoteCreateRequest,
    principal: Principal = Depends(require("doctor:appointment:write")),
):
    """Add an attributed cross-specialty clinical observation and recommendation to the board record."""
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    doctor = await _require_approved_doctor(db, principal)
    tenant_id = str(principal.tenant_id)
    doc_id = str(doctor["id"])
    now_iso = datetime.now(UTC).isoformat()

    note_id = f"bn-{secrets.token_hex(6)}"
    note_doc = {
        "id": note_id,
        "appointment_id": appointment_id,
        "tenant_id": tenant_id,
        "author_doctor_id": doc_id,
        "author_name": str(doctor.get("full_name") or "Specialist"),
        "author_specialty": str(doctor.get("specialty") or "Consulting Specialist"),
        "clinical_observation": payload.clinical_observation.strip(),
        "specialty_recommendation": payload.specialty_recommendation.strip(),
        "created_at": now_iso,
    }

    await db["consultation_virtual_board_notes"].insert_one(note_doc)

    # Mark specialist status as contributed
    await db["consultation_virtual_boards"].update_many(
        {"tenant_id": tenant_id, "appointment_id": appointment_id, "specialist_doctor_id": doc_id},
        {"$set": {"status": "contributed", "joined_at": now_iso}},
    )

    return BoardNoteRecord(
        id=note_id,
        appointment_id=appointment_id,
        author_doctor_id=doc_id,
        author_name=note_doc["author_name"],
        author_specialty=note_doc["author_specialty"],
        clinical_observation=note_doc["clinical_observation"],
        specialty_recommendation=note_doc["specialty_recommendation"],
        created_at=now_iso,
    )


@router.get("/consultations/{appointment_id}/board-notes", response_model=list[BoardNoteRecord])
async def get_virtual_board_notes(
    appointment_id: str,
    principal: Principal = Depends(require("doctor:appointment:read")),
):
    """List all attributed cross-specialty clinical notes recorded during the virtual board consultation."""
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    await _require_approved_doctor(db, principal)
    tenant_id = str(principal.tenant_id)

    cursor = db["consultation_virtual_board_notes"].find({
        "tenant_id": tenant_id,
        "appointment_id": appointment_id,
    }).sort("created_at", 1)

    notes: list[BoardNoteRecord] = []
    async for doc in cursor:
        notes.append(
            BoardNoteRecord(
                id=str(doc.get("id") or doc.get("_id")),
                appointment_id=str(doc.get("appointment_id")),
                author_doctor_id=str(doc.get("author_doctor_id")),
                author_name=str(doc.get("author_name") or "Specialist"),
                author_specialty=str(doc.get("author_specialty") or "Consultant"),
                clinical_observation=str(doc.get("clinical_observation")),
                specialty_recommendation=str(doc.get("specialty_recommendation")),
                created_at=str(doc.get("created_at")),
            )
        )
    return notes


# =============================================================================
# PHASE 4 (F-10): 3D PAIN & SYMPTOM VISUALIZER (CLINICIAN INSPECTION & ANNOTATION)
# =============================================================================

class DoctorPainAnnotationPayload(BaseModel):
    doctor_notes: str | None = None
    clinical_observations: list[str] = []
    differential_diagnosis: str | None = None
    additional_points: list[dict[str, Any]] = []


@router.get("/consultations/{appointment_id}/pain-map")
async def get_consultation_pain_map(
    appointment_id: str,
    principal: Principal = Depends(require("doctor:appointment:read")),
):
    """Retrieve patient's interactive 3D pain and symptom map for clinical review during consultation."""
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    await _require_approved_doctor(db, principal)
    tenant_id = str(principal.tenant_id)

    record = await db["appointment_pain_maps"].find_one({
        "tenant_id": tenant_id,
        "appointment_id": str(appointment_id),
    })

    if not record:
        return {
            "appointment_id": appointment_id,
            "patient_id": "",
            "points": [],
            "overall_severity": 0,
            "patient_notes": "",
            "doctor_notes": "",
            "last_updated_at": None,
            "annotated_by_doctor": False,
        }

    return {
        "appointment_id": str(record.get("appointment_id")),
        "patient_id": str(record.get("patient_id", "")),
        "points": record.get("points", []),
        "overall_severity": int(record.get("overall_severity", 0)),
        "patient_notes": record.get("patient_notes", ""),
        "doctor_notes": record.get("doctor_notes", ""),
        "last_updated_at": record.get("last_updated_at"),
        "annotated_by_doctor": bool(record.get("annotated_by_doctor")),
    }


@router.post("/consultations/{appointment_id}/pain-map")
async def annotate_consultation_pain_map(
    appointment_id: str,
    payload: DoctorPainAnnotationPayload,
    principal: Principal = Depends(require("doctor:appointment:write")),
):
    """Annotate the patient's 3D pain map with clinical palpation findings and doctor notes."""
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    tenant_id = str(principal.tenant_id)
    doc = await _require_approved_doctor(db, principal)
    now_iso = datetime.now(UTC).isoformat()

    existing = await db["appointment_pain_maps"].find_one({
        "tenant_id": tenant_id,
        "appointment_id": str(appointment_id),
    })

    points = existing.get("points", []) if existing else []
    if payload.additional_points:
        for p in payload.additional_points:
            p_dict = dict(p)
            if not p_dict.get("id"):
                p_dict["id"] = f"doc-pain-{secrets.token_hex(4)}"
            p_dict["annotated_by"] = doc.get("full_name", "Doctor")
            points.append(p_dict)

    update_dict = {
        "doctor_notes": payload.doctor_notes or (existing.get("doctor_notes") if existing else ""),
        "annotated_by_doctor": True,
        "points": points,
        "last_updated_at": now_iso,
    }

    await db["appointment_pain_maps"].update_one(
        {"tenant_id": tenant_id, "appointment_id": str(appointment_id)},
        {"$set": update_dict},
        upsert=True,
    )

    return {
        "status": "annotated",
        "appointment_id": appointment_id,
        "doctor_notes": update_dict["doctor_notes"],
        "total_points": len(points),
        "annotated_by_doctor": True,
        "last_updated_at": now_iso,
    }


# =============================================================================
# PHASE 4 (F-11): IN-CALL COLLABORATIVE TELECONSENT (CLINICIAN REQUEST)
# =============================================================================

class ClinicianTeleconsentRequestPayload(BaseModel):
    title: str = "Informed Telehealth Procedure & Treatment Consent"
    procedure_name: str
    procedure_description: str
    clauses: list[str] = [
        "I understand the nature, risks, and alternatives of the proposed clinical teleconsultation and treatment plan.",
        "I confirm voluntary agreement to clinical assessment and management via encrypted telecommunications.",
        "I confirm truthful disclosure of past medical conditions, ongoing medications, and known drug allergies.",
    ]
    risks_disclosed: list[str] = [
        "Inherent limitations of remote non-physical examination.",
        "Potential requirement for immediate in-person triage if emergency red flags arise.",
    ]
    urgency: str = "routine"


@router.post("/consultations/{appointment_id}/teleconsent/request")
async def request_in_call_teleconsent(
    appointment_id: str,
    payload: ClinicianTeleconsentRequestPayload,
    principal: Principal = Depends(require("doctor:appointment:write")),
):
    """Doctor dispatches an interactive teleconsent form directly to the patient during the live consultation."""
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    tenant_id = str(principal.tenant_id)
    doc = await _require_approved_doctor(db, principal)
    now_iso = datetime.now(UTC).isoformat()

    # Look up appointment to resolve patient_id
    appt = await db["appointments"].find_one({
        "tenant_id": tenant_id,
        "$or": [{"id": str(appointment_id)}, {"_id": str(appointment_id)}],
    })
    patient_id = appt.get("patient_id") if appt else "patient-unknown"

    consent_id = f"teleconsent-{secrets.token_hex(6)}"
    record = {
        "id": consent_id,
        "appointment_id": str(appointment_id),
        "tenant_id": tenant_id,
        "doctor_id": str(doc.get("id") or doc.get("user_id")),
        "doctor_name": str(doc.get("full_name") or "Attending Clinician"),
        "patient_id": str(patient_id),
        "title": payload.title,
        "procedure_name": payload.procedure_name,
        "procedure_description": payload.procedure_description,
        "clauses": payload.clauses,
        "risks_disclosed": payload.risks_disclosed,
        "urgency": payload.urgency,
        "status": "pending",
        "requested_at": now_iso,
    }

    await db["teleconsult_consents"].insert_one(record)

    # Dispatch high-priority patient notification
    await db["notifications"].insert_one({
        "id": f"notif-{secrets.token_hex(8)}",
        "tenant_id": tenant_id,
        "recipient_id": str(patient_id),
        "recipient_role": "patient",
        "title": "URGENT: Informed Teleconsent Signature Requested",
        "message": f"Dr. {doc.get('full_name', 'Doctor')} has requested your digital signature for: {payload.procedure_name}.",
        "priority": "high",
        "read": False,
        "created_at": now_iso,
    })

    return {
        "status": "requested",
        "consent_id": consent_id,
        "appointment_id": appointment_id,
        "patient_id": patient_id,
        "procedure_name": payload.procedure_name,
        "requested_at": now_iso,
    }


@router.get("/consultations/{appointment_id}/teleconsent/status")
async def get_consultation_teleconsent_status(
    appointment_id: str,
    principal: Principal = Depends(require("doctor:appointment:read")),
):
    """Retrieve all teleconsent requests and digital signature statuses for the current consultation encounter."""
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")
    db = mongo_database.database()
    await _require_approved_doctor(db, principal)
    tenant_id = str(principal.tenant_id)

    cursor = db["teleconsult_consents"].find({
        "tenant_id": tenant_id,
        "appointment_id": str(appointment_id),
    }).sort("requested_at", -1)

    items = []
    async for c in cursor:
        items.append({
            "id": str(c.get("id") or c.get("_id")),
            "appointment_id": str(c.get("appointment_id")),
            "title": str(c.get("title")),
            "procedure_name": str(c.get("procedure_name")),
            "status": str(c.get("status")),
            "requested_at": str(c.get("requested_at")),
            "signed_at": c.get("signed_at"),
            "signature_name": c.get("signature_name"),
            "cryptographic_seal_sha256": c.get("cryptographic_seal_sha256"),
            "urgency": str(c.get("urgency", "routine")),
        })
    return items





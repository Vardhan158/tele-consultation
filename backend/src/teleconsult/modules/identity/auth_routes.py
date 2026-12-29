import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import struct
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response, status

from teleconsult.adapters.email.templates import (
    render_recovery_email_html,
    render_verification_email_html,
)
from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import find_one_with_projection, mongo_database
from teleconsult.modules.identity.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    RecoveryRequest,
    RegisterRequest,
    ResendVerificationRequest,
    ResetPasswordRequest,
    VerifyEmailRequest,
)
from teleconsult.modules.patient_portal.avatar_storage import sanitize_avatar_url

router = APIRouter(prefix="/auth", tags=["authentication"])
GENERIC_AUTH_ERROR = "Unable to authenticate with those details"


def session_cookie_options() -> dict[str, object]:
    """Use secure cookie attributes outside local development."""
    settings = get_settings()
    is_dev = (settings.environment or "").strip().lower() in {"dev", "local", "test"}
    return {
        "httponly": True,
        "secure": not is_dev,
        "samesite": "lax" if is_dev else "none",
        "max_age": 8 * 3600,
        "path": "/",
    }


async def auth_database_session() -> AsyncIterator[None]:
    yield None


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 210_000)
    return f"pbkdf2_sha256$210000${salt.hex()}${derived.hex()}"


def password_matches(password: str, encoded: str) -> bool:
    try:
        _, rounds, salt, expected = encoded.split("$")
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(actual.hex(), expected)
    except (ValueError, TypeError):
        return False


def validate_password_strength(password: str, *, email: str = "", full_name: str = "") -> str | None:
    """Validate password complexity and return an error message or None if strong."""
    if not password or len(password) < 8:
        return "Password must be at least 8 characters long"
    if len(password) > 128:
        return "Password must be at most 128 characters long"
    if any(ch.isspace() for ch in password):
        return "Password must not contain spaces"
    if not re.search(r"[A-Z]", password):
        return "Password must include at least one uppercase letter"
    if not re.search(r"[a-z]", password):
        return "Password must include at least one lowercase letter"
    if not re.search(r"\d", password):
        return "Password must include at least one number"
    if not re.search(r"[^A-Za-z0-9]", password):
        return "Password must include at least one special character (e.g. !@#$%)"
    lower_pwd = password.lower()
    clean_email = (email or "").strip().lower()
    if clean_email:
        if lower_pwd == clean_email:
            return "Password cannot be the same as the email address"
        local_part = clean_email.split("@", 1)[0]
        if len(local_part) >= 4 and local_part in lower_pwd:
            return "Password must not contain the account email username"
    clean_name = (full_name or "").strip().lower()
    for part in clean_name.split():
        if len(part) >= 4 and part in lower_pwd:
            return "Password must not contain the account holder's name"
    return None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _is_dev_or_test_env(settings: Any) -> bool:
    return (getattr(settings, "environment", "") or "").strip().lower() in {"dev", "local", "test"}


def valid_totp(secret: str, code: str) -> bool:
    try:
        key = base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    except Exception:
        return False
    for counter in range(int(datetime.now(UTC).timestamp()) // 30 - 1, int(datetime.now(UTC).timestamp()) // 30 + 2):
        digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
        offset = digest[-1] & 15
        expected = str((struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7fffffff) % 1_000_000).zfill(6)
        if hmac.compare_digest(expected, code):
            return True
    return False


async def send_verification_email(email: str, code: str) -> None:
    html = render_verification_email_html(code)
    await send_brevo_email(
        email,
        "Verify your Kaizentrix Care account",
        f"Your verification code is {code}. It expires in 5 minutes.",
        html_content=html,
    )


async def send_recovery_email(email: str, token: str) -> None:
    html = render_recovery_email_html(token)
    await send_brevo_email(
        email,
        "Reset your Kaizentrix Care password",
        f"Use this password reset token within 15 minutes: {token}",
        html_content=html,
    )


async def _rollback_mongodb_registration(database: Any, user_id: str) -> None:
    try:
        await database["recovery_tokens"].delete_many({"user_id": user_id})
        await database["consents"].delete_many({"patient_id": user_id})
        await database["patients"].delete_many(
            {"$or": [{"user_id": user_id}, {"id": user_id}]}
        )
        await database["users"].delete_one({"id": user_id})
    except Exception:
        logging.getLogger("teleconsult.auth").exception(
            "Could not fully roll back failed registration for user %s", user_id
        )


async def send_brevo_email(
    email: str, subject: str, text: str, html_content: str | None = None
) -> None:
    settings = get_settings()
    sender = settings.brevo_sender_email or settings.email_from
    env_name = (settings.environment or "").strip().lower()
    if _is_dev_or_test_env(settings) and (not settings.brevo_api_key or not sender or env_name == "test"):
        logging.getLogger("teleconsult.auth").info(
            f"[TEST/DEV EMAIL FALLBACK] To: {email} | Subject: {subject}"
        )
        return
    if not settings.brevo_api_key or not sender:
        raise HTTPException(status_code=503, detail="Brevo email delivery is not configured")
    import aiohttp
    payload = {
        "sender": {"name": settings.brevo_sender_name, "email": sender},
        "to": [{"email": email}],
        "subject": subject,
        "textContent": text,
    }
    if html_content:
        payload["htmlContent"] = html_content

    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as client:
            async with client.post(
                "https://api.brevo.com/v3/smtp/email",
                headers={
                    "accept": "application/json",
                    "api-key": settings.brevo_api_key,
                    "content-type": "application/json",
                },
                json=payload,
            ) as result:
                if result.status >= 400:
                    raise HTTPException(status_code=503, detail="Verification email could not be delivered")
    except (aiohttp.ClientError, TimeoutError):
        logging.getLogger("teleconsult.auth").exception("Brevo email request failed")
        raise HTTPException(
            status_code=503,
            detail="Verification email service is temporarily unavailable; please retry",
        ) from None


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, response: Response) -> dict[str, str]:
    if payload.full_name.strip() != payload.full_name or len(payload.full_name.strip()) < 2:
        raise HTTPException(status_code=422, detail="Enter a valid full name")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=422, detail="Passwords do not match")
    if not payload.terms_accepted:
        raise HTTPException(status_code=422, detail="Terms and privacy acknowledgment is required")
    email = payload.email.strip().lower()

    settings = get_settings()
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="MongoDB is enabled but not connected")
    if not settings.brevo_api_key or not (settings.brevo_sender_email or settings.email_from):
        if not _is_dev_or_test_env(settings):
            raise HTTPException(status_code=503, detail="Email delivery is not configured")

    from pymongo.errors import DuplicateKeyError

    database = mongo_database.database()
    existing_user = await database["users"].find_one(
        {"tenant_id": settings.default_tenant_id, "email": email}
    )
    # E2E_OTP is strictly a local development/test convenience.  Never read it
    # for production-like environments, even if it remains in the process env.
    dev_otp = os.getenv("E2E_OTP") if _is_dev_or_test_env(settings) else None
    if _is_dev_or_test_env(settings) and not dev_otp:
        dev_otp = "123456"
    if existing_user and existing_user.get("verified_at") is None:
        now = datetime.now(UTC)
        code = dev_otp or f"{secrets.randbelow(1_000_000):06d}"
        await database["recovery_tokens"].update_many(
            {"user_id": existing_user["id"], "used_at": None},
            {"$set": {"used_at": now, "invalidated": True}},
        )
        token_id = str(uuid4())
        await database["recovery_tokens"].insert_one(
            {
                "id": token_id,
                "user_id": existing_user["id"],
                "token_hash": token_hash(code),
                "expires_at": now + timedelta(minutes=10),
                "used_at": None,
                "attempts": 0,
                "created_at": now,
            }
        )
        try:
            await send_verification_email(email, code)
        except HTTPException:
            await database["recovery_tokens"].delete_one({"id": token_id})
            raise
        return {
            "status": "verification_required",
            "user_id": existing_user["id"],
            "email": email,
        }
    if existing_user:
        raise HTTPException(status_code=409, detail="An account with this email already exists. Please sign in.")
    user_id = str(uuid4())
    now = datetime.now(UTC)
    code = dev_otp or f"{secrets.randbelow(1_000_000):06d}"
    user = {
        "id": user_id,
        "tenant_id": settings.default_tenant_id,
        "full_name": payload.full_name.strip(),
        "email": email,
        "mobile_number": payload.mobile_number,
        "password_hash": await asyncio.to_thread(password_hash, payload.password),
        "terms_version": payload.terms_version,
        "terms_accepted_at": now,
        "verified_at": None,
        "role": "patient",
        "mfa_enabled": False,
        "created_at": now,
    }
    registration_stage = "user"
    try:
        await database["users"].insert_one(user)
        registration_stage = "patient"
        await database["patients"].insert_one({
            "id": user_id, "user_id": user_id, "tenant_id": settings.default_tenant_id,
            "full_name": user["full_name"], "email": email,
            "phone": payload.mobile_number, "created_at": now,
        })
        registration_stage = "consent"
        await database["consents"].insert_one({
            "id": str(uuid4()), "tenant_id": settings.default_tenant_id,
            "patient_id": user_id, "consent_type": "registration_terms",
            "version": payload.terms_version, "created_at": now,
        })
        registration_stage = "verification_token"
        await database["recovery_tokens"].insert_one({
            "id": str(uuid4()), "user_id": user_id,
            "token_hash": token_hash(code),
            "expires_at": now + timedelta(minutes=10), "used_at": None,
            "attempts": 0, "created_at": now,
        })
        registration_stage = "verification_email"
        await send_verification_email(email, code)
    except DuplicateKeyError:
        await _rollback_mongodb_registration(database, user_id)
        raise HTTPException(status_code=409, detail="An account with this email already exists. Please sign in.") from None
    except HTTPException:
        await _rollback_mongodb_registration(database, user_id)
        raise
    except Exception:
        logging.getLogger("teleconsult.auth").exception(
            "Patient registration failed during %s", registration_stage
        )
        await _rollback_mongodb_registration(database, user_id)
        raise HTTPException(
            status_code=503,
            detail=f"Registration service is temporarily unavailable during {registration_stage}; please retry",
        ) from None
    return {"status": "verification_required", "user_id": user_id, "email": email}


@router.post("/login")
async def login(payload: LoginRequest, response: Response) -> dict[str, object]:
    settings = get_settings()
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="MongoDB is enabled but not connected")
    database = mongo_database.database()
    user = await database["users"].find_one({
        "tenant_id": settings.default_tenant_id,
        "email": payload.email.strip().lower(),
    })
    if user is None or not await asyncio.to_thread(password_matches, payload.password, user.get("password_hash", "")):
        await database["audit_logs"].insert_one({
            "id": str(uuid4()),
            "tenant_id": settings.default_tenant_id,
            "actor_id": (user or {}).get("id") or "unauthenticated",
            "action": "auth.login.failed",
            "target_id": "auth",
            "metadata": {"attempted_email": payload.email.strip().lower(), "reason": "invalid_credentials"},
            "created_at": datetime.now(UTC),
        })
        raise HTTPException(status_code=401, detail=GENERIC_AUTH_ERROR)
    now = datetime.now(UTC)
    if user.get("active") is False:
        raise HTTPException(status_code=403, detail="Account is deactivated; contact your administrator")
    if _is_restricted(user, now):
        raise HTTPException(status_code=423, detail="Account temporarily restricted; try again later")
    if user.get("verified_at") is None:
        raise HTTPException(status_code=403, detail="Email verification is required before sign in")
    totp_ok = False
    if user.get("mfa_enabled"):
        secret = user.get("mfa_secret")
        totp_ok = bool(payload.mfa_code and secret and valid_totp(secret, payload.mfa_code))
        recovery_hash = hashlib.sha256(payload.recovery_code.encode()).hexdigest() if payload.recovery_code else None
        recovery_ok = bool(recovery_hash and recovery_hash in (user.get("mfa_recovery_code_hashes") or []))
        if not totp_ok and not recovery_ok:
            await database["audit_logs"].insert_one({
                "id": str(uuid4()),
                "tenant_id": settings.default_tenant_id,
                "actor_id": user["id"],
                "action": "auth.login.mfa_failed",
                "target_id": user["id"],
                "metadata": {"reason": "mfa_verification_failed", "role": user.get("role")},
                "created_at": now,
            })
            raise HTTPException(status_code=401, detail="MFA verification is required")
        if recovery_ok:
            # Claim the recovery code atomically so concurrent requests cannot
            # both consume the same code.
            claimed = await database["users"].update_one(
                {
                    "tenant_id": settings.default_tenant_id,
                    "id": user["id"],
                    "mfa_recovery_code_hashes": recovery_hash,
                },
                {"$pull": {"mfa_recovery_code_hashes": recovery_hash}},
            )
            if not getattr(claimed, "modified_count", 0):
                raise HTTPException(status_code=401, detail="MFA verification is required")
    raw_token = secrets.token_urlsafe(48)
    await database["user_sessions"].insert_one({
        "id": secrets.token_hex(16), "tenant_id": settings.default_tenant_id,
        "user_id": user["id"], "token_hash": token_hash(raw_token),
        "expires_at": now + timedelta(hours=8),
        "mfa_verified": bool(user.get("mfa_enabled") and totp_ok),
        "last_seen_at": now,
        "created_at": now,
    })
    await database["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": settings.default_tenant_id,
        "actor_id": user["id"],
        "action": "auth.login.success",
        "target_id": user["id"],
        "metadata": {"role": user.get("role"), "login_type": "password_verified"},
        "created_at": now,
    })
    try:
        await database["users"].update_one(
            {"tenant_id": settings.default_tenant_id, "id": user["id"]},
            {"$set": {"last_activity_at": now}},
        )
    except Exception:
        pass
    response.set_cookie("teleconsult_session", raw_token, **session_cookie_options())
    return {
        "status": "authenticated", "user_id": user["id"],
        "full_name": user.get("full_name", "User"), "email": user.get("email", ""),
        "role": user.get("role", "patient"),
        "must_change_password": bool(user.get("must_change_password", False)),
        "token": raw_token,
    }


@router.post("/verify-email")
async def verify_email(payload: VerifyEmailRequest, response: Response) -> dict[str, str]:
    settings = get_settings()
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="MongoDB is enabled but not connected")
    database = mongo_database.database()
    email = payload.email.strip().lower()
    user = await database["users"].find_one({"tenant_id": settings.default_tenant_id, "email": email})
    if not user:
        raise HTTPException(status_code=400, detail="Invalid or expired verification code")

    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()

    token = await database["recovery_tokens"].find_one({
        "user_id": user["id"],
        "used_at": None,
        "$or": [
            {"expires_at": {"$gt": now_dt}},
            {"expires_at": {"$gt": now_iso}},
        ],
    }, sort=[("created_at", -1)])

    if token is None or token.get("attempts", 0) >= 5:
        raise HTTPException(status_code=400, detail="Invalid or expired verification code")

    clean_code = payload.code.strip()
    if not hmac.compare_digest(token.get("token_hash", ""), token_hash(clean_code)):
        await database["recovery_tokens"].update_one({"_id": token["_id"]}, {"$inc": {"attempts": 1}})
        raise HTTPException(status_code=400, detail="Invalid verification code")

    await database["recovery_tokens"].update_many(
        {"user_id": user["id"], "used_at": None},
        {"$set": {"used_at": now_dt}},
    )
    await database["users"].update_one({"_id": user["_id"]}, {"$set": {"verified_at": now_dt}})
    raw_token = secrets.token_urlsafe(48)
    await database["user_sessions"].insert_one({
        "id": secrets.token_hex(16), "tenant_id": settings.default_tenant_id,
        "user_id": user["id"], "token_hash": token_hash(raw_token),
        "expires_at": now_dt + timedelta(hours=8), "mfa_verified": False,
        "last_seen_at": now_dt,
        "created_at": now_dt,
    })
    try:
        await database["users"].update_one(
            {"tenant_id": settings.default_tenant_id, "id": user["id"]},
            {"$set": {"last_activity_at": now_dt}},
        )
    except Exception:
        pass
    response.set_cookie("teleconsult_session", raw_token, **session_cookie_options())
    doctor = await database["doctors"].find_one({"tenant_id": settings.default_tenant_id, "$or": [{"id": user["id"]}, {"user_id": user["id"]}]}) if user.get("role") == "doctor" else None
    return {
        "status": "authenticated",
        "user_id": user["id"],
        "full_name": user.get("full_name", "User"),
        "email": user["email"],
        "role": user.get("role", "patient"),
        "approval_status": doctor.get("approval_status", "pending") if doctor else "approved",
        "token": raw_token,
    }


@router.post("/resend-verification")
async def resend_verification(payload: ResendVerificationRequest) -> dict[str, str]:
    settings = get_settings()
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="MongoDB is enabled but not connected")
    database = mongo_database.database()
    email = payload.email.strip().lower()
    user = await database["users"].find_one({"tenant_id": settings.default_tenant_id, "email": email})
    if not user:
        return {"status": "sent", "message": "If the account exists, a new verification code has been dispatched."}

    now_dt = datetime.now(UTC)
    # Invalidate previous unused recovery tokens for this user
    await database["recovery_tokens"].update_many(
        {"user_id": user["id"], "used_at": None},
        {"$set": {"used_at": now_dt, "invalidated": True}},
    )

    # Generate new 6-digit OTP code & store as BSON Date expires_at
    code = f"{secrets.randbelow(1000000):06d}"
    await database["recovery_tokens"].insert_one({
        "id": str(uuid4()),
        "user_id": user["id"],
        "token_hash": token_hash(code),
        "expires_at": now_dt + timedelta(minutes=10),
        "used_at": None,
        "attempts": 0,
        "created_at": now_dt,
    })

    try:
        await send_verification_email(email, code)
    except Exception as e:
        logging.warning(f"Failed to send verification email to {email}: {e}")

    return {"status": "sent", "message": f"A new 6-digit verification code has been dispatched to {email}."}


def _extract_session_token(request: Request) -> str | None:
    raw_token = request.cookies.get("teleconsult_session")
    if raw_token:
        return raw_token
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        bearer = auth_header[7:].strip()
        return bearer or None
    return None


def _active_session_query(raw_token: str, tenant_id: str | None = None) -> dict[str, Any]:
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    query: dict[str, Any] = {
        "token_hash": token_hash(raw_token),
        "revoked_at": {"$exists": False},
        "$or": [
            {"expires_at": {"$gt": now_dt}},
            {"expires_at": {"$gt": now_iso}},
        ],
    }
    if tenant_id:
        query["tenant_id"] = tenant_id
    return query


def _is_restricted(user: dict[str, Any], now_dt: datetime) -> bool:
    restricted_until = user.get("restricted_until")
    if not restricted_until:
        return False
    if isinstance(restricted_until, str):
        try:
            restricted_until = datetime.fromisoformat(restricted_until.replace("Z", "+00:00"))
        except ValueError:
            return False
    if getattr(restricted_until, "tzinfo", None) is None:
        restricted_until = restricted_until.replace(tzinfo=UTC)
    return restricted_until > now_dt


def _dt_age_seconds(value: Any, now_dt: datetime) -> float | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return (now_dt - value).total_seconds()


async def _touch_session_activity(
    database: Any,
    *,
    sess_token_hash: str,
    tenant_id: str,
    user_id: str,
    now_dt: datetime,
    update_session: bool,
    update_user: bool,
) -> None:
    try:
        tasks = []
        if update_session:
            tasks.append(
                database["user_sessions"].update_one(
                    {"token_hash": sess_token_hash, "revoked_at": {"$exists": False}},
                    {"$set": {"last_seen_at": now_dt}, "$unset": {"disconnected_at": ""}},
                )
            )
        if update_user:
            tasks.append(
                database["users"].update_one(
                    {"tenant_id": tenant_id, "id": user_id},
                    {"$set": {"last_activity_at": now_dt}},
                )
            )
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    except Exception:
        pass


@router.get("/me")
async def get_me(request: Request) -> dict[str, object]:
    settings = get_settings()
    raw_token = _extract_session_token(request)
    if not raw_token:
        return {"authenticated": False}
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="Database unavailable")

    database = mongo_database.database()
    now_dt = datetime.now(UTC)
    sess_hash = token_hash(raw_token)
    session = await find_one_with_projection(
        database["user_sessions"],
        _active_session_query(raw_token),
        projection={
            "_id": 0,
            "tenant_id": 1,
            "user_id": 1,
            "last_seen_at": 1,
            "disconnected_at": 1,
        },
    )
    if not session:
        raise HTTPException(status_code=401, detail="Session expired or invalid")

    user_tenant_id = session.get("tenant_id", settings.default_tenant_id)
    user = await find_one_with_projection(
        database["users"],
        {"tenant_id": user_tenant_id, "id": session["user_id"]},
        projection={
            "_id": 1,
            "id": 1,
            "tenant_id": 1,
            "full_name": 1,
            "email": 1,
            "mobile_number": 1,
            "date_of_birth": 1,
            "gender": 1,
            "role": 1,
            "active": 1,
            "restricted_until": 1,
            "verified_at": 1,
            "must_change_password": 1,
            "avatar_url": 1,
            "last_activity_at": 1,
        },
    )
    if not user or user.get("active") is False or _is_restricted(user, now_dt):
        raise HTTPException(status_code=401, detail="Session expired or invalid")

    sess_age = _dt_age_seconds(session.get("last_seen_at"), now_dt)
    user_age = _dt_age_seconds(user.get("last_activity_at"), now_dt)
    need_sess_touch = bool(session.get("disconnected_at") is not None or sess_age is None or sess_age >= 60.0)
    need_user_touch = bool(user_age is None or user_age >= 60.0)
    if need_sess_touch or need_user_touch:
        asyncio.create_task(
            _touch_session_activity(
                database,
                sess_token_hash=sess_hash,
                tenant_id=user.get("tenant_id", settings.default_tenant_id),
                user_id=user["id"],
                now_dt=now_dt,
                update_session=need_sess_touch,
                update_user=need_user_touch,
            )
        )

    user_tenant_id = user.get("tenant_id", settings.default_tenant_id)
    role = user.get("role", "patient")
    approval_status = "approved"
    rejection_reason = None
    doc = None
    patient_doc = None
    if role == "doctor":
        doc = await find_one_with_projection(
            database["doctors"],
            {
                "tenant_id": user_tenant_id,
                "$or": [{"id": user["id"]}, {"user_id": user["id"]}, {"user_account_id": user["id"]}],
            },
            projection={
                "_id": 0,
                "approval_status": 1,
                "rejection_reason": 1,
                "avatar_url": 1,
                "date_of_birth": 1,
                "gender": 1,
            },
        )
        approval_status = doc.get("approval_status", "pending") if doc else "pending"
        rejection_reason = doc.get("rejection_reason") if doc else None
    else:
        patient_doc = await find_one_with_projection(
            database["patients"],
            {
                "tenant_id": user_tenant_id,
                "$or": [{"user_id": user["id"]}, {"id": user["id"]}],
            },
            projection={"_id": 0, "full_name": 1, "avatar_url": 1},
        )

    avatar_url = None
    if role == "doctor":
        if doc and doc.get("avatar_url"):
            avatar_url = sanitize_avatar_url(doc.get("avatar_url"))
    elif patient_doc and patient_doc.get("avatar_url"):
        avatar_url = sanitize_avatar_url(patient_doc.get("avatar_url"))

    if not avatar_url:
        avatar_url = sanitize_avatar_url(user.get("avatar_url"))
    elif user.get("avatar_url") != avatar_url:
        try:
            await database["users"].update_one(
                {"_id": user["_id"]},
                {"$set": {"avatar_url": avatar_url}},
            )
        except Exception:
            pass

    full_name = (patient_doc.get("full_name") if patient_doc and patient_doc.get("full_name") else None) or user.get("full_name")

    return {
        "authenticated": True, "user_id": user["id"],
        "tenant_id": user_tenant_id, "full_name": full_name,
        "email": user.get("email"), "phone": user.get("mobile_number"),
        "date_of_birth": user.get("date_of_birth") or (doc.get("date_of_birth") if role == "doctor" and doc else None),
        "gender": user.get("gender") or (doc.get("gender") if role == "doctor" and doc else None),
        "role": role,
        "approval_status": approval_status,
        "rejection_reason": rejection_reason,
        "email_verified": bool(user.get("verified_at")),
        "must_change_password": bool(user.get("must_change_password", False)),
        "avatar_url": avatar_url,
    }


@router.post("/change-password")
async def change_password_authenticated(
    payload: ChangePasswordRequest,
    request: Request,
) -> dict[str, Any]:
    settings = get_settings()
    if not mongo_database.enabled:
        raise HTTPException(status_code=503, detail="MongoDB is enabled but not connected")
    raw_token = _extract_session_token(request)
    if not raw_token:
        raise HTTPException(status_code=401, detail="Authentication required")
    database = mongo_database.database()
    now = datetime.now(UTC)
    session = await database["user_sessions"].find_one(_active_session_query(raw_token))
    if not session:
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    user = await database["users"].find_one({
        "tenant_id": session.get("tenant_id", settings.default_tenant_id),
        "id": session["user_id"],
    })
    if not user:
        raise HTTPException(status_code=401, detail="User account not found")
    if user.get("active") is False or _is_restricted(user, now):
        raise HTTPException(status_code=403, detail="Account is deactivated")
    if not await asyncio.to_thread(password_matches, payload.current_password, user.get("password_hash", "")):
        raise HTTPException(status_code=401, detail="Current password is incorrect")
    if await asyncio.to_thread(password_matches, payload.new_password, user.get("password_hash", "")):
        raise HTTPException(status_code=422, detail="New password must be different from your current password")
    strength_error = validate_password_strength(
        payload.new_password,
        email=user.get("email", ""),
        full_name=user.get("full_name", ""),
    )
    if strength_error:
        raise HTTPException(status_code=422, detail=strength_error)

    await database["users"].update_one(
        {"tenant_id": user["tenant_id"], "id": user["id"]},
        {
            "$set": {
                "password_hash": await asyncio.to_thread(password_hash, payload.new_password),
                "must_change_password": False,
                "password_changed_at": now,
                "updated_at": now,
            }
        },
    )
    # Revoke any other sessions/refresh tokens while keeping current session active
    await database["user_sessions"].update_many(
        {
            "tenant_id": user["tenant_id"],
            "user_id": user["id"],
            "token_hash": {"$ne": token_hash(raw_token)},
            "revoked_at": {"$exists": False},
        },
        {"$set": {"revoked_at": now}},
    )
    await database["refresh_tokens"].update_many(
        {
            "tenant_id": user["tenant_id"],
            "user_id": user["id"],
            "revoked_at": {"$exists": False},
        },
        {"$set": {"revoked_at": now}},
    )
    await database["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": user["tenant_id"],
        "actor_id": user["id"],
        "action": "auth.password_changed",
        "target_id": user["id"],
        "metadata": {"role": user.get("role")},
        "created_at": now,
    })
    return {"status": "password_updated", "must_change_password": False}


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response) -> None:
    raw_token = _extract_session_token(request)
    if raw_token:
        if mongo_database.enabled:
            now = datetime.now(UTC)
            await mongo_database.database()["user_sessions"].update_many(
                {"token_hash": token_hash(raw_token), "revoked_at": {"$exists": False}},
                {"$set": {"revoked_at": now, "disconnected_at": now}},
            )
    response.delete_cookie(
        "teleconsult_session",
        path="/",
        secure=bool(session_cookie_options()["secure"]),
        samesite=str(session_cookie_options()["samesite"]),
    )


@router.post("/recovery")
async def recovery(payload: RecoveryRequest) -> dict[str, str]:
    settings = get_settings()
    if not mongo_database.enabled:
        return {"status": "ok", "message": "If the account exists, a recovery email has been dispatched."}
    db = mongo_database.database()
    user = await db["users"].find_one({"tenant_id": settings.default_tenant_id, "email": payload.email.strip().lower()})
    if user:
        raw_token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        await db["recovery_tokens"].insert_one({
            "id": str(uuid4()),
            "user_id": user["id"],
            "token_hash": token_hash(raw_token),
            "expires_at": now + timedelta(minutes=15),
            "used_at": None,
            "attempts": 0,
            "created_at": now,
        })
        try:
            await send_recovery_email(user["email"], raw_token)
        except Exception:
            pass
    return {"status": "accepted", "message": "If the account exists, recovery instructions will be sent"}


@router.post("/recovery/reset")
async def reset_password(payload: ResetPasswordRequest) -> dict[str, str]:
    db = mongo_database.database()
    now = datetime.now(UTC)
    now_iso = now.isoformat()
    token_doc = await db["recovery_tokens"].find_one({
        "token_hash": token_hash(payload.token),
        "used_at": None,
        "$or": [
            {"expires_at": {"$gt": now}},
            {"expires_at": {"$gt": now_iso}},
        ],
    })
    if not token_doc:
        raise HTTPException(status_code=400, detail="Recovery token is invalid or expired")
    user = await db["users"].find_one({"id": token_doc["user_id"]})
    if not user:
        raise HTTPException(status_code=400, detail="Recovery token is invalid or expired")
    if user.get("active") is False or _is_restricted(user, now):
        raise HTTPException(status_code=403, detail="Account is deactivated or restricted")
    strength_error = validate_password_strength(
        payload.password,
        email=user.get("email", ""),
        full_name=user.get("full_name", ""),
    )
    if strength_error:
        raise HTTPException(status_code=422, detail=strength_error)
    await db["users"].update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "password_hash": await asyncio.to_thread(password_hash, payload.password),
                "must_change_password": False,
                "password_changed_at": now,
                "updated_at": now,
            }
        },
    )
    # Claim the token atomically after validation. Only the first concurrent
    # request matching used_at=None may proceed.
    claimed = await db["recovery_tokens"].update_one(
        {"_id": token_doc["_id"], "used_at": None},
        {"$set": {"used_at": now}},
    )
    if not getattr(claimed, "modified_count", 0):
        raise HTTPException(status_code=400, detail="Recovery token is invalid or expired")
    await db["user_sessions"].update_many(
        {"tenant_id": user["tenant_id"], "user_id": user["id"], "$or": [{"revoked_at": {"$exists": False}}, {"revoked_at": None}]},
        {"$set": {"revoked_at": now}},
    )
    await db["refresh_tokens"].update_many(
        {"tenant_id": user["tenant_id"], "user_id": user["id"], "$or": [{"revoked_at": {"$exists": False}}, {"revoked_at": None}]},
        {"$set": {"revoked_at": now}},
    )
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": user["tenant_id"],
        "actor_id": user["id"],
        "action": "auth.password_reset",
        "target_id": user["id"],
        "metadata": {"role": user.get("role")},
        "created_at": now,
    })
    return {"status": "password_updated"}

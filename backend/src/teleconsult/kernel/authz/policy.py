"""The single authorization entry point. Every non-public route must depend on require()."""
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, Request, status

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import find_one_with_projection, mongo_database


@dataclass(frozen=True)
class Principal:
    user_id: str
    tenant_id: str
    roles: frozenset[str]
    permissions: frozenset[str]
    mfa_verified: bool = False


async def get_principal(request: Request) -> Principal:
    """Resolve the authenticated principal.

    Validates session tokens against user_sessions and users, enforcing
    account active status, restriction state, password change requirements,
    and tenant scope. Never falls back to synthetic identities when a session
    cookie or Bearer token is supplied.
    """
    if request is not None and hasattr(request, "state"):
        cached = getattr(request.state, "_teleconsult_principal", None)
        if cached is not None:
            return cached

    raw_token = request.cookies.get("teleconsult_session")
    if not raw_token:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            raw_token = auth_header[7:].strip() or None

    if not raw_token:
        if get_settings().environment in {"dev", "local"}:
            if request.headers.get("X-Dev-Admin-Id"):
                user_id = request.headers["X-Dev-Admin-Id"]
                tenant_id = request.headers.get("X-Dev-Tenant-Id") or get_settings().default_tenant_id
                return Principal(
                    user_id=user_id,
                    tenant_id=tenant_id,
                    roles=frozenset({"clinic_admin", "admin"}),
                    permissions=frozenset({
                        "clinic:admin", "clinic:doctor:approve", "clinic:services:write", "clinic:schedule:write",
                        "doctor:profile:read", "doctor:payout:read", "audit:read", "support:read", "support:create",
                    }),
                )
            if request.headers.get("X-Dev-Doctor-Id"):
                user_id = request.headers["X-Dev-Doctor-Id"]
                tenant_id = request.headers.get("X-Dev-Tenant-Id") or get_settings().default_tenant_id
                return Principal(
                    user_id=user_id,
                    tenant_id=tenant_id,
                    roles=frozenset({"doctor"}),
                    permissions=frozenset({
                        "doctor:profile:read", "doctor:profile:write", "doctor:availability:read",
                        "doctor:availability:write", "doctor:appointment:read", "doctor:appointment:write",
                        "consultation:join", "consultation:admit", "consultation:complete", "clinical:read",
                        "clinical:write", "clinical:publish", "records:read", "prescription:read", "notification:read",
                        "support:read", "support:create",
                    }),
                )
            if request.headers.get("X-Dev-Patient-Id"):
                user_id = request.headers["X-Dev-Patient-Id"]
                tenant_id = request.headers.get("X-Dev-Tenant-Id") or get_settings().default_tenant_id
                return Principal(
                    user_id=user_id,
                    tenant_id=tenant_id,
                    roles=frozenset({"patient"}),
                    permissions=frozenset({"patient:profile:read", "patient:profile:write", "patient:intake:write", "directory:read", "appointment:create", "appointment:read", "appointment:write", "payment:create", "payment:read", "payment:verify", "payment:refund", "notification:read", "notification:retry", "consultation:join", "records:read", "records:upload", "prescription:read", "followup:read", "support:create", "support:read", "insurance:read", "insurance:write"}),
                )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

    if not mongo_database.enabled:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

    import hashlib
    database = mongo_database.database()
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    auth_session = await find_one_with_projection(
        database["user_sessions"],
        {
            "token_hash": token_hash,
            "revoked_at": {"$exists": False},
            "$or": [
                {"expires_at": {"$gt": now_iso}},
                {"expires_at": {"$gt": now_dt}},
            ],
        },
        projection={"_id": 0, "user_id": 1, "tenant_id": 1, "mfa_verified": 1},
    )
    if not auth_session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired or invalid")

    session_tenant = auth_session.get("tenant_id") or get_settings().default_tenant_id
    user = await find_one_with_projection(
        database["users"],
        {
            "tenant_id": session_tenant,
            "id": auth_session["user_id"],
        },
        projection={
            "_id": 0,
            "id": 1,
            "tenant_id": 1,
            "role": 1,
            "active": 1,
            "restricted_until": 1,
            "must_change_password": 1,
        },
    )
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired or invalid")
    if user.get("active") is False:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is deactivated")
    restricted_until = user.get("restricted_until")
    if restricted_until:
        if isinstance(restricted_until, str):
            try:
                restricted_until = datetime.fromisoformat(restricted_until.replace("Z", "+00:00"))
            except ValueError:
                restricted_until = None
        if restricted_until is not None:
            if getattr(restricted_until, "tzinfo", None) is None:
                restricted_until = restricted_until.replace(tzinfo=UTC)
            if restricted_until > now_dt:
                raise HTTPException(status_code=status.HTTP_423_LOCKED, detail="Account temporarily restricted")
    if user.get("must_change_password"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Password change required before accessing workspace")

    role = user.get("role", "patient")
    if role == "platform_admin":
        permissions = {
            "platform:admin", "platform:policy:read", "platform:policy:write",
            "clinic:admin", "clinic:doctor:read", "clinic:doctor:approve",
            "refund:read", "refund:approve",
            "support:read", "support:create", "audit:read",
        }
    elif role in {"clinic_admin", "admin"}:
        permissions = {
            "clinic:admin", "clinic:doctor:read", "clinic:doctor:approve",
            "platform:policy:read",
            "support:read", "support:create", "audit:read",
        }
    elif role == "doctor":
        permissions = {
            "doctor:profile:read", "doctor:profile:write", "doctor:availability:read",
            "doctor:availability:write", "doctor:appointment:read", "doctor:appointment:write",
            "consultation:join", "consultation:admit", "consultation:complete", "clinical:read",
            "clinical:write", "clinical:publish", "records:read", "prescription:read", "notification:read",
            "support:read", "support:create",
        }
    elif role == "support":
        permissions = {"support:agent", "support:read", "support:create", "platform:policy:read"}
    elif role == "support_supervisor":
        # Supervisors manage tickets and teams only; refund approval and clinical
        # record access are never implied by this role (Checkpoint 7).
        permissions = {"support:agent", "support:supervise", "refund:read", "support:read", "support:create", "platform:policy:read"}
    elif role in {"refund_supervisor", "supervisor", "finance"}:
        permissions = {"refund:read", "refund:approve", "platform:policy:read"}
    elif role in {"secops", "security_ops", "security_operations"}:
        permissions = {"secops:read"}
    elif role == "platform_support":
        permissions = {"support:read:scoped"}
    else:
        permissions = {
            "notification:read", "notification:retry", "patient:profile:read", "patient:profile:write",
            "patient:intake:write", "appointment:read", "appointment:create", "appointment:write",
            "records:read", "records:upload", "prescription:read", "followup:read", "support:read",
            "support:create", "payment:read", "payment:create", "payment:verify", "payment:refund",
            "directory:read", "consultation:join", "insurance:read", "insurance:write",
        }
    principal = Principal(
        user_id=user["id"], tenant_id=user["tenant_id"], roles=frozenset({role}),
        permissions=frozenset(permissions), mfa_verified=bool(auth_session.get("mfa_verified")),
    )
    if request is not None and hasattr(request, "state"):
        request.state._teleconsult_principal = principal
    return principal


def require(
    permission: str, *, step_up: bool = False
) -> Callable[..., Awaitable[Principal]]:
    """Dependency factory. Also add context checks (tenant, patient-clinician relationship,
    appointment, purpose) in the module's permissions.py / service layer."""

    async def _dependency(
        principal: Principal = Depends(get_principal),  # noqa: B008 - FastAPI idiom
    ) -> Principal:
        if permission not in principal.permissions:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
        if step_up and not principal.mfa_verified:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Step-up required")
        return principal

    setattr(_dependency, "_is_authz", True)  # noqa: B010 - marker checked by architecture test
    return _dependency

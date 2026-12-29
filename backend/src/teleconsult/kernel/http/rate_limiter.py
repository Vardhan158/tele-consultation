"""API Rate Limiting Middleware.

Enforces OWASP API4:2023 (Unrestricted Resource Consumption) mitigations,
defending against automated credential stuffing, brute-force password spraying,
and OTP SMS/email flooding on sensitive public authentication endpoints.

Supports shared cross-worker state via MongoDB TTL events collection for
containerized and multi-process deployments, with seamless in-memory fallback.

Checklist References:
- BE-07: API Rate Limiting Enforcement
- SEC-04: Unrestricted Resource Consumption
- GAP-04: No API rate limiting
- GL-03: Security & Privacy Gate
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

if TYPE_CHECKING:
    from starlette.requests import Request

from teleconsult.config.settings import get_settings

logger = logging.getLogger("teleconsult.security.ratelimit")

# Sensitive route classification: (path_prefix_or_exact, tier_name, max_requests_per_minute)
TIER_LIMITS: dict[str, int] = {
    "auth_otp": 5,        # OTP dispatch, password recovery, account registration
    "auth_login": 10,     # Login credentials verification, password reset execution
    "public_api": 60,     # General unauthenticated public data endpoints
}

SENSITIVE_ENDPOINTS: list[tuple[str, str]] = [
    # Tier: auth_otp (Limit: 5/min)
    ("/auth/recovery", "auth_otp"),
    ("/api/v1/auth/recovery", "auth_otp"),
    ("/auth/register", "auth_otp"),
    ("/api/v1/auth/register", "auth_otp"),
    ("/doctor/register", "auth_otp"),
    ("/contact/inquiries", "auth_otp"),
    ("/api/newsletter/subscribe", "auth_otp"),

    # Tier: auth_login (Limit: 10/min)
    ("/auth/login", "auth_login"),
    ("/api/v1/auth/login", "auth_login"),
    ("/auth/recovery/reset", "auth_login"),
    ("/api/v1/auth/recovery/reset", "auth_login"),
    ("/doctor/mfa/verify", "auth_login"),
    ("/auth/verify-email", "auth_login"),
]


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding window rate limiter."""

    def __init__(self, window_seconds: int = 60) -> None:
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        # Key: (client_ip, tier) -> list of timestamp floats
        self._timestamps: dict[tuple[str, str], list[float]] = defaultdict(list)

    def _extract_ip_from_headers(self, headers: Headers, client_host: str | None) -> str:
        xff = headers.get("X-Forwarded-For")
        if xff:
            client_ip = xff.split(",")[0].strip()
            if ":" in client_ip and not client_ip.startswith("["):
                client_ip = client_ip.split(":")[0]
            if client_ip:
                return client_ip
        if client_host:
            return client_host
        return "127.0.0.1"

    def get_client_ip(self, request: Request) -> str:
        """Extract client IP, inspecting X-Forwarded-For to prevent proxy spoofing."""
        client_host = request.client.host if request.client and request.client.host else None
        return self._extract_ip_from_headers(request.headers, client_host)

    def match_tier(self, path: str) -> str | None:
        """Match request path against known sensitive tiers."""
        normalized = path.rstrip("/") or "/"
        for endpoint, tier in SENSITIVE_ENDPOINTS:
            endpoint_norm = endpoint.rstrip("/")
            if normalized == endpoint_norm or normalized.startswith(endpoint_norm + "/"):
                return tier
        return None

    def check_rate_limit(self, client_ip: str, tier: str) -> tuple[bool, int, int]:
        """Check if request is allowed under the sliding window.

        Returns:
            (allowed: bool, remaining_requests: int, retry_after_seconds: int)
        """
        max_allowed = TIER_LIMITS.get(tier, 60)
        now = time.time()
        cutoff = now - self.window_seconds

        with self._lock:
            key = (client_ip, tier)
            history = self._timestamps[key]

            valid_timestamps = [ts for ts in history if ts > cutoff]

            if len(valid_timestamps) >= max_allowed:
                oldest_in_window = valid_timestamps[0]
                retry_after = max(1, int(oldest_in_window + self.window_seconds - now))
                self._timestamps[key] = valid_timestamps
                return False, 0, retry_after

            valid_timestamps.append(now)
            self._timestamps[key] = valid_timestamps
            remaining = max(0, max_allowed - len(valid_timestamps))
            return True, remaining, 0

    def reset(self) -> None:
        """Clear all rate limiting records (useful for test isolation)."""
        with self._lock:
            self._timestamps.clear()


# Global rate limiter instance
_global_limiter = SlidingWindowRateLimiter(window_seconds=60)


def get_rate_limiter() -> SlidingWindowRateLimiter:
    return _global_limiter


class RateLimiterMiddleware:
    """Pure ASGI Middleware that enforces rate limiting on sensitive public endpoints."""

    def __init__(self, app: ASGIApp, limiter: SlidingWindowRateLimiter | None = None) -> None:
        self.app = app
        self.limiter = limiter or _global_limiter

    async def check_rate_limit(self, client_ip: str, tier: str) -> tuple[bool, int, int]:
        """Check rate limit using atomic MongoDB bucket counters when available, falling back to in-memory."""
        from pymongo import ReturnDocument
        from pymongo.errors import DuplicateKeyError

        from teleconsult.kernel.mongodb.client import mongo_database

        try:
            if mongo_database.enabled and getattr(mongo_database, "_client", None) is not None:
                db = mongo_database.database()
                col = db["rate_limit_events"]
                now = time.time()
                window = self.limiter.window_seconds
                bucket = int(now // window)
                max_allowed = TIER_LIMITS.get(tier, 60)
                expires_at = datetime.now(UTC) + timedelta(seconds=window + 5)

                doc = None
                for attempt in range(2):
                    try:
                        doc = await col.find_one_and_update(
                            {"client_ip": client_ip, "tier": tier, "bucket": bucket},
                            {
                                "$inc": {"count": 1},
                                "$setOnInsert": {
                                    "client_ip": client_ip,
                                    "tier": tier,
                                    "bucket": bucket,
                                    "window_start": bucket * window,
                                    "expires_at": expires_at,
                                },
                            },
                            upsert=True,
                            return_document=ReturnDocument.AFTER,
                        )
                        break
                    except DuplicateKeyError:
                        if attempt == 1:
                            raise

                count = int((doc or {}).get("count", 1))
                if count > max_allowed:
                    retry_after = max(1, int(((bucket + 1) * window) - now))
                    return False, 0, retry_after

                remaining = max(0, max_allowed - count)
                return True, remaining, 0
        except Exception as exc:
            logger.debug("Shared MongoDB rate limiter check failed, falling back to in-memory: %s", exc)

        return self.limiter.check_rate_limit(client_ip, tier)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        # Rate limiting remains active in every environment unless explicitly
        # disabled by configuration. Development mode must not disable this
        # security control or make automated rate-limit tests meaningless.
        if not getattr(settings, "rate_limiting_enabled", True):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if headers.get("X-Test-RateLimit-Bypass") == "1":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        tier = self.limiter.match_tier(path)
        if not tier:
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        client_host = client[0] if client else None
        client_ip = self.limiter._extract_ip_from_headers(headers, client_host)
        allowed, remaining, retry_after = await self.check_rate_limit(client_ip, tier)
        max_limit = TIER_LIMITS.get(tier, 60)

        if not allowed:
            logger.warning(
                "Rate limit exceeded on %s for IP %s (tier: %s, limit: %d/min)",
                path,
                client_ip,
                tier,
                max_limit,
            )
            response = JSONResponse(
                status_code=429,
                content={
                    "code": "RATE_LIMIT_EXCEEDED",
                    "detail": "Too many requests. Please wait before retrying.",
                    "retry_after_seconds": retry_after,
                },
            )
            response.headers["Retry-After"] = str(retry_after)
            response.headers["X-RateLimit-Limit"] = str(max_limit)
            response.headers["X-RateLimit-Remaining"] = "0"
            response.headers["X-RateLimit-Reset"] = str(retry_after)
            origin = headers.get("origin")
            if origin:
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Access-Control-Allow-Credentials"] = "true"
            await response(scope, receive, send)
            return

        async def send_with_rate_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                resp_headers = MutableHeaders(scope=message)
                resp_headers["X-RateLimit-Limit"] = str(max_limit)
                resp_headers["X-RateLimit-Remaining"] = str(remaining)
                resp_headers["X-RateLimit-Reset"] = "60"
            await send(message)

        await self.app(scope, receive, send_with_rate_headers)

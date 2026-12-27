"""Lightweight tenant-scoped in-memory TTL cache for non-sensitive reference data (CP07)."""
from __future__ import annotations

import time
from copy import deepcopy
from typing import Any


class ScopedTTLCache:
    """Bounded in-memory TTL cache with tenant/namespace isolation and prefix invalidation."""

    def __init__(self, *, max_entries: int = 256) -> None:
        self._max_entries = max(16, int(max_entries))
        self._store: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if time.monotonic() >= expires_at:
            self._store.pop(key, None)
            return None
        return deepcopy(value)

    def set(self, key: str, value: Any, *, ttl_seconds: float = 60.0) -> None:
        now = time.monotonic()
        if len(self._store) >= self._max_entries:
            expired = [k for k, (exp, _) in self._store.items() if now >= exp]
            for k in expired:
                self._store.pop(k, None)
            if len(self._store) >= self._max_entries:
                oldest_key = next(iter(self._store), None)
                if oldest_key is not None:
                    self._store.pop(oldest_key, None)
        self._store[key] = (now + max(1.0, float(ttl_seconds)), deepcopy(value))

    def invalidate_prefix(self, prefix: str) -> None:
        keys = [k for k in self._store if k.startswith(prefix)]
        for k in keys:
            self._store.pop(k, None)

    def clear(self) -> None:
        self._store.clear()


reference_cache = ScopedTTLCache(max_entries=256)


def invalidate_tenant_reference_cache(tenant_id: str | None = None) -> None:
    """Invalidate cached public directory, booking options, and clinic config."""
    if tenant_id:
        reference_cache.invalidate_prefix(f"booking_options:{tenant_id}:")
        reference_cache.invalidate_prefix(f"clinic_tz:{tenant_id}:")
        reference_cache.invalidate_prefix(f"active_services:{tenant_id}:")
    else:
        reference_cache.clear()

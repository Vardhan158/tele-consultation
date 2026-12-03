"""Safe timezone resolution utility with fallback for systems lacking tzdata."""
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

DEFAULT_CLINIC_TIMEZONE = "Asia/Kolkata"


def get_ist_timezone() -> Any:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(DEFAULT_CLINIC_TIMEZONE)
    except Exception:
        return timezone(timedelta(hours=5, minutes=30), name="IST")


def get_safe_timezone(tz_name: str | None = None) -> Any:
    if not tz_name or "kolkata" in tz_name.lower() or "ist" in tz_name.lower() or "calcutta" in tz_name.lower():
        return get_ist_timezone()
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(tz_name)
    except Exception:
        return timezone.utc


def to_utc_datetime(value: Any, *, default_tz: Any = UTC) -> datetime:
    """Parse or normalize a datetime/ISO value to a UTC-aware datetime exactly once."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("Empty datetime string")
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    else:
        raise TypeError(f"Unsupported datetime value: {type(value).__name__}")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=default_tz)
    return parsed.astimezone(UTC)


def to_utc_iso(value: Any, *, default_tz: Any = UTC) -> str:
    """Convert a datetime/ISO value to canonical UTC ISO-8601 string."""
    return to_utc_datetime(value, default_tz=default_tz).isoformat()


def format_clinic_datetime(
    value: Any,
    *,
    tz_name: str | None = DEFAULT_CLINIC_TIMEZONE,
    fmt: str = "%b %d, %Y at %I:%M %p",
) -> str:
    """Convert a stored UTC/aware datetime once to clinic-local timezone for display."""
    utc_dt = to_utc_datetime(value, default_tz=UTC)
    clinic_tz = get_safe_timezone(tz_name)
    local_dt = utc_dt.astimezone(clinic_tz)
    tz_label = local_dt.tzname() or ("IST" if "kolkata" in str(tz_name or "").lower() else str(tz_name or "UTC"))
    return f"{local_dt.strftime(fmt)} {tz_label}"

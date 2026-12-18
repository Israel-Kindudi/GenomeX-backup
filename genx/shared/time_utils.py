"""Timezone-aware UTC helpers. Naive datetimes are a bug, not a convenience."""

from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    """Timezone-aware UTC now. Use this everywhere instead of datetime.utcnow()."""
    return datetime.now(timezone.utc)


def require_aware(dt: datetime, *, field: str) -> datetime:
    """Raise if dt is naive. Return dt unchanged otherwise."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware (got naive: {dt!r})")
    return dt


def to_iso_utc(dt: datetime) -> str:
    """ISO 8601 with explicit +00:00, per handoff §3."""
    require_aware(dt, field="dt")
    return dt.astimezone(timezone.utc).isoformat()
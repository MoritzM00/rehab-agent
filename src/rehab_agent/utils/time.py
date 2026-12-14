"""UTC timestamp and duration formatting helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

IsoTimespec = Literal["auto", "hours", "minutes", "seconds", "milliseconds", "microseconds"]


def utc_now(timespec: IsoTimespec = "seconds") -> str:
    """Return the current UTC timestamp formatted as an ISO-8601 string."""
    return datetime.now(UTC).isoformat(timespec=timespec)


def format_duration(seconds: int | None) -> str:
    """Format a duration in seconds as 'M:SS' or 'H:MM:SS'."""
    if seconds is None or seconds < 0:
        return ""
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"

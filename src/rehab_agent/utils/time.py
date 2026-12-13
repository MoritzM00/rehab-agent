"""UTC timestamp formatting helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

IsoTimespec = Literal["auto", "hours", "minutes", "seconds", "milliseconds", "microseconds"]


def utc_now(timespec: IsoTimespec = "seconds") -> str:
    """Return the current UTC timestamp formatted as an ISO-8601 string."""
    return datetime.now(UTC).isoformat(timespec=timespec)

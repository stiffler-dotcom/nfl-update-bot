"""Data source adapters. Each returns normalized records from nfl_bot.models.

Every kind of data is fetched from two independent sources, and only records on
which both agree are published (see nfl_bot.verify).
"""
from __future__ import annotations

from datetime import datetime, timezone


def to_utc_iso(value: str | None) -> str:
    if not value:
        return ""
    v = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_int(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None

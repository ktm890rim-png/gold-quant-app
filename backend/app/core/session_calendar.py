"""Nominal XAUUSD sessions; no broker connection or import-time file I/O.

Conventions (opens inclusive, closes exclusive): Asia 00:00–09:00 UTC,
London 08:00–17:00 Europe/London, New York 08:00–17:00 America/New_York.
The latter two follow their own DST rules through ``zoneinfo``. These are
liquidity windows, not exchange or broker trading guarantees. Bounds are
nominal even on closed dates. All timestamp inputs must be timezone-aware.

Weekend closure is approximated as Friday 22:00 UTC to Sunday 22:00 UTC,
year-round. Actual XAUUSD hours, DST adjustments, daily maintenance breaks,
and holiday/early closes are broker-dependent; verify with your broker.

``HOLIDAYS`` is deliberately empty: no real holiday dates are asserted.
Owners may call ``load_holidays(path)`` and pass the result as ``holidays=``
to the query helpers (or explicitly update HOLIDAYS). JSON must be an object
mapping ISO ``YYYY-MM-DD`` keys to nonempty closure descriptions. Entries
represent full UTC-day closures only; partial-day broker schedules require
separate handling. Empty template: ``{}``. Loading never mutates global state.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo

__all__ = [
    "HOLIDAYS", "current_session", "is_overlap", "session_bounds_utc",
    "is_weekend", "is_holiday", "load_holidays",
]

UTC = timezone.utc
HOLIDAYS: dict[date, str] = {}
_SESSIONS = {
    "asia": (UTC, time(0), time(9)),
    "london": (ZoneInfo("Europe/London"), time(8), time(17)),
    "new_york": (ZoneInfo("America/New_York"), time(8), time(17)),
}


def _as_utc(dt: datetime) -> datetime:
    if not isinstance(dt, datetime):
        raise TypeError("expected a timezone-aware datetime")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return dt.astimezone(UTC)


def session_bounds_utc(day: date, session: str) -> tuple[datetime, datetime]:
    """Return aware UTC (open, close) for a session's local calendar date.

    Names are case-insensitive: ``asia``, ``london``, ``new_york`` (also
    ``New York``). Unknown names raise ValueError. ``day`` must be a date,
    not a datetime. Weekends and holidays do not alter these nominal bounds.
    """
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError("day must be a date, not a datetime")
    if not isinstance(session, str):
        raise ValueError("session must be asia, london, or new_york")
    name = session.strip().lower().replace(" ", "_")
    if name not in _SESSIONS:
        raise ValueError("session must be asia, london, or new_york")
    zone, opening, closing = _SESSIONS[name]
    return (
        datetime.combine(day, opening, tzinfo=zone).astimezone(UTC),
        datetime.combine(day, closing, tzinfo=zone).astimezone(UTC),
    )


def is_weekend(dt: datetime) -> bool:
    """Approximate broker-dependent XAUUSD weekend: [Fri 22, Sun 22) UTC.

    This deliberately uses fixed UTC hours even during DST. It does not
    include holidays or broker maintenance breaks.
    """
    moment = _as_utc(dt)
    weekday = moment.weekday()
    return (
        (weekday == 4 and moment.hour >= 22)
        or weekday == 5
        or (weekday == 6 and moment.hour < 22)
    )


def load_holidays(json_path: str | Path | None = None) -> dict[date, str]:
    """Load owner-verified full UTC-day closures; no path returns {}.

    Invalid schemas/dates raise ValueError. File and JSON parsing errors
    propagate so an invalid calendar cannot silently become an empty one.
    The caller must explicitly use the returned table; no implicit reload.
    """
    if json_path is None:
        return {}
    with Path(json_path).open(encoding="utf-8") as source:
        payload = json.load(source)
    if not isinstance(payload, dict):
        raise ValueError("holiday JSON must map YYYY-MM-DD to descriptions")
    result: dict[date, str] = {}
    for key, description in payload.items():
        day = date.fromisoformat(key)
        if key != day.isoformat():
            raise ValueError("holiday dates must use YYYY-MM-DD")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("holiday descriptions must be nonempty strings")
        result[day] = description.strip()
    return result


def is_holiday(
    day: date | datetime, *, holidays: Mapping[date, str] | None = None,
) -> bool:
    """Check an owner-supplied table, or HOLIDAYS; timestamps use UTC dates."""
    if isinstance(day, datetime):
        day = _as_utc(day).date()
    elif not isinstance(day, date):
        raise TypeError("expected a date or timezone-aware datetime")
    return day in (HOLIDAYS if holidays is None else holidays)


def _active_sessions(
    moment: datetime, holidays: Mapping[date, str] | None,
) -> list[str]:
    if is_weekend(moment) or is_holiday(moment, holidays=holidays):
        return []
    active = []
    for name, (zone, _, _) in _SESSIONS.items():
        start, end = session_bounds_utc(moment.astimezone(zone).date(), name)
        if start <= moment < end:
            active.append(name)
    return active


def current_session(
    dt: datetime, *, holidays: Mapping[date, str] | None = None,
) -> str | None:
    """Return asia/london/new_york, or None outside an active window.

    During overlaps prefer the latest-opening session: New York, London,
    then Asia. Weekend and configured full UTC-day closures return None.
    None does not by itself imply the broker is closed (e.g. Sunday after
    22:00 UTC lies outside these liquidity windows).
    """
    active = _active_sessions(_as_utc(dt), holidays)
    return active[-1] if active else None


def is_overlap(
    dt: datetime, *, holidays: Mapping[date, str] | None = None,
) -> bool:
    """Whether London and New York are both active, excluding closures."""
    active = _active_sessions(_as_utc(dt), holidays)
    return "london" in active and "new_york" in active

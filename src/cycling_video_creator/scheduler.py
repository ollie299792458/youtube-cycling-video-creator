"""Deterministic YouTube publish slot scheduler."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional, Set
from zoneinfo import ZoneInfo

_WEEKDAY_MAP = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tues": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}


def parse_schedule_days(schedule_days: Iterable[str]) -> Set[int]:
    """Convert schedule_days config (e.g. ['daily'] or ['mon', 'wed', 'fri']) to weekday ints (0=Mon..6=Sun)."""
    weekdays: Set[int] = set()
    for raw in schedule_days:
        token = raw.strip().lower()
        if not token:
            continue
        if token == "daily":
            return {0, 1, 2, 3, 4, 5, 6}
        if token not in _WEEKDAY_MAP:
            raise ValueError(f"Invalid schedule day '{raw}'. Expected 'daily' or mon..sun.")
        weekdays.add(_WEEKDAY_MAP[token])
    if not weekdays:
        raise ValueError("schedule_days must not be empty.")
    return weekdays


def parse_publish_time(publish_time: str) -> tuple[int, int]:
    """Parse 'HH:MM' into (hour, minute)."""
    parts = publish_time.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid publish_time '{publish_time}'. Expected HH:MM.")
    hour = int(parts[0])
    minute = int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"publish_time out of range: '{publish_time}'.")
    return hour, minute


def parse_utc_timestamp(ts: str) -> datetime:
    """Parse an ISO-8601 / RFC-3339 timestamp string into a UTC-aware datetime."""
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_rfc3339(dt: datetime) -> str:
    """Format a datetime as UTC RFC 3339 ('YYYY-MM-DDTHH:MM:SSZ') for YouTube's publishAt."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def find_next_available_slot(
    timezone_name: str = "UTC",
    schedule_days: Iterable[str] = ("daily",),
    publish_time: str = "18:00",
    min_lead_hours: float = 2.0,
    occupied_slots: Iterable[str] = (),
    start_date: Optional[str] = None,
    now: Optional[datetime] = None,
    interval_days: int = 1,
) -> datetime:
    """
    Find the next available UTC publish slot spaced at least `interval_days`
    after the latest occupied local date (default 1 = daily, 2 = every other day).

    Picks the earliest matching weekday strictly after any already-occupied local dates
    (respecting `interval_days`) and at least `min_lead_hours` in the future
    (and on or after `start_date` if given).
    """
    if interval_days < 1:
        raise ValueError(f"interval_days must be >= 1, got {interval_days}")
    tz = ZoneInfo(timezone_name)
    allowed_weekdays = parse_schedule_days(schedule_days)
    hour, minute = parse_publish_time(publish_time)

    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    earliest_utc = now_utc + timedelta(hours=min_lead_hours)
    earliest_local_date = earliest_utc.astimezone(tz).date()

    occupied_dates: Set[date] = set()
    for raw_slot in occupied_slots:
        if not raw_slot:
            continue
        occupied_dt = parse_utc_timestamp(raw_slot)
        occupied_dates.add(occupied_dt.astimezone(tz).date())

    candidate_date = earliest_local_date
    if occupied_dates:
        after_last_occupied = max(occupied_dates) + timedelta(days=interval_days)
        if after_last_occupied > candidate_date:
            candidate_date = after_last_occupied

    if start_date:
        parsed_start = date.fromisoformat(start_date.strip())
        if parsed_start > candidate_date:
            candidate_date = parsed_start

    # Search forward up to 5 years (1825 days)
    for _ in range(1825):
        if candidate_date.weekday() in allowed_weekdays and candidate_date not in occupied_dates:
            slot_local = datetime(
                candidate_date.year,
                candidate_date.month,
                candidate_date.day,
                hour,
                minute,
                0,
                tzinfo=tz,
            )
            slot_utc = slot_local.astimezone(timezone.utc)
            if slot_utc >= earliest_utc:
                return slot_utc
        candidate_date += timedelta(days=1)

    raise RuntimeError("Could not find an available publish slot within 5 years.")

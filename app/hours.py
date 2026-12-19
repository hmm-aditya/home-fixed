from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from app.config import settings


def business_tz() -> ZoneInfo:
    return ZoneInfo(settings.business_tz)


def to_business_time(when: Optional[datetime] = None) -> datetime:
    """Return `when` as an aware datetime in the business's own time zone (Austin).

    The service runs in Docker, where the clock is UTC. The old code compared
    UTC hours against 8-18, so "business hours" were really 2am-noon in Austin.

    - None: now.
    - Aware datetime: converted to business time.
    - Naive datetime: assumed to already be business local time (tests, scripts).
      Database timestamps are naive UTC; use `from_db_timestamp` for those.
    """
    tz = business_tz()
    if when is None:
        return datetime.now(tz)
    if when.tzinfo is None:
        return when.replace(tzinfo=tz)
    return when.astimezone(tz)


def from_db_timestamp(value: str) -> datetime:
    """SQLite CURRENT_TIMESTAMP values ('YYYY-MM-DD HH:MM:SS') are UTC."""
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def is_business_hours(now: Optional[datetime] = None) -> bool:
    local = to_business_time(now)
    if local.weekday() >= 5:  # Saturday, Sunday
        return False
    return settings.business_open_hour <= local.hour < settings.business_close_hour


def next_opening_phrase(now: Optional[datetime] = None) -> str:
    """'this morning', 'tomorrow morning' or 'Monday morning', for after-hours replies.

    The old reply always said "tomorrow morning", which is wrong on Friday night
    and Saturday.
    """
    local = to_business_time(now)
    day = local
    if local.hour >= settings.business_open_hour:
        day = local + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    delta_days = (day.date() - local.date()).days
    if delta_days == 0:
        return "this morning"
    if delta_days == 1:
        return "tomorrow morning"
    return f"{day.strftime('%A')} morning"

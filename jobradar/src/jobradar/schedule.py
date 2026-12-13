"""When automatic runs may happen: the daily window, days off, the wait after the computer comes
up, and the evening limits.

Local time is this computer's zone. Since 1.16.0 the panel starts the daily run (2026-10-19: the
computer is off or asleep from 21:00 to 09:00, so the run starts once it is up, not at a fixed
time a Windows task would catch up on hours later).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from jobradar.config import AppConfig

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# Triggers that start on their own; "panel" (Run now) and "cli" are the owner's own choice.
AUTOMATIC_TRIGGERS = ("scheduler", "catch_up", "retry", "trickle")


def _local(moment: datetime | None) -> datetime:
    moment = moment or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone()


def _clock(text: str) -> time:
    hours, minutes = text.strip().split(":")
    return time(int(hours), int(minutes))


def is_day_off(config: AppConfig, now: datetime | None = None) -> bool:
    days = {day.strip().casefold() for day in config.schedule.days_off}
    return WEEKDAYS[_local(now).weekday()] in days


def latest_daily_slot(config: AppConfig, now: datetime | None = None) -> datetime | None:
    """The newest daily_at, at or before now, on a day that is not off (None if every day is off)."""
    local = _local(now)
    at = _clock(config.schedule.daily_at)
    days = {day.strip().casefold() for day in config.schedule.days_off}
    for back in range(8):
        day = (local - timedelta(days=back)).date()
        slot = datetime.combine(day, at, tzinfo=local.tzinfo)
        if slot <= local and WEEKDAYS[slot.weekday()] not in days:
            return slot.astimezone(timezone.utc)
    return None


def today_slot(config: AppConfig, now: datetime | None = None) -> datetime | None:
    """Today's daily_at (UTC): the earliest the daily run may start. None on a day off."""
    local = _local(now)
    if is_day_off(config, local):
        return None
    return datetime.combine(local.date(), _clock(config.schedule.daily_at), tzinfo=local.tzinfo).astimezone(timezone.utc)


def daily_closed(config: AppConfig, now: datetime | None = None) -> bool:
    """No daily run or catch-up starts at or after daily_latest: it would still be running when
    the computer goes to sleep at night."""
    return _local(now).time() >= _clock(config.schedule.daily_latest)


def linkedin_closed(config: AppConfig, now: datetime | None = None) -> bool:
    """No LinkedIn tick starts at or after linkedin_until."""
    return _local(now).time() >= _clock(config.schedule.linkedin_until)


def ready_at(config: AppConfig, came_up: datetime | None) -> datetime | None:
    """When automatic runs may start after the computer came up (started or woke); None when it
    is not known (a run from the command line, the tests)."""
    if came_up is None:
        return None
    return came_up + timedelta(minutes=config.schedule.startup_delay_minutes)


def is_ready(config: AppConfig, came_up: datetime | None, now: datetime | None = None) -> bool:
    ready = ready_at(config, came_up)
    return ready is None or (now or datetime.now(timezone.utc)) >= ready


def in_linkedin_quiet(config: AppConfig, now: datetime | None = None) -> bool:
    window = config.schedule.linkedin_quiet.strip()
    if not window:
        return False
    start, end = (_clock(part) for part in window.split("-"))
    current = _local(now).time()
    return start <= current < end if start <= end else (current >= start or current < end)

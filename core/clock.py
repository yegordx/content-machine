"""Time: UTC in the database, the owner's time zone for the owner, the audience's time zone for the audience."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from core.knowledge import knowledge


def now() -> datetime:
    return datetime.now(UTC)


def owner_tz() -> ZoneInfo:
    return ZoneInfo(knowledge().settings.time.owner_tz)


def owner_hours() -> tuple[time, time]:
    h = knowledge().settings.time.owner_hours
    return h.start, h.end


def local(at: datetime, tz: ZoneInfo | None = None) -> datetime:
    return at.astimezone(tz or owner_tz())


def in_owner_hours(at: datetime | None = None) -> bool:
    start, end = owner_hours()
    t = local(at or now()).time()
    return start <= t < end


def next_owner_window(at: datetime | None = None) -> datetime:
    """The nearest moment in the owner's hours: `at` itself if it is inside them, else the start of the next hours
    (UTC)."""
    at = at or now()
    if in_owner_hours(at):
        return at
    tz = owner_tz()
    start, _ = owner_hours()
    day = local(at, tz).date()
    if local(at, tz).time() >= start:
        day += timedelta(days=1)
    return datetime.combine(day, start, tzinfo=tz).astimezone(UTC)


def day_start(at: datetime | None = None, tz: ZoneInfo | None = None) -> datetime:
    """Start of the day (by default the owner's day) in UTC. Daily limits and reports count from it."""
    tz = tz or owner_tz()
    d = local(at or now(), tz).date()
    return datetime.combine(d, time.min, tzinfo=tz).astimezone(UTC)

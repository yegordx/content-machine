"""Owner time: hours 12:00–21:00 in the owner's zone (Central Europe in tests), the day too; UTC in the database."""

from datetime import UTC, datetime

from core import clock


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def test_owner_hours_in_winter() -> None:  # November: UTC+1
    assert not clock.in_owner_hours(utc(2026, 11, 26, 10, 59))
    assert clock.in_owner_hours(utc(2026, 11, 26, 11, 0))
    assert clock.in_owner_hours(utc(2026, 11, 26, 19, 59))
    assert not clock.in_owner_hours(utc(2026, 11, 26, 20, 0))


def test_owner_hours_in_summer() -> None:  # July: UTC+2
    assert clock.in_owner_hours(utc(2026, 7, 1, 10, 30))
    assert not clock.in_owner_hours(utc(2026, 7, 1, 19, 30))


def test_next_owner_window() -> None:
    assert clock.next_owner_window(utc(2026, 11, 26, 6, 0)) == utc(2026, 11, 26, 11, 0)
    inside = utc(2026, 11, 26, 15, 0)
    assert clock.next_owner_window(inside) == inside
    assert clock.next_owner_window(utc(2026, 11, 26, 20, 30)) == utc(2026, 11, 27, 11, 0)


def test_day_start_is_owner_midnight() -> None:
    assert clock.day_start(utc(2026, 11, 26, 23, 30)) == utc(2026, 11, 26, 23, 0)  # already the 27th for the owner
    assert clock.day_start(utc(2026, 11, 26, 22, 30)) == utc(2026, 11, 25, 23, 0)

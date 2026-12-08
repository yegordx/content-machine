"""Sound trends from snapshots: started by thresholds, go through a life cycle, switch off collection of faded ones."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.models import Exemplar, Snapshot, Source, Trend, TrendMember
from researcher import trends

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def snap(s: Session, sid: str, uses: int, at: datetime) -> None:
    s.add(Snapshot(subject_type="sound", key=f"tiktok:{sid}", taken_at=at, values={"uses": uses, "track": "hit"}))
    s.flush()


def trend(s: Session, sid: str) -> Trend | None:
    return s.scalar(select(Trend).where(Trend.kind == "sound", Trend.key == f"tiktok:{sid}"))


def test_growth_creates_rising_then_peak_then_fading(s: Session) -> None:
    s.add(Source(platform="tiktok", kind="sound", value="a1", group="sounds", origin="discovered"))
    for i, author in enumerate(["x", "y", "z"]):
        s.add(
            Exemplar(platform="tiktok", post_id=f"a1-{i}", url="u", author=author, sound={"id": "a1"}, status="queued")
        )
    snap(s, "a1", 2_000, T0)
    snap(s, "a1", 4_000, T0 + timedelta(days=1))
    out = trends.update(s, T0 + timedelta(days=1, hours=1))
    t = trend(s, "a1")
    assert out["new"] == 1 and t.state == "rising" and t.components["rate"] == 2000.0
    assert 0 < t.strength <= 1 and t.components["breadth"] == 0.3  # 3 authors of 10
    assert len(s.scalars(select(TrendMember).where(TrendMember.trend_id == t.id)).all()) == 3

    snap(s, "a1", 5_200, T0 + timedelta(days=2))  # +1200 a day: < 70 % of the peak
    trends.update(s, T0 + timedelta(days=2, hours=1))
    assert t.state == "peak"

    snap(s, "a1", 5_500, T0 + timedelta(days=3))  # +300 a day: < 30 % of the peak
    trends.update(s, T0 + timedelta(days=3, hours=1))
    assert t.state == "fading"
    src = s.scalar(select(Source).where(Source.value == "a1"))
    assert src.enabled is False  # a faded sound is no longer collected


def test_below_threshold_is_not_a_trend(s: Session) -> None:
    snap(s, "small", 600, T0)
    snap(s, "small", 700, T0 + timedelta(days=1))
    trends.update(s, T0 + timedelta(days=1, hours=1))
    assert trend(s, "small") is None


def test_one_snapshot_uses_sound_age_and_stays_emerging(s: Session) -> None:
    created = int((T0 - timedelta(days=10)).timestamp())
    s.add(Exemplar(platform="tiktok", post_id="e1", url="u", author="x", sound={"id": "e1", "created": created}))
    snap(s, "e1", 50_000, T0)
    trends.update(s, T0 + timedelta(hours=1))
    t = trend(s, "e1")
    assert t.state == "emerging" and abs(t.components["rate"] - 5000) < 50  # 50 000 videos in 10 days


def test_sound_not_seen_for_a_week_dies(s: Session) -> None:
    snap(s, "d1", 2_000, T0)
    snap(s, "d1", 6_000, T0 + timedelta(days=1))
    trends.update(s, T0 + timedelta(days=1, hours=1))
    assert trend(s, "d1").state == "rising"
    trends.update(s, T0 + timedelta(days=9))
    assert trend(s, "d1").state == "dead"

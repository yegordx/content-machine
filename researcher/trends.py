"""Sound trends: a trend is platform + sound id; its strength and state come from snapshots of the number of videos
using the sound.

    strength = growth × breadth × freshness        (the components are kept in trends.components)

emerging → rising → peak → fading → dead; evergreen — holds steady for > 60 days. A fading or dead sound is no longer
collected (the source is switched off); a revived one is switched on again.
"""

import math
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core import clock, status
from core.knowledge import knowledge
from core.models import Exemplar, Snapshot, Source, Trend, TrendMember

MODULE = "researcher"
RATE_FULL = 30_000  # videos per day that give growth 1.0
AUTHORS_FULL = 10  # distinct authors that give breadth 1.0
FRESH_DAYS = 30
EVERGREEN_DAYS = 60
DEAD_DAYS = 7


def _cfg() -> dict[str, Any]:
    return knowledge().settings.researcher.sounds


def rates(rows: list[tuple[datetime, dict[str, Any]]]) -> list[tuple[datetime, float]]:
    """Growth per day between adjacent snapshots (at least 6 h apart)."""
    out, prev = [], None
    for at, v in rows:
        if prev and (days := (at - prev[0]).total_seconds() / 86400) >= 0.25:
            out.append((at, max(v["uses"] - prev[1]["uses"], 0) / days))
            prev = (at, v)
        elif prev is None:
            prev = (at, v)
    return out


def components(rate: float, authors: int, first_seen: datetime, state: str, at: datetime) -> dict[str, float]:
    growth = min(max(math.log10(max(rate, 1)) / math.log10(RATE_FULL), 0.0), 1.0)
    breadth = min(max(authors / AUTHORS_FULL, 0.2), 1.0)
    age = (at - first_seen).total_seconds() / 86400
    fresh = 1.0 if state == "evergreen" else max(0.2, 1 - age / FRESH_DAYS)
    return {
        "growth": round(growth, 3),
        "breadth": round(breadth, 3),
        "freshness": round(fresh, 3),
        "rate": round(rate, 1),
    }


def next_state(
    t: Trend, rate: float, peak: float, series: list[tuple[datetime, float]], last_seen: datetime, at: datetime
) -> str:
    cfg = _cfg()
    if at - last_seen > timedelta(days=DEAD_DAYS):
        return "dead"  # the sound has not shown up for long — almost no videos use it
    week = [r for when, r in series if when >= at - timedelta(days=DEAD_DAYS)]
    if len(week) >= 2 and max(week) < 0.05 * cfg["min_per_day"]:
        return "dead"
    if not series:
        return t.state  # a single measurement: it appeared, growth is not measured yet
    age = (at - t.first_seen_at).total_seconds() / 86400
    if age > EVERGREEN_DAYS and rate >= cfg["min_per_day"] and rate >= 0.5 * peak:
        return "evergreen"
    if rate < 0.3 * peak:
        return "fading"
    if rate < 0.7 * peak:
        return "peak"
    return "rising" if rate >= cfg["min_per_day"] else t.state


def update(s: Session, at: datetime | None = None) -> Counter:
    """Recompute sound trends from 30 days of snapshots; create new ones, link exemplars, update sources."""
    at = at or clock.now()
    cfg = _cfg()
    out: Counter = Counter()
    keys = s.scalars(
        select(Snapshot.key)
        .where(Snapshot.subject_type == "sound", Snapshot.taken_at >= at - timedelta(days=30))
        .group_by(Snapshot.key)
    ).all()
    for key in keys:
        rows = s.execute(
            select(Snapshot.taken_at, Snapshot.values)
            .where(Snapshot.subject_type == "sound", Snapshot.key == key, Snapshot.taken_at >= at - timedelta(days=30))
            .order_by(Snapshot.taken_at)
        ).all()
        series = rates(list(rows))
        uses = rows[-1][1]["uses"]
        platform, sid = key.split(":", 1)
        rate = series[-1][1] if series else _rate_since_created(s, platform, sid, uses, at)
        t = s.scalar(select(Trend).where(Trend.kind == "sound", Trend.key == key))
        if t is None:
            if uses < cfg["min_uses"] or rate is None or rate < cfg["min_per_day"]:
                continue
            t = status.created(
                s,
                Trend(
                    kind="sound",
                    key=key,
                    platforms=[platform],
                    title=rows[-1][1].get("track") or key,
                    first_seen_at=rows[0][0],
                ),
                MODULE,
                f"sound: {uses} videos, +{rate:.0f} per day",
            )
            out["new"] += 1
        rate = rate or 0.0
        comp = dict(t.components or {})
        peak = max(comp.get("peak_rate", 0.0), rate)
        state = next_state(t, rate, peak, series, rows[-1][0], at)
        authors = _authors(s, platform, sid)
        comp.update(components(rate, authors, t.first_seen_at, state, at), peak_rate=round(peak, 1), uses=uses)
        t.components = comp
        t.strength = round(comp["growth"] * comp["breadth"] * comp["freshness"], 4)
        t.last_seen_at = rows[-1][0]
        if rate >= peak and rate > 0:
            t.peak_at = rows[-1][0]
        if state != t.state:
            status.move(s, t, state, MODULE, f"+{rate:.0f} per day, peak {peak:.0f}")
            out[state] += 1
        out["members"] += _link(s, t, platform, sid)
        _source(s, platform, sid, state)
    s.flush()
    return out


def _rate_since_created(s: Session, platform: str, sid: str, uses: int, at: datetime) -> float | None:
    created = s.scalar(
        select(Exemplar.sound["created"].astext)
        .where(Exemplar.platform == platform, Exemplar.sound["id"].astext == sid, Exemplar.sound.has_key("created"))
        .limit(1)
    )
    if not created:
        return None
    age = max((at.timestamp() - float(created)) / 86400, 1.0)
    return uses / age


def _authors(s: Session, platform: str, sid: str) -> int:
    return s.scalar(
        select(func.count(func.distinct(Exemplar.author))).where(
            Exemplar.platform == platform, Exemplar.sound["id"].astext == sid
        )
    )


def _link(s: Session, t: Trend, platform: str, sid: str) -> int:
    ids = s.scalars(select(Exemplar.id).where(Exemplar.platform == platform, Exemplar.sound["id"].astext == sid)).all()
    if not ids:
        return 0
    rows = [{"trend_id": t.id, "exemplar_id": i, "role": "main"} for i in ids]
    res = s.execute(insert(TrendMember).values(rows).on_conflict_do_nothing())
    return res.rowcount or 0


def _source(s: Session, platform: str, sid: str, state: str) -> None:
    """A fading or dead sound is not collected; a revived one is collected again."""
    src = s.scalar(select(Source).where(Source.platform == platform, Source.kind == "sound", Source.value == sid))
    if src:
        src.enabled = state not in ("fading", "dead")

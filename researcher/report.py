"""Researcher funnel report for the owner's day: collection, prefilter outcomes, money by groups, sounds."""

from collections import Counter
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import clock
from core.knowledge import knowledge
from core.models import Cost, Exemplar, Snapshot, Source, Trend
from researcher.collect import GROUP


def funnel(s: Session, at: datetime | None = None) -> dict:
    since = clock.day_start(at)
    rows = s.execute(
        select(Exemplar.status, Exemplar.reject_reason, func.count())
        .where(Exemplar.created_at >= since)
        .group_by(Exemplar.status, Exemplar.reject_reason)
    ).all()
    by_status, reasons = Counter(), Counter()
    for st, reason, n in rows:
        by_status[st] += n
        if reason:
            reasons[f"{st}:{reason}"] += n
    money = s.execute(
        select(GROUP, func.count(), func.sum(Cost.usd))
        .where(Cost.module == "researcher", Cost.created_at >= since)
        .group_by(GROUP)
    ).all()
    return {
        "new": sum(by_status.values()),
        "status": dict(by_status),
        "reasons": dict(reasons),
        "groups": {g or "—": {"requests": n, "usd": float(u)} for g, n, u in money},
        "sound_snapshots": s.scalar(
            select(func.count())
            .select_from(Snapshot)
            .where(Snapshot.subject_type == "sound", Snapshot.taken_at >= since)
        ),
        "trends": dict(s.execute(select(Trend.state, func.count()).group_by(Trend.state)).all()),
        "hot_sounds": s.scalar(
            select(func.count()).select_from(Source).where(Source.kind == "sound", Source.created_at >= since)
        ),
    }


def funnel_text(s: Session, at: datetime | None = None) -> str:
    f = funnel(s, at)
    labels = {}
    for group in knowledge().reasons.researcher.values():
        labels.update(group)
    st = f["status"]
    why = ", ".join(
        f"{labels.get(k.split(':')[1], k)} {v}" for k, v in sorted(f["reasons"].items(), key=lambda kv: -kv[1])
    )
    money = "; ".join(f"{g} {v['requests']} req. ${v['usd']:.3f}" for g, v in sorted(f["groups"].items()))
    return (
        f"Researcher: new {f['new']} — queued {st.get('queued', 0)}, signal {st.get('signal', 0)}, "
        f"rejected {st.get('rejected', 0)}" + (f" ({why})" if why else "") + f"\nCollection: {money or 'none'}\n"
        f"Sounds: snapshots {f['sound_snapshots']}, new hot {f['hot_sounds']}; trends: "
        + (", ".join(f"{k} {v}" for k, v in sorted(f["trends"].items())) or "none")
        + "\n"
        + competitors_text(s)
    )


def competitors_text(s: Session) -> str:
    """Report line on competitors and creative breakdowns."""
    from core.models import Competitor
    from researcher import creative

    kinds = Counter(s.scalars(select(Competitor.kind).where(Competitor.status == "confirmed")))
    spikes = s.scalar(select(func.count()).select_from(Exemplar).where(Exemplar.tech.has_key("spike")))
    by_format = creative.summary(s)
    formats = ", ".join(f"{k} {v}" for k, v in by_format.most_common(5)) or "none"
    return (
        f"Competitors: AI {kinds.get('ai', 0)}, niche {kinds.get('niche_author', 0)}; spikes {spikes}; "
        f"creative breakdowns {sum(by_format.values())} ({formats})"
    )

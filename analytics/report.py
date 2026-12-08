"""Posts in the daily report: yesterday's posts, views at 24 h, plan execution, followers."""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from analytics import feed
from core import clock
from core.models import Account, PlanSlot, Publication, Snapshot

STATUS_TEXT = {"posted": "✓", "expired": "not posted", "skipped": "skipped", "notified": "waiting", "ready": "packed"}


def _views(s: Session, pub: Publication, at: datetime) -> str:
    if not pub.platform_post_id or not pub.posted_at:
        return ""
    v24 = feed.views_at(s, pub.platform_post_id, pub.posted_at, 24)
    if v24 is not None:
        return f", {v24:,.0f} views at 24 h".replace(",", " ")
    last = feed.latest(s, pub.platform_post_id) or {}
    hours = (at - pub.posted_at).total_seconds() / 3600
    return f", {last.get('views') or 0:,} views in {hours:.0f} h".replace(",", " ") if last else ""


def posts_text(s: Session, at: datetime | None = None) -> str:
    at = at or clock.now()
    today = clock.day_start(at)
    yesterday = today - timedelta(days=1)
    lines = []
    slots = s.scalars(
        select(PlanSlot)
        .where(PlanSlot.target_at >= yesterday, PlanSlot.target_at < today, PlanSlot.status != "cancelled")
        .order_by(PlanSlot.target_at)
    ).all()
    done = 0
    for slot in slots:
        pub = s.scalar(select(Publication).where(Publication.slot_id == slot.id))
        if pub is None:
            why = "missed slot" if slot.status == "missed" else "no package"
            lines.append(f"• {clock.local(slot.target_at):%H:%M} — {why}")
            continue
        on_time = pub.status == "posted" and not pub.posted_late
        done += on_time
        late = " after the window" if pub.posted_late else ""
        lines.append(
            f"• {clock.local(slot.target_at):%H:%M} — {STATUS_TEXT.get(pub.status, pub.status)}{late}"
            f"{_views(s, pub, at)}"
        )
    extra = s.scalars(
        select(Publication).where(
            Publication.slot_id.is_(None), Publication.posted_at >= yesterday, Publication.posted_at < today
        )
    ).all()
    lines += [f"• outside the plan{_views(s, p, at)} — {p.post_url}" for p in extra]
    head = f"Posts yesterday: plan done {done} of {len(slots)}" if slots else "Posts yesterday: no slots"
    out = [head, *lines]
    for acc in s.scalars(select(Account).where(Account.status == "active")):
        snaps = s.scalars(
            select(Snapshot)
            .where(Snapshot.subject_type == "account", Snapshot.subject_id == acc.id)
            .order_by(Snapshot.taken_at.desc())
            .limit(2)
        ).all()
        if snaps:
            f = snaps[0].values.get("followers") or 0
            delta = f - (snaps[1].values.get("followers") or 0) if len(snaps) > 1 else None
            tail = f" ({delta:+d} since the last measurement)" if delta is not None else ""
            out.append(f"@{acc.handle}: {f} followers{tail}")
    return "\n".join(out)

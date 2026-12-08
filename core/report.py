"""Daily report for the owner: spending, failures, queues, the plan, posts, numbers."""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import clock, costs
from core.models import Asset, Cost, Decision, Event, Exemplar, Idea, Job, PlanSlot, Publication, TelegramOutbox


def _counts(s: Session, model, field) -> str:
    rows = s.execute(select(field, func.count()).select_from(model).group_by(field).order_by(field)).all()
    return ", ".join(f"{k} {v}" for k, v in rows) or "none"


def approve_share(s: Session, at: datetime) -> str:
    """Share of 👍 ideas over 7 days."""
    rows = s.execute(
        select(Decision.verdict, func.count())
        .where(Decision.gate == "idea", Decision.created_at >= at - timedelta(days=7))
        .group_by(Decision.verdict)
    ).all()
    c = dict(rows)
    total = c.get("approve", 0) + c.get("reject", 0)
    return f"; 👍 in 7 days {c.get('approve', 0)} of {total}" if total else ""


AT_GATE = ("review", "approved", "rejected")  # the finished video reached the owner


def week_funnel(s: Session, at: datetime) -> str:
    """The 7-day funnel — the metric that drives the project: ideas → 👍 → stories → at the gate → 👍 → posted; and the
    price of an approved video including waste: all Producer spending for 7 days over all approved finished videos
    (trial ones too: they get posted as well)."""
    since = at - timedelta(days=7)

    def n(q) -> int:
        return s.scalar(select(func.count()).select_from(q.subquery())) or 0

    final = select(Asset.id).join(Job, Job.id == Asset.job_id)
    final = final.where(Asset.final.is_(True), Asset.kind == "video", Asset.created_at >= since)
    prod = final.where(Job.purpose == "production")
    steps = [
        ("ideas", n(select(Idea.id).where(Idea.created_at >= since))),
        ("👍", n(select(Decision.id).where(Decision.gate == "idea", Decision.verdict == "approve",
                                           Decision.created_at >= since))),
        ("stories", n(select(Job.id).where(Job.purpose == "production", Job.parent_id.is_(None),
                                           Job.idea_id.is_not(None), Job.created_at >= since))),
        ("at the gate", n(prod.where(Asset.status.in_(AT_GATE)))),
        ("👍", n(prod.where(Asset.status == "approved"))),
        ("posted", n(select(Publication.id).where(Publication.status == "posted", Publication.posted_at >= since))),
    ]  # fmt: skip
    spent = float(costs.spent(s, module="producer", since=since))
    approved = n(final.where(Asset.status == "approved"))
    price = (
        f"${spent / approved:.2f} (Producer ${spent:.2f} / approved {approved})"
        if approved
        else f"none approved, Producer spent ${spent:.2f}"
    )
    return "7-day funnel: " + " → ".join(f"{k} {v}" for k, v in steps) + f"\nPrice of an approved video: {price}"


def daily(s: Session, at: datetime | None = None) -> str:
    at = at or clock.now()
    start = clock.day_start(at)
    by_module = s.execute(
        select(Cost.module, func.sum(Cost.usd))
        .where(Cost.created_at >= start)
        .group_by(Cost.module)
        .order_by(Cost.module)
    ).all()
    spent = "; ".join(f"{m} ${float(v):.2f}" for m, v in by_module) or "none"
    errors = s.scalars(
        select(Event)
        .where(Event.level == "error", Event.created_at >= at - timedelta(days=1))
        .order_by(Event.id.desc())
    ).all()
    pending = s.scalar(select(func.count()).select_from(TelegramOutbox).where(TelegramOutbox.status == "pending"))
    lines = [
        f"📋 Report for {clock.local(at).strftime('%d.%m')}",
        f"Spending: ${float(costs.spent(s, since=start)):.2f} ({spent})",
        f"Failures in 24 h: {len(errors)}" + "".join(f"\n• {e.module}: {e.text[:120]}" for e in errors[:3]),
        f"Library: {_counts(s, Exemplar, Exemplar.status)}",
        f"Ideas: {_counts(s, Idea, Idea.status)}{approve_share(s, at)}",
        f"Jobs: {_counts(s, Job, Job.status)}",
        f"Publications: {_counts(s, Publication, Publication.status)}",
        week_funnel(s, at),
        f"In the message queue: {pending}",
    ]
    from researcher.report import funnel_text  # the report only reads the module's data

    lines.insert(3, funnel_text(s, at))
    from analytics.report import posts_text  # the report only reads the module's data

    lines.insert(1, posts_text(s, at))
    tomorrow = clock.local(at).date() + timedelta(days=1)
    slots = s.execute(
        select(PlanSlot.status, func.count()).where(PlanSlot.date == tomorrow).group_by(PlanSlot.status)
    ).all()
    lines.insert(4, f"Plan for {tomorrow:%d.%m}: " + (", ".join(f"{k} {v}" for k, v in slots) or "no slots"))
    return "\n".join(lines)

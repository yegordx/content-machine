"""Measurement schedule:

- a post: every hour for the first 6 h, then once a day until day 7, then once a week until day 30;
- an account: once a day (from the same feed);
- in posting windows — the feed every 15 minutes, so the Distributor notices a posted post.

One feed page covers all recent posts at once; a post that fell off the first page is measured by link.
A missed measurement (the machine was down) is caught up on the first tick; numbers between measurements come from
interpolation.
"""

from collections import Counter
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from analytics import feed
from core import clock, events, kv
from core.knowledge import knowledge
from core.models import Account, PlanSlot, Publication, Snapshot
from researcher.sources.scrapecreators import ScrapeCreators, ScrapeCreatorsError

MODULE = "analytics"
RETRY_MIN = 5  # a ScrapeCreators failure — the next try not earlier than this


def _cfg() -> dict[str, Any]:
    return knowledge().settings.analytics


def interval(age: timedelta) -> timedelta | None:
    """Measurement step by post age; None — measurements are over."""
    c = _cfg()["snapshots"]
    if age < timedelta(hours=c["hourly_until_hours"]):
        return timedelta(hours=1)
    if age < timedelta(days=c["daily_until_days"]):
        return timedelta(days=1)
    if age < timedelta(days=c["weekly_until_days"]):
        return timedelta(days=7)
    return None


def due(s: Session, pub: Publication, at: datetime) -> bool:
    if not pub.platform_post_id or not pub.posted_at or (pub.texts or {}).get("deleted_at"):
        return False
    step = interval(at - pub.posted_at)
    if step is None:
        return False
    last = s.scalar(
        select(func.max(Snapshot.taken_at)).where(Snapshot.subject_type == "post", Snapshot.key == pub.platform_post_id)
    )
    return last is None or at - last >= step - timedelta(minutes=5)


def windows(acc: Account) -> list[tuple[time, time]]:
    if acc.posting_windows:
        return [(time.fromisoformat(w["start"]), time.fromisoformat(w["end"])) for w in acc.posting_windows]
    kind = knowledge().channels[acc.channel].default_windows
    return [(w.start, w.end) for w in kind.windows] if kind else []


def in_window(acc: Account, at: datetime) -> bool:
    t = at.astimezone(ZoneInfo(acc.timezone)).time()
    return any(a <= t < b for a, b in windows(acc))


def waiting_post(s: Session, acc: Account, at: datetime) -> bool:
    """A package was notified or the window passed recently (up to 12 h) — the post may come later, the feed is checked
    hourly."""
    since = at - timedelta(hours=12)
    return bool(
        s.scalar(
            select(Publication.id)
            .join(PlanSlot, PlanSlot.id == Publication.slot_id)
            .where(
                Publication.account_id == acc.id,
                Publication.status.in_(("notified", "expired")),
                PlanSlot.target_at >= since,
                PlanSlot.target_at <= at + timedelta(hours=1),
            )
            .limit(1)
        )
    )


def _last_fetch(s: Session, acc: Account) -> datetime | None:
    v = kv.get(s, f"analytics:feed:{acc.id}")
    return datetime.fromisoformat(v["at"]) if v else None


def account_due(s: Session, acc: Account, at: datetime) -> bool:
    last = feed.last_account_snapshot(s, acc)
    return last is None or at - last >= timedelta(hours=_cfg()["account_every_hours"]) - timedelta(minutes=5)


def tick(s: Session, at: datetime | None = None, client: ScrapeCreators | None = None) -> Counter:
    at = at or clock.now()
    out: Counter = Counter()
    every = timedelta(minutes=knowledge().settings.distributor["detect_every_min"])
    for acc in s.scalars(select(Account).where(Account.status == "active", Account.platform == "tiktok")):
        last = _last_fetch(s, acc)
        since = at - last if last else timedelta.max
        failed = kv.get(s, f"analytics:feed_error:{acc.id}")
        if failed and at - datetime.fromisoformat(failed["at"]) < timedelta(minutes=RETRY_MIN):
            continue
        posted = s.scalars(
            select(Publication).where(
                Publication.account_id == acc.id,
                Publication.status == "posted",
                Publication.posted_at >= at - timedelta(days=_cfg()["snapshots"]["weekly_until_days"]),
            )
        ).all()
        need = [p for p in posted if due(s, p, at)]
        why = (
            "window"
            if in_window(acc, at) and since >= every
            else "snapshots"
            if need
            else "account"
            if account_due(s, acc, at)
            else "waiting"
            if waiting_post(s, acc, at) and since >= timedelta(hours=1)
            else None
        )
        if why is None:
            continue
        try:
            posts = feed.fetch(s, acc, at, client)
        except (ScrapeCreatorsError, OSError) as e:
            kv.put(s, f"analytics:feed_error:{acc.id}", {"at": at.isoformat()})
            events.alert_once(s, f"feed:{acc.id}", MODULE, f"feed @{acc.handle} cannot be read: {str(e)[:150]}", at=at)
            out["feed:error"] += 1
            continue
        kv.put(s, f"analytics:feed:{acc.id}", {"at": at.isoformat(), "why": why, "posts": len(posts)})
        out[f"feed:{why}"] += 1
        seen = {p["id"] for p in posts}
        for pub in need:
            if pub.platform_post_id in seen:
                continue
            try:  # the post fell off the first feed page — measured by link
                one = feed.fetch_one(s, pub.post_url, at, client)
            except ScrapeCreatorsError, OSError:
                out["post:error"] += 1
                continue
            if one is None:
                gone(s, pub, at)
                out["post:gone"] += 1
            else:
                out["post:one"] += 1
    s.flush()
    return out


def gone(s: Session, pub: Publication, at: datetime) -> None:
    """The post was deleted or hidden: a marked snapshot, the publication is marked, the owner gets an alert."""
    s.add(Snapshot(subject_type="post", key=pub.platform_post_id, taken_at=at, values={"deleted": True}))
    pub.texts = {**(pub.texts or {}), "deleted_at": at.astimezone(UTC).isoformat()}
    events.log(s, MODULE, "error", "post_gone", f"post deleted or hidden: {pub.post_url}", {"publication_id": pub.id})

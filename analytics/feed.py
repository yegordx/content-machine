"""Our own account feed through ScrapeCreators → `snapshots`.

One feed page (1 credit) gives all recent posts with numbers and the author with followers:
- a post snapshot: subject_type "post", key — the post id, values — numbers, caption, time, length, author;
- an account snapshot: subject_type "account", subject_id — the account id, values — followers, likes, video count.

The Distributor reads post snapshots to notice a posted post (modules are linked through entities, not calls).
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import costs
from core.knowledge import knowledge
from core.models import Account, Snapshot
from researcher.sources.scrapecreators import ScrapeCreators

MODULE = "analytics"
SERVICE = "scrapecreators"


def _usd(credits: int) -> float:
    return credits * float(knowledge().settings.researcher.scrapecreators.get("usd_per_credit", 0.0019))


def post_values(i: dict[str, Any]) -> dict[str, Any]:
    """Numbers and features of a post from the raw TikTok answer (aweme)."""
    st, v, a = i.get("statistics") or {}, i.get("video") or {}, i.get("author") or {}
    dur = v.get("duration")
    flags = i.get("status") or {}
    handle = (a.get("unique_id") or "").lower()
    return {
        "views": st.get("play_count"),
        "likes": st.get("digg_count"),
        "comments": st.get("comment_count"),
        "reposts": st.get("share_count"),
        "saves": st.get("collect_count"),
        "caption": i.get("desc") or "",
        "created": i.get("create_time"),
        "duration_s": dur / 1000 if dur and dur > 1000 else dur,
        "url": f"https://www.tiktok.com/@{handle}/video/{i['aweme_id']}",
        "author": handle,
        "region": i.get("region"),
        "deleted": bool(flags.get("is_delete")),
        "private": bool(flags.get("private_status")),
    }


def account_values(a: dict[str, Any]) -> dict[str, Any]:
    return {
        "followers": a.get("follower_count"),
        "likes_total": a.get("total_favorited"),
        "videos": a.get("aweme_count"),
        "following": a.get("following_count"),
    }


def created_at(values: dict[str, Any]) -> datetime | None:
    return datetime.fromtimestamp(values["created"], UTC) if values.get("created") else None


def last_account_snapshot(s: Session, acc: Account) -> datetime | None:
    return s.scalar(
        select(func.max(Snapshot.taken_at)).where(Snapshot.subject_type == "account", Snapshot.subject_id == acc.id)
    )


def fetch(s: Session, acc: Account, at: datetime, client: ScrapeCreators | None = None) -> list[dict[str, Any]]:
    """A feed page: a snapshot of every post not older than weekly_until_days and, once per account_every_hours, an
    account snapshot. Returns the posts of the page (id + values)."""
    c = client or ScrapeCreators()
    d = c.feed(acc.handle)
    credits = int(d.get("credits_charged", 1))
    costs.record(
        s, MODULE, SERVICE, _usd(credits), credits, "credits", character_id=acc.character_id, meta={"kind": "feed"}
    )
    cfg = knowledge().settings.analytics
    horizon = at - timedelta(days=cfg["snapshots"]["weekly_until_days"])
    posts = []
    for i in d.get("aweme_list") or []:
        if not i.get("aweme_id"):
            continue
        vals = post_values(i)
        posts.append({"id": str(i["aweme_id"]), **vals})
        made = created_at(vals)
        if made and made >= horizon:
            s.add(Snapshot(subject_type="post", key=str(i["aweme_id"]), taken_at=at, values=vals))
    author = next((i["author"] for i in d.get("aweme_list") or [] if i.get("author")), None)
    last = last_account_snapshot(s, acc)
    if author and (last is None or at - last >= timedelta(hours=cfg["account_every_hours"]) - timedelta(minutes=5)):
        s.add(Snapshot(subject_type="account", subject_id=acc.id, taken_at=at, values=account_values(author)))
    s.flush()
    return posts


def fetch_one(
    s: Session, url: str, at: datetime, client: ScrapeCreators | None = None, module: str = MODULE
) -> dict[str, Any] | None:
    """One post by link. None — no post (deleted, hidden or the link is not a post)."""
    c = client or ScrapeCreators()
    d = c.video(url)
    credits = int(d.get("credits_charged", 1))
    costs.record(s, module, SERVICE, _usd(credits), credits, "credits", meta={"kind": "video"})
    i = d.get("aweme_detail") or {}
    if not i.get("aweme_id"):
        return None
    vals = post_values(i)
    if vals["deleted"]:
        return None
    s.add(Snapshot(subject_type="post", key=str(i["aweme_id"]), taken_at=at, values=vals))
    s.flush()
    return {"id": str(i["aweme_id"]), **vals}


def series(s: Session, post_id: str) -> list[tuple[datetime, dict[str, Any]]]:
    rows = s.execute(
        select(Snapshot.taken_at, Snapshot.values)
        .where(Snapshot.subject_type == "post", Snapshot.key == post_id)
        .order_by(Snapshot.taken_at)
    ).all()
    return [(t, v) for t, v in rows]


def views_at(s: Session, post_id: str, posted_at: datetime, hours: float) -> float | None:
    """Views at posted_at + hours — interpolated between the nearest measurements. None — the time has not come yet
    or there are no measurements after it."""
    target = posted_at + timedelta(hours=hours)
    pts = [(posted_at, 0.0)] + [(t, float(v["views"])) for t, v in series(s, post_id) if v.get("views") is not None]
    if pts[-1][0] < target:
        return None
    for (t0, v0), (t1, v1) in zip(pts, pts[1:], strict=False):
        if t0 <= target <= t1:
            span = (t1 - t0).total_seconds()
            return v1 if span <= 0 else v0 + (v1 - v0) * (target - t0).total_seconds() / span
    return pts[-1][1]


def latest(s: Session, post_id: str) -> dict[str, Any] | None:
    rows = series(s, post_id)
    return rows[-1][1] if rows else None

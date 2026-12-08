"""Distributor: package → notice → reminders → the post is found or the window passed.

    ready ──(notified)──► notified ──(the post is found in the feed or by the owner's link)──► posted
                               ├──(owner: "Skip")──► skipped
                               └──(the window passed)──► expired ──(the post was found after all)──► posted, "late"

It never posts by itself. It notices a posted post by the feed snapshots written by Analytics (every 15 minutes in
windows).
"""

import difflib
import re
import shutil
from collections import Counter
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import clock, kv, status
from core.knowledge import knowledge
from core.models import Account, Asset, Character, Decision, Job, PlanSlot, Publication, Snapshot, TelegramInbox
from core.settings import ROOT
from core.telegram import cards
from core.telegram.outbox import button, send
from distributor import package

MODULE = "distributor"
GATE = "publication"
URL_RE = re.compile(r"https?://\S+")
TAG_RE = re.compile(r"#\w+")


def _cfg() -> dict[str, Any]:
    return knowledge().settings.distributor


def _label(s: Session, pub: Publication) -> str:
    slot = s.get(PlanSlot, pub.slot_id) if pub.slot_id else None
    acc = s.get(Account, pub.account_id)
    ch = s.get(Character, pub.character_id)
    if slot is None:
        return f"{ch.name} · {acc.platform}"
    return f"{ch.name} · {acc.platform} · {package.when_text(slot, acc)}"


def _rel(path: str | None) -> str:
    if not path:
        return "—"
    try:
        return str(Path(path).relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return path


def _replan(s: Session, pub: Publication) -> None:
    if pub.package_path:
        package.write_plan(s, s.get(Account, pub.account_id), Path(pub.package_path).parent)


# ── Packages ─────────────────────────────────────────────────────────────────────────────────────────────────────


def build_packages(s: Session, at: datetime) -> int:
    """Slots with an approved result and no publication, window not passed yet → a package folder and a `ready`
    publication."""
    has_pub = select(Publication.slot_id).where(Publication.slot_id.is_not(None))
    slots = s.scalars(
        select(PlanSlot)
        .where(PlanSlot.status == "assigned", PlanSlot.asset_id.is_not(None), ~PlanSlot.id.in_(has_pub))
        .order_by(PlanSlot.target_at)
    ).all()
    n = 0
    for slot in slots:
        if package.window_bounds(slot)[1] <= at:
            continue  # the window passed before packing — the package is no longer needed, the result stays in stock
        pub = package.build(s, slot, at)
        if pub is None:
            continue
        status.created(s, pub, MODULE, f"package of slot {slot.id}")
        _replan(s, pub)
        n += 1
    return n


EXTRA_INDEX = 50  # slot numbers outside the brain's plan (the plan is 0…quota−1)


def evening_slot(s: Session, acc: Account, asset: Asset, at: datetime, texts: dict[str, Any]) -> PlanSlot:
    """An audience-evening slot: the nearest day where the evening is still ahead (an hour before the target) and no
    scheduled post exists."""
    cfg, tz = _cfg()["evening"], ZoneInfo(acc.timezone)

    def target(d: Any) -> datetime:
        return datetime.combine(d, time.fromisoformat(cfg["target"]), tzinfo=tz).astimezone(UTC)

    day = clock.local(at, tz).date()
    while True:
        same = s.scalars(select(PlanSlot).where(PlanSlot.account_id == acc.id, PlanSlot.date == day)).all()
        if target(day) - timedelta(hours=1) > at and not any(package.scheduled(x) for x in same):
            break
        day += timedelta(days=1)
    slot = PlanSlot(
        character_id=acc.character_id,
        account_id=acc.id,
        date=day,
        index=max([EXTRA_INDEX - 1, *(x.index for x in same)]) + 1,
        window={"start": cfg["start"], "end": cfg["end"], "timezone": acc.timezone, "scheduled": True},
        target_at=target(day),
        deadline=target(day),
        format="video",
        tier=asset.tier,
        fill="reuse",
        asset_id=asset.id,
        texts=texts,
        status="assigned",
    )
    return status.created(s, slot, MODULE, "scheduled post in the audience's evening")


def package_job(
    s: Session, job_id: int, at: datetime | None = None, caption: str = "", hashtags: list[str] | None = None
) -> Publication:
    """A package of a finished approved video of a job, by command. The slot is the audience's evening, the post is
    scheduled. A repeated call returns the same package."""
    at = at or clock.now()
    job = s.get(Job, job_id)
    if job is None:
        raise ValueError(f"no job {job_id}")
    asset = s.scalar(
        select(Asset)
        .where(Asset.job_id == job.id, Asset.final.is_(True), Asset.status == "approved")
        .order_by(Asset.id.desc())
    )
    if asset is None:
        raise ValueError(f"job {job_id} has no approved finished video")
    slot = s.scalar(select(PlanSlot).where(PlanSlot.asset_id == asset.id).order_by(PlanSlot.id.desc()))
    pub = s.scalar(select(Publication).where(Publication.slot_id == slot.id)) if slot else None
    if pub:
        return pub
    if slot is None:
        acc = s.scalar(
            select(Account)
            .where(Account.character_id == job.character_id, Account.channel == "tiktok", Account.status == "active")
            .order_by(Account.id)
        )
        if acc is None:
            raise ValueError("no active TikTok account")
        texts = {"caption": caption, "hashtags": hashtags or []}
        slot = evening_slot(s, acc, asset, at, {k: v for k, v in texts.items() if v})
    pub = package.build(s, slot, at)
    if pub is None:
        raise ValueError(f"package not made: the video file is missing — {asset.path}")
    status.created(s, pub, MODULE, f"package of job {job.id}")
    _replan(s, pub)
    return pub


def notify(s: Session, at: datetime) -> int:
    """Package ready → a notice (may wait for the owner's hours) with a "Skip" button; a video that passed the gates
    without a 👍 also gets ⛔ "Do not post" in one tap (reason bad: the brain does not take it into stock)."""
    n = 0
    for pub in s.scalars(select(Publication).where(Publication.status == "ready").order_by(Publication.id)):
        skip = [[button("⏭ Skip", cards.data(GATE, cards.REJECT))]]
        auto = any((a.tech or {}).get("auto_gate") for a in (s.get(Asset, i) for i in pub.asset_ids or []) if a)
        note = ""
        if auto:
            skip.insert(0, [button("⛔ Do not post", cards.data(GATE, "r", "bad"))])
            note = "\nThe video passed the code checks without your 👍 — watch 01.mp4; ⛔ — do not post."
        send(
            s,
            MODULE,
            f"📦 New post: {_label(s, pub)}\nFolder: {_rel(pub.package_path)}{note}",
            buttons=skip,
            subject=("publication", pub.id),
            card=True,
            at=at,
        )
        pub.notified_at = at
        status.move(s, pub, "notified", MODULE)
        _replan(s, pub)
        n += 1
    return n


def remind(s: Session, at: datetime) -> Counter:
    """Time to post; the window closes in 30 min; the window passed → `expired`, the result goes back to stock."""
    out: Counter = Counter()
    before = timedelta(minutes=_cfg()["remind_before_window_end_min"])
    for pub in s.scalars(select(Publication).where(Publication.status == "notified", Publication.slot_id.is_not(None))):
        slot = s.get(PlanSlot, pub.slot_id)
        _, end = package.window_bounds(slot)
        closing = end - before
        where = f"{_label(s, pub)}\nFolder: {_rel(pub.package_path)}"
        if at >= end:
            status.move(s, pub, "expired", MODULE, "the window passed")
            send(s, MODULE, f"❌ Not posted, the video is back in stock: {where}")
            _replan(s, pub)
            out["expired"] += 1
        elif at >= closing and (pub.reminded_at is None or pub.reminded_at < closing):
            pub.reminded_at = at
            send(s, MODULE, f"⚠️ The window closes in {before.seconds // 60} min, the post is not up: {where}")
            out["closing"] += 1
        elif at >= slot.target_at and pub.reminded_at is None and (pub.notified_at or at) < slot.target_at:
            pub.reminded_at = at
            send(s, MODULE, f"⏰ Time to post: {where}")
            out["due"] += 1
    return out


# ── The post is up ───────────────────────────────────────────────────────────────────────────────────────────────


def _norm(text: str) -> str:
    return " ".join(TAG_RE.sub(" ", text or "").lower().split())


def caption_ratio(pub: Publication, caption: str) -> float | None:
    mine, theirs = _norm((pub.texts or {}).get("caption", "")), _norm(caption)
    if not mine or not theirs:
        return None
    return difflib.SequenceMatcher(None, mine, theirs).ratio()


def match(s: Session, acc: Account, post: dict[str, Any]) -> tuple[Publication, str] | None:
    """A package for a posted post: by caption (the owner copies caption.txt); if the caption was changed — by the time
    near the window and the video length, when there is only one such package."""
    created = datetime.fromtimestamp(post["created"], UTC) if post.get("created") else clock.now()
    cands = s.scalars(
        select(Publication).where(
            Publication.account_id == acc.id,
            Publication.status.in_(("notified", "expired")),
            Publication.slot_id.is_not(None),
            Publication.platform_post_id.is_(None),
        )
    ).all()
    near = []
    for p in cands:
        start, end = package.window_bounds(s.get(PlanSlot, p.slot_id))
        if start - timedelta(hours=3) <= created <= end + timedelta(hours=_cfg()["late_hours"]):
            near.append(p)
    scored = [(caption_ratio(p, post.get("caption", "")), p) for p in near]
    strong = sorted(((r, p) for r, p in scored if r is not None and r >= _cfg()["caption_match"]), key=lambda x: -x[0])
    if strong:
        return strong[0][1], "caption"
    tol = _cfg()["duration_tolerance_s"]
    dur = post.get("duration_s")
    same = [p for p in near if dur and (p.texts or {}).get("duration_s") and abs(p.texts["duration_s"] - dur) <= tol]
    if len(same) == 1:
        return same[0], "time"
    return None


def link(s: Session, pub: Publication, post: dict[str, Any], how: str, detected_by: str, at: datetime) -> None:
    slot = s.get(PlanSlot, pub.slot_id)
    _, end = package.window_bounds(slot)
    created = datetime.fromtimestamp(post["created"], UTC) if post.get("created") else at
    pub.post_url, pub.platform_post_id = post["url"], post["id"]
    pub.posted_at, pub.detected_by = created, detected_by
    pub.posted_late = pub.status == "expired" or created > end
    late = " after the window" if pub.posted_late else ""
    status.move(s, pub, "posted", MODULE, f"{detected_by}: {how}{late}")
    note = "\nThe caption differs from caption.txt — matched by time and length." if how == "time" else ""
    send(s, MODULE, f"✅ Posted{late}: {_label(s, pub)}\n{pub.post_url}{note}")
    _replan(s, pub)


def bypass(s: Session, acc: Account, post: dict[str, Any], detected_by: str, at: datetime) -> Publication:
    """A post that matches no package — a publication without a package, for analytics."""
    created = datetime.fromtimestamp(post["created"], UTC) if post.get("created") else at
    pub = Publication(
        slot_id=None,
        account_id=acc.id,
        character_id=acc.character_id,
        asset_ids=[],
        texts={"caption": post.get("caption", ""), "bypass": True, "duration_s": post.get("duration_s")},
        posted_at=created,
        post_url=post["url"],
        platform_post_id=post["id"],
        detected_by=detected_by,
        posted_by="owner",
        status="posted",
    )
    status.created(s, pub, MODULE, "a post made outside the machine")
    send(s, MODULE, f"ℹ️ A new post by @{acc.handle} matches no package — recorded for analytics:\n{post['url']}")
    return pub


def _watch_since(s: Session, acc: Account, at: datetime) -> datetime:
    """Posts from before tracking started are not ours: only new ones are recorded as made outside the machine."""
    key = f"distributor:watch_since:{acc.id}"
    if v := kv.get(s, key):
        return datetime.fromisoformat(v["at"])
    kv.put(s, key, {"at": at.isoformat()})
    return at


def detect(s: Session, at: datetime) -> Counter:
    """New posts from feed snapshots (written by Analytics) → a package is found or the post was made outside the
    machine."""
    out: Counter = Counter()
    for acc in s.scalars(select(Account).where(Account.status == "active")):
        since = _watch_since(s, acc, at)
        known = set(
            s.scalars(
                select(Publication.platform_post_id).where(
                    Publication.account_id == acc.id, Publication.platform_post_id.is_not(None)
                )
            )
        )
        rows = s.execute(
            select(Snapshot.key, Snapshot.values)
            .where(
                Snapshot.subject_type == "post",
                Snapshot.values["author"].astext == acc.handle.lower(),
                Snapshot.taken_at >= at - timedelta(days=2),
            )
            .order_by(Snapshot.taken_at)
        ).all()
        fresh: dict[str, dict[str, Any]] = {}
        for key, vals in rows:
            if key in known or vals.get("deleted"):
                continue
            made = datetime.fromtimestamp(vals["created"], UTC) if vals.get("created") else None
            if made and made >= since - timedelta(minutes=5):
                fresh[key] = {"id": key, **vals}
        for post in sorted(fresh.values(), key=lambda p: p.get("created") or 0):
            found = match(s, acc, post)
            if found:
                link(s, found[0], post, found[1], "feed", at)
                out["posted"] += 1
            else:
                bypass(s, acc, post, "feed", at)
                out["bypass"] += 1
    return out


# ── Owner: /posted and "Skip" ────────────────────────────────────────────────────────────────────────────────────


def posted_command(s: Session, item: TelegramInbox, at: datetime, client: Any = None) -> str:
    """/posted <link>: ScrapeCreators checks that the post exists and is from our account (≈ $0.002)."""
    from analytics import feed

    urls = URL_RE.findall(item.payload or "")
    if not urls:
        return "Send it like this: /posted <post link>"
    try:
        post = feed.fetch_one(s, urls[0], at, client, module=MODULE)
    except Exception as e:  # noqa: BLE001 — a provider failure does not crash the panel
        return f"Could not check the link now ({str(e)[:80]}). Will try to find the post in the feed."
    if post is None:
        return f"No post found by the link: {urls[0]}"
    acc = s.scalar(select(Account).where(Account.status == "active", Account.handle == post["author"]))
    if acc is None:
        return f"This is a post by @{post['author']}, not by the character's account."
    if s.scalar(select(Publication.id).where(Publication.platform_post_id == post["id"])):
        return f"This post is already marked: {post['url']}"
    found = match(s, acc, post)
    if found:
        link(s, found[0], post, found[1], "owner_link", at)
        return ""
    bypass(s, acc, post, "owner_link", at)
    return ""


def skip(s: Session, d: Decision) -> None:
    """The "Skip" button with a reason: no more reminders. The reason code goes to the publication; "do not post" is
    not taken into the brain's stock, "no time" goes back to stock. The result status is not touched: the Producer
    owns it."""
    pub = s.get(Publication, int(d.subject_id))
    if pub is None or pub.status not in ("ready", "notified"):
        return
    code = (d.reasons or ["other"])[0]
    label = cards.reason_label(GATE, code)
    pub.skip_reason = f"{label}: {d.text}" if d.text else label
    pub.texts = {**(pub.texts or {}), "skip": code}
    status.move(s, pub, "skipped", "owner", pub.skip_reason)
    _replan(s, pub)


def inbox(s: Session, at: datetime, client: Any = None) -> int:
    rows = s.scalars(
        select(TelegramInbox)
        .where(TelegramInbox.module == MODULE, TelegramInbox.handled.is_(False))
        .order_by(TelegramInbox.id)
    ).all()
    for item in rows:
        if item.action == "decision":
            d = s.get(Decision, int(item.payload))
            if d and d.subject_type == "publication":
                skip(s, d)
        elif item.action == "posted":
            if reply := posted_command(s, item, at, client):
                send(s, MODULE, reply)
        item.handled = True
    s.flush()
    return len(rows)


# ── Retention ────────────────────────────────────────────────────────────────────────────────────────────────────


def cleanup(s: Session, at: datetime) -> int:
    """Package folders live packages_after_post_days after posting (or after the window); the result stays in assets."""
    days = knowledge().settings.retention["packages_after_post_days"]
    n = 0
    for pub in s.scalars(
        select(Publication).where(
            Publication.status.in_(("posted", "expired", "skipped")), Publication.package_path.is_not(None)
        )
    ):
        if (pub.texts or {}).get("package_deleted"):
            continue
        ref = pub.posted_at or pub.created_at
        if ref and at - ref >= timedelta(days=days):
            shutil.rmtree(pub.package_path, ignore_errors=True)
            pub.texts = {**(pub.texts or {}), "package_deleted": at.isoformat()}
            n += 1
    return n


def tick(s: Session, at: datetime | None = None, client: Any = None) -> Counter:
    at = at or clock.now()
    out: Counter = Counter()
    out["inbox"] = inbox(s, at, client)
    out["packages"] = build_packages(s, at)
    out["notified"] = notify(s, at)
    out.update(detect(s, at))
    out.update(remind(s, at))
    out["cleaned"] = cleanup(s, at)
    s.flush()
    return out

"""Plan: slots two days ahead from the quota of the active accounts, the exact posting time inside a window, the
stock of ready results first, how many ideas are needed, missed slots.

Account windows are in the audience's time zone, times in the database are UTC. The owner posts by hand, so the
posting time always falls inside the owner's hours (`time.owner_hours` in knowledge/settings.yaml).
"""

import hashlib
import math
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core import clock, status
from core.knowledge import knowledge
from core.models import Account, Asset, Idea, Job, PlanSlot, Publication

MODULE = "brain"
STEP_MIN = 5  # posting time is a multiple of 5 minutes
INNER = 0.6  # the exact time falls in the middle 60 % of the window


def _plan_cfg() -> dict[str, Any]:
    return knowledge().settings.brain["plan"]


def windows(acc: Account) -> list[tuple[time, time]]:
    if acc.posting_windows:
        return [(time.fromisoformat(w["start"]), time.fromisoformat(w["end"])) for w in acc.posting_windows]
    kind = knowledge().channels[acc.channel].default_windows
    return [(w.start, w.end) for w in kind.windows] if kind else []


def quota(acc: Account) -> int:
    return acc.quota_per_day if acc.quota_per_day is not None else knowledge().channels[acc.channel].default_quota


def _fraction(*key: Any) -> float:
    """A repeatable "random" number 0…1 from a key: the posting time is stable for a slot but differs by day."""
    h = hashlib.sha256("|".join(map(str, key)).encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


def target_time(acc: Account, day: date, index: int, window: tuple[time, time]) -> datetime:
    tz = ZoneInfo(acc.timezone)
    start = datetime.combine(day, window[0], tzinfo=tz)
    end = datetime.combine(day, window[1], tzinfo=tz)
    span = (end - start).total_seconds()
    offset = span * ((1 - INNER) / 2 + INNER * _fraction(acc.id, day, index))
    at = start + timedelta(seconds=offset)
    at = at.replace(minute=at.minute - at.minute % STEP_MIN, second=0, microsecond=0)
    return _into_owner_hours(at.astimezone(UTC))


def _into_owner_hours(at: datetime) -> datetime:
    """Posting by hand happens only in the owner's hours: a time outside them moves inside."""
    start, end = clock.owner_hours()
    local = clock.local(at)
    if local.time() < start:
        local = local.replace(hour=start.hour, minute=start.minute)
    elif local.time() >= end:
        local = local.replace(hour=end.hour, minute=end.minute) - timedelta(minutes=30)
    return local.astimezone(UTC)


def recipe_minutes(fmt: str) -> float:
    """Expected minutes of the recipe for a slot format (the starting estimate from the recipe)."""
    rid = {"video": "video_by_example"}.get(fmt)
    r = knowledge().recipes.get(rid) if rid else None
    return r.expected.get("minutes", 30) if r else 30


def make_slots(s: Session, at: datetime | None = None) -> int:
    """Slots for days_ahead days for every active account. A repeated run creates no duplicates."""
    at = at or clock.now()
    cfg = _plan_cfg()
    made = 0
    for acc in s.scalars(select(Account).where(Account.status == "active")):
        kind = knowledge().channels[acc.channel]
        fmt = kind.formats[0]["kind"]
        wins = windows(acc)
        if not wins:
            continue
        today = clock.local(at, ZoneInfo(acc.timezone)).date()
        for d in range(1, cfg["days_ahead"] + 1):
            day = today + timedelta(days=d)
            for i in range(quota(acc)):
                win = wins[i % len(wins)]
                target = target_time(acc, day, i, win)
                window_start = datetime.combine(day, win[0], tzinfo=ZoneInfo(acc.timezone)).astimezone(UTC)
                review = timedelta(hours=cfg["owner_review_hours"], minutes=recipe_minutes(fmt))
                row = {
                    "character_id": acc.character_id,
                    "account_id": acc.id,
                    "date": day,
                    "index": i,
                    "window": {
                        "start": win[0].strftime("%H:%M"),
                        "end": win[1].strftime("%H:%M"),
                        "timezone": acc.timezone,
                    },
                    "target_at": target,
                    "format": fmt,
                    "tier": kind.exclusive,
                    "fill": "new",
                    "deadline": window_start - review,
                    "status": "open",
                }
                new_id = s.scalar(
                    insert(PlanSlot)
                    .values(**row)
                    .on_conflict_do_nothing(index_elements=["account_id", "date", "index"])
                    .returning(PlanSlot.id)
                )
                if new_id:
                    status.created(s, s.get(PlanSlot, new_id), MODULE, "plan")
                    made += 1
    s.flush()
    return made


# ── Stock ────────────────────────────────────────────────────────────────────────────────────────────────────────


def reserve(s: Session, slot: PlanSlot, at: datetime) -> list[Asset]:
    """Ready approved results for a slot: same character and level, fresh, not yet posted on this account.
    Most valuable idea first; a result of a dead trend goes last."""
    fresh = at - timedelta(days=_plan_cfg()["reserve_fresh_days"])
    q = (
        select(Asset)
        .join(Job, Job.id == Asset.job_id)
        .where(
            Asset.character_id == slot.character_id,
            Asset.final.is_(True),
            Asset.status == "approved",
            Asset.tier == slot.tier,
            Asset.created_at >= fresh,
            Asset.kind == {"video": "video", "photo": "image"}.get(slot.format, slot.format),
            Job.purpose == "production",
        )
    )
    # not posted in its window or skipped as "no time" — back in stock; "do not post" — not
    back = (Publication.status == "expired") | (
        (Publication.status == "skipped") & (func.coalesce(Publication.texts["skip"].astext, "") != "bad")
    )
    taken: set[int] = set()
    for ids in s.scalars(select(Publication.asset_ids).where(Publication.account_id == slot.account_id, ~back)):
        taken.update(int(i) for i in ids or [])
    bad = s.scalars(select(Publication.asset_ids).where(Publication.texts["skip"].astext == "bad")).all()
    taken.update(int(i) for ids in bad for i in ids or [])  # "do not post" — on no account
    released = select(Publication.slot_id).where(back, Publication.slot_id.is_not(None))
    busy = set(s.scalars(select(PlanSlot.asset_id).where(PlanSlot.asset_id.is_not(None), ~PlanSlot.id.in_(released))))
    rows = [a for a in s.scalars(q) if a.id not in taken and a.id not in busy]

    def rank(a: Asset) -> tuple[int, float]:
        job = s.get(Job, a.job_id) if a.job_id else None
        idea = s.get(Idea, job.idea_id) if job and job.idea_id else None
        snap = (idea.score_snapshot if idea else {}) or {}
        dead = snap.get("trend_state") in ("fading", "dead")
        return (1 if dead else 0, -float(snap.get("value", 0)))

    return sorted(rows, key=rank)


def fill_from_reserve(s: Session, at: datetime | None = None) -> int:
    """Open slots of the coming days — from stock, the nearest deadline first."""
    at = at or clock.now()
    n = 0
    slots = s.scalars(
        select(PlanSlot).where(PlanSlot.status == "open", PlanSlot.deadline > at).order_by(PlanSlot.deadline)
    ).all()
    for slot in slots:
        if found := reserve(s, slot, at):
            slot.asset_id, slot.fill = found[0].id, "reuse"
            job = s.get(Job, found[0].job_id) if found[0].job_id else None
            idea = s.get(Idea, job.idea_id) if job and job.idea_id else None
            c = (idea.content if idea else None) or {}
            slot.texts = {
                k: c[k] for k in ("caption", "hashtags", "text_on_screen", "sound_note", "outfit") if c.get(k)
            }
            status.move(s, slot, "assigned", MODULE, f"stock: result {found[0].id}")
            n += 1
    s.flush()
    return n


# ── Ideas needed and missed slots ────────────────────────────────────────────────────────────────────────────────


def pass_rates(recipe_id: str = "video_by_example") -> dict[str, float]:
    """Pass rates per job: 👍 on the idea, the frame with two retries, the result. Starting values until measured."""
    r = knowledge().recipes[recipe_id].expected
    frame_try = r.get("frame_pass", 0.84)
    retries = knowledge().settings.producer["frame_retries"]
    return {
        "idea": 1.0
        if knowledge().settings.brain["ideas"].get("auto_approve")
        else knowledge().settings.brain["ideas"].get("approve_share", 0.5),
        "frame": 1 - (1 - frame_try) ** (retries + 1),
        "result": r.get("result_pass", 0.5),
    }


def ideas_needed(s: Session, at: datetime | None = None) -> int:
    """ideas needed = open slots ÷ (idea 👍 rate × frame rate × result rate) − expected output of jobs in work."""
    at = at or clock.now()
    open_slots = s.scalar(
        select(func.count()).select_from(PlanSlot).where(PlanSlot.status == "open", PlanSlot.deadline > at)
    )
    p = pass_rates()
    in_work = s.scalar(
        select(func.count())
        .select_from(Job)
        .where(Job.purpose == "production", Job.status.in_(("queued", "running", "waiting_owner")))
    )
    expected_out = in_work * p["frame"] * p["result"]
    need = open_slots / (p["idea"] * p["frame"] * p["result"]) - expected_out
    return max(math.ceil(need), 0)


def mark_missed(s: Session, at: datetime | None = None) -> int:
    """The window passed and the slot was closed neither by an idea nor from stock, or the job was late — a miss."""
    at = at or clock.now()
    rows = s.scalars(
        select(PlanSlot).where(PlanSlot.status.in_(("open", "assigned")), PlanSlot.target_at < at - timedelta(hours=2))
    ).all()
    n = 0
    for slot in rows:
        if slot.asset_id and slot.status == "assigned":
            continue  # there is a result — the Distributor decides; whether it was posted shows in the publication
        why = "nothing to fill it: no approved idea" if slot.status == "open" else "the job was not ready in time"
        status.move(s, slot, "missed", MODULE, why)
        n += 1
    s.flush()
    return n


def run(s: Session, at: datetime | None = None) -> dict[str, int]:
    at = at or clock.now()
    return {
        "slots": make_slots(s, at),
        "reserve": fill_from_reserve(s, at),
        "missed": mark_missed(s, at),
        "ideas_needed": ideas_needed(s, at),
    }

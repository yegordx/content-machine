"""The dispatcher, every few minutes:

1. an approved idea → the open slot with the nearest deadline → a Producer job with a snapshot of the character: a
   repeat of one library video (brain/repeat.py, the main path) or a story from one donor (experiment);
2. the job is done — the final video goes to the slot; it failed — the slot opens again, the idea is closed;
3. the trend died or the owner paused it — jobs that have not started a paid step are cancelled;
4. the owner's decisions on idea cards.
"""

from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from brain import ideas, repeat
from core import clock, status
from core.knowledge import knowledge
from core.models import Account, Asset, Decision, Exemplar, Idea, Job, JobStep, PlanSlot, TelegramInbox, Trend

MODULE = "brain"
LIVE = ("queued", "running", "waiting_owner")  # a live job can still produce a video


def idea_job(s: Session, idea_id: int) -> Job | None:
    """The idea's job: the live one (one live story per idea), otherwise the last one."""
    q = select(Job).where(Job.idea_id == idea_id, Job.purpose == "production")
    return s.scalar(q.where(Job.status.in_(LIVE)).order_by(Job.id.desc()).limit(1)) or s.scalar(
        q.order_by(Job.id.desc()).limit(1)
    )


def decisions(s: Session) -> int:
    rows = s.scalars(
        select(TelegramInbox).where(
            TelegramInbox.module == MODULE, TelegramInbox.action == "decision", TelegramInbox.handled.is_(False)
        )
    ).all()
    for item in rows:
        d = s.get(Decision, int(item.payload))
        if d and d.subject_type == "idea":
            ideas.handle(s, d)
        item.handled = True
    s.flush()
    return len(rows)


def slot_texts(idea: Idea | None) -> dict:
    """Slot texts for the channel: caption, hashtags, on-screen text, sound."""
    c = (idea.content if idea else None) or {}
    return {k: c[k] for k in ("caption", "hashtags", "text_on_screen", "sound_note", "outfit") if c.get(k)}


KIND = {"video": "video", "photo": "image"}  # slot format → result kind


def assign(s: Session, at: datetime) -> int:
    """Approved ideas without a slot go to the open slots of their platform with the nearest deadline; the job is
    created at once."""
    from producer import engine

    taken = select(PlanSlot.idea_id).where(PlanSlot.idea_id.is_not(None))
    n = 0
    for idea in s.scalars(select(Idea).where(Idea.status == "approved", ~Idea.id.in_(taken)).order_by(Idea.id)):
        c = idea.content or {}
        if c.get("kind") not in (ideas.KIND, repeat.KIND):
            continue
        slot = s.scalar(
            select(PlanSlot)
            .where(
                PlanSlot.status == "open",
                PlanSlot.character_id == idea.character_id,
                PlanSlot.account_id.in_(select(Account.id).where(Account.platform == idea.platform)),
                PlanSlot.deadline > at,
            )
            .order_by(PlanSlot.deadline)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if slot is None:
            break  # no free slots — the idea waits for the next ones
        live = idea_job(s, idea.id)
        if live is not None and live.status in LIVE:  # one live story per idea: the slot takes it, no second job
            live.params = {**live.params, "slot_id": slot.id}
            slot.idea_id = idea.id
            slot.texts = slot_texts(idea)
            status.move(s, slot, "assigned", MODULE, f"idea {idea.id}, live job {live.id}")
            n += 1
            continue
        if c["kind"] == repeat.KIND:
            job = repeat.job_for(s, idea)
            donor_id = idea.exemplar_id
        else:
            keep = ("title", "mechanism", "caption", "makeup", "outfit")
            meta = {**c["donor"], **{k: c.get(k) for k in keep}}
            job = engine.story_job(s, c["plan"], meta, idea.character_id, "production", idea.id)
            donor_id = c["donor"]["exemplar_id"]
        job.params = {**job.params, "slot_id": slot.id, "exemplar_id": donor_id}
        slot.idea_id = idea.id
        slot.texts = slot_texts(idea)
        status.move(s, slot, "assigned", MODULE, f"idea {idea.id}, job {job.id}")
        ex = s.get(Exemplar, donor_id)
        if ex:  # the donor video is claimed by the character on this platform
            until = (at + timedelta(days=int(knowledge().settings.brain.get("claim_days", 30)))).isoformat()
            ex.claims = [*(ex.claims or []), {"character_id": idea.character_id, "platform": idea.platform,
                                              "until": until}]  # fmt: skip
        n += 1
    return n


def follow(s: Session) -> Counter:
    """Job results: done — the result goes to the slot; failed or cancelled — the slot opens again."""
    out: Counter = Counter()
    for slot in s.scalars(select(PlanSlot).where(PlanSlot.status == "assigned", PlanSlot.asset_id.is_(None))):
        job = idea_job(s, slot.idea_id)
        if job is None:
            continue
        if job.status == "done":
            final = s.scalar(
                select(Asset)
                .where(
                    Asset.job_id == job.id,
                    Asset.final.is_(True),
                    Asset.status == "approved",
                    Asset.kind == KIND.get(slot.format, slot.format),
                )
                .order_by(Asset.id.desc())
            )
            if final:
                slot.asset_id = final.id
                out["filled"] += 1
        elif job.status in ("failed", "cancelled"):
            slot.idea_id = None
            status.move(s, slot, "open", MODULE, f"job {job.id}: {job.status}")
            out["reopened"] += 1
            if close_idea(s, job):
                out["idea_closed"] += 1
    return out


def close_idea(s: Session, job: Job) -> bool:
    """The idea of a failed job: owner 👎, a cancel or a second failure — closed, the slot takes the next idea. A
    technical failure (provider memory, a hang) gets one more attempt."""
    idea = s.get(Idea, job.idea_id) if job.idea_id else None
    if idea is None or idea.status != "approved":
        return False
    tries = s.scalar(select(func.count()).select_from(Job).where(Job.idea_id == idea.id, Job.purpose == "production"))
    if job.status == "cancelled" or "👎" in (job.error or "") or tries >= 2:
        status.move(s, idea, "cancelled", MODULE, f"job {job.id}: {job.error or job.status}")
        return True
    return False


def cancel_dead(s: Session) -> int:
    """The trend died or the owner paused it — jobs without a started paid step are cancelled."""
    n = 0
    jobs = s.scalars(
        select(Job).where(Job.status == "queued", Job.purpose == "production", Job.cancel_requested.is_(False))
    ).all()
    for job in jobs:
        idea = s.get(Idea, job.idea_id) if job.idea_id else None
        t = s.get(Trend, idea.trend_id) if idea and idea.trend_id else None
        if t and (t.state == "dead" or t.owner_paused):
            paid = s.scalar(
                select(JobStep.id).where(JobStep.job_id == job.id, JobStep.external_task_id.is_not(None)).limit(1)
            )
            if not paid:
                job.cancel_requested = True
                n += 1
    return n


def watch_deadlines(s: Session, at: datetime) -> int:
    """The job is not ready and less than the recipe time is left before posting — one alert per slot."""
    from brain.plan import recipe_minutes
    from core import events

    n = 0
    for slot in s.scalars(select(PlanSlot).where(PlanSlot.status == "assigned", PlanSlot.asset_id.is_(None))):
        job = idea_job(s, slot.idea_id)
        if job is None or job.status in ("done", "failed", "cancelled"):
            continue
        left = (slot.target_at - at).total_seconds() / 60
        if left < recipe_minutes(slot.format):
            when = clock.local(slot.target_at).strftime("%d.%m %H:%M")
            events.alert_once(s, f"deadline:{slot.id}", MODULE, f"job {job.id} may miss the slot at {when}",
                              every_hours=48, at=at)  # fmt: skip
            n += 1
    return n


def run(s: Session, at: datetime | None = None) -> Counter:
    at = at or clock.now()
    out: Counter = Counter()
    out["decisions"] = decisions(s)
    out["expired"] = ideas.expire(s, at)
    out["auto_approved"] = ideas.auto_pending(s)
    out["assigned"] = assign(s, at)
    out.update(follow(s))
    out["cancel"] = cancel_dead(s)
    out["deadline"] = watch_deadlines(s, at)
    s.flush()
    return out

"""Library analysis — a separate machine part (researcher-analyze): covers and queue → download → local analysis →
meaning in Gemini. Each exemplar is its own transaction; one failure does not stop the others.

A Gemini key without money pauses the meaning stage for 30 minutes with one alert per 6 h; download and analysis go on,
exemplars wait in analyzed.
"""

from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import clock, events, fuses, kv, status
from core.db import session
from core.gemini import Exhausted, Refused, transient
from core.knowledge import knowledge
from core.models import Exemplar, StatusLog
from researcher import collect, competitors, creative, owner, queue, requests, semantics, shots, stages, trends

MODULE = "researcher"
PAUSE_KEY = "pause:gemini:researcher"
MAX_ERRORS = 3


def downloads_since(s: Session, since: datetime) -> int:
    return s.scalar(
        select(func.count())
        .select_from(StatusLog)
        .where(StatusLog.entity == "exemplars", StatusLog.to_status == "downloaded", StatusLog.at >= since)
    )


def download_room(s: Session, at: datetime) -> int:
    """How many may be downloaded now: the daily norm spread over hours — so the machine is not loaded in a batch."""
    per_day = knowledge().settings.researcher.queue["downloads_per_day"]
    per_hour = -(-per_day // 20)
    day = per_day - downloads_since(s, clock.day_start(at))
    hour = per_hour - downloads_since(s, at - timedelta(hours=1))
    return max(min(day, hour), 0)


def downloads_today(s: Session, at: datetime | None = None) -> int:
    return s.scalar(
        select(func.count())
        .select_from(StatusLog)
        .where(
            StatusLog.entity == "exemplars", StatusLog.to_status == "downloaded", StatusLog.at >= clock.day_start(at)
        )
    )


def gemini_paused(s: Session, at: datetime) -> bool:
    p = kv.get(s, PAUSE_KEY)
    return bool(p) and datetime.fromisoformat(p["until"]) > at


def _fail(s: Session, ex: Exemplar, stage: str, e: Exception) -> None:
    """A stage failure: a counter in tech; after MAX_ERRORS — refused as broken, so it does not loop forever."""
    errs = int((ex.tech or {}).get("errors", 0)) + 1
    ex.tech = {**(ex.tech or {}), "errors": errs, "last_error": f"{stage}: {str(e)[:300]}"}
    events.log(s, MODULE, "warning", "analyze", f"exemplar {ex.id}, {stage}: {str(e)[:200]}", {"exemplar_id": ex.id})
    if errs >= MAX_ERRORS and ex.status in ("queued", "downloaded", "analyzed"):
        ex.reject_stage, ex.reject_reason = "tech", "broken"
        status.move(s, ex, "rejected", MODULE, f"{MAX_ERRORS} failures in a row")


def _each(ids: list[int], want: str, step: Callable[[Session, Exemplar], str], stage: str, out: Counter) -> None:
    for eid in ids:
        with session() as s:
            ex = s.get(Exemplar, eid, with_for_update=True)
            if ex is None or ex.status != want:
                continue
            try:
                out[f"{stage}:{step(s, ex)}"] += 1
            except Exhausted, KeyboardInterrupt:
                raise
            except Exception as e:  # noqa: BLE001 — one exemplar's failure does not stop the analysis
                _fail(s, ex, stage, e)
                out[f"{stage}:error"] += 1


def _semantic_step(s: Session, ex: Exemplar) -> str:
    try:
        if "lite" not in (ex.semantics or {}):
            res = semantics.lite_one(s, ex)
            return semantics.full_one(s, ex) if res == "needs_full" else res
        return semantics.full_one(s, ex)
    except Refused as e:
        ex.reject_stage, ex.reject_reason = "semantic", "explicit"
        ex.tech = {**(ex.tech or {}), "note": f"Gemini refused: {str(e)[:200]}"}
        status.move(s, ex, "rejected", MODULE, "Gemini refused to analyze")
        return "rejected"
    except RuntimeError as e:
        if transient(e):
            return "later"  # overload — the exemplar stays analyzed and comes back next pass
        raise


def cycle(batch: int = 3, semantic_batch: int = 5, at: datetime | None = None) -> Counter:
    at = at or clock.now()
    out: Counter = Counter()
    with session() as s:
        last = kv.get(s, "trends:updated_at")
        hourly = not last or at - datetime.fromisoformat(last["at"]) >= timedelta(hours=1)
        if hourly:
            if not collect.minimal():  # sound trends are off in minimal collection
                for k, v in trends.update(s, at).items():
                    out[f"trends:{k}"] = v
            kv.put(s, "trends:updated_at", {"at": at.isoformat()})  # the hourly tick: trends, teens, niche
        for k, v in owner.tick(s, at).items():
            out[k] = v
        for k, v in requests.tick(s, at).items():
            out[k] = v
        for k, v in competitors.tick(s, at).items():
            out[k] = v
        if hourly:
            out["teen_off"] = collect.teen_check(s, at)
            if not collect.minimal():  # authors and sounds of fit videos become new niche sources (off in minimal mode)
                out["learned"] = collect.learn_from_library(s)
        out["covers"] = queue.score_new(s, limit=30, at=at)
        out["skipped"] = queue.sweep_skipped(s, at)
        room = download_room(s, at)
        # owner's links — at once, past the daily norm and the hourly limit (the owner waits for a card)
        mine = list(
            s.scalars(
                select(Exemplar.id)
                .where(Exemplar.status == "queued", Exemplar.tech.has_key("owner_link"))
                .order_by(Exemplar.id)
                .limit(batch)
            )
        )
        picked = mine + ([e.id for e in queue.pick(s, min(batch, room)) if e.id not in mine] if room > 0 else [])
        # downloaded earlier but not analyzed (a restart between steps) — finish them
        stale = s.scalars(
            select(Exemplar.id).where(Exemplar.status == "downloaded", Exemplar.id.not_in(picked or [0])).limit(batch)
        ).all()
    _each(picked, "queued", stages.download_one, "download", out)
    _each([*picked, *stale], "downloaded", stages.analyze_one, "analyze", out)

    with session() as s:
        if gemini_paused(s, at) or not semantics.within_limit(s) or not fuses.can_spend(s, MODULE, at):
            return out
        ids = list(
            s.scalars(
                select(Exemplar.id).where(Exemplar.status == "analyzed").order_by(Exemplar.id).limit(semantic_batch)
            )
        )
    try:
        _each(ids, "analyzed", _semantic_step, "semantics", out)
        breakdowns(at, out)
        slicing(at, out)
        redescribing(out)
    except Exhausted as e:
        with session() as s:
            kv.put(s, PAUSE_KEY, {"until": (at + timedelta(minutes=30)).isoformat(), "error": str(e)[:300]})
            text = (
                "the Researcher's Gemini key ran out of money — the meaning analysis stands, "
                "videos wait; download and local analysis go on"
            )
            events.alert_once(s, "gemini:researcher", MODULE, text, level="error", at=at)
        out["semantics:paused"] += 1
    return out


def breakdowns(at: datetime, out: Counter) -> None:
    """Creative breakdown: the owner's links and competitor spikes, several per pass.
    A Gemini overload — the exemplar comes back next pass; another error — a mark, so it does not loop forever."""
    with session() as s:
        if not semantics.within_limit(s):
            return
        n = knowledge().settings.director.competitors.get("breakdowns_per_tick", 3)
        ids = creative.queue(s, at, n)
    for eid in ids:
        with session() as s:
            ex = s.get(Exemplar, eid, with_for_update=True)
            if ex is None or "creative" in (ex.semantics or {}):
                continue
            try:
                out[f"creative:{creative.breakdown_one(s, ex)}"] += 1
            except Exhausted:
                raise
            except Exception as e:  # noqa: BLE001 — one breakdown's failure does not stop the others
                if transient(e):
                    out["creative:later"] += 1
                    continue
                ex.tech = {**(ex.tech or {}), "creative_error": str(e)[:200]}
                why = f"exemplar {ex.id}: {str(e)[:200]}"
                events.log(s, MODULE, "warning", "creative", why, {"exemplar_id": ex.id})
                out["creative:error"] += 1


def slicing(at: datetime, out: Counter) -> None:
    """Cutting library videos into shots: several videos per pass. A failure rolls back the shot and marks the video,
    so it does not loop forever."""
    with session() as s:
        if not semantics.within_limit(s):
            return
        ids = shots.todo(s, getattr(knowledge().settings.director.shots, "per_cycle", 1))
    for eid in ids:
        with session() as s:
            ex = s.get(Exemplar, eid, with_for_update=True)
            if ex is None or "shots_at" in (ex.tech or {}):
                continue
            try:
                for k, v in shots.slice_one(s, ex, at).items():
                    out[f"shots:{k}"] += v
            except Exhausted:
                raise
            except Exception as e:  # noqa: BLE001 — one video's failure does not stop the cutting
                s.rollback()
                ex = s.get(Exemplar, eid, with_for_update=True)
                ex.tech = {**(ex.tech or {}), "shots_at": at.isoformat(), "shots_error": str(e)[:200]}
                events.log(s, MODULE, "warning", "shots", f"exemplar {eid}: {str(e)[:200]}", {"exemplar_id": eid})
                out["shots:error"] += 1


def redescribing(out: Counter) -> None:
    """Re-describe ready shots described by an older schema: several per pass, until none are left."""
    with session() as s:
        if not semantics.within_limit(s):
            return
        ids = shots.stale(s, int(getattr(knowledge().settings.director.shots, "redescribe_per_cycle", 10)))
        if ids:
            for k, v in shots.redescribe(s, ids).items():
                out[f"redescribe:{k}"] += v

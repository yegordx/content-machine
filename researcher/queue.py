"""Download queue — step 3 of the funnel:

    value = trend strength × freshness × engagement × demand

- trend strength — of a known sound trend; a source sound without a computed trend — hot_sound_strength; else 0.3;
- demand — similarity of the cover to the references of the active characters (SigLIP, on the CPU);
- 20 % of downloads are outside demand: this collects data on looks we do not have yet;
- not downloaded in 3 days — skipped, its metadata works for trends for 30 days.
"""

import math
import random
from datetime import datetime, timedelta
from typing import Any

from PIL import UnidentifiedImageError
from sqlalchemy import Float, String, cast, select
from sqlalchemy.orm import Session

from core import clock, status, vectors
from core.knowledge import knowledge
from core.models import Character, EmbVisual, Exemplar, Source, Trend
from researcher import download

MODULE = "researcher"
STATE_WEIGHT_KEY = "trend_state_weights"


def _cfg() -> dict[str, Any]:
    return knowledge().settings.researcher.queue


OWNER_VALUE = 10.0  # an owner's link skips the queue


def references(s: Session) -> list[list[float]]:
    """Demand samples in the same model as the covers: references of the active characters and covers of videos the
    owner sent as links that passed the analysis (adults, in the library)."""
    active = select(Character.id).where(Character.status == "active")
    q = select(EmbVisual.vector).where(
        EmbVisual.subject_type == "character",
        EmbVisual.kind == "reference",
        EmbVisual.model == vectors.visual_model(),
        EmbVisual.subject_id.in_(active),
    )
    picks = select(cast(Exemplar.id, String)).where(
        Exemplar.tech.has_key("owner_link"), Exemplar.status == "in_library"
    )
    # a link is downloaded at once, without a cover score — then its frames are used
    q2 = select(EmbVisual.vector).where(
        EmbVisual.subject_type == "exemplar",
        EmbVisual.kind.in_(("cover", "keyframes")),
        EmbVisual.model == vectors.visual_model(),
        EmbVisual.subject_id.in_(picks),
    )
    return [list(v) for v in s.scalars(q)] + [list(v) for v in s.scalars(q2)]


def demand(vec: list[float], refs: list[list[float]]) -> float:
    if not refs:
        return 0.5
    lo, hi = _cfg()["demand_sim"]
    sim = max(sum(a * b for a, b in zip(vec, r, strict=False)) for r in refs)
    return min(max((sim - lo) / (hi - lo), 0.05), 1.0)


def strength(s: Session, ex: Exemplar) -> float:
    sid = (ex.sound or {}).get("id")
    if not sid:
        return knowledge().settings.researcher.no_trend_strength
    t = s.scalar(select(Trend).where(Trend.kind == "sound", Trend.key == f"{ex.platform}:{sid}"))
    if t:
        return t.strength * knowledge().settings.brain[STATE_WEIGHT_KEY].get(t.state, 0.0)
    hot = s.scalar(select(Source.id).where(Source.platform == ex.platform, Source.kind == "sound", Source.value == sid))
    return _cfg()["hot_sound_strength"] if hot else knowledge().settings.researcher.no_trend_strength


def freshness(ex: Exemplar, at: datetime) -> float:
    if not ex.posted_at:
        return 0.5
    age = (at - ex.posted_at).total_seconds() / 86400
    return max(0.2, 1 - age / _cfg()["fresh_days"])


def engagement(ex: Exemplar) -> float:
    m = ex.metrics or {}
    views, likes = m.get("views") or 0, m.get("likes") or 0
    if not views:
        return 0.3
    ratio = min(likes / views / _cfg()["engagement_norm"], 1.0)
    reach = min(math.log10(max(views, 10)) / 6, 1.0)  # 1M views — full
    return max(0.05, 0.6 * ratio + 0.4 * reach)


def score(s: Session, ex: Exemplar, refs: list[list[float]], at: datetime) -> dict[str, float]:
    """Cover → vector → value breakdown in tech.queue. No cover — neutral demand."""
    path = download.cover(ex.platform, ex.post_id, (ex.files or {}).get("cover_url"))
    d = 0.5
    if path:
        try:
            vec = vectors.embed_images([path])[0]
        except UnidentifiedImageError, OSError:
            path.unlink(missing_ok=True)  # not a picture (HEIC, a truncated file) — neutral demand
        else:
            vectors.save(s, EmbVisual, ("exemplar", ex.id), "cover", vectors.visual_model(), vec)
            d = demand(vec, refs)
    parts = {"strength": strength(s, ex), "freshness": freshness(ex, at), "engagement": engagement(ex), "demand": d}
    parts["meta_fit"] = meta_fit(ex)
    if (ex.tech or {}).get("owner_link"):
        parts["owner"] = 1.0
    _values(parts)
    ex.tech = {**(ex.tech or {}), "queue": {k: round(v, 4) for k, v in parts.items()}}
    s.flush()
    return parts


def meta_fit(ex: Exemplar) -> float:
    """Fitness by metadata before download: duration and orientation from the recipe needs (video by example).
    A clearly unfit video is not excluded — its value is lower, and it is downloaded mostly in the "outside demand"
    share."""
    needs = knowledge().effective_needs("video_by_example")
    lo, hi = needs.get("duration_s", [0, 10**6])
    from researcher.producibility import _trim

    if trim := _trim("video_by_example"):
        hi = max(hi, trim["max_s"])  # the recipe trims long ones up to max_s
    t = ex.tech or {}
    dur = t.get("duration_s") or 0
    vertical = (t.get("height") or 0) > (t.get("width") or 0) if t.get("height") and t.get("width") else True
    ok = ex.kind == "video" and lo <= dur <= hi and vertical
    return 1.0 if ok else _cfg().get("meta_fit_penalty", 0.3)


def _values(parts: dict[str, float]) -> None:
    if parts.get("owner"):
        parts["value"] = parts["value_no_demand"] = OWNER_VALUE
        return
    base = parts["strength"] * parts["freshness"] * parts["engagement"]
    parts["value"] = base * parts["demand"] * parts.get("meta_fit", 1.0)
    parts["value_no_demand"] = base  # the "outside demand" share — no demand and no fitness: data on other videos


def rescore(s: Session) -> int:
    """Recompute queue values from the saved parts (no new vectors) — after a formula change."""
    rows = s.scalars(select(Exemplar).where(Exemplar.status == "queued", Exemplar.tech.has_key("queue"))).all()
    for ex in rows:
        parts = dict(ex.tech["queue"])
        parts["meta_fit"] = meta_fit(ex)
        _values(parts)
        ex.tech = {**ex.tech, "queue": {k: round(v, 4) for k, v in parts.items()}}
    s.flush()
    return len(rows)


def score_new(s: Session, limit: int = 50, at: datetime | None = None) -> int:
    """Score the covers of queued exemplars that have no value yet."""
    at = at or clock.now()
    rows = s.scalars(
        select(Exemplar)
        .where(Exemplar.status == "queued", ~Exemplar.tech.has_key("queue"))
        .order_by(Exemplar.tech.has_key("owner_link").desc(), Exemplar.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    refs = references(s)
    for ex in rows:
        score(s, ex, refs, at)
    return len(rows)


def pick(s: Session, n: int) -> list[Exemplar]:
    """The best by value plus the share outside demand — the best without similarity to the characters."""
    value = cast(Exemplar.tech["queue"]["value"].astext, Float)
    free = cast(Exemplar.tech["queue"]["value_no_demand"].astext, Float)
    from researcher import collect

    base = select(Exemplar).where(Exemplar.status == "queued", Exemplar.tech.has_key("queue"))
    if collect.minimal():  # minimal collection: only exemplars of owner and competitor sources are downloaded
        base = base.where(Exemplar.source_id.in_(select(Source.id).where(collect.kept())))
    outside = sum(random.random() < _cfg()["outside_demand"] for _ in range(n))
    top = s.scalars(base.order_by(value.desc()).limit(n - outside).with_for_update(skip_locked=True)).all()
    taken = {e.id for e in top}
    rest = s.scalars(
        base.where(Exemplar.id.not_in(taken) if taken else True)
        .order_by(free.desc())
        .limit(outside)
        .with_for_update(skip_locked=True)
    ).all()
    return [*top, *rest]


def sweep_skipped(s: Session, at: datetime | None = None) -> int:
    """Queued longer than skip_after_days — skipped."""
    at = at or clock.now()
    edge = at - timedelta(days=knowledge().settings.researcher.skip_after_days)
    rows = s.scalars(
        select(Exemplar)
        .where(Exemplar.status == "queued", Exemplar.created_at < edge)
        .with_for_update(skip_locked=True)
    ).all()
    for ex in rows:
        ex.reject_reason = "not_downloaded"
        status.move(s, ex, "skipped", MODULE, "not downloaded in 3 days")
    return len(rows)

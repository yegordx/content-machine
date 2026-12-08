"""Collection — step 1 of the funnel: source → provider page → candidates → exemplars with a status after the
prefilter. The budget is split by source groups; the ScrapeCreators limit is per owner's day.

A TikTok sound snapshot is written for every candidate during collection, so even a refusal gives a trend measurement.
A hot sound — many videos and fast growth — becomes a source of the sounds group by itself. Our own accounts are dropped
at once.
"""

import random
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from core import clock, costs, events, fuses, kv, status
from core.knowledge import knowledge
from core.models import Account, Character, Competitor, Cost, Exemplar, Snapshot, Source
from researcher import prefilter
from researcher.sources.base import Candidate, Page
from researcher.sources.scrapecreators import ScrapeCreators, ScrapeCreatorsError

MODULE = "researcher"
SERVICE = "scrapecreators"
# The source group in costs. The key as text, not as a parameter: one expression in SELECT and GROUP BY.
GROUP = Cost.meta.op("->>")(literal_column("'group'"))


def _cfg() -> Any:
    return knowledge().settings.researcher


# ── Minimal collection ───────────────────────────────────────────────────────────────────────────────────────────

KEEP_GROUPS = ("ai_competitors", "owner_links", "requests")


def minimal() -> bool:
    """Minimal collection (`researcher.minimal` in settings): only the owner's links and profiles, competitor feeds and
    brain requests are collected. The radar, sound trends, niche authors from the library and hashtag scouting are off,
    and no new sources of these groups are created."""
    return bool(getattr(_cfg(), "minimal", False))


def kept() -> Any:
    """A condition on a source collected even in minimal mode: from the owner, a competitor or request group, a niche
    author only if a registered competitor (their spikes are story ideas)."""
    rivals = select(Competitor.name).where(Competitor.status != "dismissed")
    return or_(
        Source.origin == "owner",
        Source.group.in_(KEEP_GROUPS),
        and_(Source.group == "niche_authors", Source.kind == "account", func.lower(Source.value).in_(rivals)),
    )


def _only_kept() -> list[Any]:
    return [kept()] if minimal() else []


# ── Budget by groups ─────────────────────────────────────────────────────────────────────────────────────────────


def budgets(s: Session) -> dict[str, float]:
    """Group share × daily limit. The budget of groups without sources is split among the other exemplar groups; fixed
    shares (AI competitors, scouting) do not flow over. In minimal mode — one common limit without shares."""
    cfg = _cfg()
    limit = cfg.limits_usd_per_day[SERVICE]
    active = set(s.scalars(select(Source.group).where(Source.enabled.is_(True), *_only_kept()).distinct()))
    if minimal():  # minimal collection: no shares — one daily limit for all that is left (feeds and links)
        return dict.fromkeys(sorted(active), limit)
    fixed = set(cfg.fixed_shares)
    flexible = {g: v for g, v in cfg.shares.items() if g not in fixed}
    live = {g: v for g, v in flexible.items() if g in active}
    pool = sum(flexible.values())
    out = {g: cfg.shares[g] * limit for g in fixed}
    for g, v in live.items():
        out[g] = (v / sum(live.values())) * pool * limit
    return out


def spent_by_group(s: Session, at: datetime | None = None) -> dict[str, Decimal]:
    rows = s.execute(
        select(GROUP, func.sum(Cost.usd))
        .where(Cost.module == MODULE, Cost.service == SERVICE, Cost.created_at >= clock.day_start(at))
        .group_by(GROUP)
    ).all()
    return {g: v for g, v in rows if g}


def next_source(s: Session, at: datetime | None = None) -> Source | None:
    """A source that is due and whose group still has money. The group with the smaller spent share goes first."""
    at = at or clock.now()
    cfg = _cfg()
    if not costs.within_limit(s, cfg.limits_usd_per_day[SERVICE], MODULE, SERVICE, at):
        return None
    if not fuses.can_spend(s, MODULE, at):
        return None
    plan, spent = budgets(s), spent_by_group(s, at)
    step = Decimal(str(cfg.scrapecreators["usd_per_credit"] * 2))
    open_groups = [g for g, b in plan.items() if spent.get(g, Decimal(0)) + step <= Decimal(str(b))]
    open_groups.sort(key=lambda g: float(spent.get(g, 0)) / max(plan[g], 1e-9))
    for g in open_groups:
        src = s.scalar(
            select(Source)
            .where(
                Source.enabled.is_(True),
                Source.group == g,
                (Source.next_check_at.is_(None)) | (Source.next_check_at <= at),
                *_only_kept(),
            )
            .order_by(Source.next_check_at.asc().nulls_first(), Source.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if src:
            return src
    return None


# ── One source ───────────────────────────────────────────────────────────────────────────────────────────────────


def _requests(src: Source) -> list[dict[str, Any]]:
    """Which pages to take from a source per check."""
    sc = _cfg().scrapecreators
    if src.kind == "keyword" and src.platform == "instagram":  # Reels search: a freshness window, no sorting
        return [{"params": {"date_posted": sc.get("ig_window", "last-month")}}]
    if src.kind == "keyword":
        return [{"params": {"date_posted": w, "sort_by": sc["radar_sort"]}} for w in sc["radar_windows"]]
    if src.kind == "account":
        sort = "popular" if (src.stats or {}).get("last_sort") == "latest" else "latest"
        return [{"params": {"sort_by": sort}}]
    if src.kind == "sound":
        return [{"cursor": (src.stats or {}).get("cursor")}]
    return [{}]


def run_source(s: Session, client: ScrapeCreators, src: Source, at: datetime | None = None) -> dict[str, int]:
    """Check a source: pages, candidates, costs, the next check. A provider error increments the failure counter."""
    at = at or clock.now()
    cfg = _cfg()
    stats = dict(src.stats or {})
    found = Counter()
    for req in _requests(src):
        try:
            page = client.page(src.platform, src.kind, src.value, req.get("cursor"), req.get("params"))
        except ScrapeCreatorsError as e:
            src.failures += 1
            if src.failures >= cfg.scrapecreators["max_failures"]:
                src.enabled = False
                events.log(s, MODULE, "warning", "source_off", f"source {src.kind} «{src.value}» switched off: {e}")
            src.next_check_at = at + timedelta(hours=1)
            s.flush()
            return dict(found)
        _cost(s, src, page)
        found.update(store(s, page.candidates, src, at))
        found["raw"] += page.raw_count
        if src.kind == "sound":
            stats["cursor"] = page.next_cursor
        if src.kind == "account":
            stats["last_sort"] = req["params"]["sort_by"]
    src.failures = 0
    stats["runs"] = stats.get("runs", 0) + 1
    for k, v in found.items():
        stats[k] = stats.get(k, 0) + v
    src.stats = stats
    src.next_check_at = at + timedelta(hours=cfg.scrapecreators["every_hours"].get(src.kind, 24))
    s.flush()
    return dict(found)


def _cost(s: Session, src: Source, page: Page) -> None:
    usd = page.credits * _cfg().scrapecreators["usd_per_credit"]
    meta = {"group": src.group, "source_id": src.id, "kind": src.kind, "params": page.params}
    costs.record(s, MODULE, SERVICE, usd, page.credits, "credits", meta=meta)


# ── Candidates → exemplars ───────────────────────────────────────────────────────────────────────────────────────


def own_handles(s: Session) -> set[tuple[str, str]]:
    return {(p, h.lower()) for p, h in s.execute(select(Account.platform, Account.handle))}


def context(s: Session) -> prefilter.Context:
    black = (kv.get(s, "blacklist:authors") or {}).get("tiktok", [])
    ai = s.scalars(select(Competitor.name).where(Competitor.kind == "ai", Competitor.status == "confirmed"))
    return prefilter.Context(blacklist=set(black), ai_authors={a.lower() for a in ai})


def store(s: Session, cands: list[Candidate], src: Source | None, at: datetime) -> Counter:
    """New candidates → exemplars with a status after the prefilter; duplicates and our own posts are not written."""
    out: Counter = Counter()
    own, ctx = own_handles(s), context(s)
    for c in cands:
        if (c.platform, c.author or "") in own:
            out["own"] += 1
            continue
        if c.platform == "tiktok":
            sound_snapshot(s, c, at)
        row = {
            "platform": c.platform,
            "post_id": c.post_id,
            "url": c.url,
            "kind": c.kind,
            "author": c.author or "",
            "author_followers": c.author_followers,
            "posted_at": c.posted_at,
            "caption": c.caption,
            "hashtags": c.hashtags,
            "metrics": c.metrics,
            "sound": c.sound,
            "source_id": src.id if src else None,
            "files": {k: v for k, v in (("media_url", c.media_url), ("cover_url", c.cover_url)) if v},
            "tech": {
                **c.tech,
                "duration_s": c.duration_s,
                "ai_label": c.ai_label,
                "author_bio": c.author_bio,
                "metrics_at": at.isoformat(),
            },
            "status": "found",
        }
        new_id = s.scalar(
            insert(Exemplar)
            .values(**row)
            .on_conflict_do_nothing(index_elements=["platform", "post_id"])
            .returning(Exemplar.id)
        )
        if new_id is None:
            out["duplicate"] += 1
            refresh_metrics(s, c, at)
            continue
        ex = s.get(Exemplar, new_id)
        status.created(s, ex, MODULE)
        v = prefilter.check(c, ctx)
        if v.status != "queued":
            ex.reject_stage, ex.reject_reason = v.stage, v.reason
        status.move(s, ex, v.status, MODULE, v.reason)
        out["new"] += 1
        out[v.status] += 1
    if (src is None or src.group != "exploration") and not minimal():
        discover_hashtags(s, cands, at)
    s.flush()
    return out


def refresh_metrics(s: Session, c: Candidate, at: datetime) -> None:
    """The post was met again (a competitor feed once a day) — fresh numbers and the measurement time: the author's
    median and spikes are computed from them. Numbers without views do not overwrite older ones."""
    if not (c.metrics or {}).get("views"):
        return
    ex = s.scalar(select(Exemplar).where(Exemplar.platform == c.platform, Exemplar.post_id == c.post_id))
    if ex is None:
        return
    ex.metrics = {**(ex.metrics or {}), **{k: v for k, v in c.metrics.items() if v is not None}}
    ex.tech = {**(ex.tech or {}), "metrics_at": at.isoformat()}
    if c.author_followers:
        ex.author_followers = c.author_followers


# ── Sounds ───────────────────────────────────────────────────────────────────────────────────────────────────────


def sound_snapshot(s: Session, c: Candidate, at: datetime) -> None:
    """A sound snapshot from the results — at most every snapshot_every_hours; a hot sound becomes a source."""
    sid, uses = c.sound.get("id"), c.sound.get("uses")
    if not sid or not uses:
        return
    key = f"tiktok:{sid}"
    every = timedelta(hours=_cfg().sounds["snapshot_every_hours"])
    last = s.scalar(select(func.max(Snapshot.taken_at)).where(Snapshot.subject_type == "sound", Snapshot.key == key))
    if last and at - last < every:
        return
    s.add(Snapshot(subject_type="sound", key=key, taken_at=at, values={"uses": uses, "track": c.sound.get("track")}))
    s.flush()
    if not minimal() and is_hot(s, key, c.sound, at):
        add_sound_source(s, sid, c.sound, at)


def per_day(s: Session, key: str, sound: dict[str, Any], at: datetime) -> float | None:
    """Growth of videos using the sound per day: from two measurements within 7 days, else since the sound appeared."""
    rows = s.execute(
        select(Snapshot.taken_at, Snapshot.values)
        .where(Snapshot.subject_type == "sound", Snapshot.key == key, Snapshot.taken_at >= at - timedelta(days=7))
        .order_by(Snapshot.taken_at)
    ).all()
    if len(rows) >= 2 and (days := (rows[-1][0] - rows[0][0]).total_seconds() / 86400) >= 0.25:
        return (rows[-1][1]["uses"] - rows[0][1]["uses"]) / days
    if created := sound.get("created"):
        age = max((at.timestamp() - created) / 86400, 1.0)
        return sound["uses"] / age
    return None


def is_hot(s: Session, key: str, sound: dict[str, Any], at: datetime) -> bool:
    cfg = _cfg().sounds
    if (sound.get("uses") or 0) < cfg["min_uses"]:
        return False
    lang = sound.get("language")
    if sound.get("original") and sound.get("voice") and lang and lang not in cfg["languages"]:
        return False  # the author's speech is not English; songs in any language are a dance trend
    rate = per_day(s, key, sound, at)
    return rate is not None and rate >= cfg["min_per_day"]


def add_sound_source(s: Session, sid: str, sound: dict[str, Any], at: datetime) -> Source | None:
    if s.scalar(select(Source.id).where(Source.platform == "tiktok", Source.kind == "sound", Source.value == sid)):
        return None
    today = s.scalar(
        select(func.count())
        .select_from(Source)
        .where(Source.kind == "sound", Source.origin == "discovered", Source.created_at >= clock.day_start(at))
    )
    if today >= _cfg().sounds["max_new_per_day"]:
        return None
    src = Source(
        platform="tiktok",
        kind="sound",
        value=sid,
        group="sounds",
        origin="discovered",
        stats={"track": sound.get("track"), "artist": sound.get("artist"), "uses_at_start": sound.get("uses")},
    )
    s.add(src)
    s.flush()
    return src


# ── Scouting ─────────────────────────────────────────────────────────────────────────────────────────────────────


def discover_hashtags(s: Session, cands: list[Candidate], at: datetime) -> int:
    """Frequent hashtags of the results that are not sources yet go to scouting, at most hashtags_per_day per day."""
    limit = _cfg().exploration["hashtags_per_day"]
    today = s.scalar(
        select(func.count())
        .select_from(Source)
        .where(Source.group == "exploration", Source.origin == "discovered", Source.created_at >= clock.day_start(at))
    )
    room = limit - (today or 0)
    if room <= 0:
        return 0
    counts = Counter(h for c in cands for h in c.hashtags if 3 <= len(h) <= 40 and h not in {"fyp", "foryou", "viral"})
    top = [h for h, n in counts.most_common(10) if n >= 3]
    random.shuffle(top)
    added = 0
    for h in top:
        if added >= room:
            break
        if s.scalar(select(Source.id).where(Source.platform == "tiktok", Source.kind == "hashtag", Source.value == h)):
            continue
        s.add(Source(platform="tiktok", kind="hashtag", value=h, group="exploration", origin="discovered"))
        added += 1
    s.flush()
    return added


# ── Starting sources ─────────────────────────────────────────────────────────────────────────────────────────────


def seed(s: Session, phrases: list[str], platform: str = "tiktok") -> int:
    """The platform's radar phrases as in seed.yaml: new ones are added, ones removed from the file are switched off
    (history stays)."""
    n = 0
    for p in phrases:
        src = s.scalar(select(Source).where(Source.platform == platform, Source.kind == "keyword", Source.value == p))
        if src is None:
            s.add(Source(platform=platform, kind="keyword", value=p, group="radar", origin="seed"))
            n += 1
        elif not src.enabled and (src.stats or {}).get("off") == "seed":
            src.enabled = True
    for src in s.scalars(
        select(Source).where(
            Source.platform == platform, Source.kind == "keyword", Source.origin == "seed", Source.enabled
        )
    ):
        if src.value not in phrases:
            src.enabled = False
            src.stats = {**(src.stats or {}), "off": "seed"}
    s.flush()
    return n


def learn_from_library(s: Session, limit: int = 5) -> int:
    """Search learns from hits: the author and the sound of a fit video whose look matches an active character become
    sources — so more of the same is found."""
    from core.looks import compatibility  # look rules live in the core

    cards = [c.card for c in s.scalars(select(Character).where(Character.status == "active"))]
    n = 0
    for ex in s.scalars(
        select(Exemplar)
        .where(Exemplar.status == "in_library", Exemplar.producibility["video_by_example"]["ok"].astext == "true")
        .order_by(Exemplar.id.desc())
    ):
        sem = ex.sem()
        if not any(compatibility(card, sem) > 0 for card in cards):
            continue
        new = []
        if ex.author and not s.scalar(
            select(Source.id).where(Source.platform == ex.platform, Source.kind == "account", Source.value == ex.author)
        ):
            new.append(Source(platform=ex.platform, kind="account", value=ex.author, group="niche_authors"))
        sid = str((ex.sound or {}).get("id") or "")
        if sid and not s.scalar(
            select(Source.id).where(Source.platform == ex.platform, Source.kind == "sound", Source.value == sid)
        ):
            new.append(Source(platform=ex.platform, kind="sound", value=sid, group="sounds"))
        for src in new:
            src.origin, src.stats = "discovered", {"from_exemplar": ex.id}
            s.add(src)
        n += bool(new)
        if n >= limit:
            break
    s.flush()
    return n


def teen_check(s: Session, at: datetime | None = None) -> int:
    """A source that brings mostly teens switches itself off: of the source's videos analyzed by Gemini at least
    min_analyzed, the share of "under 18" from max_share. The owner's sources are not touched."""
    cfg = _cfg().teen_off
    n = 0
    for src in s.scalars(
        select(Source).where(
            Source.enabled, Source.origin != "owner", Source.kind.in_(("keyword", "sound", "hashtag", "account"))
        )
    ):
        rows = s.execute(
            select(Exemplar.reject_reason, func.count())
            .where(
                Exemplar.source_id == src.id,
                (Exemplar.status == "in_library") | (Exemplar.reject_stage == "semantic"),
            )
            .group_by(Exemplar.reject_reason)
        ).all()
        total = sum(c for _, c in rows)
        minors = sum(c for r, c in rows if r == "minor")
        if total >= cfg["min_analyzed"] and minors / total >= cfg["max_share"]:
            src.enabled = False
            src.stats = {**(src.stats or {}), "off": "teens", "teens": f"{minors}/{total}"}
            events.log(
                s,
                MODULE,
                "info",
                "source_off",
                f"source {src.kind} «{src.value}» switched off: teens {minors} of {total}",
            )
            n += 1
    s.flush()
    return n

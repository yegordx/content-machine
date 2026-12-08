"""Competitors: the list, the author's median, spikes, the owner's links file.

The list maintains itself, without cards:
- an AI character — an author with ≥ 2 of our collected posts marked as AI (the platform label, AI words in the caption
  or profile, the Gemini flag) and ≥ add_min_followers followers; search by AI hashtags brings such authors by itself;
- a niche author — an author already followed (a source of the niche_authors group) or the author of an owner's link;
- `/drop @handle` removes an account.

A competitor's feed is a regular `account` source of its group (AI — ai_competitors, niche — niche_authors): collection
takes it once a day and updates the numbers of known posts. The author's median — over the last median_posts posts whose
views were measured at an age ≥ settle_hours. A spike: x = views / median ≥ outlier_x and views ≥ the platform's
min_views.

The owner's links file `refs/links.txt`: a line "link [what caught you]", `#` — a comment. Each link is taken once: the
post goes to the library without a card, the author to competitors, the post first to the creative breakdown
(researcher/creative.py).
"""

import re
import statistics
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import costs, kv, status
from core.knowledge import knowledge
from core.models import Competitor, Exemplar, Source, TelegramInbox
from core.settings import ROOT
from core.telegram.outbox import send
from researcher import collect
from researcher.sources import scrapecreators
from researcher.sources.scrapecreators import ScrapeCreators, ScrapeCreatorsError

MODULE = "researcher"
REFS = ROOT / "refs" / "links.txt"
REFS_KEY = "refs:done"
URL_RE = re.compile(r"https?://\S+")
GROUP = {"ai": "ai_competitors", "niche_author": "niche_authors"}


def _cfg() -> dict[str, Any]:
    return knowledge().settings.director.competitors


def _ai_words() -> list[str]:
    return knowledge().settings.researcher.prefilter_words["ai"]


# ── The list ─────────────────────────────────────────────────────────────────────────────────────────────────────


LINK_RE = re.compile(r"(tiktok|instagram)\.com/@?([\w.]+)")


def accounts(c: Competitor) -> list[tuple[str, str]]:
    """A competitor's accounts (platform, handle). Links come in two shapes: {platform, handle} and a profile URL
    string."""
    out = []
    for link in c.links or []:
        if isinstance(link, dict) and link.get("platform") and link.get("handle"):
            out.append((link["platform"], link["handle"].lower()))
        elif isinstance(link, str) and (m := LINK_RE.search(link)):
            out.append((m.group(1), m.group(2).lower()))
    return out


def find(s: Session, platform: str, handle: str) -> Competitor | None:
    for c in s.scalars(select(Competitor).where(Competitor.name == handle.lower())):
        if any(p == platform for p, _ in accounts(c)):
            return c
    return None


def register(s: Session, platform: str, handle: str, kind: str, why: str, at: datetime) -> Competitor | None:
    """Account → a competitor with its own feed source. A repeated call duplicates nothing; one removed by the owner
    (`/drop`) does not come back. AI signs beat the niche: a niche author with AI posts becomes an AI competitor."""
    handle = handle.lstrip("@").lower()
    if not handle:
        return None
    c = find(s, platform, handle)
    if c is not None and c.status == "dismissed":
        return None
    if c is None:
        c = Competitor(name=handle, kind=kind, links=[{"platform": platform, "handle": handle}])
        c.evidence = {"added": at.isoformat(), "why": why}
        status.created(s, c, MODULE, why)
        status.move(s, c, "confirmed", MODULE, "auto-added by signs (no cards)")
    elif kind == "ai" and c.kind != "ai":
        c.kind = "ai"
        c.evidence = {**(c.evidence or {}), "ai": why}
    src = s.scalar(select(Source).where(Source.platform == platform, Source.kind == "account", Source.value == handle))
    if src is None:
        src = Source(platform=platform, kind="account", value=handle, group=GROUP[c.kind], origin="discovered")
        s.add(src)
    src.competitor_id = c.id
    if c.kind == "ai":
        src.group = GROUP["ai"]  # AI videos are knowledge only; the feed comes from the fixed AI competitors share
    s.flush()
    return c


def is_persona(ex: Exemplar) -> bool:
    """An AI character sign: AI words in the author's caption or profile. The platform's "AI-generated" label alone is
    not enough — TikTok also puts it on AI effects and CapCut templates."""
    t = ex.tech or {}
    text = f"{ex.caption} {t.get('author_bio', '')}".lower()
    return any(w in text for w in _ai_words())


def is_ai(ex: Exemplar) -> bool:
    """An AI post: AI words, the platform label, the Gemini flag or the "AI video" refusal at the prefilter."""
    t = ex.tech or {}
    return bool(is_persona(ex) or t.get("ai_label") or ex.reject_reason == "ai_content" or ex.sem().get("ai_generated"))


def discover(s: Session, at: datetime) -> int:
    """New AI characters from what was already collected: ≥ 2 posts of the author with AI words in the caption or
    profile and enough followers. Niche authors are already followed accounts of the niche_authors group."""
    cfg = _cfg()
    posts: Counter = Counter()
    followers: dict[tuple[str, str], int] = {}
    for ex in s.scalars(select(Exemplar).where(Exemplar.reject_reason == "ai_content", Exemplar.author != "")):
        if not is_persona(ex):
            continue
        key = (ex.platform, ex.author)
        posts[key] += 1
        followers[key] = max(followers.get(key, 0), ex.author_followers or 0)
    n = 0
    for (platform, handle), count in posts.items():
        if count < 2 or followers[(platform, handle)] < cfg["add_min_followers"] or find(s, platform, handle):
            continue
        if register(s, platform, handle, "ai", f"{count} AI posts in collection", at):
            n += 1
    for src in s.scalars(
        select(Source).where(Source.kind == "account", Source.group == "niche_authors", Source.competitor_id.is_(None))
    ):
        if register(s, src.platform, src.value, "niche_author", "followed niche author", at):
            n += 1
    return n


def recheck_ai(s: Session) -> int:
    """AI competitors found by the old rule (only the platform label) without a character sign are removed: the feed
    is switched off, the author comes back only by an owner's link."""
    n = 0
    for c in list(s.scalars(select(Competitor).where(Competitor.kind == "ai", Competitor.status == "confirmed"))):
        if not str((c.evidence or {}).get("why", "")).endswith("AI posts in collection"):
            continue
        handles = [h for _, h in accounts(c)]
        rows = s.scalars(select(Exemplar).where(Exemplar.author.in_(handles), Exemplar.reject_reason == "ai_content"))
        if sum(1 for ex in rows if is_persona(ex)) >= 2:
            continue
        status.move(s, c, "dismissed", MODULE, "not an AI character: only the platform label, no AI words")
        for src in s.scalars(select(Source).where(Source.competitor_id == c.id)):
            src.enabled = False
        n += 1
    s.flush()
    return n


def ensure_seed(s: Session, at: datetime) -> int:
    """Starting AI characters from researcher/seed.yaml become competitors; existing and removed ones are untouched."""
    import yaml

    seed = yaml.safe_load((ROOT / "researcher" / "seed.yaml").read_text(encoding="utf-8")) or {}
    n = 0
    for platform, handles in (seed.get("ai_competitors") or {}).items():
        for h in handles:
            if find(s, platform, h) is None and register(s, platform, h, "ai", "starting list (seed.yaml)", at):
                n += 1
    return n


def ensure_hashtags(s: Session) -> int:
    """AI hashtags are sources of the ai_competitors group: they bring posts of AI characters, and new competitors from
    them."""
    n = 0
    for tag in _cfg().get("discovery_hashtags", []):
        q = select(Source.id).where(Source.platform == "tiktok", Source.kind == "hashtag", Source.value == tag)
        if not s.scalar(q):
            s.add(Source(platform="tiktok", kind="hashtag", value=tag, group="ai_competitors", origin="seed"))
            n += 1
    s.flush()
    return n


def drop(s: Session, arg: str) -> str:
    handle = arg.strip().lstrip("@").lower()
    rows = list(s.scalars(select(Competitor).where(Competitor.name == handle)))
    if not handle or not rows:
        return f"Competitor «{arg.strip()}» is not in the list. Example: /drop @nick"
    for c in rows:
        if c.status != "dismissed":
            status.move(s, c, "dismissed", "owner", "/drop")
        for src in s.scalars(select(Source).where(Source.competitor_id == c.id)):
            src.enabled = False
    s.flush()
    return f"@{handle} removed from watching: its feed is no longer collected."


# ── Median and spikes ────────────────────────────────────────────────────────────────────────────────────────────


def settled_views(ex: Exemplar, settle: timedelta) -> float | None:
    """Post views if they were measured at an age ≥ settle (by then they almost stop growing)."""
    views = (ex.metrics or {}).get("views")
    if not views or not ex.posted_at:
        return None
    seen = (ex.tech or {}).get("metrics_at")
    seen_at = datetime.fromisoformat(seen) if seen else ex.created_at
    return float(views) if seen_at - ex.posted_at >= settle else None


def spikes(s: Session, at: datetime) -> int:
    """Every competitor's median and spikes. A spike is marked in tech.spike; statistics go to competitors.stats."""
    cfg = _cfg()
    settle = timedelta(hours=cfg["settle_hours"])
    marked = 0
    for c in s.scalars(select(Competitor).where(Competitor.status == "confirmed")):
        stats: dict[str, Any] = {}
        for platform, handle in accounts(c):
            rows = list(
                s.scalars(
                    select(Exemplar)
                    .where(Exemplar.platform == platform, Exemplar.author == handle)
                    .order_by(Exemplar.posted_at.desc().nulls_last())
                )
            )
            settled = [(ex, v) for ex in rows if (v := settled_views(ex, settle)) is not None][: cfg["median_posts"]]
            stats[platform] = {"posts": len(rows), "settled": len(settled)}
            if len(settled) < cfg["min_posts"]:
                continue
            median = statistics.median(v for _, v in settled)
            stats[platform]["median"] = median
            if median < cfg.get("min_median", {}).get(platform, 0):
                # a random hit of a tiny account is a lottery, not a format
                for ex, _ in settled:
                    if (ex.tech or {}).get("spike") and "creative" not in (ex.semantics or {}):
                        ex.tech = {k: v for k, v in ex.tech.items() if k != "spike"}
                stats[platform]["small"] = True
                continue
            floor = cfg["min_views"].get(platform, 0)
            for ex, v in settled:
                x = v / median if median else 0.0
                if x >= cfg["outlier_x"] and v >= floor and not (ex.tech or {}).get("spike"):
                    ex.tech = {**(ex.tech or {}), "spike": {"x": round(x, 2), "median": median, "at": at.isoformat()}}
                    marked += 1
            stats[platform]["spikes"] = sum(1 for ex, _ in settled if (ex.tech or {}).get("spike"))
        c.stats = {**(c.stats or {}), **stats, "updated_at": at.isoformat()}
    s.flush()
    return marked


# ── The owner's links file ───────────────────────────────────────────────────────────────────────────────────────


def parse_refs(text: str) -> list[tuple[str, str]]:
    """File lines → (link, what caught you). Empty lines and lines starting with # are skipped."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if m := URL_RE.search(line):
            note = (line[: m.start()] + line[m.end() :]).strip(" -—:\t")
            out.append((m.group(0), note))
    return out


def take_ref(s: Session, url: str, note: str, at: datetime, client: ScrapeCreators) -> str:
    """One link of the file: the post goes to the database marked owner_ref, the author to competitors. No card."""
    from researcher.owner import owner_source

    insta = "instagram.com" in url
    if "tiktok.com" not in url and not insta:
        return "not_supported"
    try:
        d = client.ig_post(url) if insta else client.video(url)
    except ScrapeCreatorsError:
        return "unavailable"
    credits = int(d.get("credits_charged", 1))
    usd = credits * knowledge().settings.researcher.scrapecreators["usd_per_credit"]
    costs.record(s, MODULE, "scrapecreators", usd, credits, "credits", meta={"group": "owner_links", "refs": True})
    raw = (d.get("data") or {}).get("xdt_shortcode_media") if insta else d.get("aweme_detail")
    cand = (scrapecreators.instagram if insta else scrapecreators.tiktok)(raw or {})
    if cand is None:
        return "not_found"
    collect.store(s, [cand], owner_source(s), at)
    ex = s.scalar(select(Exemplar).where(Exemplar.platform == cand.platform, Exemplar.post_id == cand.post_id))
    if ex is None:
        return "own"
    ex.tech = {**(ex.tech or {}), "owner_ref": {"note": note, "url": url, "at": at.isoformat()}}
    if ex.status == "rejected":
        return "rejected"  # teens, school, explicit — not analyzed
    if cand.author:
        register(s, cand.platform, cand.author, "ai" if is_ai(ex) else "niche_author", "owner's link", at)
    return "taken"


def read_refs(s: Session, at: datetime, client: ScrapeCreators | None = None, path: Path = REFS) -> Counter:
    """New lines of the links file — at most refs_per_tick per pass; each link once."""
    out: Counter = Counter()
    if not path.is_file():
        return out
    done = set((kv.get(s, REFS_KEY) or {}).get("urls", []))
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251", errors="replace")  # Windows Notepad in ANSI encoding
    fresh = [(u, n) for u, n in parse_refs(text) if u not in done]
    if not fresh:
        return out
    client = client or ScrapeCreators()
    for url, note in fresh[: _cfg().get("refs_per_tick", 10)]:
        out[take_ref(s, url, note, at, client)] += 1
        done.add(url)
    kv.put(s, REFS_KEY, {"urls": sorted(done)})
    out["left"] = max(len(fresh) - sum(out.values()), 0)
    return out


# ── Commands and the tick ────────────────────────────────────────────────────────────────────────────────────────


def inbox(s: Session, at: datetime | None = None, client: ScrapeCreators | None = None) -> int:
    """Owner's commands: /drop — remove a competitor, /ref — links to profiles and videos for analysis."""
    rows = s.scalars(
        select(TelegramInbox).where(
            TelegramInbox.module == MODULE,
            TelegramInbox.action.in_(("drop", "ref")),
            TelegramInbox.handled.is_(False),
        )
    ).all()
    for item in rows:
        if item.action == "ref":
            send(s, MODULE, ref_command(s, item.payload or "", at or datetime.now().astimezone(), client))
        else:
            send(s, MODULE, drop(s, item.payload or ""))
        item.handled = True
    s.flush()
    return len(rows)


# ── /ref: profiles and videos from the owner ─────────────────────────────────────────────────────────────────────


POST_RE = re.compile(
    r"tiktok\.com/@[\w.]+/(?:video|photo)/|vm\.tiktok\.com|vt\.tiktok\.com|instagram\.com/(?:p|reels?|tv)/"
)
PROFILE_RE = re.compile(r"(tiktok)\.com/@([\w.]+)/?(?:\?|$)|(instagram)\.com/([\w.]+)/?(?:\?|$)")


def profile_of(url: str) -> tuple[str, str] | None:
    """A profile link → (platform, handle); a video link → None."""
    if POST_RE.search(url):
        return None
    m = PROFILE_RE.search(url)
    if not m:
        return None
    platform, handle = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    return (platform, handle.lower()) if handle.lower() not in ("explore", "stories", "accounts") else None


def best_recent(s: Session, platform: str, handle: str, at: datetime) -> list[tuple[Exemplar, float]]:
    """The author's best recent videos: within ref_days days, at least 2 days old, x = views / author's median ≥
    ref_min_x; the best ref_top by x · e^(−age/recency_days). No breakout ones — the best by views."""
    import math

    cfg = _cfg()
    rows = [
        ex
        for ex in s.scalars(select(Exemplar).where(Exemplar.platform == platform, Exemplar.author == handle))
        if (ex.metrics or {}).get("views") and ex.posted_at and ex.status != "rejected"
    ]
    if not rows:
        return []
    median = statistics.median(float(ex.metrics["views"]) for ex in rows) or 1.0
    days, top = cfg.get("ref_days", 60), cfg.get("ref_top", 3)
    fresh = [ex for ex in rows if timedelta(days=2) <= at - ex.posted_at <= timedelta(days=days)] or rows
    scored = [(ex, float(ex.metrics["views"]) / median) for ex in fresh]
    good = [(ex, x) for ex, x in scored if x >= cfg.get("ref_min_x", 1.5)]
    if good:
        age = lambda ex: (at - ex.posted_at).total_seconds() / 86400  # noqa: E731
        return sorted(good, key=lambda p: p[1] * math.exp(-age(p[0]) / cfg["recency_days"]), reverse=True)[:top]
    return sorted(scored, key=lambda p: p[1], reverse=True)[: min(top, 2)]


def take_profile(s: Session, platform: str, handle: str, note: str, at: datetime, client: ScrapeCreators) -> str:
    """A profile from the owner: the author goes to competitors (AI or live — by AI words in the profile and captions),
    the feed is collected at once (recent and popular), the best recent videos go first to the creative breakdown."""
    c = register(s, platform, handle, "niche_author", "profile from the owner", at)
    if c is None:
        return f"@{handle}: removed by you (/drop) — not taken"
    src = s.scalar(select(Source).where(Source.platform == platform, Source.kind == "account", Source.value == handle))
    src.origin, src.enabled = "owner", True
    got = 0
    for _ in range(2):  # recent and popular — collection alternates the sorting by itself
        got += sum(collect.run_source(s, client, src, at).values())
    mine = list(s.scalars(select(Exemplar).where(Exemplar.platform == platform, Exemplar.author == handle)))
    if any(is_persona(ex) for ex in mine):
        register(s, platform, handle, "ai", "profile from the owner: AI words in the profile or captions", at)
    picked = best_recent(s, platform, handle, at)
    for ex, x in picked:
        ex.tech = {
            **(ex.tech or {}),
            "owner_ref": {"note": note, "url": ex.url, "at": at.isoformat(), "via": "profile", "x": round(x, 2)},
        }
    s.flush()
    if not mine:
        return f"@{handle} ({platform}): no videos found — the profile is private or empty"
    kind = "AI influencer" if c.kind == "ai" else "creator"
    xs = ", ".join(f"×{x:.1f}" for _, x in picked)
    return f"@{handle} ({platform}, {kind}): {len(mine)} videos, {len(picked)} best recent ones go to analysis ({xs})"


def ref_command(s: Session, text: str, at: datetime, client: ScrapeCreators | None = None) -> str:
    """/ref — links one per line: a profile → the author's best recent videos, a video → itself; after a link you may
    write what caught you. The creative breakdown runs in the next pass, before spikes."""
    lines = [
        (m.group(0), (line[: m.start()] + line[m.end() :]).strip(" -—:\t"))
        for line in text.splitlines()
        for m in URL_RE.finditer(line)
    ]
    if not lines:
        return (
            "Send it like this: /ref and links one per line — TikTok/Instagram profiles or videos. "
            "After a link you may write what caught you."
        )
    client = client or ScrapeCreators()
    out = []
    for url, note in lines:
        prof = profile_of(url)
        try:
            if prof:
                out.append(take_profile(s, prof[0], prof[1], note, at, client))
            else:
                r = take_ref(s, url, note, at, client)
                out.append(
                    {
                        "taken": "video — to analysis",
                        "rejected": "video not taken: teens, school or explicit",
                        "not_supported": "not TikTok or Instagram",
                        "unavailable": "video unavailable",
                        "not_found": "video not found",
                        "own": "this is our video",
                    }.get(r, r)
                    + f": {url}"
                )
        except ScrapeCreatorsError as e:
            out.append(f"{url}: collection did not answer ({str(e)[:80]}) — send it later")
    return "Links accepted:\n" + "\n".join(f"• {x}" for x in out) + "\nBreakdowns within an hour, results — in ideas."


def tick(s: Session, at: datetime, client: ScrapeCreators | None = None) -> dict[str, int]:
    """Once an hour: commands, hashtags, the links file, new competitors, medians and spikes."""
    out: dict[str, int] = {"competitors:commands": inbox(s, at, client)}
    last = kv.get(s, "competitors:updated_at")
    if last and at - datetime.fromisoformat(last["at"]) < timedelta(hours=1):
        return out
    out["competitors:hashtags"] = ensure_hashtags(s)
    out["competitors:seed"] = ensure_seed(s, at)
    out["competitors:not_ai"] = recheck_ai(s)
    for k, v in read_refs(s, at, client).items():
        out[f"refs:{k}"] = v
    out["competitors:new"] = discover(s, at)
    out["competitors:spikes"] = spikes(s, at)
    kv.put(s, "competitors:updated_at", {"at": at.isoformat()})
    return out

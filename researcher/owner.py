"""The owner's links and answers: "try videos like this one and learn from them".

A video link sent to the bot:
1. the video is analyzed out of turn — first, even if it has a million views (the owner bypasses the "viral is a
   signal" rule); safety refusals (teens, school) stay;
2. the owner gets a card: is it fit for a video by example and why;
3. the machine learns: an adult author joins followed authors, the sound joins sounds, the cover joins the demand
samples of the queue;
4. the brain takes a fit video into an idea first.

Answers to breakdown cards (the library gate): "Actually fit / not fit" — the owner's decision over the filter.
"""

import re
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import costs, status
from core.knowledge import knowledge
from core.models import Decision, Exemplar, Source, TelegramInbox
from core.telegram.outbox import send
from researcher import collect, producibility
from researcher.sources import scrapecreators
from researcher.sources.scrapecreators import ScrapeCreators, ScrapeCreatorsError

MODULE = "researcher"
URL_RE = re.compile(r"https?://\S+")
RECIPE = "video_by_example"
OWNER_GROUP = "owner_links"
BEAUTY_TEXT = {"none": "none", "light": "light", "strong": "strong", True: "yes", False: "no"}


def owner_source(s: Session) -> Source:
    """One source for all owner links; switched off so collection does not poll it."""
    src = s.scalar(select(Source).where(Source.platform == "tiktok", Source.kind == "link", Source.value == "owner"))
    if src is None:
        src = Source(platform="tiktok", kind="link", value="owner", group=OWNER_GROUP, origin="owner", enabled=False)
        s.add(src)
        s.flush()
    return src


def is_pick(ex: Exemplar) -> bool:
    return bool((ex.tech or {}).get("owner_link"))


def add_link(s: Session, url: str, at: datetime, client: ScrapeCreators | None = None) -> str:
    """One link → an exemplar marked by the owner. Returns a line for the bot answer."""
    insta = "instagram.com" in url
    if "tiktok.com" not in url and not insta:
        return f"• {url} — only TikTok and Instagram are supported"
    c = client or ScrapeCreators()
    try:
        d = c.ig_post(url) if insta else c.video(url)
    except ScrapeCreatorsError as e:
        return f"• {url} — ScrapeCreators could not open the video ({str(e)[:80]})"
    credits = int(d.get("credits_charged", 1))
    usd = credits * float(knowledge().settings.researcher.scrapecreators.get("usd_per_credit", 0.0019))
    costs.record(s, MODULE, "scrapecreators", usd, credits, "credits", meta={"group": OWNER_GROUP})
    if insta:
        cand = scrapecreators.instagram((d.get("data") or {}).get("xdt_shortcode_media") or {})
    else:
        cand = scrapecreators.tiktok(d.get("aweme_detail") or {})
    if cand is None:
        return f"• {url} — video not found (deleted or private)"
    mark = {"at": at.isoformat(), "url": url}
    ex = s.scalar(select(Exemplar).where(Exemplar.platform == cand.platform, Exemplar.post_id == cand.post_id))
    if ex is None:
        collect.store(s, [cand], owner_source(s), at)
        ex = s.scalar(select(Exemplar).where(Exemplar.platform == cand.platform, Exemplar.post_id == cand.post_id))
    if ex is None:
        return f"• {url} — this is our own account's video, no need to analyze"
    fresh = not (ex.files or {}).get("video")
    if ex.status in ("signal", "skipped") and fresh:
        # viral, longer than 60 s, not downloaded in time — the owner asks to analyze it anyway
        ex.reject_reason = None
        status.move(s, ex, "queued", MODULE, "owner's link")
    if ex.status == "rejected":
        mark["reported"] = at.isoformat()  # a safety or metadata refusal — answered at once, no card
        ex.tech = {**(ex.tech or {}), "owner_link": mark}
        return f"• @{ex.author} — {reject_text(ex)}"
    ex.tech = {**(ex.tech or {}), "owner_link": mark}
    if ex.status == "queued":
        ex.tech = {k: v for k, v in ex.tech.items() if k != "queue"}  # re-scored — first in the queue
        return f"• @{ex.author} — will analyze out of turn and send a card"
    return f"• @{ex.author} — already analyzed, the card is below"


def reject_text(ex: Exemplar) -> str:
    labels: dict[str, str] = {}
    for group in knowledge().reasons.researcher.values():
        labels.update(group)
    return f"not taken: {labels.get(ex.reject_reason or '', ex.reject_reason or 'refusal')}"


def card_text(ex: Exemplar) -> str:
    sem = ex.sem()
    t = ex.tech or {}
    p = (ex.producibility or {}).get(RECIPE, {})
    if ex.status in ("rejected", "signal"):
        verdict = f"❌ {reject_text(ex)}"
    elif p.get("ok") is True:
        verdict = "✅ fit for a video by example — the brain will make an idea from it first"
    else:
        verdict = f"❌ not fit for a video by example: {producibility.why_text(p.get('why') or p.get('pending') or [])}"
    cam = "static" if t.get("camera_static") else f"moves (shift {t.get('camera_shift')})"
    lines = [
        f"🔗 Your link · @{ex.author} · {t.get('duration') or t.get('duration_s') or 0:.0f} s",
        sem.get("what_happens") or sem.get("summary") or "",
        f"Breakdown: age {sem.get('age_group', '—')}, outfit {sem.get('outfit_level', '—')}, "
        f"beauty filter {BEAUTY_TEXT.get(sem.get('beauty_filter'), '—')}; face {t.get('face_height_median', '—')}, "
        f"people {t.get('people_mode', '—')}, cuts {t.get('cuts_total', '—')}, camera {cam}"
        + (f", video rotated by {t['rotation']}°" if t.get("rotation") else ""),
        verdict,
    ]
    if ex.status == "in_library":
        lines.append("Learned: the author and the sound become sources, the video joins queue samples.")
    lines.append(ex.url)
    return "\n".join(x for x in lines if x)


def learn(s: Session, ex: Exemplar, at: datetime) -> None:
    """An adult video fit by meaning teaches collection: the author and the sound become sources."""
    if ex.author and not s.scalar(
        select(Source.id).where(Source.platform == ex.platform, Source.kind == "account", Source.value == ex.author)
    ):
        s.add(Source(platform=ex.platform, kind="account", value=ex.author, group="niche_authors", origin="owner"))
    sid = (ex.sound or {}).get("id")
    if sid and not s.scalar(
        select(Source.id).where(Source.platform == ex.platform, Source.kind == "sound", Source.value == str(sid))
    ):
        s.add(Source(platform=ex.platform, kind="sound", value=str(sid), group="sounds", origin="owner"))
    s.flush()


def report_done(s: Session, at: datetime) -> int:
    """Analyzed owner links → a card and learning; each one once."""
    n = 0
    for ex in s.scalars(
        select(Exemplar).where(
            Exemplar.tech.has_key("owner_link"), Exemplar.status.in_(("in_library", "rejected", "signal"))
        )
    ):
        mark = ex.tech["owner_link"]
        if mark.get("reported"):
            continue
        if ex.status == "in_library":
            learn(s, ex, at)
        video = (ex.files or {}).get("video")
        # the answer to a link is a message without buttons; a fit video becomes an idea
        send(
            s,
            MODULE,
            card_text(ex),
            kind="video" if video else "text",
            media=[video] if video else [],
            subject=("exemplar", ex.id),
        )
        ex.tech = {**ex.tech, "owner_link": {**mark, "reported": at.isoformat()}}
        n += 1
    return n


def decision(s: Session, d: Decision) -> None:
    """Answer to a breakdown card: "Actually fit / not fit" — the owner's decision over the filter."""
    ex = s.get(Exemplar, int(d.subject_id)) if d.subject_type == "exemplar" else None
    if ex is None or d.verdict != "reject":
        return
    codes = set(d.reasons or [])
    prod = dict(ex.producibility or {})
    cur = dict(prod.get(RECIPE) or {})
    if "fit_actually" in codes:
        prod[RECIPE] = {**cur, "ok": True, "why": [], "owner": "fit"}
    elif "unfit_actually" in codes:
        prod[RECIPE] = {**cur, "ok": False, "why": [*cur.get("why", []), "owner"], "owner": "not fit"}
    else:
        return
    ex.producibility = prod


def inbox(s: Session, at: datetime, client: ScrapeCreators | None = None) -> int:
    rows = s.scalars(
        select(TelegramInbox)
        .where(
            TelegramInbox.module == MODULE,
            TelegramInbox.action.in_(("link", "decision")),
            TelegramInbox.handled.is_(False),
        )
        .order_by(TelegramInbox.id)
    ).all()
    for item in rows:
        if item.action == "link":
            urls = URL_RE.findall(item.payload or "")
            lines = [add_link(s, u, at, client) for u in urls[:10]]
            send(s, MODULE, "Links accepted:\n" + "\n".join(lines))
        elif item.action == "decision":
            d = s.get(Decision, int(item.payload))
            if d and d.gate == "library":
                decision(s, d)
        item.handled = True
    s.flush()
    return len(rows)


def tick(s: Session, at: datetime, client: Any = None) -> dict[str, int]:
    return {"owner:inbox": inbox(s, at, client), "owner:cards": report_done(s, at)}

"""Search requests (the "Requests" source group of the collection budget).

A request is written by the brain (matching is empty — videos similar to the character are needed) or by the owner
(`/find <text>`). The Researcher turns its phrases into sources of the `requests` group — TikTok and Instagram search. A
request is closed when ≥ 3 fit exemplars were found within 48 h (setting `request_closed`) or by deadline; its sources
are switched off.

`/source <handle or link>` — the owner adds a creator: TikTok or Instagram, the "niche authors" group.
"""

import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import status
from core.knowledge import knowledge
from core.models import Exemplar, ResearchRequest, Source, TelegramInbox
from core.telegram.outbox import send

MODULE = "researcher"
PLATFORMS = ("tiktok", "instagram")


def phrases_of(req: ResearchRequest) -> list[str]:
    return [p for p in (req.params or {}).get("phrases") or [req.text] if p.strip()][:5]


def activate(s: Session, req: ResearchRequest) -> int:
    """Request phrases → TikTok and Instagram search sources (group requests), checked at once."""
    n = 0
    for phrase in phrases_of(req):
        for platform in PLATFORMS:
            src = s.scalar(
                select(Source).where(Source.platform == platform, Source.kind == "keyword", Source.value == phrase)
            )
            if src is None:
                src = Source(platform=platform, kind="keyword", value=phrase, group="requests", origin=req.origin)
                s.add(src)
                n += 1
            elif (src.stats or {}).get("off") == "teens":
                continue  # the phrase already showed it brings teens — not brought back
            src.enabled = True
            src.next_check_at = None
            src.stats = {**(src.stats or {}), "request_id": req.id}
    status.move(s, req, "active", MODULE, f"sources: {n}")
    s.flush()
    return n


def good_found(s: Session, req: ResearchRequest) -> int:
    srcs = select(Source.id).where(Source.stats["request_id"].astext == str(req.id))
    return s.scalar(
        select(func.count())
        .select_from(Exemplar)
        .where(
            Exemplar.source_id.in_(srcs),
            Exemplar.status == "in_library",
            Exemplar.producibility["video_by_example"]["ok"].astext == "true",
        )
    )


def close_due(s: Session, at: datetime) -> int:
    """≥ min_good fit ones found — the request is closed; 48 h passed — too, the request's sources are switched off."""
    cfg = knowledge().settings.researcher.request_closed
    n = 0
    for req in s.scalars(select(ResearchRequest).where(ResearchRequest.status == "active")):
        req.found = good_found(s, req)
        late = at - req.created_at >= timedelta(hours=cfg["within_hours"])
        if req.found >= cfg["min_good"] or late:
            for src in s.scalars(select(Source).where(Source.stats["request_id"].astext == str(req.id))):
                if src.group == "requests":
                    src.enabled = False
            req.closed_at = at
            status.move(s, req, "done", MODULE, f"fit: {req.found}")
            if req.origin == "owner":
                send(s, MODULE, f"🔎 Request «{req.text}» closed: fit exemplars — {req.found}.")
            n += 1
    s.flush()
    return n


def add_source(s: Session, arg: str) -> str:
    """`/source <handle or link>` — a TikTok or Instagram creator goes to "niche authors"."""
    arg = arg.strip()
    platform = "instagram" if "instagram.com" in arg else "tiktok"
    m = re.search(r"(?:tiktok\.com/@|instagram\.com/)([A-Za-z0-9._]+)", arg)
    handle = (m.group(1) if m else arg.lstrip("@").split()[0] if arg else "").lower()
    if not handle:
        return "Send it like this: /source <handle or a TikTok or Instagram profile link>"
    src = s.scalar(select(Source).where(Source.platform == platform, Source.kind == "account", Source.value == handle))
    if src is None:
        s.add(Source(platform=platform, kind="account", value=handle, group="niche_authors", origin="owner"))
        s.flush()
        return f"Creator @{handle} ({platform}) added — their videos will go to analysis."
    src.enabled, src.next_check_at = True, None
    return f"Creator @{handle} ({platform}) is already a source — will check their videos again."


def inbox(s: Session, at: datetime) -> int:
    rows = s.scalars(
        select(TelegramInbox)
        .where(
            TelegramInbox.module == MODULE,
            TelegramInbox.action.in_(("find", "source")),
            TelegramInbox.handled.is_(False),
        )
        .order_by(TelegramInbox.id)
    ).all()
    for item in rows:
        text = (item.payload or "").strip()
        if item.action == "source":
            send(s, MODULE, add_source(s, text))
        elif text:
            req = ResearchRequest(origin="owner", text=text, params={"phrases": [text]})
            status.created(s, req, "owner", "/find")
            activate(s, req)
            send(s, MODULE, f"🔎 Searching «{text}» on TikTok and Instagram; will close after 3 fit ones or in 48 h.")
        else:
            send(s, MODULE, "Send it like this: /find <query>, e.g. /find morning routine vlog")
        item.handled = True
    s.flush()
    return len(rows)


def tick(s: Session, at: datetime) -> dict[str, Any]:
    new = s.scalars(select(ResearchRequest).where(ResearchRequest.status == "new")).all()
    for req in new:  # brain requests
        activate(s, req)
    return {"requests:new": len(new), "requests:closed": close_due(s, at), "requests:owner": inbox(s, at)}

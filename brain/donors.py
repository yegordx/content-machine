"""Story donors: one real library video per story, never a mix of several sources.

A donor is a library video with 1–4 shots that the video model can reproduce; these are the author's shots, in order.
The story takes all of them: the room, the light, the framing and the motion are real, and the cuts sit where the
author put them. The scriptwriter sees 15–20 candidates and picks one; what is left to write is the hook, the text on
screen, the caption, the outfit and the makeup.

Picking candidates:
1. hard filters: an adult woman, one person in every shot, the shot is fit for the video model (`shot_video`), the look
   is compatible with the character (core/looks.py), the video was not used for `casting.reuse_days` days — neither in
   a job nor in a live idea (counter `Shot.uses`);
2. closeness to the concept: mean similarity of the shot descriptions (BGE-M3 vectors) to the concept text.
"""

import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import clock, vectors
from core.knowledge import knowledge
from core.models import Character, EmbText, Exemplar, Idea, Shot

MAX_PLANS = 4
LIVE_IDEA = ("draft", "proposed", "approved")
SECONDS = (1.5, 4.2)  # shot length in a story: a video-model clip is up to 5 s, 0.8 s of it is a tail margin


def _reuse_days() -> int:
    return int(knowledge().settings.director.casting.get("reuse_days", 30))


def wan_ok(x: Shot) -> bool:
    return bool(((x.producibility or {}).get("shot_video") or {}).get("ok"))


def plans(s: Session, exemplar_id: int) -> list[Shot]:
    """The donor's plans: shots fit for the video model, in order, at most MAX_PLANS."""
    rows = s.scalars(
        select(Shot).where(Shot.exemplar_id == exemplar_id, Shot.status == "ready").order_by(Shot.t0)
    ).all()
    return [x for x in rows if wan_ok(x)][:MAX_PLANS]


def plan_seconds(x: Shot) -> float:
    return round(min(max(float(x.t1 - x.t0), SECONDS[0]), SECONDS[1]), 2)


def describe_plan(x: Shot) -> dict[str, Any]:
    sem = x.semantics or {}
    keep = ("action", "action_type", "place", "framing", "light", "energy", "looks_at_camera", "outfit_level",
            "hairstyle", "outfit", "light_source", "phone")  # fmt: skip
    return {"shot": x.id, "seconds": plan_seconds(x), **{k: sem.get(k) for k in keep}}


def recently_used(s: Session, at: datetime | None = None, days: int | None = None) -> set[int]:
    """Donor videos used in the last `days` days: marks in Shot.uses (jobs) and live ideas with this donor."""
    at = at or clock.now()
    edge = at - timedelta(days=days if days is not None else _reuse_days())
    out: set[int] = set()
    for x in s.scalars(select(Shot).where(Shot.uses != [])):
        if any(datetime.fromisoformat(u["at"]) >= edge for u in x.uses or [] if u.get("at")):
            out.add(int(x.exemplar_id))
    for i in s.scalars(select(Idea).where(Idea.status.in_(LIVE_IDEA), Idea.created_at >= edge)):
        if eid := ((i.content or {}).get("donor") or {}).get("exemplar_id"):
            out.add(int(eid))
    return out


def mark_used(
    s: Session, shot_ids: list[int], character_id: str, idea_id: int | None = None, job_id: int | None = None,
    at: datetime | None = None,
) -> None:  # fmt: skip
    """Mark the shots as used: the donor is not repeated for `reuse_days` days."""
    at = at or clock.now()
    for sid in shot_ids:
        if x := s.get(Shot, int(sid)):
            use = {"character_id": character_id, "idea_id": idea_id, "job_id": job_id, "at": at.isoformat()}
            x.uses = [*(x.uses or []), use]


def candidates(
    s: Session, concept: str, character_id: str, n: int = 20, at: datetime | None = None, keep: int | None = None,
) -> list[dict[str, Any]]:  # fmt: skip
    """15–20 donor videos for the scriptwriter: hard filters first, then closeness to the concept. `keep` — a donor that
    stays in the list even if used recently (the owner edits an idea). A "before/after" concept (`change_donors`) gives
    transition and GRWM videos a boost: the change of look must happen inside one donor."""
    prefer, boost = change_wanted(concept)
    from core.looks import compatibility

    card = s.get(Character, character_id).card
    used = recently_used(s, at) - ({keep} if keep else set())
    by_ex: dict[int, list[Shot]] = {}
    for x in s.scalars(select(Shot).where(Shot.status == "ready", Shot.exemplar_id.is_not(None)).order_by(Shot.t0)):
        if wan_ok(x) and x.exemplar_id not in used and (x.semantics or {}).get("people", 1) == 1:
            by_ex.setdefault(int(x.exemplar_id), []).append(x)
    pool = []
    for eid, shots in by_ex.items():
        ex = s.get(Exemplar, eid)
        sem = ex.sem() if ex else {}
        if not ex or sem.get("gender") not in ("female", None) or sem.get("age_group") in ("child", "teen"):
            continue
        look = compatibility(card, sem)
        if look < 0.5:
            continue
        pool.append((ex, shots[:MAX_PLANS], look))
    if not pool:
        return []
    sims = _similarity(s, concept, [x.id for _, shots, _ in pool for x in shots])
    scored = []
    for ex, shots, look in pool:
        sim = sum(sims.get(x.id, 0.0) for x in shots) / len(shots)
        if prefer & set(ex.sem().get("categories") or []):
            sim += boost
        scored.append((-(sim + 0.1 * look), ex.id, ex, shots, look, sim))
    out = []
    for _, _, ex, shots, look, sim in sorted(scored, key=lambda t: t[:2])[:n]:
        out.append(
            {
                "id": ex.id,
                "url": ex.url,
                "author": ex.author,
                "look": round(look, 2),
                "sim": round(sim, 3),
                "seconds": round(sum(plan_seconds(x) for x in shots), 1),
                "plans": [describe_plan(x) for x in shots],
            }
        )
    return out


def change_wanted(concept: str) -> tuple[set[str], float]:
    """Donor categories with a change of look and their boost — if the concept is a "before/after" one."""
    cfg = (getattr(knowledge().settings.director, "remake", None) or {}).get("change_donors") or {}
    text = concept.lower()
    if any(re.search(rf"\b{re.escape(w)}\b", text) for w in cfg.get("words") or []):
        return set(cfg.get("categories") or []), float(cfg.get("boost", 0.0))
    return set(), 0.0


def _similarity(s: Session, concept: str, shot_ids: list[int]) -> dict[int, float]:
    """Similarity of shot descriptions to the concept (BGE-M3 vectors; a shot without a vector — 0)."""
    import numpy as np

    if not shot_ids or not concept.strip():
        return {}
    rows = s.execute(
        select(EmbText.subject_id, EmbText.vector).where(
            EmbText.subject_type == "shot", EmbText.kind == "action", EmbText.subject_id.in_([str(i) for i in shot_ids])
        )
    ).all()
    if not rows:
        return {}
    q = np.array(vectors.embed_texts([concept])[0], dtype=np.float32)
    return {int(sid): float(np.array(list(v), dtype=np.float32) @ q) for sid, v in rows}


def donor_info(s: Session, exemplar_id: int) -> dict[str, Any]:
    """The donor for an idea and a package: link, author, sound (the donor's sound goes into the package)."""
    ex = s.get(Exemplar, exemplar_id)
    return {"exemplar_id": ex.id, "url": ex.url, "author": ex.author, "sound": ex.sound or {}}

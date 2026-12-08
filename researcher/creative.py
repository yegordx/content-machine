"""Creative breakdown — how a video that worked is built.

Queue: the owner's links (file `refs/links.txt` and the bot) first, then competitor spikes by x · e^(−age/14 d).
The video is downloaded only for the breakdown: the exemplar status does not change, AI competitors' videos never become
donors.

Gemini's answer — `exemplars.semantics.creative`; the `structure_summary` vector — `emb_text` of kind `structure`.
Matching a format: Gemini names a format from the list of starting formats by their descriptions; the vector similarity
of the breakdown and the format is written next to it and calibrates the threshold for new formats. A breakdown with a
known format is evidence of the format (`formats.evidence`); one with a teen or explicit content is not.
"""

import math
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import clock, costs, gemini, vectors
from core.knowledge import knowledge
from core.models import Cost, EmbText, Exemplar, Format
from researcher import download
from researcher.errors import Unusable

MODULE = "researcher"
STAGE = "creative"
STRING, NUMBER, INTEGER, BOOLEAN = ({"type": t} for t in ("STRING", "NUMBER", "INTEGER", "BOOLEAN"))


def _enum(*values: str) -> dict[str, Any]:
    return {"type": "STRING", "enum": list(values)}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "OBJECT", "properties": props, "required": list(props)}


def schema(format_ids: list[str]) -> dict[str, Any]:
    shot = _obj(
        {
            "t0": NUMBER,
            "t1": NUMBER,
            "what": STRING,
            "framing": _enum("close", "medium", "wide"),
            "camera": _enum("static", "handheld", "moving"),
            "place": STRING,
            "people": INTEGER,
            "text": STRING,
        }
    )
    return _obj(
        {
            "format_hint": _enum(*format_ids, "unknown"),
            "structure_summary": STRING,
            "hook": _obj(
                {
                    "seconds": NUMBER,
                    "visual": STRING,
                    "text": STRING,
                    "mechanism": _enum("relatable", "aspirational", "curiosity", "humor", "cozy", "identity"),
                }
            ),
            "beats": {"type": "ARRAY", "items": STRING},
            "shots": {"type": "ARRAY", "items": shot},
            "edit": _obj(
                {
                    "cuts_per_10s": NUMBER,
                    "transitions": {"type": "ARRAY", "items": STRING},
                    "text_style": STRING,
                    "on_beat": BOOLEAN,
                }
            ),
            "sound": _obj({"kind": _enum("trend_song", "voiceover", "original", "none"), "mood": STRING}),
            "why_it_works": STRING,
            "production_guess": _enum("photos_i2v", "motion_transfer", "lipsync", "real_footage", "unknown"),
            "safety": _obj({"minor": BOOLEAN, "explicit": BOOLEAN}),
        }
    )


def _cfg() -> dict[str, Any]:
    return knowledge().settings.director.competitors


def _format_list() -> str:
    return "\n".join(f"- {f.id}: {f.title} — {' '.join(f.story['rules'])}" for f in knowledge().formats.values())


def format_text(f: Any) -> str:
    """Format text for the vector: the same words the scriptwriter sees — story parts and rules."""
    return f"{' '.join(f.story.get('beats', []))}. {' '.join(f.story['rules'])}"


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


# ── Queue ────────────────────────────────────────────────────────────────────────────────────────────────────────


def done_today(s: Session, at: datetime) -> int:
    return s.scalar(
        select(func.count())
        .select_from(Cost)
        .where(Cost.module == MODULE, Cost.created_at >= clock.day_start(at), Cost.meta["stage"].astext == STAGE)
    )


def queue(s: Session, at: datetime, limit: int) -> list[int]:
    """What to analyze: the owner's links first, then spikes by descending x · e^(−age/recency_days)."""
    pending = (
        select(Exemplar)
        .where(~Exemplar.semantics.has_key(STAGE), Exemplar.status != "rejected")
        .where(~Exemplar.tech.has_key("creative_error"))
    )
    mine = list(
        s.scalars(
            pending.where(Exemplar.tech.has_key("owner_ref") | Exemplar.tech.has_key("owner_link"))
            .order_by(Exemplar.id)
            .limit(limit)
        )
    )
    if len(mine) >= limit:
        return [e.id for e in mine]
    left = max(min(limit - len(mine), _cfg()["breakdowns_per_day"] - done_today(s, at)), 0)
    days = _cfg()["recency_days"]

    cap = _cfg().get("x_cap", 20)

    def weight(ex: Exemplar) -> float:
        """x · e^(−age/days); x is capped — hundreds of medians of a small author do not outrun everything else."""
        age = (at - ex.posted_at).total_seconds() / 86400 if ex.posted_at else days
        return min(ex.tech["spike"]["x"], cap) * math.exp(-age / days)

    found = s.scalars(pending.where(Exemplar.tech.has_key("spike")))
    spikes = sorted((e for e in found if relevant(e)), key=weight, reverse=True)
    return [e.id for e in mine] + [e.id for e in spikes[:left] if e.id not in {m.id for m in mine}]


def relevant(ex: Exemplar) -> bool:
    """A spike in our niche: if the meaning is analyzed — an adult woman is in the frame. Without analysis (AI
    competitors' posts are a signal, Gemini has not seen them) — pass on: the creative breakdown checks it (safety)."""
    sem = ex.sem()
    if not sem:
        return True
    return sem.get("gender") in ("female", "mixed") and sem.get("age_group") not in ("child", "teen")


# ── Breakdown ────────────────────────────────────────────────────────────────────────────────────────────────────


def fetch(ex: Exemplar) -> Path:
    """The video file: downloaded before or downloaded now — only for the breakdown."""
    have = (ex.files or {}).get("video")
    if have and Path(have).is_file():
        return Path(have)
    path = download.video(ex.platform, ex.post_id, ex.url, (ex.files or {}).get("media_url"))
    keep = (clock.now() + timedelta(days=_cfg()["keep_files_days"])).isoformat()
    ex.files = {**(ex.files or {}), "video": str(path), "keep_until": keep}
    return path


def match(s: Session, ex: Exemplar, data: dict[str, Any], vec: list[float] | None) -> str | None:
    """The breakdown's format and evidence in formats.evidence. Similarity to each format — for threshold
    calibration."""
    k = knowledge()
    sims: dict[str, float] = {}
    if vec:
        fmts = list(k.formats.values())
        for f, fv in zip(fmts, vectors.embed_texts([format_text(f) for f in fmts]), strict=True):
            sims[f.id] = round(_cos(vec, fv), 3)
    hint = data.get("format_hint")
    fid = hint if hint in k.formats else None
    safe = not any((data.get("safety") or {}).values())
    data["match"] = {"format": fid, "sims": sims, "evidence": bool(fid and safe)}
    if fid and safe and (row := s.get(Format, fid)):
        x = ((ex.tech or {}).get("spike") or {}).get("x")
        item = {"exemplar_id": ex.id, "x": x, "owner": "owner_ref" in (ex.tech or {}), "at": clock.now().isoformat()}
        row.evidence = [*[e for e in row.evidence or [] if e.get("exemplar_id") != ex.id], item]
    return fid


def breakdown_one(s: Session, ex: Exemplar, transport: httpx.BaseTransport | None = None) -> str:
    """One creative breakdown: file → Gemini on the video → breakdown, vector, format. The exemplar status does not
    change."""
    try:
        path = fetch(ex)
    except (Unusable, RuntimeError) as e:
        ex.tech = {**(ex.tech or {}), "creative_error": str(e)[:200]}
        return "unavailable"
    if path.stat().st_size > knowledge().settings.gemini["researcher"]["inline_max_mb"] * 2**20:
        ex.tech = {**(ex.tech or {}), "creative_error": "the file is over the Gemini limit"}
        return "too_big"
    model = knowledge().settings.gemini["researcher"]["full_model"]
    spike = (ex.tech or {}).get("spike") or {}
    prompt = (
        knowledge()
        .prompt("creative_breakdown")
        .format(
            formats=_format_list(),
            caption=ex.caption or "",
            views=(ex.metrics or {}).get("views") or "unknown",
            x=spike.get("x") or "unknown",
        )
    )
    parts = [{"text": prompt}, gemini.video_part(path)]
    data, cost, usage = gemini.json_call(MODULE, model, parts, schema(list(knowledge().formats)), transport=transport)
    tokens = sum(usage.get(k, 0) for k in ("promptTokenCount", "candidatesTokenCount", "thoughtsTokenCount"))
    costs.record(s, MODULE, "gemini", cost, tokens, "tokens", exemplar_id=ex.id, meta={"stage": STAGE, "model": model})
    vec = None
    if summary := data.get("structure_summary"):
        vec = vectors.embed_texts([summary])[0]
        vectors.save(s, EmbText, ("exemplar", ex.id), "structure", vectors.text_model(), vec)
    fid = match(s, ex, data, vec)
    ex.semantics = {**(ex.semantics or {}), STAGE: data}
    versions = dict(ex.analysis_versions or {})
    versions[STAGE] = {"model": model, "prompt": knowledge().version("prompts/creative_breakdown.md")}
    ex.analysis_versions = versions
    return f"format:{fid}" if fid else "format:unknown"


def summary(s: Session) -> Counter:
    """How many breakdowns per format — for the report."""
    out: Counter = Counter()
    for (sem,) in s.execute(select(Exemplar.semantics).where(Exemplar.semantics.has_key(STAGE))):
        out[((sem.get(STAGE) or {}).get("match") or {}).get("format") or "unknown"] += 1
    return out

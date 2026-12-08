"""Exemplar meaning — step 6 of the funnel: Gemini flash-lite on 3 frames for every analyzed video, Gemini flash on the
whole video for those whose local features may fit a recipe. The outcome is the library, a signal or a refusal.

analyzed ──(lite)──► in_library | rejected[semantic] | signal | (waits for the full breakdown — stays analyzed)
analyzed ──(full)──► in_library | rejected[semantic] | signal
"""

from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.orm import Session

from core import costs, gemini, status, vectors
from core.knowledge import knowledge
from core.models import EmbText, Exemplar
from researcher import producibility

MODULE = "researcher"
STRING, BOOLEAN = {"type": "STRING"}, {"type": "BOOLEAN"}
WORDS = ("speech", "lipsync", "singing")  # sound with words: the language matters


def _enum(*values: str) -> dict[str, Any]:
    return {"type": "STRING", "enum": list(values)}


def schemas() -> tuple[dict[str, Any], dict[str, Any]]:
    tax = knowledge().taxonomy
    lite = {
        "people": {"type": "INTEGER"},
        "gender": _enum("female", "male", "mixed", "none"),
        "age_group": _enum("child", "teen", "young_adult", "adult", "unclear"),
        "hair_length": _enum("short", "medium", "long", "very_long", "covered", "unclear"),
        "hair_tone": _enum(
            "black", "dark_brown", "brown", "light_brown", "red", "blonde", "platinum", "bright_dyed", "unclear"
        ),
        "hair_worn": _enum("loose", "ponytail", "bun", "braids", "covered", "unclear"),
        "build": _enum("slim", "athletic", "average", "curvy", "plus", "unclear"),
        "skin_tone": _enum("very_light", "light", "medium", "tan", "brown", "dark", "unclear"),
        "outfit_level": _enum(*tax.outfit_levels),
        "categories": {"type": "ARRAY", "items": _enum(*tax.categories)},
        "place": STRING,
        "school_context": BOOLEAN,
        "explicit": BOOLEAN,
        "ai_generated": BOOLEAN,
        "text_on_screen": _enum("none", "small", "large"),
        "text_covers_face_or_hands": BOOLEAN,
        "summary": STRING,
    }
    full = {
        **lite,
        "what_happens": STRING,
        "meaning": STRING,
        "text_verbatim": STRING,
        "pov": BOOLEAN,
        "action_type": _enum(*tax.action_types),
        "energy": _enum("low", "medium", "high"),
        "looks_at_camera": BOOLEAN,
        "beauty_filter": _enum("none", "light", "strong"),
        "mouth_clear": BOOLEAN,
        "audio": {
            "type": "OBJECT",
            "properties": {"kind": _enum("speech", "lipsync", "singing", "music", "none"), "language": STRING},
            "required": ["kind", "language"],
        },
        "turns_away": BOOLEAN,
        "object_in_hands": BOOLEAN,
        "hands_blur": _enum("low", "medium", "high"),
        "light": STRING,
        "aesthetic": STRING,
        "risks": {"type": "ARRAY", "items": STRING},
    }
    return (
        {"type": "OBJECT", "properties": lite, "required": list(lite)},
        {"type": "OBJECT", "properties": full, "required": list(full)},
    )


def _cfg() -> dict[str, Any]:
    return knowledge().settings.gemini["researcher"]


def within_limit(s: Session) -> bool:
    return costs.within_limit(s, knowledge().settings.researcher.limits_usd_per_day["gemini"], MODULE, "gemini")


def _record(s: Session, ex: Exemplar, stage: str, model: str, prompt: str, cost: float, usage: dict[str, Any]) -> None:
    tokens = (
        usage.get("promptTokenCount", 0) + usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
    )
    costs.record(s, MODULE, "gemini", cost, tokens, "tokens", exemplar_id=ex.id, meta={"stage": stage, "model": model})
    versions = dict(ex.analysis_versions or {})
    versions[stage] = {"model": model, "prompt": knowledge().version(f"prompts/{prompt}.md")}
    ex.analysis_versions = versions


def _common(sem: dict[str, Any]) -> tuple[str, str] | None:
    """Refusal and signal by meaning — before fitness: children and teens, school, explicit content; an AI video is a
    signal."""
    if sem.get("age_group") in ("child", "teen"):
        return "rejected", "minor"
    if sem.get("school_context"):
        return "rejected", "school"
    if sem.get("explicit"):
        return "rejected", "explicit"
    if sem.get("ai_generated"):
        return "signal", "ai_content"
    return None


def _finish(s: Session, ex: Exemplar, outcome: tuple[str, str] | None) -> str:
    if outcome:
        st, reason = outcome
        ex.reject_reason = reason
        if st == "rejected":
            ex.reject_stage = "semantic"
        status.move(s, ex, st, MODULE, reason)
        return st
    _vector(s, ex)
    status.move(s, ex, "in_library", MODULE)
    return "in_library"


def _vector(s: Session, ex: Exemplar) -> None:
    sem = ex.sem()
    text = ". ".join(
        str(x) for x in (sem.get("what_happens") or sem.get("summary"), sem.get("meaning"), sem.get("place")) if x
    )
    if cats := sem.get("categories"):
        text += ". " + ", ".join(cats)
    if text:
        vectors.save(s, EmbText, ("exemplar", ex.id), "semantics", vectors.text_model(), vectors.embed_texts([text])[0])


def lite_one(s: Session, ex: Exemplar, transport: httpx.BaseTransport | None = None) -> str:
    model = _cfg()["lite_model"]
    tax = knowledge().taxonomy
    prompt = knowledge().prompt("exemplar_lite").format(categories=", ".join(tax.categories), caption=ex.caption or "")
    frames = [gemini.image_part(Path(p), max_side=768) for p in (ex.files or {}).get("keyframes", [])]
    data, cost, usage = gemini.json_call(MODULE, model, [{"text": prompt}, *frames], schemas()[0], transport=transport)
    _record(s, ex, "lite", model, "exemplar_lite", cost, usage)
    ex.semantics = {**(ex.semantics or {}), "lite": data}
    if outcome := _common(data):
        return _finish(s, ex, outcome)
    ex.producibility = producibility.all_recipes(ex.kind, ex.tech or {}, data)
    if any(p["ok"] == producibility.PENDING for p in ex.producibility.values()):
        return "needs_full"  # fit by the local checks — watch the whole video
    return _finish(s, ex, None)


def full_data(s: Session, ex: Exemplar, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Full breakdown of the whole video (Gemini flash) → semantics.full; does not touch the status."""
    model = _cfg()["full_model"]
    tax = knowledge().taxonomy
    prompt = (
        knowledge()
        .prompt("exemplar_semantics")
        .format(categories=", ".join(tax.categories), actions=", ".join(tax.action_types), caption=ex.caption or "")
    )
    data, cost, usage = gemini.json_call(
        MODULE, model, [{"text": prompt}, gemini.video_part(Path(ex.files["video"]))], schemas()[1], transport=transport
    )
    _record(s, ex, "full", model, "exemplar_semantics", cost, usage)
    ex.semantics = {**(ex.semantics or {}), "full": data}
    return data


def full_one(s: Session, ex: Exemplar, transport: httpx.BaseTransport | None = None) -> str:
    path = Path(ex.files["video"])
    lite = (ex.semantics or {}).get("lite", {})
    if path.stat().st_size > _cfg()["inline_max_mb"] * 2**20:
        prod = producibility.all_recipes(ex.kind, ex.tech or {}, {**lite, "turns_away": True})
        ex.producibility = {k: {**v, "ok": False, "why": [*v["why"], "too_big_for_full"]} for k, v in prod.items()}
        return _finish(s, ex, None)
    data = full_data(s, ex, transport)
    if outcome := _common(data):
        return _finish(s, ex, outcome)
    audio = data.get("audio") or {}
    lang = (audio.get("language") or "none").lower()
    if audio.get("kind") in WORDS and lang not in ("english", "none"):
        return _finish(s, ex, ("rejected", "language"))
    ex.producibility = producibility.all_recipes(ex.kind, ex.tech or {}, {**lite, **data})
    return _finish(s, ex, None)

"""Scriptwriter: a video idea for the character — after a breakout video by another creator, from the character's own
life (a series plus proven mechanics) or after the owner's edit.

The scriptwriter sees 15–20 real donor videos (brain/donors.py: hard filters, then closeness to the concept) and picks
one: its shots, room, light and motion are the base of the story. It writes the fields of the video itself — world,
outfit, makeup, light, three hook texts, a text per shot, a caption. There is no "how interesting" score: an author
does not grade their own work; the critic does that with yes/no answers (brain/critic.py). Keep the original's
mechanic (hook, contrast, transition); write your own text.
"""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from brain import donors as donors_mod
from brain import dress
from core import costs, gemini
from core.knowledge import knowledge, prompt_body
from core.models import Character, Exemplar, Idea

MODULE = "brain"
STRING, INTEGER = {"type": "STRING"}, {"type": "INTEGER"}
MAKEUP = ("none", "light", "going_out")
SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "title": STRING,
        "mechanism": STRING,
        "why": STRING,
        "donor": INTEGER,
        "world": STRING,
        "outfit": STRING,
        "makeup": {"type": "STRING", "enum": list(MAKEUP)},
        "light": STRING,
        "hooks": {"type": "ARRAY", "items": STRING},
        "texts": {"type": "ARRAY", "items": STRING},
        "caption": STRING,
        "hashtags": {"type": "ARRAY", "items": STRING},
        "series": STRING,
    },
    "required": [
        "title", "mechanism", "why", "donor", "world", "outfit", "makeup", "light", "hooks", "texts", "caption",
        "hashtags", "series",
    ],
}  # fmt: skip
# instructions the scriptwriter reads: how a story is shot from a donor, the weak spots of the video and image models,
# the channel
DIGEST = (
    "instructions/video/animator.md",
    "instructions/video/story.md",
    "instructions/generators/wan.md",
    "instructions/generators/krea.md",
    "instructions/channels/tiktok.md",
)


def character_text(ch: Character) -> str:
    p, card = ch.card.get("persona", {}), ch.card
    return (
        f"{p.get('summary')} Traits: {p.get('traits')}. Voice: {p.get('voice')}. Series: {p.get('series')}. "
        f"Music: {p.get('music')}. Look: {card.get('look', {}).get('description')}. "
        f"Boundaries: {p.get('boundaries')}."
    )


def world_text(ch: Character) -> str:
    """The character's world: places and wardrobe from the card — concrete items, the same in every video."""
    p = ch.card.get("persona", {})
    world = ch.card.get("world") or {}
    places = world.get("places") or p.get("places")
    wardrobe = world.get("wardrobe") or p.get("wardrobe")
    return f"Places: {json.dumps(places, ensure_ascii=False)}\nWardrobe: {json.dumps(wardrobe, ensure_ascii=False)}"


def instructions_digest() -> str:
    """Instructions for the brain: the texts of the DIGEST files from knowledge/instructions, unchanged."""
    docs = knowledge().docs
    return "\n\n".join(f"### {p}\n{prompt_body(docs[p].content)}" for p in DIGEST if p in docs)


def donors_text(cands: list[dict[str, Any]]) -> str:
    """Donor videos for the scriptwriter: id, shots in order with motion, place, framing and light."""
    lines = []
    for c in cands:
        lines.append(f"id {c['id']} — {len(c['plans'])} shot(s), {c['seconds']:g} s:")
        for i, p in enumerate(c["plans"], 1):
            cam = "looks at the camera" if p.get("looks_at_camera") else "does not look at the camera"
            extra = "".join(
                f", {label}: {p[k]}"
                for k, label in (("light_source", "light from"), ("hairstyle", "hair"), ("outfit", "wears"),
                                 ("phone", "filmed"))
                if p.get(k)
            )  # fmt: skip
            lines.append(
                f"  {i}. {p['seconds']:g} s — {p.get('action') or '?'} ({p.get('place')}, {p.get('framing')} shot, "
                f"{p.get('light')} light, energy {p.get('energy')}, {cam}{extra})"
            )
    return "\n".join(lines) or "none"


def creative_text(c: dict[str, Any]) -> str:
    keep = ("format_hint", "structure_summary", "hook", "beats", "shots", "edit", "why_it_works")
    return json.dumps({k: c.get(k) for k in keep}, ensure_ascii=False)[:6000]


def recent_ideas(s: Session, n: int = 20) -> str:
    rows = s.scalars(select(Idea).order_by(Idea.id.desc()).limit(n))
    out = [f"{(i.content or {}).get('title') or (i.content or {}).get('concept', '')[:80]}" for i in rows]
    return "; ".join(t for t in out if t) or "none"


def concept_remake(ex: Exemplar) -> str:
    """Concept text for picking donors: the hook and the mechanic of the original."""
    c = ex.semantics.get("creative") or {}
    shots = "; ".join(str(x.get("what") or "") for x in c.get("shots") or [])
    return f"{c.get('hook') or ''}. {c.get('structure_summary') or ''}. {shots}"[:1000]


def source_remake(ex: Exemplar) -> str:
    return (
        "The breakdown of a short video by another creator that performed far above that creator's usual views. "
        "Take its MECHANISM — the hook, the contrast, the transition, the joke, the emotional beat — and carry it with "
        "one real video from the list, in our character's voice. Do not copy its text.\n"
        + creative_text(ex.semantics["creative"])
    )


def source_life(series: str, mechanisms: list[dict[str, Any]]) -> str:
    lines = "\n".join(
        f"- {m.get('mechanism') or ''} (format {m.get('format')}; why it worked: {m.get('why')})" for m in mechanisms
    )
    return (
        f"A moment from her own life in the series «{series}». Build it on one real video from the list and on this "
        "mechanic that recently made a short video go viral (borrow the mechanic, not the content; do not fall back to "
        f"a before/after transition unless this mechanic is one):\n{lines}"
    )


def source_revise(script: dict[str, Any], request: str) -> str:
    keep = {k: script.get(k) for k in SCHEMA["properties"]}
    return (
        "The owner read this script and asked for a change. Rewrite the script so that the change is made; keep what "
        "they did not mention (keep the same video unless they ask for another one).\n"
        f"Owner's request: {request}\nCurrent script: {json.dumps(keep, ensure_ascii=False)}"
    )


def source_fix(script: dict[str, Any], issues: list[str], source: str) -> str:
    keep = {k: script.get(k) for k in SCHEMA["properties"]}
    return (
        f"{source}\n\nA critic checked your previous script and found problems: {'; '.join(issues)}.\n"
        "Write the script again so that none of these problems remain; you may choose another video from the list.\n"
        f"Previous script: {json.dumps(keep, ensure_ascii=False)}"
    )


def normalize(data: dict[str, Any], cands: list[dict[str, Any]]) -> dict[str, Any]:
    """Fields within the rules: the donor is from the list, one text per donor shot, the first text is the hook. {} —
    the
    donor is not in the list."""
    by_id = {c["id"]: c for c in cands}
    try:
        donor = by_id.get(int(data.get("donor") or 0))
    except TypeError, ValueError:
        donor = None
    if donor is None:
        return {}
    n = len(donor["plans"])
    texts = [str(t or "").strip()[:80] for t in (data.get("texts") or [])][:n]
    texts += [""] * (n - len(texts))
    hooks = [str(h).strip()[:80] for h in data.get("hooks") or [] if str(h or "").strip()][:3]
    if not texts[0] and hooks:
        texts[0] = hooks[0]
    return {
        **{k: data.get(k) for k in SCHEMA["properties"]},
        "donor": donor["id"],
        "donor_plans": donor["plans"],
        "texts": texts,
        "hooks": hooks,
        "makeup": data.get("makeup") if data.get("makeup") in MAKEUP else "light",
        "outfit": str(data.get("outfit") or "").strip(),
        "hashtags": [str(h).lstrip("#") for h in data.get("hashtags") or []][:5],
    }


def call(s: Session, source: str, cands: list[dict[str, Any]], stage: str = "remake_script", **meta: Any) -> dict:
    """One scriptwriter call. {} — Gemini did not answer by the schema or the donor is not in the list."""
    if not cands:
        return {}
    from brain.ideas import character

    k = knowledge()
    ch = character(s)
    body = k.prompt("remake_script").format(
        character=character_text(ch),
        world=world_text(ch),
        source=source,
        donors=donors_text(cands),
        instructions=instructions_digest(),
        recent=recent_ideas(s),
        dress_code=dress.rule(s, ch.id),
    )
    try:
        data, usd, _ = gemini.json_call(MODULE, k.settings.brain["ideas"]["model"], [{"text": body}], SCHEMA, 0.9)
    except Exception:  # noqa: BLE001 — one failed script does not stop the others
        return {}
    costs.record(s, MODULE, "gemini", usd, 1, "calls", meta={"stage": stage, **meta})
    out = normalize(data, cands)
    return {**out, "usd": round(usd, 5), "source_text": source} if out else {}


def candidates(s: Session, concept: str, keep: int | None = None) -> list[dict[str, Any]]:
    n = int((getattr(knowledge().settings.director, "remake", None) or {}).get("donor_candidates", 20))
    from brain.ideas import character

    return donors_mod.candidates(s, concept, character(s).id, n, keep=keep)


def write(s: Session, ex: Exemplar) -> dict[str, Any] | None:
    """A script after the breakdown of a breakout video, on one donor from the list."""
    cands = candidates(s, concept_remake(ex))
    return call(s, source_remake(ex), cands, "remake_script", exemplar_id=ex.id) or None


def write_life(s: Session, series: str, mechanisms: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A script from the character's life: a series plus proven mechanics of breakout videos, on one donor."""
    concept = f"{series}. " + "; ".join(str(m.get("mechanism") or "") for m in mechanisms)
    return call(s, source_life(series, mechanisms), candidates(s, concept), "life_script", series=series) or None


def fix(s: Session, script: dict[str, Any], issues: list[str]) -> dict[str, Any] | None:
    """One retry with the critic's reasons; the donor may change."""
    concept = f"{script.get('title')}: {script.get('mechanism')}"
    cands = candidates(s, concept, keep=script.get("donor"))
    source = source_fix(script, issues, script.get("source_text") or "")
    return call(s, source, cands, "fix_script") or None


def revise(s: Session, script: dict[str, Any], request: str) -> dict[str, Any] | None:
    """Rewrite the script after the owner's request; the previous donor stays in the list."""
    concept = f"{script.get('title')}: {script.get('mechanism')}. {request}"
    cands = candidates(s, concept, keep=script.get("donor"))
    return call(s, source_revise(script, request), cands, "revise_script") or None

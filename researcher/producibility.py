"""Exemplar fitness for recipes: the needs of a recipe and its generators (`needs`) against the local features
(`tech`) and the meaning (`semantics`). Unknown until the full breakdown means "pending", not "no"."""

from typing import Any

from core.knowledge import knowledge

PENDING = "pending"


def _check(key: str, need: Any, kind: str, tech: dict[str, Any], sem: dict[str, Any]) -> bool | str:
    t, m = tech, sem
    match key:
        case "exemplar":
            return True
        case "kind":
            return kind == need
        case "persons":
            return t.get("people_mode") == need and (t.get("people_max") or 0) <= need
        case "face_visible":
            return bool(t.get("face_visible")) == need
        case "duration_s":
            return need[0] <= (t.get("duration") or 0) <= need[1]
        case "cuts":
            return (t.get("cuts_total") or 0) <= need
        case "camera":
            return bool(t.get("camera_static")) if need == "static" else True
        case "camera_jerk_max":  # camera motion is fine, hand shake is not
            j = t.get("camera_jerk")
            return bool(t.get("camera_static")) if j is None else j <= need
        case "mouth_clear":  # in videos with words the mouth must be clearly visible
            kind = (m.get("audio") or {}).get("kind")
            if kind is None:
                return PENDING
            if kind not in ("lipsync", "singing", "speech"):
                return True
            v = m.get("mouth_clear")
            return PENDING if v is None else bool(v) == need
        case "orientation":
            return t.get("orientation") == need
        case "min_resolution":
            w, h = sorted((t.get("width") or 0, t.get("height") or 0))
            return w >= min(need) and h >= max(need)
        case "face_height_min":
            # by the video's mean face: the best frames let a small face through — the frame came out artificial
            return (t.get("face_height_median") or 0) >= need
        case "upright":  # a video shot sideways or upside down cannot give a vertical video
            return (t.get("rotation") or 0) == 0 if need else True
        case "beauty_filter":  # only a strong one is cut off: light smoothing is fine
            v = m.get("beauty_filter")
            return PENDING if v is None else (v in (True, "strong")) == need
        case "turns_away" | "object_in_hands":
            return PENDING if key not in m else bool(m[key]) == need
        case "hands_blur":  # allowed values — one or a list
            return PENDING if key not in m else m[key] in (need if isinstance(need, list) else [need])
        case "text_over_face_or_hands":
            v = m.get("text_covers_face_or_hands")
            return PENDING if v is None else bool(v) == need
    return PENDING


WHY_RU = {
    "kind": "not a video",
    "persons": "not exactly one person in the frame",
    "face_visible": "the face is visible in less than 60 % of frames",
    "duration_s": "duration out of range",
    "cuts": "has cuts",
    "cut_inside": "a cut inside the shot",
    "camera": "the camera moves",
    "orientation": "not vertical",
    "min_resolution": "low resolution",
    "face_height_min": "the face is small",
    "turns_away": "turns their back",
    "object_in_hands": "an object in the hands",
    "hands_blur": "strong hand motion blur",
    "text_over_face_or_hands": "text over the face or hands",
    "upright": "the video is rotated (shot sideways)",
    "camera_jerk_max": "the camera shakes (hand shake)",
    "mouth_clear": "the mouth is hard to see (far, half-turned or in shadow) — the lips will not transfer",
    "beauty_filter": "a strong beauty filter (airbrushed skin, enlarged eyes)",
    "too_big_for_full": "the file is too big for the full breakdown",
    "owner": "owner: not fit",
    "minor": "a teen (under 18)",
    "language": "words not in English",
    "school": "school",
    "explicit": "explicit",
    "ai_content": "an AI video",
}


def why_text(codes: list[str]) -> str:
    return ", ".join(WHY_RU.get(c, c) for c in codes) or "—"


def evaluate(recipe_id: str, kind: str, tech: dict[str, Any], sem: dict[str, Any]) -> dict[str, Any]:
    """{ok: True | False | "pending", why: [unmet needs], pending: [unknown]}."""
    needs = knowledge().effective_needs(recipe_id)
    why, pending = [], []
    for key, need in needs.items():
        r = _check(key, need, kind, tech, sem)
        if r == PENDING:
            pending.append(key)
        elif not r:
            why.append(key)
    out: dict[str, Any] = {}
    trim = _trim(recipe_id)
    if "duration_s" in why and trim and trim["over_s"] < (tech.get("duration") or 0) <= trim["max_s"]:
        why.remove("duration_s")  # longer than the limit, but the recipe trims it to trim.to_s
        out["trim_to_s"] = trim["to_s"]
    ok: bool | str = False if why else (PENDING if pending else True)
    return {"ok": ok, "why": why, "pending": pending, **out}


def _trim(recipe_id: str) -> dict[str, Any] | None:
    """Parameters of the recipe's trim step, if it has one (the trim tool)."""
    k = knowledge()
    for st in k.recipes[recipe_id].steps:
        if st.tool == "trim":
            return k.tools["trim"].model_extra.get("params")
    return None


def all_recipes(kind: str, tech: dict[str, Any], sem: dict[str, Any]) -> dict[str, Any]:
    """Fitness for all recipes by example."""
    k = knowledge()
    return {
        rid: evaluate(rid, kind, tech, sem)
        for rid, r in k.recipes.items()
        if r.format == "by_example" and r.role == "post"
    }

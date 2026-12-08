"""Producer prompter: the addition to the Krea prompt, built from the donor video markup (pose, light, lamps, time of
day) and the character card (frame_prep). Only affirmative phrases: negations do not work at CFG 1.
"""

import re
from typing import Any

KREA_VERSION = "krea-6"
# Makeup is a script field, not a face trait: a fixed makeup line in the card made every frame look glossy.
MAKEUP = {
    "none": "Her face is bare and natural: natural brows, natural lashes, natural lip color, real skin texture.",
    "light": "She wears light everyday makeup: a touch of mascara, groomed natural brows and a sheer lip tint.",
    "going_out": "She wears going-out makeup: defined eyeliner, mascara, soft contour and a glossy lip.",
}
LAMPS = {
    "table_or_floor_lamp": "table lamp",
    "ceiling_lamp": "ceiling light",
    "ring_light": "ring light",
    "neon_or_led": "LED lights",
    "screen": "screen",
}


def _p(prod: dict[str, Any] | None, key: str) -> str:
    return str((prod or {}).get(key) or "").strip().rstrip(".")


def identity(card: dict[str, Any]) -> str:
    """Appearance for Krea: skin, eyes, hair from the card's frame_prep."""
    p = card["frame_prep"]
    skin = f"Her skin is {p['skin'].strip()}. "
    if card.get("krea_eyes"):  # named directly: Krea tends to darken the iris until the pupil disappears
        eyes = f"Her eyes have {card['krea_eyes'].strip()}. "
    else:  # without krea_eyes: the colour from frame_prep, its "not green or hazel" part (meant for Gemini) is cut
        eyes = f"Her eyes are {re.sub(r',?\s*not [a-z ,]+(?=\))', '', p['eyes'].strip())}. "
    return f"{skin}{eyes}Her hair is {p['hair'].strip()}, the same deep dark color from roots to tips."


def makeup(level: str | None) -> str:
    """The makeup line for the Krea addition; no level — empty (Krea keeps the makeup of the frame)."""
    return MAKEUP.get(str(level or ""), "")


def with_makeup(extra: str, level: str | None) -> str:
    return " ".join(x for x in (extra.strip(), makeup(level)) if x)


def krea(card: dict[str, Any], prod: dict[str, Any] | None = None) -> str:
    """The addition to the Krea prompt (the workflow's LLM writes the prompt from the frame): pose, appearance, "the
    same light as in the photo". Krea tends to switch lamps on and change the time of day, so the light is named."""
    parts = []
    if pose := _p(prod, "body_position_en"):
        parts.append(f"She is {pose}.")
    parts.append(identity(card))
    light = _p(prod, "lighting_en")
    parts.append(
        "Keep exactly the same lighting as in the photo"
        + (f" ({light})" if light else "")
        + ": the same light sources and lamp states, brightness, shadows and color temperature, and the same "
        "background."
    )
    off = list(
        dict.fromkeys(
            LAMPS[x["kind"]]
            for x in (prod or {}).get("light_sources") or []
            if not x.get("on") and x.get("in_frame") and x.get("kind") in LAMPS
        )
    )
    if off:
        parts.append(f"The {' and the '.join(off)} {'is' if len(off) == 1 else 'are'} switched off and unlit.")
    if (prod or {}).get("time_of_day") == "day":
        parts.append("It is daytime, the room is lit by daylight.")
    return " ".join(parts)

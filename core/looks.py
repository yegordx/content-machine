"""Look rules: how close the person in a video is to the character. Shared by the brain (donor picking) and the
Researcher (search learning): modules do not call each other — shared rules live in the core."""

from typing import Any

from core.knowledge import knowledge


def _cfg() -> dict[str, Any]:
    return knowledge().settings.brain


# Adjacent builds (compatibility 0.7): average is next to slim, athletic and curvy.
NEAR = {
    "slim": {"athletic", "average"},
    "athletic": {"slim", "average"},
    "average": {"slim", "athletic", "curvy"},
    "curvy": {"average", "plus"},
    "plus": {"curvy"},
}


def compatibility(card: dict[str, Any], sem: dict[str, Any]) -> float:
    """How close the person in a video is to the character. Impossible in principle — only another gender and a
    distant skin tone (zero). Hair, build and clothes adjust the value: frame prep adapts hair and clothes."""
    gender = card["look"].get("gender")
    if gender and sem.get("gender") not in (None, "unclear", "none") and sem["gender"] != gender:
        return 0.0
    skin = skin_factor(card, sem)
    if skin == 0:
        return 0.0
    return skin * hair_factor(card, sem) * body_factor(card, sem) * hair_tone_factor(card, sem)


HAIR_LEN = ["short", "medium", "long", "very_long"]


def hair_factor(card: dict[str, Any], sem: dict[str, Any]) -> float:
    """Hair length and style — soft: frame prep gives the character's hair, but the further the video's hairstyle, the
    more the video model fights it in motion."""
    hair, k = card["look"]["hair"], _cfg()["fit"]["hair"]
    out = 1.0
    theirs = sem.get("hair_length")
    if theirs in HAIR_LEN and hair.get("length") in HAIR_LEN:
        mine = "long" if hair["length"] == "very_long" else hair["length"]
        theirs = "long" if theirs == "very_long" else theirs
        d = abs(HAIR_LEN.index(mine) - HAIR_LEN.index(theirs))
        out *= 1.0 if d == 0 else k["length_step"] ** d
    if hair.get("worn") == "down" and sem.get("hair_worn") in ("ponytail", "bun", "braids"):
        out *= k["tied"]
    return out


def body_factor(card: dict[str, Any], sem: dict[str, Any]) -> float:
    b, mine, w = sem.get("build"), card["look"]["build"], _cfg()["fit"]["compatibility"]
    if b in NEAR and mine in NEAR:
        return w["same"] if b == mine else w["adjacent"] if b in NEAR[mine] else w["incompatible"]
    return w["adjacent"]


SKIN = ["very_light", "light", "medium", "tan", "brown", "dark"]
TONES = ["black", "dark_brown", "brown", "light_brown"]


def card_skin(card: dict[str, Any]) -> str | None:
    """The character's skin tone on the Monk scale from the card (1–10) → the breakdown scale."""
    monk = card["look"].get("skin_monk")
    if not monk:
        return None
    return SKIN[min(int(monk) - 1, 9) * len(SKIN) // 10]


def skin_factor(card: dict[str, Any], sem: dict[str, Any]) -> float:
    """Skin tone — the same or adjacent: the face swap does not recolor skin, a distant tone gives "not her"."""
    mine, theirs = card_skin(card), sem.get("skin_tone")
    if mine is None or theirs not in SKIN:
        return 1.0
    d = abs(SKIN.index(mine) - SKIN.index(theirs))
    return {0: 1.0, 1: 0.8, 2: 0.5}.get(d, 0.0)


def hair_tone_factor(card: dict[str, Any], sem: dict[str, Any]) -> float:
    """Hair color — soft: frame prep recolors hair, but the further the color, the more repainting."""
    mine, theirs = card["look"]["hair"].get("tone"), sem.get("hair_tone")
    if mine not in TONES or theirs in (None, "unclear"):
        return 1.0
    if theirs in TONES:
        return 1.0 if abs(TONES.index(mine) - TONES.index(theirs)) <= 1 else 0.85
    return 0.6  # blonde, red, platinum, bright colors

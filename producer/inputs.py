"""A snapshot of the character for a job: LoRA, Krea traits, frame prep, prompt addition, seed. A job finishes on the
card and LoRA versions it started with, even if the card changes later."""

from typing import Any

from sqlalchemy.orm import Session

from core.knowledge import knowledge
from core.models import Character, Lora
from producer import prompter


def character_inputs(s: Session, character_id: str, light: str | None = None) -> dict[str, Any]:
    ch = s.get(Character, character_id)
    prod = ch.card["production"]
    lora = s.get(Lora, ch.active_lora_id) if ch.active_lora_id else None
    seed = knowledge().tools["krea_swap"].model_extra.get("params", {}).get("seed_base", 0)
    return {
        "lora": lora.file if lora else None,
        "lora_id": lora.id if lora else None,
        "card_version": ch.version,
        "traits": prod["krea_traits"],
        "frame_prep": prod["frame_prep"],
        "extra_prompt": prompter.krea(prod, {"lighting_en": light} if light else None),
        "seed": seed,
    }

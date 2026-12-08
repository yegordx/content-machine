"""Gemini as a generator (provider kind: api, service: gemini) — frame prep (`gemini_prep`): the hair and eyes of the
person in the donor frame are changed to the character's, motion blur and anything covering the face are removed.
Krea then puts the character's face on it.

The call is synchronous: submit_task does the work and stores the result in storage/tmp/sync, poll_task picks it up —
so the engine has one interface for every provider. A Gemini filter refusal with `on_refusal: skip` lets the frame go
on without prep.
"""

import json
import shutil
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

from core import gemini
from core.knowledge import prompt_body
from core.settings import ROOT, settings
from producer.adapters.base import AdapterError, Result, RetryLater

ASPECTS = {"1:1": 1, "2:3": 2 / 3, "3:2": 1.5, "3:4": 0.75, "4:3": 4 / 3, "4:5": 0.8, "5:4": 1.25, "9:16": 9 / 16,
           "16:9": 16 / 9}  # fmt: skip


def aspect(path: Path) -> str:
    w, h = Image.open(path).size
    return min(ASPECTS, key=lambda k: abs(ASPECTS[k] - w / h))


def _sync_dir() -> Path:
    d = settings().storage_dir / "tmp" / "sync"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _later(e: RuntimeError) -> None:
    """Gemini overload (429/5xx after its own retries) — retry the step later; anything else is re-raised."""
    if gemini.transient(e):
        raise RetryLater(str(e)[:400]) from e
    raise e


def submit_task(card: dict[str, Any], inputs: dict[str, Any]) -> str:
    frame = Path(inputs["frame"])
    prep = inputs.get("frame_prep") or {}
    outfit = str(inputs.get("outfit_change") or "").strip()  # the script's outfit replaces the donor's
    text = prompt_body((ROOT / card["prompt"]).read_text(encoding="utf-8")).format(
        hair=str(prep.get("hair", "")).strip(),
        eyes=str(prep.get("eyes", "")).strip(),
        and_outfit=", the clothing" if outfit else "",
        outfit_line=(
            f" Clothing: dress her in {outfit}; it fits the pose naturally and covers the body like everyday clothes."
            if outfit
            else ""
        ),
        keep_clothing="" if outfit else "all clothing fully worn, ",
    )
    tid = uuid.uuid4().hex
    out = _sync_dir() / f"{tid}.png"
    refused = None
    try:
        out.write_bytes(
            gemini.image_call(
                "producer", card["provider"]["model"], [{"text": text}, gemini.image_part(frame)], aspect(frame)
            )
        )
    except gemini.Refused as e:
        if card.get("on_refusal") != "skip":
            raise AdapterError(f"Gemini refused: {e}") from e
        shutil.copy2(frame, out)  # worse without prep, but the work does not stop
        refused = str(e)[:200]
    except gemini.Exhausted as e:
        raise AdapterError(f"the Gemini key is out of money: {e}") from e
    except RuntimeError as e:
        _later(e)
    price = float((card.get("price") or {}).get("usd_per_image", 0))
    (_sync_dir() / f"{tid}.json").write_text(
        json.dumps({"file": str(out), "usd": price, "refused": refused}), encoding="utf-8"
    )
    return f"sync:{tid}"


def poll_task(card: dict[str, Any], task_id: str, out_dir: Path) -> Result:
    meta = json.loads((_sync_dir() / f"{task_id.split(':', 1)[1]}.json").read_text(encoding="utf-8"))
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / "prep.png"
    shutil.copy2(meta["file"], dest)
    return Result(files=[dest], usd=meta["usd"], meta={"refused": meta["refused"]} if meta["refused"] else {})

"""Vectors on the local machine: visual ones — SigLIP 2, semantic ones — a local text model (BGE-M3).

Models are set in knowledge/settings.yaml (vectors), files live in models/hf (not in git). Computed on the CPU by
default, so the GPU stays free. A vector is about 3 KB per picture and lives in the database. Changing the model means
recomputing: the model is written in every row, old and new vectors never mix.
"""

import os
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.knowledge import knowledge
from core.models import EmbText, EmbVisual
from core.settings import ROOT

os.environ.setdefault("HF_HOME", str(ROOT / "models" / "hf"))
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")


def _cfg() -> dict[str, Any]:
    return knowledge().settings.vectors


def device(prefer: str | None = None) -> str:
    """cpu by default. cuda only when asked explicitly."""
    import torch

    if (prefer or _cfg().get("device", "cpu")) == "cuda" and torch.cuda.is_available():
        return "cuda"
    _limit_threads()
    return "cpu"


@lru_cache(maxsize=1)
def _limit_threads() -> None:
    """At most cpu_threads threads: the machine stays responsive."""
    import torch

    torch.set_num_threads(int(_cfg().get("cpu_threads", 6)))


@lru_cache(maxsize=2)
def _visual(dev: str):
    import torch
    from transformers import AutoModel, AutoProcessor

    name = _cfg()["visual"]
    dtype = torch.float16 if dev == "cuda" else torch.float32
    model = AutoModel.from_pretrained(name, dtype=dtype).to(dev).eval()
    return model, AutoProcessor.from_pretrained(name)


@lru_cache(maxsize=2)
def _text(dev: str):
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(_cfg()["text"], device=dev)


def visual_model() -> str:
    return _cfg()["visual"]


def text_model() -> str:
    return _cfg()["text"]


def embed_images(paths: Sequence[Path], dev: str | None = None) -> list[list[float]]:
    """Normalized picture vectors."""
    import torch
    from PIL import Image

    dev = device(dev)
    model, proc = _visual(dev)
    images = [Image.open(p).convert("RGB") for p in paths]
    inputs = proc(images=images, return_tensors="pt").to(dev)
    with torch.inference_mode():
        out = model.get_image_features(**inputs)
        feats = out.pooler_output if hasattr(out, "pooler_output") else out
        feats = torch.nn.functional.normalize(feats.float(), dim=-1)
    return feats.cpu().tolist()


def embed_image_texts(texts: Sequence[str], dev: str | None = None) -> list[list[float]]:
    """Texts in the SigLIP picture space — for rough features without training ("two women", "long hair")."""
    import torch

    dev = device(dev)
    model, proc = _visual(dev)
    inputs = proc(text=list(texts), padding="max_length", max_length=64, return_tensors="pt").to(dev)
    with torch.inference_mode():
        out = model.get_text_features(**inputs)
        feats = out.pooler_output if hasattr(out, "pooler_output") else out
        feats = torch.nn.functional.normalize(feats.float(), dim=-1)
    return feats.cpu().tolist()


def embed_texts(texts: Sequence[str], dev: str | None = None) -> list[list[float]]:
    """Normalized semantic text vectors."""
    model = _text(device(dev))
    return model.encode(list(texts), normalize_embeddings=True, convert_to_numpy=True).tolist()


def save(
    s: Session,
    table: type[EmbVisual] | type[EmbText],
    subject: tuple[str, str | int],
    kind: str,
    model: str,
    vector: list[float],
) -> Any:
    """Write or replace a subject's vector (key: subject + kind + model)."""
    stype, sid = subject[0], str(subject[1])
    row = s.scalar(
        select(table).where(
            table.subject_type == stype, table.subject_id == sid, table.kind == kind, table.model == model
        )
    )
    if row is None:
        row = table(subject_type=stype, subject_id=sid, kind=kind, model=model, vector=vector)
        s.add(row)
    else:
        row.vector = vector
    s.flush()
    return row

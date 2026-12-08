"""Duplicates by perceptual hashes of three frames: the same video under another id or on another platform."""

import cv2
import imagehash
import numpy as np
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.knowledge import knowledge
from core.models import ExemplarHash


def phash(frame: np.ndarray) -> int:
    """A 64-bit pHash as a signed integer (BIGINT in Postgres)."""
    h = int(str(imagehash.phash(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))), 16)
    return h - (1 << 64) if h >= (1 << 63) else h


def hamming(a: int, b: int) -> int:
    return ((a ^ b) & ((1 << 64) - 1)).bit_count()


def find_duplicate(s: Session, exemplar_id: int, hashes: list[int]) -> int | None:
    """Another exemplar with at least min_matching_frames frames matching ours."""
    c = knowledge().settings.researcher.dedup
    rows = s.execute(select(ExemplarHash.exemplar_id, ExemplarHash.hash).where(ExemplarHash.exemplar_id != exemplar_id))
    matches: dict[int, int] = {}
    for eid, h in rows:
        if any(hamming(h, mine) <= c["max_hamming"] for mine in hashes):
            matches[eid] = matches.get(eid, 0) + 1
    best = max(matches.items(), key=lambda kv: kv[1], default=None)
    return best[0] if best and best[1] >= c["min_matching_frames"] else None


def save(s: Session, exemplar_id: int, hashes: list[int]) -> None:
    for h in set(hashes):
        s.merge(ExemplarHash(exemplar_id=exemplar_id, hash=h))
    s.flush()

"""Funnel stages after the queue: download and analysis on the local machine.

queued ──► downloaded | rejected (the video was deleted before download)
downloaded ──► analyzed | rejected[tech] (broken, duplicate) | signal (blurry, static, no person)
"""

from pathlib import Path
from typing import Any

import cv2
from sqlalchemy.orm import Session

from core import status, vectors
from core.knowledge import knowledge
from core.models import EmbVisual, Exemplar
from researcher import analyze, dedup, download
from researcher.errors import Unusable

MODULE = "researcher"
cv2.setNumThreads(4)  # the machine stays responsive


def _reject(s: Session, ex: Exemplar, reason: str, note: str = "") -> str:
    ex.reject_stage, ex.reject_reason = "tech", reason
    if note:
        ex.tech = {**(ex.tech or {}), "note": note}
    status.move(s, ex, "rejected", MODULE, note or reason)
    return "rejected"


def download_one(s: Session, ex: Exemplar) -> str:
    try:
        path = download.video(ex.platform, ex.post_id, ex.url, (ex.files or {}).get("media_url"))
    except Unusable as e:
        return _reject(s, ex, "broken", str(e))
    ex.files = {**(ex.files or {}), "video": str(path)}
    status.move(s, ex, "downloaded", MODULE)
    return "downloaded"


def features(path: Path) -> dict[str, Any]:
    """Technical features of a video: cut detection by "jumps", motion, sharpness of the person."""
    info = analyze.analyze(path)
    jumps = analyze.jump_cuts(path)
    info["jump_cuts"] = len(jumps)
    info["cuts_total"] = info["cuts"] + len(jumps)
    info["motion"] = analyze.motion(path)
    info["person_sharpness"] = analyze.person_sharpness(path)
    info["brightness"] = analyze.brightness(path)
    info["orientation"] = "vertical" if info["height"] > info["width"] else "horizontal"
    return info


def _signal(info: dict[str, Any]) -> str | None:
    a = knowledge().settings.researcher.analysis
    if not info.get("people_max"):
        return "no_person"
    if info.get("motion") is not None and info["motion"] < a["min_motion"]:
        return "static"
    if info.get("person_sharpness") is not None and info["person_sharpness"] < a["min_person_sharpness"]:
        return "soft"
    return None


def analyze_one(s: Session, ex: Exemplar) -> str:
    path = Path(ex.files["video"])
    try:
        info = features(path)
        frames = analyze.keyframes(path, 3)
    except Unusable as e:
        return _reject(s, ex, "broken", str(e))
    hashes = [dedup.phash(f) for f in frames]
    if dup := dedup.find_duplicate(s, ex.id, hashes):
        ex.tech = {**(ex.tech or {}), **info, "duplicate_of": dup}
        return _reject(s, ex, "duplicate", f"duplicate of exemplar {dup}")
    dedup.save(s, ex.id, hashes)
    folder = path.parent / "keyframes"
    folder.mkdir(exist_ok=True)
    paths = []
    for i, f in enumerate(frames):
        p = folder / f"{i}.jpg"
        cv2.imwrite(str(p), f, [cv2.IMWRITE_JPEG_QUALITY, 92])
        paths.append(p)
    ex.files = {**ex.files, "keyframes": [str(p) for p in paths]}
    if paths:
        vecs = vectors.embed_images(paths)
        mean = [sum(col) / len(vecs) for col in zip(*vecs, strict=True)]
        norm = sum(x * x for x in mean) ** 0.5 or 1.0
        vectors.save(s, EmbVisual, ("exemplar", ex.id), "keyframes", vectors.visual_model(), [x / norm for x in mean])
    ex.tech = {**(ex.tech or {}), **info}
    if reason := _signal(info):
        ex.reject_reason = reason
        status.move(s, ex, "signal", MODULE, reason)
        return "signal"
    status.move(s, ex, "analyzed", MODULE)
    return "analyzed"

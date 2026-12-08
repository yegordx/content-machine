"""Cutting library videos into shots — motion donors.

Which videos: in the library, with meaning, an adult woman in the frame, the file is in place. Videos with cuts go
first — they hold the most ready shots. Each video is cut once (tech.shots_at).

    boundaries B = {0} ∪ cuts ∪ jump cuts ∪ {T}
    a shot shorter than motion_min_s is dropped; one longer than max_s is cut by windows: the next boundary is the
    moment of least motion (adjacent frame difference) in [start + split_s[0], start + split_s[1]]

A shot: a 720p file without sound in storage/shots/<exemplar>/, local features (the same analysis as for videos),
a pre-filter (exactly one person, a face in a share of frames, camera jerks, not rotated), a Gemini flash-lite
description on 3 frames, vectors (description text — bge-m3, the middle frame — SigLIP), fitness for shot recipes:
- shot_video — motion transfer by the video model: the needs of the video generator card, length within motion shot
limits;
- shot_photo — a pose frame without video: one person, the face is visible, not from behind.

new → described → ready (fit for at least one recipe) | unusable (with a reason).
"""

import math
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import costs, gemini, status, vectors
from core.knowledge import knowledge
from core.models import EmbText, EmbVisual, Exemplar, Shot
from core.settings import settings
from researcher import analyze

MODULE = "researcher"
STRING, BOOLEAN, INTEGER = {"type": "STRING"}, {"type": "BOOLEAN"}, {"type": "INTEGER"}
PLACES = (
    "bedroom",
    "kitchen",
    "living_room",
    "bathroom",
    "cafe",
    "gym",
    "street",
    "beach",
    "car",
    "store",
    "office",
    "nature",
    "other",
)


def _cfg() -> Any:
    return knowledge().settings.director.shots


def _enum(*values: str) -> dict[str, Any]:
    return {"type": "STRING", "enum": list(values)}


PHONE = ("selfie_in_hand", "mirror_selfie", "propped_or_tripod", "filmed_by_someone", "unclear")
# risks as an enum, not free text
RISKS = ("minor", "nudity", "sexual", "brand_or_logo", "other")


def schema() -> dict[str, Any]:
    tax = knowledge().taxonomy
    props = {
        "action": STRING,
        "action_type": _enum(*tax.action_types),
        "place": _enum(*PLACES),
        "light": _enum("daylight", "warm_indoor", "cool_indoor", "golden_hour", "night", "mixed"),
        "framing": _enum("close", "medium", "wide"),
        "energy": _enum("low", "medium", "high"),
        "looks_at_camera": BOOLEAN,
        "object_in_hands": BOOLEAN,
        "turns_away": BOOLEAN,
        "people": INTEGER,
        "gender": _enum("female", "male", "mixed", "none"),
        "age_group": _enum("child", "teen", "young_adult", "adult", "unclear"),
        "outfit_level": _enum(*tax.outfit_levels),
        "text_on_screen": _enum("none", "small", "large"),
        "risks": {"type": "ARRAY", "items": _enum(*RISKS)},
        # what a story from one donor relies on: hairstyle, clothes, light, phone
        "hairstyle": STRING,
        "outfit": STRING,
        "light_source": STRING,
        "phone": _enum(*PHONE),
        # frame risk signs the description did not catch
        "face_covered": _enum("no", "partly", "mostly"),
        "screen_recording": BOOLEAN,
        "faces_besides_her": BOOLEAN,
    }
    return {"type": "OBJECT", "properties": props, "required": list(props)}


# ── Boundaries ───────────────────────────────────────────────────────────────────────────────────────────────────


def bounds(cuts: list[float], duration: float, energy: np.ndarray, times: np.ndarray) -> list[tuple[float, float]]:
    """Shots by cuts; a long take — by windows, the boundary at the moment of least motion. energy — adjacent frame
    difference (len = frames − 1), times — timestamp of the second frame of each pair, s (analyze.frame_diffs)."""
    c = _cfg()
    lo, hi = c.split_s
    points = sorted({0.0, *(t for t in cuts if 0 < t < duration), float(duration)})
    times = np.asarray(times, dtype=float)
    out: list[tuple[float, float]] = []
    for a, b in zip(points, points[1:], strict=False):
        start = a
        while b - start > c.max_s:
            sel = np.flatnonzero((times >= start + lo) & (times <= min(start + hi, b - c.motion_min_s)))
            sel = sel[sel < len(energy)]
            cut = float(times[sel[int(np.argmin(energy[sel]))]]) if len(sel) else start + hi
            out.append((floor2(start), floor2(cut)))
            start = cut
        if b - start >= c.motion_min_s:
            out.append((floor2(start), floor2(b)))
    return [(a, b) for a, b in out if b - a >= c.motion_min_s]


def floor2(x: float) -> float:
    """Shot boundary rounded down to 0.01 s: the cut frame (timestamp ≥ boundary) does not get into the end of the
    shot, while rounding up would catch it."""
    return math.floor(x * 100 + 1e-6) / 100


# ── Picking videos ───────────────────────────────────────────────────────────────────────────────────────────────


def adult_woman(ex: Exemplar) -> bool:
    sem = ex.sem()
    return sem.get("gender") in ("female", "mixed") and sem.get("age_group") in ("young_adult", "adult")


def todo(s: Session, limit: int) -> list[int]:
    """Videos to cut: videos with cuts first."""
    rows = s.scalars(
        select(Exemplar)
        .where(Exemplar.status == "in_library", Exemplar.kind == "video", ~Exemplar.tech.has_key("shots_at"))
        .order_by(Exemplar.id)
    )
    ready = [e for e in rows if adult_woman(e) and (e.files or {}).get("video") and Path(e.files["video"]).is_file()]
    ready.sort(key=lambda e: -((e.tech or {}).get("cuts_total") or 0))
    return [e.id for e in ready[:limit]]


# ── Shot ─────────────────────────────────────────────────────────────────────────────────────────────────────────


def folder(ex: Exemplar) -> Path:
    d = settings().storage_dir / "shots" / str(ex.id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def cut_file(src: Path, t0: float, t1: float, out: Path) -> Path:
    """A shot in the source resolution without sound: the frame for the face swap is taken from it — compression and
    downscaling spoil the skin."""
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t0:.2f}", "-to", f"{t1:.2f}", "-i", str(src),
        "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", str(out),
    ]  # fmt: skip
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    return out


def preselect(t: dict[str, Any]) -> list[str]:
    """A free local filter — before the Gemini description."""
    c = _cfg()
    why = []
    if t.get("people_mode") != 1 or (t.get("people_max") or 0) > 1:
        why.append("people")
    if (t.get("face_frames_share") or 0) < c.face_share_min:
        why.append("face")
    jerk = t.get("camera_jerk")
    if jerk is not None and jerk > c.jerk_max:
        why.append("shaky")
    if t.get("rotation"):
        why.append("rotated")
    if t.get("cuts") or t.get("jump_cut_times"):  # second check: a cut inside the shot
        why.append("cut_inside")
    return why


def producible(t: dict[str, Any], sem: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Shot fitness for shot recipes. shot_video — the needs of the video generator card, length — shot limits."""
    c = _cfg()
    wan = knowledge().tools["wan_soft"].needs
    video, photo = [], []
    # face: not smaller than the face swap needs and not larger than face_max — on an extreme close-up with a cropped
    # face the face swap paints the skin as a mosaic
    face = t.get("face_height_median") or 0
    lo = knowledge().tools["krea_swap"].needs.get("face_height_min", 0)
    if not lo <= face <= getattr(c, "face_max", 1):
        video.append("face_size")
        photo.append("face_size")
    if sem.get("people") != 1 or sem.get("age_group") not in ("young_adult", "adult"):
        video.append("people")
        photo.append("people")
    if sem.get("turns_away"):
        video.append("turns_away")
        photo.append("turns_away")
    # the face is covered most of the shot, a screen recording, other faces (posters, screens) — not for the models
    for key, bad in (("face_covered", "mostly"), ("screen_recording", True), ("faces_besides_her", True)):
        if sem.get(key) == bad:
            video.append(key)
            photo.append(key)
    if {"nudity", "sexual"} & set(sem.get("risks") or []):  # ethics: no nudity and no sexual scenes
        video.append("nudity")
        photo.append("nudity")
    if sem.get("object_in_hands") and wan.get("object_in_hands") is False:
        video.append("object_in_hands")
    jerk = t.get("camera_jerk")
    if jerk is not None and jerk > wan.get("camera_jerk_max", 1):
        video.append("shaky")
    if not c.motion_min_s <= (t.get("duration") or 0) <= c.max_s + 0.5:
        video.append("duration")
    return {"shot_video": {"ok": not video, "why": video}, "shot_photo": {"ok": not photo, "why": photo}}


def describe(s: Session, shot: Shot, frames: list[np.ndarray], transport: httpx.BaseTransport | None = None) -> dict:
    model = knowledge().settings.gemini["researcher"]["lite_model"]
    prompt = knowledge().prompt("shot_describe").format(actions=", ".join(knowledge().taxonomy.action_types))
    parts = [{"text": prompt}]
    for f in frames:
        ok, buf = cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if ok:
            parts.append(gemini.image_part(buf.tobytes(), max_side=768))
    data, cost, usage = gemini.json_call(MODULE, model, parts, schema(), transport=transport)
    tokens = sum(usage.get(k, 0) for k in ("promptTokenCount", "candidatesTokenCount", "thoughtsTokenCount"))
    costs.record(
        s,
        MODULE,
        "gemini",
        cost,
        tokens,
        "tokens",
        exemplar_id=shot.exemplar_id,
        meta={"stage": "shot", "model": model},
    )
    return data


def sentence(sem: dict[str, Any]) -> str:
    """Text for the vector: action, place, framing, light — what a script asks of a donor."""
    return (
        f"{sem.get('action', '')}. {sem.get('place', '')}, {sem.get('framing', '')} shot, {sem.get('light', '')} light"
    )


def make_shot(
    s: Session, ex: Exemplar, src: Path, t0: float, t1: float, transport: httpx.BaseTransport | None = None
) -> str:
    """One shot: file, features, pre-filter, description, vectors, fitness."""
    if s.scalar(select(Shot.id).where(Shot.exemplar_id == ex.id, Shot.t0 == t0)):
        return "exists"  # re-cutting does not touch ready shots; a shot with a cut inside is marked — see check_cuts
    shot = status.created(s, Shot(exemplar_id=ex.id, t0=t0, t1=t1), MODULE)
    path = cut_file(src, t0, t1, folder(ex) / f"{int(t0 * 100):06d}.mp4")
    shot.file = str(path)
    tech = analyze.analyze(path)
    tech = {k: v for k, v in tech.items() if k not in ("boxes",)}
    tech["jump_cut_times"] = analyze.jump_cuts(path)  # second check — on the shot itself
    shot.tech = tech
    if why := preselect(tech):
        shot.producibility = {"pc": {"ok": False, "why": why}}
        status.move(s, shot, "unusable", MODULE, ", ".join(why))
        return "unusable"
    frames = analyze.frames_at(path, [0.1, 0.5, 0.9])
    sem = describe(s, shot, frames, transport)
    shot.semantics = sem
    status.move(s, shot, "described", MODULE)
    if (
        sem.get("age_group") in ("child", "teen")
        or sem.get("risks")
        and any("minor" in r.lower() for r in sem["risks"])
    ):
        shot.producibility = {"safety": {"ok": False, "why": ["minor"]}}
        status.move(s, shot, "unusable", MODULE, "teen or child")
        return "unusable"
    vectors.save(s, EmbText, ("shot", shot.id), "action", vectors.text_model(), vectors.embed_texts([sentence(sem)])[0])
    if frames:
        mid = path.with_suffix(".jpg")
        cv2.imwrite(str(mid), frames[len(frames) // 2], [cv2.IMWRITE_JPEG_QUALITY, 90])
        vectors.save(s, EmbVisual, ("shot", shot.id), "frame", vectors.visual_model(), vectors.embed_images([mid])[0])
    shot.producibility = producible(tech, sem)
    ok = any(v["ok"] for v in shot.producibility.values())
    status.move(s, shot, "ready" if ok else "unusable", MODULE, None if ok else "fits no shot recipe")
    return "ready" if ok else "unusable"


def slice_one(s: Session, ex: Exemplar, at: datetime, transport: httpx.BaseTransport | None = None) -> Counter:
    """Video → shots. Jump cuts and motion strength come from the adjacent frame difference."""
    src = Path(ex.files["video"])
    t = ex.tech or {}
    a = knowledge().settings.researcher.analysis["jump_cut"]
    energy, times = analyze.frame_diffs(src)
    jumps = analyze.jump_cut_times(energy, times, a["ratio"], a["isolation"], a["floor"])
    duration = t.get("duration") or (float(times[-1]) if len(times) else 0.0)
    cuts = analyze.refine_cuts(t.get("cut_times") or [], energy, times)
    spans = bounds([*cuts, *jumps], duration, energy, times)
    out: Counter = Counter()
    for t0, t1 in spans:
        out[make_shot(s, ex, src, t0, t1, transport)] += 1
    ex.tech = {**t, "jump_cut_times": jumps, "shots_at": at.isoformat(), "shots": dict(out)}
    return out


# ── Re-description ───────────────────────────────────────────────────────────────────────────────────────────────


NEW_FIELDS = ("phone", "face_covered")  # a shot was described by an older schema if one of these is missing


def stale(s: Session, limit: int | None = None) -> list[int]:
    """Ready shots described by an older schema: they lack the phone and risk fields."""
    rows = s.scalars(select(Shot).where(Shot.status == "ready").order_by(Shot.id))
    ids = [x.id for x in rows if any(k not in (x.semantics or {}) for k in NEW_FIELDS)]
    return ids[:limit] if limit else ids


def redescribe(
    s: Session, ids: list[int] | None = None, limit: int | None = None, transport: httpx.BaseTransport | None = None
) -> Counter:
    """Describe ready shots again by the current schema: hairstyle, clothes, light, phone and risk signs. The action
    vector is recomputed, fitness too; a shot that became unfit goes to unusable with a reason. The Researcher's daily
    Gemini limit applies, as for the analysis."""
    from researcher import semantics

    out: Counter = Counter()
    for shot_id in ids or stale(s, limit):
        if not semantics.within_limit(s):
            out["limit"] += 1
            break
        shot = s.get(Shot, shot_id)
        if shot is None or shot.status != "ready" or not shot.file or not Path(shot.file).is_file():
            out["skipped"] += 1
            continue
        frames = analyze.frames_at(Path(shot.file), [0.1, 0.5, 0.9])
        sem = describe(s, shot, frames, transport)
        shot.semantics = {**(shot.semantics or {}), **sem}
        if sem.get("age_group") in ("child", "teen") or "minor" in (sem.get("risks") or []):
            shot.producibility = {"safety": {"ok": False, "why": ["minor"]}}
            status.move(s, shot, "unusable", MODULE, "teen or child (re-description)")
            out["unusable"] += 1
            s.commit()
            continue
        vec = vectors.embed_texts([sentence(sem)])[0]
        vectors.save(s, EmbText, ("shot", shot.id), "action", vectors.text_model(), vec)
        shot.producibility = producible(shot.tech or {}, shot.semantics)
        if any(v["ok"] for v in shot.producibility.values()):
            out["ready"] += 1
        else:
            why = sorted({w for v in shot.producibility.values() for w in v["why"]})
            status.move(s, shot, "unusable", MODULE, "re-description: " + ", ".join(why))
            out["unusable"] += 1
        s.commit()
    return out


# ── Library check ────────────────────────────────────────────────────────────────────────────────────────────────


def check_cuts(s: Session, apply: bool = False, ids: list[int] | None = None) -> dict[str, Any]:
    """A second local check of ready shots, free: a jump cut or a shot change inside a shot. apply — such shots leave
    the donors (unusable, reason cut_inside). Re-cutting the video will not bring them back: a ready shot with the
    same start is not recreated."""
    q = select(Shot).where(Shot.status == "ready")
    if ids:
        q = q.where(Shot.id.in_(ids))
    found, checked, missing = [], 0, 0
    for shot in s.scalars(q.order_by(Shot.id)):
        path = Path(shot.file or "")
        if not path.is_file():
            missing += 1
            continue
        checked += 1
        jumps = analyze.jump_cuts(path)
        hist = (shot.tech or {}).get("cut_times") or []
        if not jumps and not hist:
            continue
        found.append({"shot": shot.id, "exemplar": shot.exemplar_id, "jumps": jumps, "cuts": hist})
        if apply:
            shot.tech = {**(shot.tech or {}), "jump_cut_times": jumps}
            shot.producibility = {**(shot.producibility or {}), "pc": {"ok": False, "why": ["cut_inside"]}}
            where = ", ".join(f"{x:.2f} s" for x in sorted([*jumps, *hist]))
            status.move(s, shot, "unusable", MODULE, f"cut inside the shot: {where}")
    return {"checked": checked, "missing": missing, "with_cut": len(found), "applied": apply, "shots": found}

"""The best frame of a video for the frame workflow: a face looking at the camera, as much of the body in the frame
as possible, sharpness.

- YuNet: the face (fast, finds small faces). Two comparable faces — the frame is skipped (a second person).
- MediaPipe FaceLandmarker on a crop around the face: head turn, gaze, open eyes.
- MediaPipe PoseLandmarker: which body parts are visible (shoulders, elbows, wrists, hips, knees, ankles), hands above
  the shoulders. The frame for Wan Animate must show all of the body that appears in the video, otherwise Wan draws
  the legs and arms by itself. Coverage = the share of body parts seen anywhere in the video that are visible in this
  frame; plus the figure size in the frame.
- Sharpness (variance of the Laplacian): frames blurrier than the median among frames with a face are not taken
  (SHARP_GATE).
"""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks.python import BaseOptions, vision

from core.settings import ROOT

MODELS = ROOT / "models"
FACE_MODEL = MODELS / "face_detection_yunet_2023mar.onnx"
FACE_LANDMARKER_MODEL = MODELS / "face_landmarker.task"  # storage.googleapis.com/mediapipe-models/face_landmarker/
POSE_MODEL = MODELS / "pose_landmarker_full.task"

MAX_SAMPLES = 150  # at most this many frames are analysed
ANALYSIS_WIDTH = 480  # width for YuNet, pose and sharpness
FACE_CROP_MARGIN = 0.8  # margin around the face for the FaceLandmarker crop (share of size)
MIN_FACE_HEIGHT = 0.05  # a face smaller than this share of the frame height cannot carry a likeness
SECOND_FACE = 0.3  # a second confident face bigger than this share of the main one — two people
HANDS_UP_PENALTY = 0.15  # penalty for hands above the shoulders (gestures at the face)
SHARP_GATE = 0.5  # frames with a face below this sharpness rank are not taken
# Criteria weights (sum = 1): the body matters most for Wan — coverage 0.30 and figure size 0.10
W_GAZE, W_HEAD, W_EYES, W_BODY, W_SIZE, W_SHARP = 0.25, 0.15, 0.10, 0.30, 0.10, 0.10
PARTS = {
    "shoulders": (11, 12),
    "elbows": (13, 14),
    "hands": (15, 16),
    "hips": (23, 24),
    "knees": (25, 26),
    "ankles": (27, 28),
}
PART_W = {"shoulders": 0.2, "elbows": 0.15, "hands": 0.15, "hips": 0.2, "knees": 0.15, "ankles": 0.15}
SEEN = 0.5  # a body part "is in the video" if it is seen with this confidence in at least one frame


def _clip01(x: float) -> float:
    return float(min(max(x, 0.0), 1.0))


@contextmanager
def _quiet_native_stderr() -> Iterator[None]:
    """MediaPipe (LiteRT) writes dozens of service lines to stderr from C++ when models load and close — silence
    them."""
    try:
        fd = sys.stderr.fileno()
    except AttributeError, OSError, ValueError:
        yield
        return
    sys.stderr.flush()
    saved = os.dup(fd)
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, fd)
    try:
        yield
    finally:
        os.dup2(saved, fd)
        os.close(null)
        os.close(saved)


def _mp_image(bgr: np.ndarray) -> mp.Image:
    return mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)))


def _face_metrics(face_lm: vision.FaceLandmarker, frame: np.ndarray, box: np.ndarray) -> dict[str, float] | None:
    """Head turn and gaze from a crop around the face; None if no face mesh is found."""
    x, y, w, h = box
    m = FACE_CROP_MARGIN * max(w, h)
    x0, y0 = int(max(0, x - m)), int(max(0, y - m))
    x1, y1 = int(min(frame.shape[1], x + w + m)), int(min(frame.shape[0], y + h + m))
    crop = frame[y0:y1, x0:x1]
    if crop.size == 0:
        return None
    if crop.shape[1] < 256:  # a small face is upscaled, otherwise the mesh is not built
        crop = cv2.resize(crop, (256, int(crop.shape[0] * 256 / crop.shape[1])))
    res = face_lm.detect(_mp_image(crop))
    if not res.face_landmarks:
        return None
    rot = np.array(res.facial_transformation_matrixes[0])[:3, :3]
    yaw = np.degrees(np.arctan2(-rot[2, 0], np.hypot(rot[2, 1], rot[2, 2])))
    pitch = np.degrees(np.arctan2(rot[2, 1], rot[2, 2]))
    b = {c.category_name: c.score for c in res.face_blendshapes[0]}

    def avg(a: str, c: str) -> float:
        return (b[a] + b[c]) / 2

    return {
        "yaw": float(abs(yaw)),
        "pitch": float(pitch),
        "down": avg("eyeLookDownLeft", "eyeLookDownRight"),
        "up": avg("eyeLookUpLeft", "eyeLookUpRight"),
        "side": max(avg("eyeLookOutLeft", "eyeLookInRight"), avg("eyeLookInLeft", "eyeLookOutRight")),
        "closed": max(avg("eyeBlinkLeft", "eyeBlinkRight"), avg("eyeSquintLeft", "eyeSquintRight") - 0.15),
    }


def body_parts(pose: vision.PoseLandmarker, small: np.ndarray) -> dict[str, Any]:
    """Visibility of body parts in the frame (0..1, out of frame — 0), hands above the shoulders, figure area (share of
    the frame)."""
    res = pose.detect(_mp_image(small))
    if not res.pose_landmarks:
        return {"parts": dict.fromkeys(PARTS, 0.0), "hands_up": False, "area": 0.0}
    lm = res.pose_landmarks[0]
    shoulder_y = min(lm[11].y, lm[12].y)
    # a wrist or index finger above the shoulders — a gesture at the face, not a neutral pose
    hands_up = any(lm[i].visibility > 0.5 and lm[i].y < shoulder_y for i in (15, 16, 19, 20))

    def vis(i: int) -> float:
        return lm[i].visibility if 0 <= lm[i].x <= 1 and 0 <= lm[i].y <= 1 else 0.0

    pts = np.array([(p.x, p.y) for p in lm if p.visibility > 0.5]).clip(0, 1)
    area = float((pts[:, 0].max() - pts[:, 0].min()) * (pts[:, 1].max() - pts[:, 1].min())) if len(pts) > 2 else 0.0
    return {
        "parts": {k: float(np.mean([vis(i) for i in ids])) for k, ids in PARTS.items()},
        "hands_up": hands_up,
        "area": area,
    }


def coverage(parts: dict[str, float], seen: dict[str, float]) -> float:
    """The weighted share of body parts that appear in the video and are visible in this frame. Legs never seen in
    the video are not penalised."""
    keys = [k for k in PARTS if seen.get(k, 0) >= SEEN]
    if not keys:
        return 0.0
    return float(sum(PART_W[k] * parts.get(k, 0.0) for k in keys) / sum(PART_W[k] for k in keys))


def score_bodies(rows: list[dict[str, Any]]) -> None:
    """Score frames with a face after the pass over the video: body coverage relative to the whole video and figure
    size relative to the biggest frame."""
    faced = [r for r in rows if "parts" in r]
    if not faced:
        return
    seen = {k: max(r["parts"][k] for r in faced) for k in PARTS}
    amax = max(r["area"] for r in faced) or 1.0
    for r in faced:
        r["body"] = coverage(r["parts"], seen)
        r["size"] = r["area"] / amax
        r["score"] = (
            W_GAZE * r["gaze"]
            + W_HEAD * r["head"]
            + W_EYES * r["eyes"]
            + W_BODY * r["body"]
            + W_SIZE * r["size"]
            - (HANDS_UP_PENALTY if r["hands_up"] else 0.0)
        )


def pose_score(f: dict[str, float]) -> tuple[float, float, float]:
    """(gaze, head, eyes) 0..1. Thresholds calibrated on real donor frames."""
    gaze = 1 - _clip01(max(f["side"] - 0.3, f["down"] - 0.25, f["up"] - 0.25, 0) / 0.3)
    # pitch is ~10° for a frontal face (model bias); deviation either way is bad
    head = 1 - _clip01(f["yaw"] / 25) * 0.6 - _clip01(abs(f["pitch"] - 10) / 20) * 0.4
    eyes = 1 - _clip01((f["closed"] - 0.2) / 0.35)
    return gaze, head, eyes


def _main_face(faces: np.ndarray | None, height: int) -> np.ndarray | None:
    """The biggest face, if it is not smaller than MIN_FACE_HEIGHT and there is no second comparable face."""
    if faces is None or not len(faces):
        return None
    faces = sorted(faces, key=lambda f: f[2] * f[3], reverse=True)
    main = faces[0]
    if main[3] / height < MIN_FACE_HEIGHT:
        return None
    if len(faces) > 1 and faces[1][14] >= 0.8 and faces[1][2] * faces[1][3] > SECOND_FACE * main[2] * main[3]:
        return None
    return main


def totals(rows: list[dict[str, Any]]) -> None:
    """The total of every row (rows[i]["total"]): face and body score plus a sharpness-rank bonus. Frames with a face
    blurrier than SHARP_GATE get -1 (never chosen) if sharper frames exist. No faces — simply the sharpest."""
    rank = np.argsort(np.argsort([r["sharp"] for r in rows])) / max(len(rows) - 1, 1)
    for r, k in zip(rows, rank, strict=True):
        r["sharp_rank"] = float(k)
    faced = [r for r in rows if "gaze" in r]
    if not faced:
        for r in rows:
            r["total"] = r["sharp_rank"]
        return
    face_rank = np.argsort(np.argsort([r["sharp"] for r in faced])) / max(len(faced) - 1, 1)
    for r in rows:
        r["total"] = -1.0
    for r, k in zip(faced, face_rank, strict=True):
        r["total"] = r["score"] + W_SHARP * r["sharp_rank"] if k >= SHARP_GATE or len(faced) == 1 else -1.0


def read_frame(path: Path, index: int) -> np.ndarray:
    cap = cv2.VideoCapture(str(path))
    for _ in range(index):
        cap.grab()
    ok, frame = cap.read()
    cap.release()
    if not ok:
        raise ValueError(f"{path.name}: frame {index} cannot be read")
    return frame


def best_frame(path: Path) -> tuple[np.ndarray, dict[str, Any]]:
    """The best frame of a video in full resolution and its scores."""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ValueError(f"{path.name}: the video cannot be read")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, total // MAX_SAMPLES)
    rows: list[dict[str, Any]] = []
    yunet = None
    face_opts = vision.FaceLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(FACE_LANDMARKER_MODEL)),
        output_face_blendshapes=True,
        output_facial_transformation_matrixes=True,
        num_faces=1,
    )
    pose_opts = vision.PoseLandmarkerOptions(base_options=BaseOptions(model_asset_path=str(POSE_MODEL)), num_poses=1)
    with _quiet_native_stderr():
        face_lm = vision.FaceLandmarker.create_from_options(face_opts)
        pose = vision.PoseLandmarker.create_from_options(pose_opts)
    try:
        idx = 0
        while True:
            if idx % step:
                if not cap.grab():
                    break
                idx += 1
                continue
            ok, frame = cap.read()
            if not ok:
                break
            h, w = frame.shape[:2]
            scale = ANALYSIS_WIDTH / w
            small = cv2.resize(frame, (ANALYSIS_WIDTH, max(1, int(h * scale))))
            if yunet is None:
                yunet = cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (small.shape[1], small.shape[0]), 0.6)
            row: dict[str, Any] = {
                "idx": idx,
                "time_s": idx / fps,
                "sharp": float(cv2.Laplacian(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()),
            }
            _, faces = yunet.detect(small)
            face = _main_face(faces, small.shape[0])
            if face is not None:
                metrics = _face_metrics(face_lm, frame, face[:4] / scale)
                if metrics is not None:
                    row.update(zip(("gaze", "head", "eyes"), pose_score(metrics), strict=True))
                    row.update(body_parts(pose, small))
            rows.append(row)
            idx += 1
    finally:
        with _quiet_native_stderr():
            face_lm.close()
            pose.close()
    cap.release()
    if not rows:
        raise ValueError(f"{path.name}: no frame could be read")
    score_bodies(rows)
    totals(rows)
    best = max(rows, key=lambda r: r["total"])
    info = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in best.items() if k != "parts"}
    info["faced"] = sum("gaze" in r for r in rows)
    info["sampled"] = len(rows)
    return read_frame(path, best["idx"]), info


def save_png(path: Path, img: np.ndarray) -> None:
    """Via imencode: cv2.imwrite on Windows cannot write to non-ASCII paths."""
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise ValueError(f"cannot encode {path.name}")
    path.write_bytes(buf.tobytes())

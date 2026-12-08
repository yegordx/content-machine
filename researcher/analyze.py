"""Technical analysis of a video on the local machine: file properties, cuts, people, face, camera, sharpness, light,
tilt, motion. Thresholds — knowledge/settings.yaml, researcher.analysis.

Models live in models/: YuNet (faces), MediaPipe Pose (people), selfie_multiclass (body mask), face_landmarker.
"""

import json
import subprocess
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from core.knowledge import knowledge
from core.settings import ROOT
from researcher.errors import Unusable

MODELS = ROOT / "models"


def cfg() -> dict[str, Any]:
    return {"analysis": knowledge().settings.researcher.analysis}


WORK_WIDTH = 480


_TL = threading.local()


def per_thread(fn):
    """A detector instance per thread: OpenCV/MediaPipe detectors cannot be shared between threads, and with separate
    instances videos are analyzed in parallel."""

    def wrap():
        cache = _TL.__dict__.setdefault("detectors", {})
        if fn.__name__ not in cache:
            cache[fn.__name__] = fn()
        return cache[fn.__name__]

    wrap.__name__ = fn.__name__
    return wrap


def sampled(path: Path, n: int = 8) -> list[np.ndarray]:
    """n evenly spaced frames in full resolution. The video is read once per thread: face likeness, light and tilt
    take frames from here instead of opening the file again."""
    key = (str(path), n)
    if getattr(_TL, "sample_key", None) != key:
        cap = cv2.VideoCapture(str(path))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
        frames = []
        for i in range(n):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (i + 0.5) / n))
            ok, f = cap.read()
            if ok:
                frames.append(f)
        cap.release()
        _TL.sample_key, _TL.sample_frames = key, frames
    return _TL.sample_frames


def probe(path: Path) -> dict[str, Any]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise Unusable("the file cannot be read (broken or empty)")
    data = json.loads(out.stdout)
    v = next((s for s in data.get("streams", []) if s["codec_type"] == "video"), None)
    if v is None:
        raise Unusable("no video track — audio only (an image slideshow)")
    num, den = (v.get("avg_frame_rate") or "0/1").split("/")
    rotation = abs(int((v.get("tags") or {}).get("rotate", 0)))
    w, h = int(v["width"]), int(v["height"])
    if rotation in (90, 270):
        w, h = h, w
    return {
        "width": w,
        "height": h,
        "fps": round(int(num) / max(int(den), 1), 2),
        "duration": float(data["format"].get("duration", 0)),
        "bitrate_kbps": round(int(data["format"].get("bit_rate", 0)) / 1000),
        "has_audio": any(s["codec_type"] == "audio" for s in data["streams"]),
    }


def _read(path: Path, fps: float) -> tuple[list[np.ndarray], list[float], float]:
    """Frames at roughly `fps` (every n-th), downscaled to WORK_WIDTH, their timestamps, s, and the mean sampling rate.
    Time comes only from frame timestamps: with a variable frame rate, the frame number divided by the rate drifts from
    the real time by up to 0.8 s."""
    cap = cv2.VideoCapture(str(path))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30
    step = max(int(round(src_fps / fps)), 1)
    frames, times, i = [], [], 0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if i % step == 0:
            ok, f = cap.retrieve()
            if ok:
                h, w = f.shape[:2]
                frames.append(cv2.resize(f, (WORK_WIDTH, round(h * WORK_WIDTH / w)), interpolation=cv2.INTER_AREA))
                times.append(frame_time(cap, i, src_fps))
        i += 1
    cap.release()
    return frames, times, src_fps / step


def frame_time(cap: cv2.VideoCapture, i: int, fps: float) -> float:
    """Timestamp of the frame just taken, s; no timestamp — number ÷ rate."""
    ms = cap.get(cv2.CAP_PROP_POS_MSEC)
    return ms / 1000 if ms > 0 or i == 0 else i / fps


def read_frames(path: Path, fps: float) -> tuple[list[np.ndarray], float]:
    """Frames at the given rate, downscaled to WORK_WIDTH, and the mean sampling rate."""
    frames, _, real = _read(path, fps)
    return frames, real


def read_frames_t(path: Path, fps: float) -> tuple[list[np.ndarray], list[float]]:
    """Frames at the given rate and their timestamps, s — for everything that cuts the video by time."""
    frames, times, _ = _read(path, fps)
    return frames, times


def count_cuts(frames: list[np.ndarray], threshold: float) -> list[int]:
    """Indices of frames where the picture changes sharply (an edit cut)."""
    cuts, prev = [], None
    for i, f in enumerate(frames):
        hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
        cv2.normalize(hist, hist)
        if prev is not None and cv2.compareHist(prev, hist, cv2.HISTCMP_CORREL) < threshold:
            cuts.append(i)
        prev = hist
    return cuts


def background_mask(shape: tuple[int, ...], boxes: list[tuple[float, float, float, float]]) -> np.ndarray:
    """Background mask: the whole frame except the people boxes (expanded by 15%)."""
    h, w = shape[:2]
    mask = np.full((h, w), 255, np.uint8)
    for x0, y0, x1, y1 in boxes:
        dx, dy = (x1 - x0) * 0.15, (y1 - y0) * 0.15
        cv2.rectangle(mask, (int((x0 - dx) * w), int((y0 - dy) * h)), (int((x1 + dx) * w), int((y1 + dy) * h)), 0, -1)
    return mask


MOTION_FPS = 8.0  # hand shake is faster than 4 frames per second — measured more often than cuts


MOTION_VERSION = 2  # 2 — dense flow on the background: feature points on a wall were noisy when a face fills the frame


def jerk_of(steps: list[tuple[float, float]], fps: float) -> dict[str, float] | None:
    """Camera motion by background shifts between adjacent frames (shares of width): speed — smooth motion (the video
    model carries it), jerks — how sharply the motion changes from frame to frame (hand shake). Shifts are smoothed over
    three frames: a single measurement error is not shake."""
    v = np.array(steps, dtype=float)
    if len(v) < 6:
        return None
    speed = float(np.median(np.hypot(v[:, 0], v[:, 1])) * fps)
    smooth = np.stack(
        [np.convolve(np.pad(v[:, i], 1, mode="edge"), np.ones(3) / 3, mode="valid") for i in range(2)], axis=1
    )
    jerk = float(np.median(np.hypot(*np.diff(smooth, axis=0).T)) * fps)
    return {"camera_speed": round(speed, 4), "camera_jerk": round(jerk, 4), "camera_motion_v": MOTION_VERSION}


@per_thread
def _dense_flow() -> cv2.DISOpticalFlow:
    return cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)


def camera_motion(path: Path, boxes_per_sec: list[list[tuple[float, float, float, float]]]) -> dict[str, float] | None:
    """Camera jerks and speed at 8 frames per second: dense optical flow, median over background pixels (people are cut
    out by the boxes of the nearest second). Robust to a plain wall and to a face filling almost the whole frame
    (a point-based measurement gave 0.33 instead of 0.09 on such a video)."""
    frames, real = read_frames(path, MOTION_FPS)
    per = max(int(round(real)), 1)
    flow = _dense_flow()
    steps = []
    for k, (a, b) in enumerate(zip(frames, frames[1:], strict=False)):
        bx = boxes_per_sec[min(k // per, len(boxes_per_sec) - 1)] if boxes_per_sec else []
        ga, gb = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
        mask = background_mask(ga.shape, bx) > 0
        if mask.mean() < 0.03:  # almost no background — the step cannot be measured
            continue
        f = flow.calc(ga, gb, None)
        w = ga.shape[1]
        steps.append((float(np.median(f[..., 0][mask])) / w, float(np.median(f[..., 1][mask])) / w))
    return jerk_of(steps, real or MOTION_FPS)


def camera_shift(frames: list[np.ndarray], boxes: list[list[tuple[float, float, float, float]]]) -> float | None:
    """Median background shift between adjacent frames (share of width). None — nothing in the background to track."""
    shifts = camera_shifts(frames, boxes)
    return float(np.median(shifts)) if shifts else None


def camera_shifts(frames: list[np.ndarray], boxes: list[list[tuple[float, float, float, float]]]) -> list[float]:
    """Background shift between every pair of adjacent frames (share of width).

    Background points (without people) are tracked by optical flow; the dominant motion comes from them (RANSAC).
    Works on plain walls with few details too. None — nothing in the background to track.
    """
    shifts = []
    for a, b, ba in zip(frames, frames[1:], boxes, strict=False):  # pairs of adjacent frames
        ga, gb = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
        pts = cv2.goodFeaturesToTrack(ga, 300, 0.005, 7, mask=background_mask(ga.shape, ba))
        if pts is None or len(pts) < 8:
            continue
        nxt, st, _ = cv2.calcOpticalFlowPyrLK(ga, gb, pts, None, winSize=(31, 31), maxLevel=4)
        ok = st.ravel() == 1
        if ok.sum() < 8:
            continue
        m, _ = cv2.estimateAffinePartial2D(pts[ok], nxt[ok], method=cv2.RANSAC, ransacReprojThreshold=2)
        if m is None:
            continue
        zoom = abs(float(np.hypot(m[0, 0], m[1, 0])) - 1) * ga.shape[1]
        shifts.append((float(np.hypot(m[0, 2], m[1, 2])) + zoom) / ga.shape[1])
    return shifts


@per_thread
def _face_detector() -> cv2.FaceDetectorYN:
    return cv2.FaceDetectorYN.create(str(MODELS / "face_detection_yunet_2023mar.onnx"), "", (320, 320), 0.7)


@per_thread
def _pose_detector():
    from mediapipe.tasks.python import BaseOptions, vision

    det = vision.PoseLandmarker.create_from_options(
        vision.PoseLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(MODELS / "pose_landmarker_full.task")),
            num_poses=3,
            min_pose_detection_confidence=0.6,
        )
    )
    return det


def people_and_faces(frames: list[np.ndarray]) -> dict[str, Any]:
    import mediapipe as mp

    det, pose = _face_detector(), _pose_detector()
    people, face_h, boxes = [], [], []
    for f in frames:
        h, w = f.shape[:2]
        det.setInputSize((w, h))
        _, faces = det.detect(f)
        face_h.append(max((float(x[3]) / h for x in faces), default=0.0) if faces is not None else 0.0)
        rgb = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(f, cv2.COLOR_BGR2RGB))
        poses = pose.detect(rgb).pose_landmarks
        people.append(len(poses))
        boxes.append(
            [(min(p.x for p in lm), min(p.y for p in lm), max(p.x for p in lm), max(p.y for p in lm)) for lm in poses]
        )
    return {
        "boxes": boxes,
        "people_max": max(people, default=0),
        "people_mode": int(np.bincount(people).argmax()) if people else 0,
        "face_height_median": round(float(np.median(face_h)), 3) if face_h else 0.0,
        # the face in the best frames: the recipe takes the frame with the largest face, not an average one
        "face_height_p90": round(float(np.percentile(face_h, 90)), 3) if face_h else 0.0,
        "face_frames_share": round(float(np.mean([x >= cfg()["analysis"]["min_face_height"] for x in face_h])), 2)
        if face_h
        else 0.0,
    }


def sharpness(frames: list[np.ndarray]) -> float:
    vals = [cv2.Laplacian(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var() for f in frames]
    return round(float(np.median(vals)), 1) if vals else 0.0


TURNS = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def _faces_in(frames: list[np.ndarray]) -> int:
    det = _face_detector()
    n = 0
    for f in frames:
        h, w = f.shape[:2]
        det.setInputSize((w, h))
        _, faces = det.detect(f)
        n += faces is not None and len(faces) > 0
    return n


def rotation(frames: list[np.ndarray], sample: int = 8) -> int:
    """The video is shot sideways or upside down: faces are found only in rotated frames.
    0 — the video is upright or there are no faces in any rotation."""
    if not frames:
        return 0
    sub = frames[:: max(len(frames) // sample, 1)][:sample]
    base = _faces_in(sub)
    best, deg = base, 0
    for d, code in TURNS.items():
        n = _faces_in([cv2.rotate(f, code) for f in sub])
        if n > best:
            best, deg = n, d
    return deg if deg and best >= max(2 * base, len(sub) // 2) else 0


def analyze(path: Path) -> dict[str, Any]:
    a = cfg()["analysis"]
    info = probe(path)
    frames, times, real_fps = _read(path, a["sample_fps"])
    per_sec = frames[:: max(int(round(real_fps)), 1)]
    cuts = count_cuts(frames, a["cut_threshold"])
    pf = people_and_faces(per_sec)
    turned = 0
    if pf["face_frames_share"] < a["face_frames_share"] and (turned := rotation(per_sec)):
        per_sec = [cv2.rotate(f, TURNS[turned]) for f in per_sec]  # faces and camera are measured upright
        pf = people_and_faces(per_sec)
    boxes = pf.pop("boxes")
    shifts = camera_shifts(per_sec, boxes)
    motion = None if turned else camera_motion(path, boxes)  # a rotated video is unfit anyway
    shift = float(np.median(shifts)) if shifts else None
    return {
        **info,
        **pf,
        "cuts": len(cuts),
        "cut_times": [round(times[i], 1) for i in cuts],
        "camera_shift": round(shift, 4) if shift is not None else None,
        # share of seconds when the camera moved noticeably: catches frequent small jerks that do not change the median
        "camera_moving_share": round(float(np.mean([x > a["camera_move_step"] for x in shifts])), 2)
        if shifts
        else None,
        "camera_p90": round(float(np.percentile(shifts, 90)), 4) if shifts else None,
        "camera_static": shift is not None and shift <= a["static_max_shift"],
        "sharpness": sharpness(per_sec),
        "face_visible": pf["face_frames_share"] >= a["face_frames_share"],
        "rotation": turned,
        **(motion or {}),
    }


def frame_diffs(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """Mean brightness difference of adjacent frames at the full rate (a 144×256 grey frame) and the timestamp of the
    second frame of each pair, s: transition k is between frames k and k + 1, a cut on it is at the moment of frame k +
    1."""
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    prev, out, times, i = None, [], [], 0
    while True:
        ok, f = cap.read()
        if not ok:
            break
        g = cv2.cvtColor(cv2.resize(f, (144, 256), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY).astype(np.int16)
        if prev is not None:
            out.append(float(np.mean(np.abs(g - prev))))
            times.append(frame_time(cap, i, fps))
        prev = g
        i += 1
    cap.release()
    return np.array(out), np.array(times)


DUP_FRAME = 0.2  # a smaller difference — a repeated frame (15 fps posted as 30, slow motion): not a transition


def jump_cut_times(d: np.ndarray, times: np.ndarray, ratio: float, isolation: float, floor: float) -> list[float]:
    """Jump cuts by the difference of adjacent frames: a single spike ≥ ratio × the median of a ±15 transition window,
    ≥ isolation × both neighbours and not below floor. Fast motion gives high differences in a row, not a single one.
    Repeated frames are dropped first: in a video with doubled frames every real difference sits between two zeros and
    looked like a "single spike" — cuts "every other frame"."""
    idx = np.flatnonzero(np.asarray(d) >= DUP_FRAME)
    v = np.asarray(d)[idx]
    out = []
    for j in range(1, len(v) - 1):
        local = float(np.median(np.r_[v[max(0, j - 15) : j], v[j + 1 : j + 16]]))
        if v[j] >= floor and v[j] >= ratio * max(local, 0.5) and v[j] >= isolation * max(v[j - 1], v[j + 1], 0.5):
            out.append(round(float(times[idx[j]]), 2))
    return out


def refine_cuts(
    cuts: list[float], energy: np.ndarray, times: np.ndarray, before: float = 0.35, after: float = 0.1
) -> list[float]:
    """A shot change found by histogram on a 4 fps sample is written with 0.1 s precision: the real transition may be
    up to a quarter of a second earlier. The exact moment is the sharpest full-rate transition in [t − before,
    t + after], if it stands out (≥ 8 and ≥ 2 window medians); otherwise unchanged. Without this a shot catches frames
    of the next shot. energy, times — from frame_diffs."""
    times = np.asarray(times, dtype=float)
    out = []
    for c in cuts:
        sel = np.flatnonzero((times >= c - before) & (times <= c + after))
        sel = sel[sel < len(energy)]
        j = sel[int(np.argmax(energy[sel]))] if len(sel) else None
        sharp = j is not None and energy[j] >= max(8.0, 2 * float(np.median(energy[sel])))
        out.append(round(float(times[j]), 3) if sharp else float(c))
    return out


def jump_cuts(path: Path) -> list[float]:
    """Moments of jump cuts in the same room, s. The background does not change — adjacent histograms match at 0.99,
    count_cuts and Gemini do not see them; the frame difference at these moments is 25–67 times higher than usual.
    Checked: zero false positives on 59 dance videos."""
    c = cfg()["analysis"]["jump_cut"]
    d, times = frame_diffs(path)
    return jump_cut_times(d, times, c["ratio"], c["isolation"], c["floor"])


def keyframes(path: Path, n: int = 3) -> list[np.ndarray]:
    """n frames at 25/50/75% of the length — for dedup and previews."""
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    out = []
    for k in range(1, n + 1):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * k / (n + 1)))
        ok, f = cap.read()
        if ok:
            out.append(f)
    cap.release()
    return out


@per_thread
def _face_recognizer() -> cv2.FaceRecognizerSF:
    return cv2.FaceRecognizerSF.create(str(MODELS / "face_recognition_sface_2021dec.onnx"), "")


@lru_cache
def reference_face(path: str) -> np.ndarray | None:
    """Face embedding from the character's reference photo."""
    img = cv2.imread(path)
    return face_embedding(img) if img is not None else None


def face_embedding(img: np.ndarray) -> np.ndarray | None:
    """SFace embedding of the largest face in the frame (None — no face)."""
    det = _face_detector()
    h, w = img.shape[:2]
    det.setInputSize((w, h))
    _, faces = det.detect(img)
    if faces is None or not len(faces):
        return None
    face = max(faces, key=lambda x: x[2] * x[3])
    rec = _face_recognizer()
    return rec.feature(rec.alignCrop(img, face))


def face_similarity(path: Path, reference: Path, n: int = 8) -> dict[str, float] | None:
    """Likeness of the face in the video to the character's reference (SFace cosine) over n even frames: median and
    max."""
    ref = reference_face(str(reference))
    if ref is None:
        return None
    sims = []
    for frame in sampled(path, n):
        if (emb := face_embedding(frame)) is not None:
            sims.append(float(_face_recognizer().match(ref, emb, cv2.FaceRecognizerSF_FR_COSINE)))
    if not sims:
        return None
    return {"median": round(float(np.median(sims)), 3), "max": round(max(sims), 3), "frames": len(sims)}


def brightness(path: Path, n: int = 8) -> dict[str, float] | None:
    """Lighting over n frames: mean brightness of the frame and the face (L channel of Lab, 0–255) and the overexposed
    share.
    Median over frames. The face is the largest by YuNet; no face — face = None."""
    det, frame_l, face_l, clipped, face_clipped = _face_detector(), [], [], [], []
    for f in sampled(path, n):
        lum = cv2.cvtColor(f, cv2.COLOR_BGR2LAB)[:, :, 0]
        frame_l.append(float(lum.mean()))
        clipped.append(float((lum > 250).mean()))
        h, w = f.shape[:2]
        det.setInputSize((w, h))
        _, faces = det.detect(f)
        if faces is not None and len(faces):
            x, y, fw, fh = (int(max(v, 0)) for v in max(faces, key=lambda z: z[2] * z[3])[:4])
            box = lum[y : y + fh, x : x + fw]
            if box.size:
                face_l.append(float(box.mean()))
                face_clipped.append(float((box > 245).mean()))
    if not frame_l:
        return None
    return {
        "frame": round(float(np.median(frame_l)), 1),
        "face": round(float(np.median(face_l)), 1) if face_l else None,
        "clipped": round(float(np.median(clipped)), 3),
        "face_clipped": round(float(np.median(face_clipped)), 3) if face_clipped else None,
    }


ROTATIONS = [(0, None), (90, cv2.ROTATE_90_COUNTERCLOCKWISE), (180, cv2.ROTATE_180), (-90, cv2.ROTATE_90_CLOCKWISE)]


def face_roll(frame: np.ndarray) -> float | None:
    """Face tilt from the frame vertical, 0–180°. The face detector does not see a face lying on its side, so the frame
    is rotated by 0/90/180/270° and the rotation with the most confident face is taken; the eye tilt is added to it."""
    det, best = _face_detector(), None
    for rot, code in ROTATIONS:
        img = frame if code is None else cv2.rotate(frame, code)
        h, w = img.shape[:2]
        det.setInputSize((w, h))
        _, faces = det.detect(img)
        if faces is None or not len(faces):
            continue
        fc = max(faces, key=lambda z: z[2] * z[3])
        if best is None or fc[-1] > best[1][-1] + 0.05:  # prefer the original frame at equal confidence
            best = (rot, fc)
    if best is None:
        return None
    rot, fc = best
    (rx, ry), (lx, ly) = fc[4:6], fc[6:8]  # right and left eye
    eyes = float(np.degrees(np.arctan2(ly - ry, lx - rx)))
    return round(abs((rot + eyes + 180) % 360 - 180), 1)  # 0 — level, 90 — on the side, 180 — upside down


def tilt(path: Path, n: int = 8) -> dict[str, Any] | None:
    """Tilt of the person against the frame vertical, degrees (0 — upright, 90 — lying on the side, e.g. the phone was
    held rotated). By the torso (mid-hips → mid-shoulders, MediaPipe Pose) if shoulders and hips are visible;
    otherwise by the eye line (YuNet). Median over n frames."""
    import mediapipe as mp

    pose, angles, src = _pose_detector(), [], []
    for f in sampled(path, n):
        h, w = f.shape[:2]
        lms = pose.detect(
            mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(f, cv2.COLOR_BGR2RGB))
        ).pose_landmarks
        if lms:
            lm = lms[0]
            pts = [lm[k] for k in (11, 12, 23, 24)]
            if all((x.visibility or 0) > 0.5 for x in pts):
                sx, sy = (pts[0].x + pts[1].x) / 2 * w, (pts[0].y + pts[1].y) / 2 * h
                hx, hy = (pts[2].x + pts[3].x) / 2 * w, (pts[2].y + pts[3].y) / 2 * h
                angles.append(abs(float(np.degrees(np.arctan2(sx - hx, hy - sy)))))
                src.append("body")
                continue
        if (ang := face_roll(f)) is not None:
            angles.append(ang)
            src.append("eyes")
    if not angles:
        return None
    return {
        "deg": round(float(np.median(angles)), 1),
        "max": round(max(angles), 1),
        "by": max(set(src), key=src.count),
        "frames": len(angles),
    }


def motion(path: Path) -> float | None:
    """How much the frames differ: median of the mean brightness difference of adjacent frames (2 fps, 0–255).
    Near zero — a "picture video" (a still image posted as a video); live videos start at 7."""
    frames, _ = read_frames(path, 2)
    g = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32) for f in frames]
    d = [float(np.mean(np.abs(a - b))) for a, b in zip(g, g[1:], strict=False)]
    return round(float(np.median(d)), 2) if d else None


@per_thread
def _segmenter():
    from mediapipe.tasks.python import BaseOptions, vision

    return vision.ImageSegmenter.create_from_options(
        vision.ImageSegmenterOptions(
            base_options=BaseOptions(model_asset_path=str(MODELS / "selfie_segmenter.tflite")),
            output_category_mask=True,
        )
    )


def person_mask(frame: np.ndarray) -> np.ndarray:
    """Mask of the whole person with hair (MediaPipe Selfie Segmentation): 255 — person."""
    import mediapipe as mp

    res = _segmenter().segment(mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
    m = res.category_mask.numpy_view()
    m = (m > 0).astype(np.uint8) * 255 if m.mean() < 127 else (m == 0).astype(np.uint8) * 255  # the person class
    return cv2.dilate(m, np.ones((15, 15), np.uint8))


@per_thread
def _multiclass():
    from mediapipe.tasks.python import BaseOptions, vision

    return vision.ImageSegmenter.create_from_options(
        vision.ImageSegmenterOptions(
            base_options=BaseOptions(model_asset_path=str(MODELS / "selfie_multiclass_256x256.tflite")),
            output_confidence_masks=True,
            output_category_mask=False,
        )
    )


def body_mask(frame: np.ndarray) -> np.ndarray:
    """Person mask with almost no margin (Selfie Multiclass: everything that is not background — hair, skin, clothes),
    bool. The same as producer/light.person_mask(dilate=0), on which the blur threshold was calibrated."""
    import mediapipe as mp

    rgb = np.ascontiguousarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    background = _multiclass().segment(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)).confidence_masks[0]
    person = cv2.resize(1 - background.numpy_view().astype(np.float32), (frame.shape[1], frame.shape[0])) > 0.5
    return cv2.dilate(person.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))) > 0


def person_sharpness(path: Path, n: int = 8) -> float | None:
    """Sharpness of the person in the video: max over n frames of the high-frequency energy share (Laplacian variance /
    brightness variance) inside the person mask, frame 720 px wide. Independent of brightness and almost independent of
    framing — unlike frame sharpness. A blurry source gives a "fog" on the face after the face swap, so such videos are
    not used. max — one sharp frame is enough: the character frame is taken from the best one."""
    vals = []
    for frame in sampled(path, n):
        h, w = frame.shape[:2]
        im = cv2.resize(frame, (720, round(h * 720 / w)), interpolation=cv2.INTER_AREA)
        m = body_mask(im)
        if m.sum() < 2000:
            continue
        g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype(np.float32)
        lap = cv2.Laplacian(g, cv2.CV_32F)
        vals.append(float(lap[m].var() / (g[m].var() + 1e-6)))
    return round(max(vals), 4) if vals else None


def camera_motion_seg(path: Path, fps: float = 2.0) -> dict[str, Any] | None:
    """Camera motion on the background without the person (segmentation mask with hair — more precise than pose boxes
    on close-ups). Shift between adjacent frames (share of width); background under 8% of the frame — not measurable."""
    frames, _ = read_frames(path, fps)
    shifts, bg_share = [], []
    for a, b in zip(frames, frames[1:], strict=False):
        ga, gb = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
        bg = cv2.bitwise_not(person_mask(a))
        bg_share.append(float((bg > 0).mean()))
        if bg_share[-1] < 0.08:
            continue
        pts = cv2.goodFeaturesToTrack(ga, 300, 0.005, 7, mask=bg)
        if pts is None or len(pts) < 8:
            continue
        nxt, st, _ = cv2.calcOpticalFlowPyrLK(ga, gb, pts, None, winSize=(31, 31), maxLevel=4)
        ok = st.ravel() == 1
        if ok.sum() < 8:
            continue
        m, _ = cv2.estimateAffinePartial2D(pts[ok], nxt[ok], method=cv2.RANSAC, ransacReprojThreshold=2)
        if m is None:
            continue
        zoom = abs(float(np.hypot(m[0, 0], m[1, 0])) - 1) * ga.shape[1]
        rot = abs(float(np.degrees(np.arctan2(m[1, 0], m[0, 0]))))
        shifts.append(((float(np.hypot(m[0, 2], m[1, 2])) + zoom) / ga.shape[1], rot))
    if not shifts:
        return {"median": None, "bg_share": round(float(np.median(bg_share)), 2) if bg_share else None}
    sh = [x for x, _ in shifts]
    return {
        "median": round(float(np.median(sh)), 4),
        "p90": round(float(np.percentile(sh, 90)), 4),
        "moving_share": round(float(np.mean([x > 0.02 for x in sh])), 2),
        "rot_p90": round(float(np.percentile([r for _, r in shifts], 90)), 2),
        "bg_share": round(float(np.median(bg_share)), 2),
        "pairs": len(sh),
    }


def frames_at(path: Path, positions: list[float]) -> list[np.ndarray]:
    """Frames at the given shares of the video length (0–1), full resolution."""
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    out = []
    for x in positions:
        cap.set(cv2.CAP_PROP_POS_FRAMES, min(int(total * x), total - 1))
        ok, f = cap.read()
        if ok:
            out.append(f)
    cap.release()
    return out

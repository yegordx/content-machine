"""Recipe tool steps — local code, free: the trim of a long video, the best frame, video checks, the final render,
the shot clip for Wan and the montage (story experiments).

Defects caught by code never reach the owner: a check fails the step with a reason, and the job fails before a gate.
"""

import json
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from core.settings import ROOT
from producer.adapters.base import AdapterError, Result
from producer.tools import frames

FACE_MODEL = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
MIN_FACE_SHARE = 0.5  # the face must be visible in at least half of the check frames
STRETCH_MAX = 1.1  # a result much longer than its source: Wan stretched the motion, the donor sound is off the mouth


def best_frame(inputs: dict[str, Any], out_dir: Path, params: dict[str, Any]) -> Result:
    img, info = frames.best_frame(Path(inputs["video"]))
    out = out_dir / "best_frame.png"
    frames.save_png(out, img)
    return Result(files=[out], meta={"best_frame": info})


def probe(path: Path) -> dict[str, Any]:
    cmd = ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration", "-of", "json",
           str(path)]  # fmt: skip
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise AdapterError("the result file cannot be read")
    d = json.loads(r.stdout)
    video = next((x for x in d.get("streams", []) if x.get("codec_type") == "video"), None)
    if not video:
        raise AdapterError("the result has no video stream")
    return {
        "width": video["width"],
        "height": video["height"],
        "duration": float(d.get("format", {}).get("duration", 0)),
        "audio": any(x.get("codec_type") == "audio" for x in d.get("streams", [])),
    }


def face_share(path: Path, n: int = 6) -> float:
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    det, seen = None, 0
    for i in range(n):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (i + 0.5) / n))
        ok, f = cap.read()
        if not ok:
            continue
        small = cv2.resize(f, (480, int(f.shape[0] * 480 / f.shape[1])))
        if det is None:
            det = cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (small.shape[1], small.shape[0]), 0.6)
        _, faces = det.detect(small)
        seen += faces is not None and len(faces) > 0
    cap.release()
    return seen / n


def video_checks(inputs: dict[str, Any], out_dir: Path, params: dict[str, Any]) -> Result:
    path = Path(inputs["media"])
    info = probe(path)
    src = probe(Path(inputs["video"])) if inputs.get("video") else None
    if info["duration"] < 1:
        raise AdapterError(f"the result video is too short: {info['duration']:.1f} s")
    if src and info["duration"] < 0.8 * src["duration"]:
        raise AdapterError(f"the result is shorter than the source: {info['duration']:.1f} s of {src['duration']:.1f}")
    if src and info["duration"] > STRETCH_MAX * src["duration"] + 0.5:
        raise AdapterError(f"the motion is stretched: {info['duration']:.1f} s of {src['duration']:.1f} — off beat")
    if info["width"] > info["height"]:
        raise AdapterError(f"the video is sideways: {info['width']}×{info['height']}")
    if src and src["audio"] and not info["audio"]:
        raise AdapterError("the source has sound, the result has none")
    info["face_share"] = round(face_share(path), 2)
    if info["face_share"] < MIN_FACE_SHARE:
        raise AdapterError(f"the face is visible in only {info['face_share']:.0%} of the check frames")
    return Result(files=[path], meta={"checks": info})


def clip(inputs: dict[str, Any], out_dir: Path, params: dict[str, Any]) -> Result:
    """The start of the donor shot, as long as the script's seconds: one Wan block at most — no block seams and no light
    drift inside."""
    src = Path(inputs["video"])
    have = probe(src)["duration"]
    want = min(float(inputs.get("seconds") or params["max_s"]), float(params["max_s"]), have)
    if (cut := first_cut(src)) is not None and cut < want:  # a Wan clip never crosses a cut
        want = cut - 0.01
        if want < float(params["min_s"]):
            raise AdapterError(f"a cut at {cut:.2f} s — the clip before it is shorter than {params['min_s']} s")
    if want < float(params["min_s"]):
        raise AdapterError(f"the shot is {have:.1f} s, shorter than {params['min_s']} s")
    out = out_dir / f"clip_{want:.1f}s.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-t", f"{want:.2f}", "-an"]
    cmd += ["-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise AdapterError(f"ffmpeg: {r.stderr[-300:]}")
    return Result(files=[out], meta={"clip_s": round(want, 2)})


def first_cut(src: Path) -> float | None:
    """The first cut inside a shot, s (by frame timestamps): a jump cut or a scene change by histogram."""
    from core.knowledge import knowledge
    from researcher import analyze

    a = knowledge().settings.researcher.analysis
    d, ts = analyze.frame_diffs(src)
    jumps = analyze.jump_cut_times(d, ts, a["jump_cut"]["ratio"], a["jump_cut"]["isolation"], a["jump_cut"]["floor"])
    frames_, times = analyze.read_frames_t(src, a["sample_fps"])
    hist = analyze.refine_cuts([times[i] for i in analyze.count_cuts(frames_, a["cut_threshold"])], d, ts)
    found = sorted(t for t in [*jumps, *hist] if t > 0.05)
    return found[0] if found else None


def _ff_path(path: Path | str) -> str:
    """A path for an ffmpeg filter: forward slashes, the drive colon escaped."""
    return str(path).replace("\\", "/").replace(":", r"\:")


def no_emoji(text: str) -> str:
    """The montage font cannot draw emoji (they come out as boxes): none on screen, they stay in the caption."""
    import re

    out = re.sub(r"[🀀-🫿☀-➿️‍⬀-⯿]", "", text)
    return re.sub(r"\s{2,}", " ", out).strip()


def motion_window(path: Path, want: float, head: float, tail: float, least: float) -> tuple[float, float]:
    """The part of a shot of length `want` with the most motion: a generated clip often has a "dead" start (the model
    warming up) and a shaky Wan tail; `head` and `tail` are never taken. Less than `want` between them — as much as
    there is if it is not shorter than `least`; otherwise the start of the shot. Times by frame timestamps.
    Returns (start, length), s."""
    from researcher.analyze import frame_diffs

    d, ts = frame_diffs(path)
    if len(ts) < 2:
        return 0.0, want
    step = float(np.median(np.diff(ts))) if len(ts) > 2 else 1 / 30
    dur = float(ts[-1]) + step
    lo, hi = head, dur - tail
    if hi - lo < want:
        return (lo, round(hi - lo, 3)) if hi - lo >= least else (0.0, min(want, dur))
    best, best_score = lo, -1.0
    for a in np.arange(lo, hi - want + 1e-6, step):
        sel = (ts > a) & (ts <= a + want)  # difference k leads to the frame with timestamp ts[k]
        score = float(d[sel].sum())
        if score > best_score:
            best, best_score = float(a), score
    return round(best, 3), want


def montage(inputs: dict[str, Any], out_dir: Path, params: dict[str, Any]) -> Result:
    """The montage of shots: from every shot — the motion window as long as the script's seconds, 1080×1920, 30 fps,
    phone-like grain that changes from frame to frame (director.montage.grain), no sound (the sound goes to the
    package); the shot text — TikTok Sans in the upper third, wrapped to the frame width."""
    import textwrap

    from core.knowledge import knowledge

    clips = inputs.get("clips") or {}
    if not clips:
        raise AdapterError("no shots to edit")
    m = knowledge().settings.director.montage
    least = float((m.get("min_cut_s") or {}).get("motion", 1.5))
    font = Path(params["font"]) if Path(params["font"]).is_absolute() else ROOT / params["font"]
    shots = {str(x["n"]): x for x in inputs.get("shots") or []}
    parts, total, windows = [], 0.0, {}
    for k in sorted(clips, key=int):
        x = shots.get(str(k), {})
        want = float(x.get("seconds") or params["shot_s"])
        head, tail = float(m.get("head_s", 0.2)), float(m.get("tail_s", 0.6))
        start, secs = motion_window(Path(clips[k]), want, head, tail, least)
        windows[k] = [start, secs]
        vf = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30,setsar=1"
        if grain := int(m.get("grain") or 0):
            vf += f",noise=alls={grain}:allf=t"
        text = no_emoji(str(x.get("text") or ""))
        if text and params.get("text", True):
            tf = out_dir / f"text_{k}.txt"
            tf.write_text("\n".join(textwrap.wrap(text, int(params.get("wrap", 24)))), encoding="utf-8")
            vf += (
                f",drawtext=fontfile='{_ff_path(font)}':textfile='{_ff_path(tf)}':fontcolor=white"
                f":fontsize={params.get('font_size', 64)}:borderw={params.get('border', 2)}:bordercolor=black@0.6"
                f":shadowx=0:shadowy={params.get('shadow', 3)}:shadowcolor=black@0.45:line_spacing=10"
                ":x=(w-text_w)/2:y=h*0.16"
            )
        part = out_dir / f"part_{k}.mp4"
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", str(clips[k]), "-t", f"{secs:.2f}", "-an"]
        cmd += ["-vf", vf, "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p", str(part)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise AdapterError(f"ffmpeg, shot {k}: {r.stderr[-300:]}")
        parts.append(part)
        total += secs
    lst = out_dir / "parts.txt"
    lst.write_text("".join(f"file '{q.as_posix()}'\n" for q in parts), encoding="utf-8")
    out = out_dir / "montage.mp4"
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise AdapterError(f"ffmpeg, concat: {r.stderr[-300:]}")
    return Result(files=[out], meta={"montage": {"parts": len(parts), "seconds": round(total, 2), "windows": windows}})


def _window(faces: list[float], cuts: set[int], times: list[float], seconds: float) -> float:
    """Start of a `seconds` long segment with no cut inside and the biggest face on average. faces and times are per
    sampled frame, cuts are the sampled frames where a new shot starts."""
    end = times[-1] if times else 0.0
    best, best_score = 0.0, -1.0
    for i, t0 in enumerate(times):
        if t0 + seconds > end + 1e-6 and i:
            break
        inside = [k for k in range(i, len(times)) if times[k] < t0 + seconds]
        if any(i < c <= inside[-1] for c in cuts):
            continue
        score = sum(faces[k] for k in inside) / len(inside)
        if score > best_score:
            best, best_score = t0, score
    return best


def trim(inputs: dict[str, Any], out_dir: Path, params: dict[str, Any]) -> Result:
    """A video longer than over_s → the to_s segment with a big face and no cuts (Wan takes up to ~20 s); shorter —
    as is. The donor sound is kept: it goes into the final video."""
    src = Path(inputs["video"])
    d = probe(src)["duration"]
    if d <= params["over_s"]:
        return Result(files=[src], meta={"trim": None})
    if d > params["max_s"]:
        raise AdapterError(f"the video is {d:.0f} s, longer than {params['max_s']} s — trimming does not help")
    from core.knowledge import knowledge
    from researcher.analyze import count_cuts, read_frames_t

    frames_, times = read_frames_t(src, float(params.get("sample_fps", 2)))
    cuts = set(count_cuts(frames_, knowledge().settings.researcher.analysis["cut_threshold"]))
    det, faces = None, []
    for f in frames_:
        if det is None:
            det = cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (f.shape[1], f.shape[0]), 0.6)
        _, found = det.detect(f)
        faces.append(max((float(x[3]) / f.shape[0] for x in found), default=0.0) if found is not None else 0.0)
    start = _window(faces, cuts, times, float(params["to_s"]))
    out = out_dir / f"trim_{start:.1f}s.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(src), "-t", str(params["to_s"])]
    cmd += ["-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise AdapterError(f"ffmpeg: {r.stderr[-300:]}")
    meta = {"trim": {"from_s": round(start, 1), "to_s": params["to_s"], "source_s": round(d, 1)}}
    return Result(files=[out], meta=meta)


def resize(inputs: dict[str, Any], out_dir: Path, params: dict[str, Any]) -> Result:
    """The final video: 1080×1920 (a plain stretch, no upscaler), H.264, the sound as it was, the mp4 index at the
    start — it plays at once on a phone and in the library."""
    src = Path(inputs["media"])
    w, h = int(params.get("width", 1080)), int(params.get("height", 1920))
    out = out_dir / f"final_{w}x{h}.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", f"scale={w}:{h}", "-c:v", "libx264", "-crf", "18"]
    cmd += ["-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise AdapterError(f"ffmpeg: {r.stderr[-300:]}")
    return Result(files=[out], meta={"size": [w, h]})


TOOLS = {
    "trim": trim,
    "best_frame": best_frame,
    "video_checks": video_checks,
    "resize_1080x1920": resize,
    "clip": clip,
    "montage": montage,
}


def run(tool_id: str, inputs: dict[str, Any], out_dir: Path, params: dict[str, Any]) -> Result:
    if tool_id not in TOOLS:
        raise AdapterError(f"no code for tool {tool_id}")
    out_dir.mkdir(parents=True, exist_ok=True)
    return TOOLS[tool_id](inputs, out_dir, params)

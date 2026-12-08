"""Cutting into shots: bounds by cuts and calm windows, local filtering, fitness for shot recipes, the path of a shot
to ready with a description and vectors, video selection."""

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import vectors
from core.models import EmbText, EmbVisual, Exemplar, Shot
from researcher import analyze, shots

NOW = datetime(2026, 12, 2, 20, 0, tzinfo=UTC)
FPS = 30.0


def energy(seconds: float, calm_at: float | None = None) -> np.ndarray:
    """Neighbour frame difference: motion 5 everywhere, calm 0.1 at calm_at."""
    e = np.full(int(seconds * FPS) - 1, 5.0)
    if calm_at is not None:
        e[int(calm_at * FPS) - 1] = 0.1
    return e


def times(seconds: float) -> np.ndarray:
    """Timestamps of the second frame of every pair at a steady 30 fps."""
    return (np.arange(int(seconds * FPS) - 1) + 1) / FPS


# ── Bounds ──────────────────────────────────────────────────────────────────────────────────────────────────────


def test_bounds_follow_cuts_and_drop_short_pieces() -> None:
    assert shots.bounds([2.0, 3.0, 7.5], 10.0, energy(10.0), times(10.0)) == [(0.0, 2.0), (3.0, 7.5), (7.5, 10.0)]


def test_long_plan_is_split_at_the_calmest_moment() -> None:
    spans = shots.bounds([], 14.0, energy(14.0, calm_at=4.2), times(14.0))
    assert spans[0] == (0.0, 4.2)
    assert all(1.5 <= b - a <= 6.0 for a, b in spans) and spans[-1][1] == 14.0


def test_split_without_calm_takes_window_end() -> None:
    spans = shots.bounds([], 12.0, energy(12.0), times(12.0))
    assert all(b - a <= 6.0 for a, b in spans) and sum(b - a for a, b in spans) == pytest.approx(12.0)


def test_time_comes_from_frame_timestamps() -> None:
    """Variable frame rate: frames go at 1/30 or 1/15 s — frame number ÷ 30 would drift."""
    gaps = [1 / 30] * 30 + [1 / 15] * 30 + [1 / 30] * 30
    ts = np.cumsum(gaps)  # timestamp of the second frame of each pair
    e = np.full(len(ts), 3.0)
    e[70] = 40.0  # a jump cut: one sharp transition
    assert analyze.jump_cut_times(e, ts, 4.5, 2.5, 8.0) == [round(float(ts[70]), 2)]
    assert round(float(ts[70]), 2) != round(71 / 30, 2)  # counting by frame number would give another time


def test_hist_cut_is_moved_to_exact_frame_and_bounds_never_round_up() -> None:
    e, ts = energy(6.0), times(6.0)
    e[40] = 60.0  # the real transition is at frame 41 (1.367 s); the 4 fps histogram wrote 1.5
    assert analyze.refine_cuts([1.5], e, ts) == [pytest.approx(41 / 30, abs=1e-3)]
    assert analyze.refine_cuts([4.0], energy(6.0), ts) == [4.0]  # no sharp transition nearby — unchanged
    assert shots.floor2(41 / 30) == 1.36  # the shot ends before the cut frame, not 1.37 with the next take's frame


def test_shot_with_cut_inside_is_not_a_donor() -> None:
    assert "cut_inside" in shots.preselect({**GOOD_TECH, "jump_cut_times": [1.4]})
    assert "cut_inside" in shots.preselect({**GOOD_TECH, "cuts": 1})
    assert "cut_inside" not in shots.preselect(GOOD_TECH)


# ── Filtering and fitness ───────────────────────────────────────────────────────────────────────────────────────

GOOD_TECH = {
    "people_mode": 1,
    "people_max": 1,
    "face_frames_share": 0.9,
    "camera_jerk": 0.05,
    "duration": 3.0,
    "face_height_median": 0.2,
}
GOOD_SEM = {
    "action": "girl stretches her arms up by a bright window",
    "action_type": "pose",
    "place": "bedroom",
    "light": "daylight",
    "framing": "medium",
    "energy": "low",
    "looks_at_camera": True,
    "object_in_hands": False,
    "turns_away": False,
    "people": 1,
    "gender": "female",
    "age_group": "young_adult",
    "outfit_level": "regular",
    "text_on_screen": "small",
    "risks": [],
}


def test_preselect_reasons() -> None:
    assert shots.preselect(GOOD_TECH) == []
    bad = {**GOOD_TECH, "people_mode": 2, "people_max": 2, "face_frames_share": 0.2, "camera_jerk": 0.6}
    assert shots.preselect(bad) == ["people", "face", "shaky"]


def test_producibility_for_video_and_photo() -> None:
    p = shots.producible(GOOD_TECH, GOOD_SEM)
    assert p["shot_video"]["ok"] and p["shot_photo"]["ok"]
    cup = shots.producible({**GOOD_TECH, "camera_jerk": 0.2}, {**GOOD_SEM, "object_in_hands": True})
    assert cup["shot_video"]["why"] == ["object_in_hands", "shaky"]  # Wan is stricter: an object in hands and shake
    assert cup["shot_photo"]["ok"]  # a pose frame is fine


# ── Path of a shot ──────────────────────────────────────────────────────────────────────────────────────────────


def gemini_answer(payload: dict) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}],
            "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 120},
        }
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


@pytest.fixture
def fake_pc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Heavy local work is faked: shot file, features, frames, vectors."""
    tech: dict = dict(GOOD_TECH)

    def cut(src: Path, t0: float, t1: float, out: Path) -> Path:
        out.write_bytes(b"\x00")
        return out

    monkeypatch.setattr(shots, "cut_file", cut)
    monkeypatch.setattr(shots, "folder", lambda ex: tmp_path)
    monkeypatch.setattr(analyze, "analyze", lambda path: dict(tech))
    monkeypatch.setattr(analyze, "frames_at", lambda path, pos: [np.zeros((32, 18, 3), np.uint8) for _ in pos])
    monkeypatch.setattr(vectors, "embed_texts", lambda t, dev=None: [[1.0, 0.0] for _ in t])
    monkeypatch.setattr(vectors, "embed_images", lambda p, dev=None: [[0.0, 1.0] for _ in p])
    return tech


def exemplar(s: Session, pid: str, sem: dict | None = None, cuts: int = 0) -> Exemplar:
    ex = Exemplar(
        platform="tiktok",
        post_id=pid,
        url="u",
        status="in_library",
        files={"video": __file__},
        tech={"cuts_total": cuts, "duration": 10.0},
        semantics={"lite": sem or {"gender": "female", "age_group": "young_adult"}},
    )
    s.add(ex)
    s.flush()
    return ex


def test_shot_goes_to_ready_with_vectors(s: Session, fake_pc: dict) -> None:
    ex = exemplar(s, "s1")
    assert shots.make_shot(s, ex, Path(__file__), 0.0, 3.0, gemini_answer(GOOD_SEM)) == "ready"
    shot = s.scalar(select(Shot).where(Shot.exemplar_id == ex.id))
    assert shot.status == "ready" and shot.semantics["place"] == "bedroom" and shot.producibility["shot_video"]["ok"]
    assert s.scalar(select(EmbText).where(EmbText.subject_type == "shot", EmbText.subject_id == str(shot.id)))
    assert s.scalar(select(EmbVisual).where(EmbVisual.subject_type == "shot", EmbVisual.kind == "frame"))
    assert shots.make_shot(s, ex, Path(__file__), 0.0, 3.0, gemini_answer(GOOD_SEM)) == "exists"


def test_crowd_is_cut_off_before_gemini(s: Session, fake_pc: dict) -> None:
    fake_pc.update(people_mode=3, people_max=3)
    ex = exemplar(s, "s2")

    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Gemini must not be called")

    assert shots.make_shot(s, ex, Path(__file__), 0.0, 3.0, httpx.MockTransport(never)) == "unusable"
    assert s.scalar(select(Shot)).producibility["pc"]["why"] == ["people"]


def test_teen_in_shot_is_unusable(s: Session, fake_pc: dict) -> None:
    ex = exemplar(s, "s3")
    assert (
        shots.make_shot(s, ex, Path(__file__), 0.0, 3.0, gemini_answer({**GOOD_SEM, "age_group": "teen"})) == "unusable"
    )


def test_todo_takes_adult_women_with_cuts_first(s: Session) -> None:
    plain = exemplar(s, "t1")
    cut = exemplar(s, "t2", cuts=4)
    exemplar(s, "t3", sem={"gender": "male", "age_group": "young_adult"})
    exemplar(s, "t4", sem={"gender": "female", "age_group": "teen"})
    assert shots.todo(s, 5) == [cut.id, plain.id]


def test_slice_one_marks_exemplar(s: Session, fake_pc: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    ex = exemplar(s, "u1", cuts=1)
    ex.tech = {**ex.tech, "cut_times": [4.0]}
    monkeypatch.setattr(analyze, "frame_diffs", lambda p: (energy(10.0), times(10.0)))
    monkeypatch.setattr(shots, "describe", lambda s, shot, frames, transport=None: dict(GOOD_SEM))
    out = shots.slice_one(s, ex, NOW)
    assert out["ready"] == 2  # 0–4 and 4–10: a 6 s take is one more shot
    assert ex.tech["shots"] == {"ready": 2} and ex.tech["shots_at"] == NOW.isoformat()


def test_worker_slicing_pass_reads_settings(s: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from collections import Counter

    from core import paid
    from researcher import worker

    monkeypatch.setattr(worker, "session", paid.sessions_of(s))
    seen: list[int] = []
    monkeypatch.setattr(shots, "todo", lambda s, n: seen.append(n) or [])
    worker.slicing(NOW, Counter())
    assert seen == [1]
    monkeypatch.setattr(shots, "stale", lambda s, n: seen.append(n) or [7])
    monkeypatch.setattr(shots, "redescribe", lambda s, ids: Counter(ready=len(ids)))
    out: Counter = Counter()
    worker.redescribing(out)
    assert seen == [1, 10] and out["redescribe:ready"] == 1


def test_extreme_close_up_and_tiny_face_are_not_producible() -> None:
    for face in (0.6, 0.05):  # half a face filling the frame — a mosaic from Krea; a tiny face looks artificial
        p = shots.producible({**GOOD_TECH, "face_height_median": face}, GOOD_SEM)
        assert "face_size" in p["shot_video"]["why"] and not p["shot_photo"]["ok"]


def test_wan_clip_never_crosses_a_cut(tmp_path: Path) -> None:
    """A Wan clip is the start of the donor; a cut inside trims it to the cut."""
    import subprocess

    from producer.tools import runner

    src = tmp_path / "donor.mp4"
    two = ["-f", "lavfi", "-i", "testsrc=size=180x320:rate=30:duration=2", "-f", "lavfi"]
    two += ["-i", "color=c=red:size=180x320:rate=30:duration=2"]
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", *two, "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]",
         "-pix_fmt", "yuv420p", str(src)],
        check=True,
    )  # fmt: skip
    assert runner.first_cut(src) == pytest.approx(2.0, abs=0.04)
    res = runner.clip({"video": str(src), "seconds": 3.5}, tmp_path, {"min_s": 1.5, "max_s": 5.0})
    assert res.meta["clip_s"] == pytest.approx(1.99, abs=0.04)
    with pytest.raises(Exception, match="a cut at"):
        runner.clip({"video": str(src), "seconds": 3.5}, tmp_path, {"min_s": 2.5, "max_s": 5.0})


V3 = {
    "hairstyle": "messy bun",
    "outfit": "grey hoodie",
    "light_source": "window on the left",
    "phone": "mirror_selfie",
    "face_covered": "no",
    "screen_recording": False,
    "faces_besides_her": False,
}


def test_redescribe_fills_new_fields_and_drops_risky_shots(s: Session, fake_pc: dict) -> None:
    """Re-description: old fit shots get the v3 fields; a screen recording, other people's faces and nudity remove
    the shot from the donors."""
    ex = exemplar(s, "r1")
    for t0 in (0.0, 3.0, 6.0):
        assert shots.make_shot(s, ex, Path(__file__), t0, t0 + 3.0, gemini_answer(GOOD_SEM)) == "ready"
    a, b, c = s.scalars(select(Shot.id).where(Shot.exemplar_id == ex.id).order_by(Shot.id)).all()
    assert shots.stale(s) == [a, b, c]
    assert shots.redescribe(s, [a], transport=gemini_answer({**GOOD_SEM, **V3}))["ready"] == 1
    assert s.get(Shot, a).semantics["phone"] == "mirror_selfie" and shots.stale(s) == [b, c]
    res = shots.redescribe(s, [b], transport=gemini_answer({**GOOD_SEM, **V3, "screen_recording": True}))
    assert res["unusable"] == 1 and s.get(Shot, b).status == "unusable"
    shots.redescribe(s, [c], transport=gemini_answer({**GOOD_SEM, **V3, "risks": ["nudity"]}))
    assert s.get(Shot, c).producibility["shot_photo"]["why"] == ["nudity"] and shots.stale(s) == []

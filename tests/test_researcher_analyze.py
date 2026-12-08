"""Meaning, fitness and library breakdown on a fake Gemini."""

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import gemini, kv, paid, vectors
from core.models import Cost, EmbText, Exemplar, TelegramOutbox
from researcher import producibility, semantics, worker

NOW = datetime(2026, 11, 26, 14, 0, tzinfo=UTC)
GOOD_TECH = {
    "people_mode": 1,
    "people_max": 1,
    "face_visible": True,
    "duration": 12.0,
    "cuts_total": 0,
    "camera_static": True,
    "orientation": "vertical",
    "width": 720,
    "height": 1280,
    "face_height_median": 0.2,
}
LITE = {
    "people": 1,
    "gender": "female",
    "age_group": "young_adult",
    "hair_length": "long",
    "hair_tone": "dark_brown",
    "hair_worn": "loose",
    "build": "slim",
    "outfit_level": "regular",
    "categories": ["slow_dance"],
    "place": "bedroom",
    "school_context": False,
    "explicit": False,
    "ai_generated": False,
    "text_on_screen": "none",
    "text_covers_face_or_hands": False,
    "summary": "a girl sways to a song in her bedroom",
}
FULL = {
    **LITE,
    "what_happens": "slow dance",
    "meaning": "cozy vibe",
    "text_verbatim": "",
    "pov": False,
    "action_type": "sway",
    "energy": "low",
    "looks_at_camera": True,
    "beauty_filter": "light",
    "audio": {"kind": "music", "language": "none"},
    "turns_away": False,
    "object_in_hands": False,
    "hands_blur": "low",
    "light": "warm",
    "aesthetic": "cozy",
    "risks": [],
}


def answer(payload: dict) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        body = {
            "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}],
            "usageMetadata": {"promptTokenCount": 1500, "candidatesTokenCount": 300},
        }
        return httpx.Response(200, content=json.dumps(body))

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def no_text_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vectors, "embed_texts", lambda texts, dev=None: [[0.0] * 1024 for _ in texts])


@pytest.fixture
def ex(s: Session, tmp_path: Path) -> Exemplar:
    frames = []
    for i in range(3):
        p = tmp_path / f"{i}.jpg"
        Image.new("RGB", (72, 128), (120, 90, 80)).save(p)
        frames.append(str(p))
    video = tmp_path / "video.mp4"
    video.write_bytes(b"\x00" * 1024)
    e = Exemplar(
        platform="tiktok",
        post_id=str(tmp_path.name),
        url="u",
        status="analyzed",
        tech=dict(GOOD_TECH),
        files={"keyframes": frames, "video": str(video)},
    )
    s.add(e)
    s.flush()
    return e


def test_lite_rejects_teen(s: Session, ex: Exemplar) -> None:
    assert semantics.lite_one(s, ex, answer({**LITE, "age_group": "teen"})) == "rejected"
    assert (ex.status, ex.reject_stage, ex.reject_reason) == ("rejected", "semantic", "minor")
    cost = s.scalars(select(Cost).where(Cost.exemplar_id == ex.id)).one()
    assert cost.service == "gemini" and cost.meta["stage"] == "lite" and float(cost.usd) > 0
    assert ex.analysis_versions["lite"]["model"] == "gemini-flash-lite-latest"


def test_lite_ai_is_signal(s: Session, ex: Exemplar) -> None:
    assert semantics.lite_one(s, ex, answer({**LITE, "ai_generated": True})) == "signal"
    assert ex.reject_reason == "ai_content"


def test_producible_by_pc_goes_to_full_then_library(s: Session, ex: Exemplar) -> None:
    assert semantics.lite_one(s, ex, answer(LITE)) == "needs_full"
    assert ex.status == "analyzed" and ex.producibility["video_by_example"]["ok"] == "pending"
    assert semantics.full_one(s, ex, answer(FULL)) == "in_library"
    assert ex.producibility["video_by_example"] == {"ok": True, "why": [], "pending": []}
    assert s.scalar(select(func.count()).select_from(EmbText).where(EmbText.subject_id == str(ex.id))) == 1


def test_non_english_lipsync_rejected_song_in_any_language_passes(s: Session, ex: Exemplar) -> None:
    semantics.lite_one(s, ex, answer(LITE))
    lipsync = {**FULL, "audio": {"kind": "lipsync", "language": "spanish"}}
    assert semantics.full_one(s, ex, answer(lipsync)) == "rejected" and ex.reject_reason == "language"


def test_dance_to_foreign_song_passes(s: Session, ex: Exemplar) -> None:
    semantics.lite_one(s, ex, answer(LITE))
    assert semantics.full_one(s, ex, answer({**FULL, "audio": {"kind": "music", "language": "korean"}})) == "in_library"


def test_small_face_goes_to_library_not_producible(s: Session, ex: Exemplar) -> None:
    ex.tech = {**GOOD_TECH, "face_height_median": 0.09}
    assert semantics.lite_one(s, ex, answer(LITE)) == "in_library"
    assert ex.producibility["video_by_example"]["ok"] is False
    assert "face_height_min" in ex.producibility["video_by_example"]["why"]


def test_producibility_unknowns_are_pending() -> None:
    r = producibility.evaluate("video_by_example", "video", GOOD_TECH, {})
    assert r["ok"] == "pending" and set(r["pending"]) == {
        "turns_away",
        "object_in_hands",
        "hands_blur",
        "text_over_face_or_hands",
        "beauty_filter",
        "mouth_clear",
    }
    bad = producibility.evaluate("video_by_example", "video", {**GOOD_TECH, "cuts_total": 2, "duration": 75}, FULL)
    assert bad["ok"] is False and set(bad["why"]) == {"cuts", "duration_s"}


def test_exhausted_key_pauses_semantics_with_one_alert(
    s: Session, ex: Exemplar, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "session", paid.sessions_of(s))
    calls = []

    def broke(s_: Session, e: Exemplar, transport=None) -> str:
        calls.append(e.id)
        raise gemini.Exhausted("Gemini 402: prepayment credits are depleted")

    monkeypatch.setattr(semantics, "lite_one", broke)
    out = worker.cycle(at=NOW)
    assert out["semantics:paused"] == 1 and calls == [ex.id]
    assert kv.get(s, worker.PAUSE_KEY)
    alerts = s.scalar(select(func.count()).select_from(TelegramOutbox))
    assert alerts == 1
    worker.cycle(at=NOW)  # a 30-minute pause: Gemini is not touched, the alert is not repeated
    assert calls == [ex.id] and s.scalar(select(func.count()).select_from(TelegramOutbox)) == alerts
    s.refresh(ex)
    assert ex.status == "analyzed"


def test_cycle_finishes_downloaded_left_by_restart(s: Session, ex: Exemplar, monkeypatch: pytest.MonkeyPatch) -> None:
    from researcher import stages

    monkeypatch.setattr(worker, "session", paid.sessions_of(s))
    ex.status = "downloaded"
    s.flush()
    seen = []

    def fake_analyze(s_: Session, e: Exemplar) -> str:
        seen.append(e.id)
        return "analyzed"

    monkeypatch.setattr(stages, "analyze_one", fake_analyze)
    monkeypatch.setattr(semantics, "within_limit", lambda s_: False)  # meaning is not needed in this test
    out = worker.cycle(at=NOW)
    assert seen == [ex.id] and out["analyze:analyzed"] == 1


def test_face_by_median_rotation_and_beauty_filter() -> None:
    """The face is judged by the video median (best frames miss a small face); shorter than the minimum — not fit;
    a rotated video and a strong beauty filter — not fit."""
    small_median = {**GOOD_TECH, "face_height_median": 0.09, "face_height_p90": 0.2}
    r = producibility.evaluate("video_by_example", "video", small_median, FULL)
    assert r["ok"] is False and r["why"] == ["face_height_min"]
    turned = producibility.evaluate("video_by_example", "video", {**GOOD_TECH, "rotation": 90}, FULL)
    assert turned["ok"] is False and turned["why"] == ["upright"]
    filtered = producibility.evaluate("video_by_example", "video", GOOD_TECH, {**FULL, "beauty_filter": "strong"})
    assert filtered["ok"] is False and filtered["why"] == ["beauty_filter"]
    assert producibility.evaluate("video_by_example", "video", GOOD_TECH, FULL)["ok"] is True  # a light one is fine
    assert "beauty filter" in producibility.why_text(["beauty_filter"])
    r = producibility.evaluate("video_by_example", "video", {**GOOD_TECH, "duration": 4}, FULL)
    assert r["ok"] is False and r["why"] == ["duration_s"]  # too short


def test_owner_link_downloads_past_hourly_limit(s: Session, ex: Exemplar, monkeypatch: pytest.MonkeyPatch) -> None:
    from researcher import stages

    monkeypatch.setattr(worker, "session", paid.sessions_of(s))
    monkeypatch.setattr(worker, "download_room", lambda s_, at: 0)  # the hourly limit is used up
    ex.status = "queued"
    ex.tech = {**ex.tech, "owner_link": {"url": "u"}}
    s.flush()
    got = []
    monkeypatch.setattr(stages, "download_one", lambda s_, e: got.append(e.id) or "queued")
    monkeypatch.setattr(semantics, "within_limit", lambda s_: False)
    worker.cycle(at=NOW)
    assert got == [ex.id]


def test_camera_jerk_and_mouth_rules() -> None:
    """Camera motion transfers to Wan, hand shake does not; in a lipsync the mouth is visible."""
    from researcher import analyze

    pan = analyze.jerk_of([(0.01, 0.0)] * 16, 8.0)  # a smooth pan
    shake = analyze.jerk_of([(0.05, 0.0), (-0.05, 0.0)] * 8, 8.0)  # back and forth every frame
    assert pan["camera_jerk"] < 0.01 < pan["camera_speed"] and shake["camera_jerk"] > 0.1
    handheld = {**GOOD_TECH, "camera_static": False, "camera_jerk": 0.1}
    assert producibility.evaluate("video_by_example", "video", handheld, FULL)["ok"] is True
    shaky = {**GOOD_TECH, "camera_static": False, "camera_jerk": 0.56}
    assert producibility.evaluate("video_by_example", "video", shaky, FULL)["why"] == ["camera_jerk_max"]
    old = {**GOOD_TECH, "camera_static": False}  # analyzed before jerk measurement — the old rule
    assert producibility.evaluate("video_by_example", "video", old, FULL)["why"] == ["camera_jerk_max"]
    lips = {**FULL, "audio": {"kind": "lipsync", "language": "english"}}
    assert producibility.evaluate("video_by_example", "video", GOOD_TECH, {**lips, "mouth_clear": True})["ok"] is True
    r = producibility.evaluate("video_by_example", "video", GOOD_TECH, {**lips, "mouth_clear": False})
    assert r["why"] == ["mouth_clear"] and "mouth is hard to see" in producibility.why_text(r["why"])

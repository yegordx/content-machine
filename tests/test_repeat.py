"""The main path: a repeat of one library video — pick → idea → slot → job → frame card → video → final → video card."""

import shutil
import subprocess
from itertools import count
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from brain import dispatcher, repeat
from core import clock
from core.knowledge import knowledge
from core.models import Asset, Character, Exemplar, Job, JobStep, TelegramOutbox
from producer import engine, generators
from producer.adapters.base import AdapterError, Result
from producer.tools import runner
from tests.test_creative_ideas import LOOK, mila, open_slot  # noqa: F401
from tests.test_engine import FakeAdapter, decide, fake, gates  # noqa: F401 — fake is a fixture

posts = count(1)


def clip(path: Path, seconds: int = 3, audio: bool = True, size: str = "180x320") -> Path:
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=duration={seconds}", "-shortest", "-c:a", "aac"]
    subprocess.run([*cmd, "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def library_video(s: Session, tmp: Path, ok: bool = True, tech: dict | None = None, **sem: object) -> Exemplar:
    k = next(posts)
    ex = Exemplar(
        platform="tiktok", post_id=f"rep{k}", url=f"https://www.tiktok.com/@her{k}/video/{k}", author=f"her{k}",
        kind="video", status="in_library", files={"video": str(clip(tmp / f"src{k}.mp4"))},
        semantics={"lite": {**LOOK, "people": 1, "text_on_screen": "none", "summary": "she dances",
                            "audio": {"kind": "music", "language": "none"}, "outfit_level": "regular", **sem}},
        tech={"has_audio": True, **(tech or {})}, producibility={"video_by_example": {"ok": ok}},
    )  # fmt: skip
    s.add(ex)
    s.flush()
    return ex


@pytest.mark.usefixtures("mila")
def test_pick_keeps_only_videos_fit_for_a_repeat(s: Session, tmp_path: Path) -> None:
    good = library_video(s, tmp_path)
    library_video(s, tmp_path, age_group="teen")  # no minors
    library_video(s, tmp_path, summary="a mirror selfie")  # the phone in the hand is not in the reflection
    library_video(s, tmp_path, audio={"kind": "speech", "language": "russian"})  # the donor sound stays in the video
    library_video(s, tmp_path, audio={"kind": "speech", "language": "english"})  # a person's own voice — off by default
    library_video(s, tmp_path, audio={"kind": "singing", "language": "english"})
    library_video(s, tmp_path, explicit=True)
    library_video(s, tmp_path, school_context=True)
    library_video(s, tmp_path, outfit_level="lingerie")  # the donor's clothes stay: the dress code decides
    library_video(s, tmp_path, text_on_screen="caption")
    library_video(s, tmp_path, tech={"rotation": 90})
    library_video(s, tmp_path, ok=False)  # the recipe cannot make it
    library_video(s, tmp_path, gender="male")  # compatibility 0
    assert [ex.id for ex, _ in repeat.pick(s, 10)] == [good.id]
    s.add(Job(character_id="mila", recipe_id="video_by_example", recipe_version="v", purpose="test",
              params={"inputs": {"video": good.files["video"]}}))  # fmt: skip
    s.flush()
    assert repeat.pick(s, 10) == []  # a video already repeated is not taken again


@pytest.mark.usefixtures("mila")
def test_own_voice_is_taken_only_when_the_owner_allows_it(s: Session, tmp_path: Path, monkeypatch) -> None:
    talk = library_video(s, tmp_path, audio={"kind": "speech", "language": "english"})
    trend = library_video(s, tmp_path, audio={"kind": "lipsync", "language": "english"})
    assert {ex.id for ex, _ in repeat.pick(s, 10)} == {trend.id}
    monkeypatch.setitem(knowledge().settings.brain["repeat"], "audio", ["music", "lipsync", "none", "speech"])
    assert {ex.id for ex, _ in repeat.pick(s, 10)} == {talk.id, trend.id}


class VideoFake(FakeAdapter):
    """A generator that returns a real short video with sound (the frame steps get it too — it is a fake)."""

    def __init__(self, tmp: Path, source: Path) -> None:
        super().__init__(tmp)
        self.source = source

    def poll_task(self, card: dict, task_id: str, out_dir: Path) -> Result | None:
        self.polls[task_id] = self.polls.get(task_id, 0) + 1
        if self.polls[task_id] < 2:
            return None
        f = self.tmp / f"{task_id}.mp4"
        shutil.copy(self.source, f)
        return Result(files=[f], usd=0.1, seconds=60)


def ticks(n: int = 8) -> None:
    for _ in range(n):
        engine.tick()


def until_gate(s: Session, limit: int = 30) -> list[JobStep]:
    for _ in range(limit):
        if g := gates(s):
            return g
        engine.tick()
    return []


@pytest.mark.usefixtures("fake")
def test_repeat_path_end_to_end(s: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ex = library_video(s, tmp_path)
    ad = VideoFake(tmp_path, Path(ex.files["video"]))
    monkeypatch.setattr(generators, "adapter", lambda c: ad)
    monkeypatch.setitem(runner.TOOLS, "best_frame", lambda i, o, p: Result(files=[Path(i["video"])]))
    monkeypatch.setitem(runner.TOOLS, "video_checks", lambda i, o, p: Result(files=[Path(i["media"])]))
    assert s.get(Character, "mila")
    slot = open_slot(s)

    assert repeat.tick(s, clock.now()) == 1  # the idea is approved at once — no idea card
    assert dispatcher.assign(s, clock.now()) == 1
    job = s.scalar(select(Job).where(Job.idea_id == slot.idea_id))
    assert job.recipe_id == "video_by_example" and job.params["slot_id"] == slot.id
    ticks()
    steps = [x["id"] for x in job.params["steps"]]
    assert steps == ["trim", "best_frame", "prep", "frame", "frame_gate", "video", "checks", "final", "result_gate"]

    g = until_gate(s)  # owner card 1: the frame
    assert [x.step for x in g] == ["frame_gate"]
    card = s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id.desc())).first()
    assert card.subject_id == str(g[0].id) and card.media
    decide(s, ("job_step", g[0].id), "frame", "approve")
    ticks()

    g = until_gate(s)  # owner card 2: the finished video
    assert [x.step for x in g] == ["result_gate"]
    decide(s, ("job_step", g[0].id), "video", "approve")
    ticks(2)
    s.refresh(job)
    assert job.status == "done"
    final = s.scalars(
        select(Asset).where(Asset.job_id == job.id, Asset.final.is_(True)).order_by(Asset.id.desc())
    ).first()
    info = runner.probe(Path(final.path))
    assert final.status == "approved" and (info["width"], info["height"]) == (1080, 1920) and info["audio"]
    head = Path(final.path).read_bytes()[:4096]
    assert b"moov" in head  # the mp4 index is at the start: a phone plays it at once
    stmt = select(JobStep).where(JobStep.job_id == job.id, JobStep.step == "video")
    trim = s.scalars(select(JobStep).where(JobStep.job_id == job.id, JobStep.step == "trim")).one()
    assert s.scalars(stmt).one().inputs["video"] == trim.outputs["files"][0]  # Wan got the trimmed segment


def test_checks_catch_stretched_sideways_and_silent(tmp_path: Path) -> None:
    src = clip(tmp_path / "src.mp4", 4)
    cases = {
        "stretched": clip(tmp_path / "long.mp4", 6),
        "sideways": clip(tmp_path / "side.mp4", 4, size="320x180"),
        "sound": clip(tmp_path / "mute.mp4", 4, audio=False),
    }
    for why, result in cases.items():
        with pytest.raises(AdapterError, match=why):
            runner.video_checks({"media": str(result), "video": str(src)}, tmp_path, {})


def test_telegram_gets_the_real_video_size(tmp_path: Path) -> None:
    from core.telegram import api

    v = clip(tmp_path / "v.mp4", 2)
    assert api.video_meta(v) == {"width": 180, "height": 320, "duration": 2}
    media, files = api.album_media([v])
    assert media[0]["height"] == 320 and files["p0"][1][4:8] == b"ftyp"
    assert api.video_meta(tmp_path / "none.mp4") == {}

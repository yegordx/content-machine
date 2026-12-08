"""Assembly job: shot jobs, a numbered frame album, redo of only the named numbers (frame — a new seed, source — the
next donor), videos of motion shots, a shot dropping out."""

from itertools import count
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import paid
from core.knowledge import load
from core.models import Character, Decision, Exemplar, Job, JobStep, Shot, TelegramInbox, TelegramOutbox
from producer import engine, generators
from producer.adapters.base import Result
from producer.inputs import character_inputs
from producer.tools import runner
from studio import migrate

updates = count(50_000)
STEPS = [
    {"id": "frames", "fanout": "frame"},
    {"id": "frames_done", "join": "frames"},
    {
        "id": "frames_gate",
        "gate": "frames",
        "on_reject": {"frame": {"redo": "frames", "max": 2}, "source": {"redo": "frames", "max": 2}},
    },
    {"id": "clips", "fanout": "video"},
    {"id": "clips_done", "join": "clips", "on_fail": {"drop": True}},
]


class Fake:
    """Generators and tools: every step returns a file; Wan fails on the shots it is told to."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.n, self.submitted, self.fail_video_of = tmp, 0, [], set()

    def _file(self, ext: str) -> Path:
        self.n += 1
        f = self.tmp / f"f{self.n}.{ext}"
        f.write_bytes(b"\x00" * 16)
        return f

    def submit_task(self, card: dict, inputs: dict) -> str:
        self.submitted.append((card["id"], inputs))
        return f"T{len(self.submitted)}"

    def poll_task(self, card: dict, task_id: str, out_dir: Path) -> Result:
        source, inputs = self.submitted[int(task_id[1:]) - 1]
        wan = "wan" in str(source)
        if wan and any(stem in str(inputs.get("video")) for stem in self.fail_video_of):
            from producer.adapters.base import AdapterError

            raise AdapterError("OOM at the provider")
        return Result(files=[self._file("mp4" if wan else "png")], usd=0.1 if wan else 0)

    def tool(self, tool_id: str, inputs: dict, out_dir: Path, params: dict) -> Result:
        if tool_id == "clip":  # the clip name remembers the donor — the fake fails Wan by it
            f = self._file("mp4")
            return Result(files=[f.rename(f.with_name(f"clip_{Path(inputs['video']).stem}_{f.name}"))])
        return Result(files=[self._file("png")])


@pytest.fixture
def fake(s: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    if not s.get(Character, "mila"):
        migrate.import_character(s, migrate.load_seed("mila"))
    f = Fake(tmp_path)
    monkeypatch.setattr(engine, "session", paid.sessions_of(s))
    monkeypatch.setattr(generators, "card", lambda source: ({"id": source, "provider": {"kind": "runninghub"}}, "v1"))
    monkeypatch.setattr(generators, "paid", lambda c: False)
    monkeypatch.setattr(generators, "adapter", lambda c: f)
    monkeypatch.setattr(generators, "out_dir", lambda *a: tmp_path)
    monkeypatch.setattr(runner, "run", f.tool)
    return f


def story(s: Session, tmp: Path, kinds: str = "mmmmpp", min_shots: int = 4) -> Job:
    """An assembly job: shots 1..n, three donors each."""
    ex = Exemplar(platform="tiktok", post_id=f"d{next(updates)}", url="u", status="in_library")
    s.add(ex)
    s.flush()
    shots = []
    for k, kind in enumerate(kinds, 1):
        donors = []
        for d in range(3):
            f = tmp / f"donor_{k}_{d}.mp4"
            f.write_bytes(b"\x00")
            sh = Shot(exemplar_id=ex.id, t0=k * 10 + d, t1=k * 10 + d + 3, file=str(f), status="ready")
            s.add(sh)
            s.flush()
            donors.append(sh.id)
        shots.append({"n": k, "kind": "motion" if kind == "m" else "photo", "donors": donors, "seconds": 3.0})
    job = Job(
        character_id="mila",
        recipe_id="story_video",
        recipe_version="t",
        status="queued",
        params={"steps": STEPS, "shots": shots, "min_shots": min_shots, "inputs": character_inputs(s, "mila")},
    )
    s.add(job)
    s.flush()
    return job


def run(times: int = 12) -> None:
    for _ in range(times):
        engine.tick()


def kids(s: Session, job: Job, phase: str) -> list[Job]:
    rows = s.scalars(select(Job).where(Job.parent_id == job.id).order_by(Job.id)).all()
    return [c for c in rows if c.params["shot"]["phase"] == phase]


def decide(s: Session, job: Job, verdict: str, reasons: list[str] | None = None, text: str | None = None) -> None:
    gate = s.scalars(
        select(JobStep).where(JobStep.job_id == job.id, JobStep.kind == "gate", JobStep.status == "waiting")
    ).one()
    d = Decision(
        subject_type="job_step", subject_id=str(gate.id), gate="frames", verdict=verdict, reasons=reasons or [],
        text=text,
    )  # fmt: skip
    s.add(d)
    s.flush()
    s.add(
        TelegramInbox(update_id=next(updates), kind="callback", module="producer", action="decision", payload=str(d.id))
    )
    s.flush()


def test_parse_numbers() -> None:
    assert engine.parse_numbers("2 4 light; 5 source", "frame", [1, 2, 3, 4, 5]) == {
        2: "frame",
        4: "frame",
        5: "source",
    }
    assert engine.parse_numbers("", "source", [1, 2]) == {1: "source", 2: "source"}
    assert engine.parse_numbers("9", "frame", [1, 2]) == {1: "frame", 2: "frame"}  # unknown numbers mean all


def test_album_redo_only_named_shots_then_videos(s: Session, fake: Fake, tmp_path: Path) -> None:
    job = story(s, tmp_path)
    run()
    frames = kids(s, job, "frame")
    assert len(frames) == 6 and all(c.status == "done" for c in frames)
    assert {c.child_key for c in frames} == {f"{k}:frame:1" for k in range(1, 7)}
    card = s.scalars(select(TelegramOutbox).where(TelegramOutbox.subject_type == "job_step")).one()
    assert card.kind == "album" and len(card.media) == 6 and "5 — photo" in card.text
    assert s.get(Job, job.id).status == "waiting_owner"

    decide(s, job, "reject", ["frame.other"], "2 light; 5 source")
    run()
    frames = kids(s, job, "frame")
    redo = {c.child_key: c.params["shot"] for c in frames if c.params["shot"]["attempt"] == 2}
    assert set(redo) == {"2:frame:2", "5:frame:2"}
    assert (
        redo["2:frame:2"]["donor"] == 0 and redo["5:frame:2"]["donor"] == 1
    )  # frame — the same donor, source — the next one
    seeds = {c.child_key: c.params["inputs"]["seed"] for c in frames}
    assert seeds["2:frame:2"] == seeds["2:frame:1"] + 1
    albums = s.scalars(select(TelegramOutbox).where(TelegramOutbox.subject_type == "job_step")).all()
    assert len(albums) == 2 and len(albums[-1].media) == 6

    decide(s, job, "approve")
    run()
    videos = kids(s, job, "video")
    assert sorted(c.params["shot"]["n"] for c in videos) == [1, 2, 3, 4]  # photo shots get no video
    v2 = next(c for c in videos if c.params["shot"]["n"] == 2)
    assert v2.params["inputs"]["seconds"] == pytest.approx(3.8)  # shot seconds + a margin for the Wan tail
    assert v2.params["inputs"]["frame"] and v2.params["inputs"]["video"].endswith("donor_2_0.mp4")
    assert s.get(Job, job.id).status == "done"
    clips = s.scalars(select(JobStep).where(JobStep.job_id == job.id, JobStep.step == "clips_done")).one()
    assert sorted(clips.outputs["by_n"]) == ["1", "2", "3", "4"]


def test_failed_video_shot_drops_when_enough_left(s: Session, fake: Fake, tmp_path: Path) -> None:
    job = story(s, tmp_path)
    fake.fail_video_of = {"donor_3_0"}
    run()
    decide(s, job, "approve")
    run()
    assert s.get(Job, job.id).status == "done" and 3 in s.get(Job, job.id).params["dropped"]


def test_too_few_shots_left_fails_the_job(s: Session, fake: Fake, tmp_path: Path) -> None:
    job = story(s, tmp_path, kinds="mm", min_shots=2)
    fake.fail_video_of = {"donor_1_0"}
    run()
    decide(s, job, "approve")
    run()
    assert s.get(Job, job.id).status == "failed" and "1 shots left" in s.get(Job, job.id).error


def test_source_redo_runs_out_of_donors(s: Session, fake: Fake, tmp_path: Path) -> None:
    job = story(s, tmp_path, kinds="mmmm", min_shots=3)
    run()
    for _ in range(3):  # "another donor" three times for shot 1: there are only 3 donors
        decide(s, job, "reject", ["source.other"], "1")
        run()
    assert 1 in s.get(Job, job.id).params["dropped"]
    decide(s, job, "approve")
    run()
    assert s.get(Job, job.id).status == "done"


def test_part_recipes_are_not_post_recipes() -> None:
    k = load()
    assert k.recipes["shot_frame"].role == "part" and k.recipes["shot_video"].role == "part"
    from researcher import producibility

    assert set(producibility.all_recipes("video", {}, {})) == {"video_by_example"}


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        ([{"id": "a", "join": "frames"}], "join waits for a step that is not an earlier fanout"),
        (
            [{"id": "frames", "fanout": "frame"}, {"id": "g", "gate": "frames", "on_reject": {"any": {"redo": "x"}}}],
            "redo points to a step not an earlier fanout",
        ),
        ([{"id": "a", "fanout": "frame", "tool": "clip"}], "exactly one of tool"),
    ],
)
def test_assembly_recipe_is_checked(steps: list, expected: str) -> None:
    from pydantic import ValidationError

    from core.knowledge import Recipe

    with pytest.raises(ValidationError) as e:
        Recipe.model_validate(
            {"id": "x", "version": 1, "title": "x", "format": "by_example", "output": "video", "tier": "free",
             "needs": {"exemplar": True}, "steps": steps, "expected": {}}
        )  # fmt: skip
    assert expected in str(e.value)


def test_gate_card_kind() -> None:
    assert engine.card_kind(["a.png", "b.png"]) == "album"
    assert engine.card_kind(["clip.mp4"]) == "video"
    assert engine.card_kind(["frame.png"]) == "photo"  # a single shot frame goes as a photo, not as text
    assert engine.card_kind([]) == "text"

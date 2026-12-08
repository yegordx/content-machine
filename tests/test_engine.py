"""The job engine on a fake generator."""

from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import paid
from core.models import Decision, Job, JobStep, TelegramInbox
from producer import engine, generators
from producer.adapters.base import Result
from studio import migrate

updates = count(10_000)
CARD = {
    "id": "newgen",
    "title": "New motion transfer",
    "capability": "video_by_example",
    "provider": {"kind": "runninghub", "workflow_id": "x"},
    "params": {},
    "fields": [{"node": "1", "field": "video", "from": "input.video"}],
    "price": {"usd_per_second": 0.03},
}


class FakeAdapter:
    def __init__(self, tmp: Path) -> None:
        self.tmp, self.polls, self.submitted = tmp, {}, []

    def submit_task(self, card: dict, inputs: dict) -> str:
        tid = f"T{len(self.submitted) + 1}"
        self.submitted.append((tid, inputs))
        return tid

    def poll_task(self, card: dict, task_id: str, out_dir: Path) -> Result | None:
        self.polls[task_id] = self.polls.get(task_id, 0) + 1
        if self.polls[task_id] < 2:
            return None  # the first poll — still running
        f = self.tmp / f"{task_id}.mp4"
        f.write_bytes(b"\x00" * 64)
        return Result(files=[f], usd=0.4, seconds=600)


@pytest.fixture
def fake(s: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeAdapter:
    migrate.import_character(s, migrate.load_seed("mila")) if not s.get(
        __import__("core.models").models.Character, "mila"
    ) else None
    ad = FakeAdapter(tmp_path)
    monkeypatch.setattr(engine, "session", paid.sessions_of(s))
    monkeypatch.setattr(generators, "card", lambda source: (dict(CARD), "v1hash000000000"))
    monkeypatch.setattr(generators, "adapter", lambda c: ad)
    monkeypatch.setattr(generators, "out_dir", lambda *a: tmp_path)
    return ad


def decide(s: Session, subject: tuple[str, str], gate: str, verdict: str, reasons: list[str] | None = None) -> None:
    d = Decision(subject_type=subject[0], subject_id=str(subject[1]), gate=gate, verdict=verdict, reasons=reasons or [])
    s.add(d)
    s.flush()
    s.add(
        TelegramInbox(update_id=next(updates), kind="callback", module="producer", action="decision", payload=str(d.id))
    )
    s.flush()


def gates(s: Session) -> list[JobStep]:
    return list(
        s.scalars(select(JobStep).where(JobStep.kind == "gate", JobStep.status == "waiting").order_by(JobStep.id))
    )


def test_frame_reason_retries_then_fails(s: Session, fake: FakeAdapter) -> None:
    steps = [
        {"id": "frame", "capability": "video_by_example"},
        {"id": "frame_gate", "gate": "frame", "on_reject": {"frame": {"retry": "frame", "max": 2}, "source": "fail"}},
    ]
    job = Job(
        character_id="mila", recipe_id="x", recipe_version="v", purpose="test", params={"steps": steps, "inputs": {}}
    )
    s.add(job)
    s.flush()
    for attempt in range(3):
        for _ in range(4):
            engine.tick()
        g = gates(s)
        assert len(g) == 1, f"attempt {attempt + 1}"
        decide(s, ("job_step", g[0].id), "frame", "reject", ["frame.hair"])
        engine.tick()
    s.refresh(job)
    assert job.status == "failed" and "after 3 attempts" in job.error
    assert len(fake.submitted) == 3  # the frame was redone twice, the third 👎 — a failure


def test_source_reason_fails_without_retry(s: Session, fake: FakeAdapter) -> None:
    steps = [
        {"id": "frame", "capability": "video_by_example"},
        {"id": "frame_gate", "gate": "frame", "on_reject": {"frame": {"retry": "frame", "max": 2}, "source": "fail"}},
    ]
    job = Job(
        character_id="mila", recipe_id="x", recipe_version="v", purpose="test", params={"steps": steps, "inputs": {}}
    )
    s.add(job)
    s.flush()
    for _ in range(4):
        engine.tick()
    decide(s, ("job_step", gates(s)[0].id), "frame", "reject", ["source.cuts"])
    engine.tick()
    s.refresh(job)
    assert job.status == "failed" and len(fake.submitted) == 1


def test_cancel_requested_waits_for_step_boundary(s: Session, fake: FakeAdapter) -> None:
    steps = [
        {"id": "gen", "capability": "video_by_example"},
        {"id": "g", "gate": "video", "on_reject": {"any": "fail"}},
    ]
    job = Job(
        character_id="mila", recipe_id="x", recipe_version="v", purpose="test", params={"steps": steps, "inputs": {}}
    )
    s.add(job)
    s.flush()
    engine.tick()  # the task is submitted — paid
    job.cancel_requested = True
    s.flush()
    engine.tick()  # poll: still running
    engine.tick()  # the task is finished — paid work is not thrown away
    engine.tick()  # step boundary: the gate does not open, the job is cancelled
    s.refresh(job)
    assert job.status == "cancelled"
    assert (
        s.scalars(select(JobStep).where(JobStep.job_id == job.id, JobStep.kind == "generator")).one().status == "done"
    )


def test_paused_module_keeps_step_pending(s: Session, fake: FakeAdapter) -> None:
    from core import fuses

    fuses.pause(s, "producer", "test")
    steps = [{"id": "gen", "capability": "video_by_example"}]
    job = Job(
        character_id="mila", recipe_id="x", recipe_version="v", purpose="test", params={"steps": steps, "inputs": {}}
    )
    s.add(job)
    s.flush()
    engine.tick()
    step = s.scalars(select(JobStep).where(JobStep.job_id == job.id)).one()
    assert step.status == "pending" and fake.submitted == []
    _ = SimpleNamespace


def test_owner_retry_restarts_only_failed_step(s: Session, fake: FakeAdapter) -> None:
    from producer.adapters.base import AdapterError

    steps = [{"id": "gen", "capability": "video_by_example"}]
    job = Job(
        character_id="mila",
        recipe_id="x",
        recipe_version="v",
        purpose="test",
        params={"steps": steps, "inputs": {"seed": 5}},
    )
    s.add(job)
    s.flush()
    good = fake.poll_task

    def crash(card: dict, task_id: str, out_dir: Path) -> Result | None:
        raise AdapterError("RunningHub: task failed: OOM_KILLED")

    fake.poll_task = crash
    engine.tick()  # submitted
    engine.tick()  # failed
    engine.tick()  # the job is closed
    s.refresh(job)
    assert job.status == "failed"
    assert "retry from step gen" in engine.retry(s, job.id)
    assert "only a failed job" in engine.retry(s, job.id)  # the second time — already queued
    fake.poll_task = good
    for _ in range(4):
        engine.tick()
    s.refresh(job)
    rows = s.scalars(select(JobStep).where(JobStep.job_id == job.id).order_by(JobStep.n)).all()
    assert job.status == "done" and [r.status for r in rows] == ["failed", "done"]
    assert fake.submitted[1][1]["seed"] == 6  # a new run — with another seed

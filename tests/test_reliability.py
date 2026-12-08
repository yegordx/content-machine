"""Core reliability: work time instead of wall time, "retry later" instead of "broken", one live story per idea —
and one machine run on fake generators through the real database: with a pause in the middle, a restart during a
step, a provider failure and a manual retry."""

from datetime import datetime, timedelta
from itertools import count
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from core import clock, fuses, kv, paid, status, worktime
from core.models import Account, Character, Decision, Idea, Job, JobStep, PlanSlot, TelegramInbox
from producer import engine, generators
from producer.adapters.base import AdapterError, Result, RetryLater
from studio import migrate

ids = count(50_000)
CARD = {
    "id": "newgen",
    "title": "Paid generator",
    "capability": "video_by_example",
    "provider": {"kind": "runninghub", "workflow_id": "x"},
    "params": {},
    "fields": [],
    "price": {"usd_per_second": 0.03},
}
GATED = [
    {"id": "gen", "capability": "video_by_example"},
    {"id": "g", "gate": "video", "on_reject": {"any": "fail"}},
]


class Clock:
    """Test clock: moved by hand, as if hours or days passed."""

    def __init__(self) -> None:
        self.t = datetime.now(clock.now().tzinfo)

    def __call__(self) -> datetime:
        return self.t

    def go(self, **kw: float) -> datetime:
        self.t += timedelta(**kw)
        return self.t


class Fake:
    """A fake provider: the failure scenario is given by lists — what to raise on submit and on poll."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.submitted, self.polls = tmp, [], {}
        self.submit_fail: list[BaseException] = []
        self.poll_fail: list[BaseException] = []
        self.polls_to_finish = 2

    def submit_task(self, card: dict, inputs: dict) -> str:
        if self.submit_fail:
            raise self.submit_fail.pop(0)
        tid = f"T{len(self.submitted) + 1}"
        self.submitted.append((tid, inputs))
        return tid

    def poll_task(self, card: dict, task_id: str, out_dir: Path) -> Result | None:
        if self.poll_fail:
            raise self.poll_fail.pop(0)
        self.polls[task_id] = self.polls.get(task_id, 0) + 1
        if self.polls[task_id] < self.polls_to_finish:
            return None
        f = self.tmp / f"{task_id}.mp4"
        f.write_bytes(b"\x00" * 64)
        return Result(files=[f], usd=0.4, seconds=60)


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(clock, "now", c)
    return c


@pytest.fixture
def fake(s: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    if not s.get(Character, "mila"):
        migrate.import_character(s, migrate.load_seed("mila"))
    ad = Fake(tmp_path)
    monkeypatch.setattr(engine, "session", paid.sessions_of(s))
    monkeypatch.setattr(generators, "card", lambda source: (dict(CARD), "v1hash000000000"))
    monkeypatch.setattr(generators, "adapter", lambda c: ad)
    monkeypatch.setattr(generators, "out_dir", lambda *a: tmp_path)
    monkeypatch.setattr(generators, "balance", lambda c: None)
    return ad


def new_job(s: Session, steps: list[dict] | None = None, **kw: object) -> Job:
    job = Job(
        character_id="mila",
        recipe_id="x",
        recipe_version="v",
        purpose=str(kw.pop("purpose", "test")),
        params={"steps": steps or [{"id": "gen", "capability": "video_by_example"}], "inputs": {}},
        **kw,
    )
    s.add(job)
    s.flush()
    return job


def gen_step(s: Session, job: Job) -> JobStep:
    return s.scalars(select(JobStep).where(JobStep.job_id == job.id, JobStep.kind == "generator")).all()[-1]


def approve(s: Session, step: JobStep) -> None:
    d = Decision(subject_type="job_step", subject_id=str(step.id), gate="video", verdict="approve", reasons=[])
    s.add(d)
    s.flush()
    s.add(TelegramInbox(update_id=next(ids), kind="callback", module="producer", action="decision", payload=str(d.id)))
    s.flush()


# ── Rule 1: work time ────────────────────────────────────────────────────────────────────────────────────────


def test_worktime_skips_pause_downtime_and_old_pause(s: Session) -> None:
    t0 = clock.now()
    fuses.pause(s, "producer", "test", at=t0 + timedelta(hours=1))
    fuses.resume(s, "producer", at=t0 + timedelta(hours=3))
    assert worktime.worked(s, "producer", t0, t0 + timedelta(hours=4)) == pytest.approx(2 * 3600)
    kv.put(s, "hb:producer", {"at": (t0 + timedelta(hours=4)).isoformat()})  # the machine was switched off
    assert worktime.note_start(s, "producer", t0 + timedelta(hours=10)) == pytest.approx(6 * 3600)
    assert worktime.worked(s, "producer", t0, t0 + timedelta(hours=11)) == pytest.approx(3 * 3600)
    # a pause set before work time was tracked counts from its own start
    kv.put(s, "fuse:brain", {"reason": "old pause", "at": t0.isoformat(), "data": {}})
    worktime.note_start(s, "brain", t0 + timedelta(hours=2))
    assert worktime.worked(s, "brain", t0, t0 + timedelta(hours=2)) == 0
    fuses.resume(s, "brain", at=t0 + timedelta(hours=2))
    assert worktime.worked(s, "brain", t0, t0 + timedelta(hours=5)) == pytest.approx(3 * 3600)


def test_gate_waits_while_factory_paused(s: Session, fake: Fake, now: Clock) -> None:
    job = new_job(s, GATED)
    for _ in range(5):
        engine.tick()
    assert s.get(Job, job.id).status == "waiting_owner"
    fuses.pause(s, "producer", "the owner stopped the factory")
    engine.tick(now.go(days=5))
    assert s.get(Job, job.id).status == "waiting_owner"  # 5 days of pause are not "3 days without an answer"
    fuses.resume(s, "producer")
    engine.tick(now.go(days=2))
    assert s.get(Job, job.id).status == "waiting_owner"
    engine.tick(now.go(days=1, hours=1))
    assert s.get(Job, job.id).status == "cancelled"  # 3 work days without an answer


def test_restart_collects_result_before_stuck_check(s: Session, fake: Fake, now: Clock) -> None:
    """A step is submitted, the machine is off for 5 h: after start the result is collected, not "hangs for 3 h"."""
    job = new_job(s)
    engine.tick()
    assert gen_step(s, job).status == "running"
    kv.put(s, "hb:producer", {"at": now().isoformat()})
    now.go(hours=5)
    worktime.note_start(s, "producer")
    engine.tick()  # the first poll — still running; the stuck check after the poll: downtime does not count
    assert gen_step(s, job).status == "running"
    engine.tick()
    engine.tick()
    assert gen_step(s, job).status == "done" and s.get(Job, job.id).status == "done"


def test_really_stuck_step_still_stops(s: Session, fake: Fake, now: Clock) -> None:
    fake.polls_to_finish = 10**6
    job = new_job(s)
    engine.tick()
    engine.tick(now.go(hours=3, minutes=5))
    assert gen_step(s, job).status == "failed" and "hangs" in gen_step(s, job).error


# ── Rule 2: "retry later" and "broken" ──────────────────────────────────────────────────────────────────────


def test_busy_provider_retries_later_then_succeeds(s: Session, fake: Fake, now: Clock) -> None:
    fake.submit_fail = [RetryLater("queue is full"), httpx.ConnectError("network blinked")]
    job = new_job(s)
    engine.tick()
    step = gen_step(s, job)
    assert step.status == "pending" and step.outputs["retry_later"]["n"] == 1 and "retry 1/3" in step.error
    engine.tick(now.go(minutes=1))
    assert fake.submit_fail and fake.submitted == []  # the 5-minute pause has not passed — not submitting
    engine.tick(now.go(minutes=5))  # the second failure — network: the request did not go out
    assert gen_step(s, job).outputs["retry_later"]["n"] == 2
    engine.tick(now.go(minutes=16))
    assert gen_step(s, job).status == "running" and gen_step(s, job).error is None
    for _ in range(3):  # poll, poll, end of the job
        engine.tick()
    assert s.get(Job, job.id).status == "done" and len(fake.submitted) == 1


def test_retries_end_after_max(s: Session, fake: Fake, now: Clock) -> None:
    fake.submit_fail = [RetryLater("busy")] * 4
    job = new_job(s)
    for minutes in (0, 6, 16, 46):
        engine.tick(now.go(minutes=minutes))
    step = gen_step(s, job)
    assert step.status == "failed" and "not submitted" in step.error and fake.submitted == []
    engine.tick()
    assert s.get(Job, job.id).status == "failed"


def test_unclear_paid_submit_is_not_repeated(s: Session, fake: Fake, now: Clock) -> None:
    """No answer came — the task may have been created: a retry would pay twice. The step fails with a hint to check."""
    fake.submit_fail = [httpx.ReadTimeout("no answer")]
    job = new_job(s)
    engine.tick()
    step = gen_step(s, job)
    assert step.status == "failed" and "unclear whether the task was created" in step.error


def test_broken_input_fails_at_once(s: Session, fake: Fake) -> None:
    fake.submit_fail = [AdapterError("the job has no frame")]
    job = new_job(s)
    engine.tick()
    assert gen_step(s, job).status == "failed" and "retry_later" not in gen_step(s, job).outputs


def test_provider_side_failure_resubmits_and_poll_blink_waits(s: Session, fake: Fake, now: Clock) -> None:
    job = new_job(s)
    engine.tick()  # task T1
    fake.poll_fail = [httpx.ConnectError("network"), RetryLater("provider: a failure on their side, not charged")]
    engine.tick()  # the network blinked on poll — the task is alive
    assert gen_step(s, job).status == "running" and gen_step(s, job).external_task_id == "T1"
    engine.tick()  # the task died at the provider unpaid — the step waits and is submitted again
    step = gen_step(s, job)
    assert step.status == "pending" and step.external_task_id is None and step.outputs["tasks_lost"] == ["T1"]
    for minutes in (6, 0, 0, 0):
        engine.tick(now.go(minutes=minutes))
    assert s.get(Job, job.id).status == "done" and [t for t, _ in fake.submitted] == ["T1", "T2"]


def test_engine_blink_does_not_kill_job(s: Session, fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    job = new_job(s)
    real = engine.advance
    fails = [OperationalError("SELECT", {}, Exception("database busy"))]

    def flaky(sess: Session, j: Job, at: datetime) -> str:
        if fails:
            raise fails.pop()
        return real(sess, j, at)

    monkeypatch.setattr(engine, "advance", flaky)
    assert engine.tick()["later"] == 1
    assert s.get(Job, job.id).status == "queued" and s.get(Job, job.id).params["engine_errors"] == 1
    engine.tick()
    assert "engine_errors" not in s.get(Job, job.id).params  # the tick passed — the count starts from zero

    def bug(sess: Session, j: Job, at: datetime) -> str:
        raise KeyError("a bug in the code")

    monkeypatch.setattr(engine, "advance", bug)
    engine.tick()
    assert s.get(Job, job.id).status == "failed"  # a bug in the code is "broken", not retried


# ── One live story per idea ─────────────────────────────────────────────────────────────────────────────────


def idea_and_slot(s: Session) -> tuple[Idea, PlanSlot]:
    idea = Idea(character_id="mila", platform="tiktok", origin="trend", recipe_id="x", recipe_version="v",
                card_version=1, content={"kind": "story"}, score_snapshot={}, llm={}, status="approved")  # fmt: skip
    acc = Account(character_id="mila", channel="tiktok", platform="tiktok", handle=f"h{next(ids)}",
                  status="active", timezone="America/New_York", posting_windows=[])  # fmt: skip
    s.add_all([idea, acc])
    s.flush()
    t = clock.now()
    slot = PlanSlot(character_id="mila", account_id=acc.id, date=t.date(), index=next(ids) % 1000,
                    target_at=t + timedelta(hours=5), deadline=t + timedelta(hours=4), format="video",
                    tier="free", status="open", window={})  # fmt: skip
    s.add(slot)
    s.flush()
    return idea, slot


def test_one_live_story_per_idea(s: Session, fake: Fake) -> None:
    from brain import dispatcher

    idea, slot = idea_and_slot(s)
    old = new_job(s, purpose="production", idea_id=idea.id)
    s.add(JobStep(job_id=old.id, n=1, step="gen", kind="generator", tool="newgen", status="failed", inputs={}))
    status.move(s, old, "failed", "test", "network")
    newer = new_job(s, purpose="production", idea_id=idea.id)
    assert "not starting a second one" in engine.retry(s, old.id)  # one idea is never paid twice
    assert s.get(Job, old.id).status == "failed"

    status.move(s, newer, "cancelled", "test", "cancelled")
    assert "retry" in engine.retry(s, old.id)  # no other live jobs — a retry is allowed
    before = s.scalar(select(Job.id).order_by(Job.id.desc()).limit(1))
    assert dispatcher.assign(s, clock.now()) == 1
    assert s.scalar(select(Job.id).order_by(Job.id.desc()).limit(1)) == before  # no second job
    assert slot.status == "assigned" and s.get(Job, old.id).params["slot_id"] == slot.id
    assert dispatcher.idea_job(s, idea.id).id == old.id  # the slot follows the live job, not the latest


# ── End-to-end run: pause, restart, provider failure, manual retry ─────────────────────────────────────────


def test_factory_run_on_fakes(s: Session, fake: Fake, now: Clock) -> None:
    steps = [
        {"id": "gen", "capability": "video_by_example"},
        {"id": "g", "gate": "video", "on_reject": {"any": "fail"}},
        {"id": "gen2", "capability": "video_by_example"},
    ]
    job = new_job(s, steps)
    fuses.pause(s, "producer", "owner: stop")  # a pause before the first spend
    engine.tick()
    assert gen_step(s, job).status == "pending" and fake.submitted == []
    fuses.resume(s, "producer")
    engine.tick(now.go(minutes=1))  # submitted
    kv.put(s, "hb:producer", {"at": now().isoformat()})  # a machine restart in the middle of a step: 6 h downtime
    now.go(hours=6)
    worktime.note_start(s, "producer")
    for _ in range(3):
        engine.tick()
    assert gen_step(s, job).status == "done" and s.get(Job, job.id).status == "waiting_owner"
    gate = s.scalars(select(JobStep).where(JobStep.job_id == job.id, JobStep.kind == "gate")).one()
    approve(s, gate)
    fake.submit_fail = [RetryLater("RunningHub: TASK_QUEUE_MAXED")]
    engine.tick(now.go(minutes=1))  # 👍 applied
    engine.tick()  # the second step: the provider queue is full — later
    assert gen_step(s, job).status == "pending" and gen_step(s, job).outputs["retry_later"]["n"] == 1
    fake.poll_fail = [AdapterError("RunningHub: task failed: OOM")]  # "broken": the step and the job fail
    engine.tick(now.go(minutes=6))
    engine.tick()
    engine.tick()
    assert s.get(Job, job.id).status == "failed"
    assert "retry from step gen2" in engine.retry(s, job.id)  # a manual retry — from the failed step, 👍 stays
    for _ in range(4):
        engine.tick()
    rows = s.scalars(select(JobStep).where(JobStep.job_id == job.id).order_by(JobStep.n)).all()
    assert s.get(Job, job.id).status == "done"
    assert [(r.step, r.status) for r in rows] == [("gen", "done"), ("g", "approved"), ("gen2", "failed"),
                                                  ("gen2", "done")]  # fmt: skip
    assert len(fake.submitted) == 3 and float(s.get(Job, job.id).cost_usd) == pytest.approx(0.8)

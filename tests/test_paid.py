"""A paid call: the task id is written before waiting; a restart does not pay a second time."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import fuses, paid
from core.models import Cost, Event
from tests.factories import job_with_step


def never(_: dict) -> str:
    pytest.fail("the task was submitted again — double payment")


def test_crash_while_waiting_resumes_without_resubmit(s: Session) -> None:
    job, step = job_with_step(s)
    sessions = paid.sessions_of(s)

    def crash(task_id: str) -> paid.Result:
        raise RuntimeError("the process died while waiting")

    with pytest.raises(RuntimeError):
        paid.run_step(
            step.id, module="producer", service="runninghub", submit=lambda i: "T-1", wait=crash, sessions=sessions
        )
    s.refresh(step)
    assert step.external_task_id == "T-1" and step.status == "running"
    assert "submitting_at" not in step.outputs
    assert s.scalars(select(Cost).where(Cost.step_id == step.id)).all() == []

    done = paid.run_step(
        step.id,
        module="producer",
        service="runninghub",
        submit=never,
        wait=lambda t: paid.Result({"video": "v.mp4"}, 0.39, 15, "s"),
        sessions=sessions,
    )
    assert done.status == "done" and done.outputs["video"] == "v.mp4"
    cost = s.scalars(select(Cost).where(Cost.step_id == step.id)).one()
    assert float(cost.usd) == 0.39 and cost.job_id == job.id and cost.meta["external_task_id"] == "T-1"
    s.refresh(job)
    assert float(job.cost_usd) == 0.39

    again = paid.run_step(step.id, module="producer", service="runninghub", submit=never, wait=never, sessions=sessions)
    assert again.status == "done"
    assert len(s.scalars(select(Cost).where(Cost.step_id == step.id)).all()) == 1


def test_interrupted_submit_fails_instead_of_paying_twice(s: Session) -> None:
    _, step = job_with_step(s)
    step.outputs = {"submitting_at": "2026-11-26T10:00:00+00:00"}
    s.flush()
    with pytest.raises(paid.SubmitInterrupted):
        paid.run_step(
            step.id, module="producer", service="runninghub", submit=never, wait=never, sessions=paid.sessions_of(s)
        )
    s.refresh(step)
    assert step.status == "failed" and "dashboard" in step.error
    assert s.scalars(select(Event).where(Event.kind == "paid", Event.level == "error")).first()


def test_paused_module_does_not_submit(s: Session) -> None:
    _, step = job_with_step(s)
    fuses.pause(s, "producer", "test")
    with pytest.raises(paid.NotAllowed):
        paid.run_step(
            step.id, module="producer", service="runninghub", submit=never, wait=never, sessions=paid.sessions_of(s)
        )
    s.refresh(step)
    assert step.status == "running" and step.attempts == 0

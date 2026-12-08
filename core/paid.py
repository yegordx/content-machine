"""A paid call of a job step:

1. before submitting — a "submitting" mark and a commit;
2. submit the task to the service, write external_task_id and commit;
3. wait for the result outside a transaction;
4. result, cost and step status — in one transaction.

After a restart a step with external_task_id picks up the paid task and does not create a new one. A step with the
"submitting" mark but no id is never resubmitted: the task may have been created and paid — the step fails with an
alert, and the owner checks the service dashboard.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from core import clock, costs, events, fuses, status
from core.db import session
from core.models import Job, JobStep

SessionFactory = Callable[[], AbstractContextManager[Session]]


@dataclass
class Result:
    outputs: dict[str, Any]
    usd: float | Decimal
    units: float = 0
    unit: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


class NotAllowed(RuntimeError):
    """A fuse blocks: the module is paused or spending is abnormal. The step stays running and waits."""


class SubmitInterrupted(RuntimeError):
    """Submitting was interrupted before the id was written — retrying could pay twice."""


def run_step(
    step_id: int,
    *,
    module: str,
    service: str,
    submit: Callable[[dict[str, Any]], str],
    wait: Callable[[str], Result],
    sessions: SessionFactory = session,
) -> JobStep:
    """Bring a paid step to done. The step is already running (the job engine moves it there)."""
    stop: Exception | None = None  # a pause and a step failure are committed before the exception
    with sessions() as s:
        step = s.get(JobStep, step_id, with_for_update=True)
        if step is None:
            raise LookupError(f"step {step_id} not found")
        if step.status == "done":
            return step
        if step.status != "running":
            raise RuntimeError(f"step {step_id} is {step.status}, expected running")
        task_id = step.external_task_id
        if not task_id:
            if step.outputs.get("submitting_at"):
                _interrupted(s, step, module)
                stop = SubmitInterrupted(f"step {step_id}: submitting was interrupted before the id was written")
            elif not fuses.can_spend(s, module):
                stop = NotAllowed(f"{module}: a fuse blocks the paid step")
            else:
                step.outputs = {**step.outputs, "submitting_at": clock.now().isoformat()}
                step.attempts += 1
                inputs = dict(step.inputs)
    if stop:
        raise stop

    if not task_id:
        task_id = submit(inputs)
        with sessions() as s:
            step = s.get(JobStep, step_id, with_for_update=True)
            step.external_task_id = task_id
            step.outputs = {k: v for k, v in step.outputs.items() if k != "submitting_at"}

    result = wait(task_id)

    with sessions() as s:
        step = s.get(JobStep, step_id, with_for_update=True)
        if step.status == "done":  # another process was faster
            return step
        job = s.get(Job, step.job_id, with_for_update=True)
        usd = Decimal(str(result.usd))
        step.outputs = {**step.outputs, **result.outputs}
        step.cost_usd = (step.cost_usd or Decimal(0)) + usd
        job.cost_usd = (job.cost_usd or Decimal(0)) + usd
        costs.record(
            s,
            module,
            service,
            usd,
            result.units,
            result.unit,
            character_id=job.character_id,
            job_id=job.id,
            step_id=step.id,
            meta={"external_task_id": task_id, **result.meta},
        )
        status.move(s, step, "done", module)
        return step


def _interrupted(s: Session, step: JobStep, module: str) -> None:
    step.error = "submit interrupted before the task id was written — check the service dashboard for a paid task"
    status.move(s, step, "failed", module, step.error)
    events.log(s, module, "error", "paid", f"job {step.job_id}, step {step.step}: {step.error}", {"step_id": step.id})


def sessions_of(s: Session) -> SessionFactory:
    """A factory for tests and nested calls: one session, "commit" saves a savepoint."""
    from contextlib import contextmanager

    @contextmanager
    def factory() -> Iterator[Session]:
        yield s
        s.commit()

    return factory

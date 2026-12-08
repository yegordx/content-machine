"""Fuses are not limits but protection from failures (knowledge/settings.yaml, safeguards):

- the service balance is too low for a run → the task waits, alert;
- a task hangs for more than 3 h → stop, alert;
- a module spent three times its usual hour → module pause, alert. The owner lifts the pause.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import clock, costs, events, kv, status, worktime
from core.knowledge import knowledge
from core.models import Job, JobStep
from core.telegram.outbox import button


def _cfg():
    return knowledge().settings.safeguards


# ── Module pause ─────────────────────────────────────────────────────────────────────────────────────────────────


def paused(s: Session, module: str) -> dict[str, Any] | None:
    return kv.get(s, f"fuse:{module}")


def pause(s: Session, module: str, reason: str, data: dict[str, Any] | None = None, at: datetime | None = None) -> None:
    at = at or clock.now()
    kv.put(s, f"fuse:{module}", {"reason": reason, "at": at.isoformat(), "data": data or {}})
    worktime.idle_from(s, module, at)  # while the module is paused, deadlines stand still
    resume_button = [[button("▶️ Resume", f"f|resume|{module}")]]
    text = f"module {module} paused: {reason}"
    events.log(s, "core", "error", "fuse", text, {"module": module, **(data or {})}, buttons=resume_button)


def resume(s: Session, module: str, actor: str = "owner", at: datetime | None = None) -> bool:
    """Lift the pause. The owner has already seen the spending so far — it no longer counts as a spike."""
    if not paused(s, module):
        return False
    kv.delete(s, f"fuse:{module}")
    kv.put(s, f"fuse_resumed:{module}", {"at": (at or clock.now()).isoformat(), "by": actor})
    worktime.idle_until(s, module, at)
    events.log(s, "core", "info", "fuse", f"module {module} works again ({actor})", {"module": module})
    return True


# ── Abnormal spending ────────────────────────────────────────────────────────────────────────────────────────────


def usual_hour(s: Session, module: str, at: datetime | None = None) -> Decimal:
    """The module's usual hour: spending over baseline_days before the last hour ÷ number of hours."""
    c = _cfg().cost_anomaly
    end = (at or clock.now()) - timedelta(hours=1)
    total = costs.spent(s, module=module, since=end - timedelta(days=c.baseline_days), until=end)
    return total / (c.baseline_days * 24)


def anomaly(s: Session, module: str, at: datetime | None = None) -> dict[str, Any] | None:
    """Spending of the last hour above factor × max(usual hour, floor) — a breakdown, else None."""
    at = at or clock.now()
    c = _cfg().cost_anomaly
    since = at - timedelta(hours=1)
    if resumed := kv.get(s, f"fuse_resumed:{module}"):
        since = max(since, datetime.fromisoformat(resumed["at"]))
    last = costs.spent(s, module=module, since=since, until=at + timedelta(microseconds=1))
    usual = usual_hour(s, module, at)
    threshold = Decimal(str(c.factor)) * max(usual, Decimal(str(c.floor(module))))
    if last > threshold:
        return {"last_hour": float(last), "usual_hour": float(usual), "threshold": float(threshold)}
    return None


def can_spend(s: Session, module: str, at: datetime | None = None) -> bool:
    """Before a paid step: the module is not paused and spending is normal. An anomaly pauses it and alerts."""
    if paused(s, module):
        return False
    if found := anomaly(s, module, at):
        reason = (
            f"${found['last_hour']:.2f} in an hour — over ${found['threshold']:.2f} "
            f"(usually ${found['usual_hour']:.2f})"
        )
        pause(s, module, reason, found, at)
        return False
    return True


# ── Service balance ──────────────────────────────────────────────────────────────────────────────────────────────


def balance_ok(
    s: Session, module: str, service: str, balance_usd: float, need_usd: float, at: datetime | None = None
) -> bool:
    """Is there enough money for a run. No — the task waits, an alert at most once per 6 h."""
    if balance_usd >= need_usd:
        return True
    text = f"{service} balance ${balance_usd:.2f}, a run needs ${need_usd:.2f} — tasks wait for a top-up"
    events.alert_once(s, f"balance:{service}", module, text, data={"balance": balance_usd, "need": need_usd}, at=at)
    return False


# ── Stuck tasks ──────────────────────────────────────────────────────────────────────────────────────────────────


def stuck_steps(s: Session, at: datetime | None = None, module: str = "producer") -> list[JobStep]:
    """Steps running for more than stuck_task_hours of the module's working time: pauses and machine downtime do not
    count. While a step waits for an external service, its row is not updated. Waiting for assembly children (join)
    does not count: a child may hang, and this same fuse stops it."""
    at = at or clock.now()
    limit = _cfg().stuck_task_hours * 3600
    edge = at - timedelta(seconds=limit)
    q = (
        select(JobStep)
        # join waits for children,
        .where(JobStep.status == "running", JobStep.updated_at < edge, JobStep.kind != "join")
        .with_for_update(skip_locked=True)  # they have their own fuse
    )
    return [x for x in s.scalars(q) if worktime.worked(s, module, x.updated_at, at) >= limit]


def fail_stuck(s: Session, actor: str = "producer", at: datetime | None = None) -> int:
    """Stop stuck steps and their jobs, an alert for each."""
    hours = _cfg().stuck_task_hours
    n = 0
    for step in stuck_steps(s, at, actor):
        step.error = f"hangs for more than {hours:g} h"
        status.move(s, step, "failed", actor, step.error)
        job = s.get(Job, step.job_id, with_for_update=True)
        if job and job.status in ("running", "waiting_owner"):
            job.error = f"step {step.step}: {step.error}"
            status.move(s, job, "failed", actor, job.error)
        events.log(
            s,
            actor,
            "error",
            "stuck",
            f"job {step.job_id}, step {step.step}: hangs for more than {hours:g} h — stopped",
            {"job_id": step.job_id, "step_id": step.id, "external_task_id": step.external_task_id},
        )
        n += 1
    return n

"""Fuses: abnormal spending, balance, stuck tasks; Researcher daily limits."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from core import costs, fuses
from core.models import Cost, Event, JobStep, TelegramOutbox
from tests.factories import job_with_step

NOW = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)


def spend(s: Session, module: str, usd: float, at: datetime) -> None:
    c = costs.record(s, module, "gemini", usd)
    c.created_at = at
    s.flush()


def alerts(s: Session) -> int:
    return s.scalar(select(func.count()).select_from(TelegramOutbox)) or 0


def test_cost_spike_pauses_module_once(s: Session) -> None:
    for h in range(6, 7 * 24, 6):  # usual background: $0.02 every 6 h
        spend(s, "brain", 0.02, NOW - timedelta(hours=h))
    assert fuses.can_spend(s, "brain", NOW)

    for m in (5, 20, 40):  # a spike: $1.5 in the last hour with a threshold of 3 × $0.25
        spend(s, "brain", 0.5, NOW - timedelta(minutes=m))
    assert fuses.anomaly(s, "brain", NOW)["last_hour"] == 1.5
    assert not fuses.can_spend(s, "brain", NOW)
    assert fuses.paused(s, "brain")["reason"].startswith("$1.50 in an hour")
    sent = alerts(s)
    assert sent == 1

    assert not fuses.can_spend(s, "brain", NOW)  # the pause holds, no second alert
    assert alerts(s) == sent
    assert fuses.can_spend(s, "researcher", NOW)  # another module keeps working


def test_resume_forgives_the_spike_already_seen(s: Session) -> None:
    for m in (5, 20, 40):
        spend(s, "producer", 1.5, NOW - timedelta(minutes=m))
    assert not fuses.can_spend(s, "producer", NOW)
    assert fuses.resume(s, "producer", at=NOW)
    assert fuses.can_spend(s, "producer", NOW)


def test_floor_ignores_normal_video_burst(s: Session) -> None:
    for m in (10, 30):  # two finished videos in one hour are normal for the Producer
        spend(s, "producer", 0.5, NOW - timedelta(minutes=m))
    assert fuses.can_spend(s, "producer", NOW)


def test_low_balance_waits_and_alerts_once(s: Session) -> None:
    assert fuses.balance_ok(s, "producer", "runninghub", 5.0, 1.0)
    assert not fuses.balance_ok(s, "producer", "runninghub", 0.4, 1.0, at=NOW)
    assert not fuses.balance_ok(s, "producer", "runninghub", 0.4, 1.0, at=NOW + timedelta(hours=1))
    assert alerts(s) == 1
    assert not fuses.balance_ok(s, "producer", "runninghub", 0.4, 1.0, at=NOW + timedelta(hours=7))
    assert alerts(s) == 2


def test_stuck_step_is_stopped(s: Session) -> None:
    job, step = job_with_step(s)
    s.execute(update(JobStep).where(JobStep.id == step.id).values(updated_at=NOW - timedelta(hours=4)))
    assert fuses.fail_stuck(s, at=NOW) == 1
    s.refresh(step)
    s.refresh(job)
    assert step.status == "failed" and job.status == "failed"
    assert "hangs for more than 3 h" in job.error
    assert s.scalars(select(Event).where(Event.kind == "stuck")).one().level == "error"
    assert fuses.fail_stuck(s, at=NOW) == 0


def test_waiting_for_pieces_is_not_stuck(s: Session) -> None:
    job, step = job_with_step(s)
    step.kind = "join"  # an assembly waits for its shots: shots have their own fuse
    s.flush()
    s.execute(update(JobStep).where(JobStep.id == step.id).values(updated_at=NOW - timedelta(hours=6)))
    assert fuses.fail_stuck(s, at=NOW) == 0


def test_daily_limit_by_owner_day(s: Session) -> None:
    day = datetime(2026, 11, 26, 23, 0, tzinfo=UTC)  # owner midnight
    spend(s, "researcher", 0.9, day - timedelta(minutes=5))  # still yesterday for the owner
    spend(s, "researcher", 0.6, day + timedelta(minutes=5))
    calib = costs.record(s, "researcher", "gemini", 5.0, meta={"calibration": True})
    calib.created_at = day + timedelta(minutes=6)
    s.flush()
    at = day + timedelta(hours=1)
    assert float(costs.spent_today(s, "researcher", at=at)) == 0.6
    assert costs.within_limit(s, 1.0, "researcher", at=at)
    assert not costs.within_limit(s, 0.5, "researcher", at=at)
    assert s.scalar(select(func.count()).select_from(Cost)) == 3

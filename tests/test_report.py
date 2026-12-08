"""Daily report: the 7-day funnel and the price of an approved video including waste."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from core import costs
from core.models import Account, Asset, Decision, Idea, Job, Publication
from core.report import daily, week_funnel
from tests.factories import character

AT = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)


def idea(s: Session, ch: str, created: datetime) -> Idea:
    row = Idea(character_id=ch, platform="tiktok", origin="trend", recipe_id="story_one_donor", recipe_version="v1",
               card_version=1, content={}, score_snapshot={}, llm={}, status="approved",
               created_at=created)  # fmt: skip
    s.add(row)
    s.flush()
    return row


def video(s: Session, job: Job, status: str, tmp: Path) -> Asset:
    a = Asset(character_id=job.character_id, job_id=job.id, kind="video", path=str(tmp / f"{job.id}_{status}.mp4"),
              final=True, status=status, created_at=AT - timedelta(days=1))  # fmt: skip
    s.add(a)
    s.flush()
    return a


def test_week_funnel_and_price_with_waste(s: Session, tmp_path: Path) -> None:
    ch = character(s).id
    ideas = [idea(s, ch, AT - timedelta(days=d)) for d in (1, 2, 3, 10)]  # the last one is older than a week
    for i in ideas[:2]:
        s.add(Decision(subject_type="idea", subject_id=str(i.id), gate="idea", verdict="approve"))
    jobs = []
    for i in ideas[:2]:
        j = Job(character_id=ch, idea_id=i.id, recipe_id="story_one_donor", recipe_version="v1", purpose="production")
        s.add(j)
        s.flush()
        jobs.append(j)
    test_job = Job(character_id=ch, recipe_id="video_by_example", recipe_version="v1", purpose="test")
    s.add(test_job)
    s.flush()
    video(s, jobs[0], "approved", tmp_path)
    video(s, jobs[1], "rejected", tmp_path)  # waste: money spent, no video
    video(s, test_job, "approved", tmp_path)  # a test video is posted too — it counts as approved in the price
    costs.record(s, "producer", "runninghub", usd=3.0, job_id=jobs[0].id)
    costs.record(s, "producer", "runninghub", usd=2.0, job_id=jobs[1].id)
    costs.record(s, "researcher", "scrapecreators", usd=9.0)  # not production
    acc = Account(character_id=ch, channel="tiktok", platform="tiktok", handle="r_t", timezone="America/New_York",
                  status="active")  # fmt: skip
    s.add(acc)
    s.flush()
    s.add(Publication(account_id=acc.id, character_id=ch, status="posted", posted_at=AT - timedelta(hours=5)))
    s.flush()
    text = week_funnel(s, AT)
    assert "ideas 3 → 👍 2 → stories 2 → at the gate 2 → 👍 1 → posted 1" in text
    assert "Price of an approved video: $2.50 (Producer $5.00 / approved 2)" in text
    assert "7-day funnel" in daily(s, AT)


def test_week_funnel_without_approved(s: Session) -> None:
    character(s)
    assert "none approved, Producer spent $0.00" in week_funnel(s, AT)

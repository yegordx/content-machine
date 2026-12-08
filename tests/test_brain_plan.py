"""Brain plan: slots for two days, post time inside the window and the owner's hours, reserve, skips, ideas needed."""

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from brain import plan
from core import clock
from core.models import Account, Asset, Job, PlanSlot
from tests.factories import character

AT = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)  # 09:00 owner time — plan time
WINDOWS = [{"start": "07:00", "end": "09:00"}, {"start": "12:00", "end": "15:00"}]


def account(s: Session, state: str = "active", handle: str = "mila_t") -> Account:
    ch = character(s)
    acc = Account(
        character_id=ch.id,
        channel="tiktok",
        platform="tiktok",
        handle=handle,
        timezone="America/New_York",
        posting_windows=WINDOWS,
        status=state,
    )
    s.add(acc)
    s.flush()
    return acc


def slots(s: Session) -> list[PlanSlot]:
    return list(s.scalars(select(PlanSlot).order_by(PlanSlot.date, PlanSlot.index)))


def test_two_days_two_slots_in_owner_hours(s: Session) -> None:
    acc = account(s)
    assert plan.make_slots(s, AT) == 4
    rows = slots(s)
    assert [(r.date, r.index) for r in rows] == [
        (date(2026, 11, 27), 0),
        (date(2026, 11, 27), 1),
        (date(2026, 11, 28), 0),
        (date(2026, 11, 28), 1),
    ]
    for r in rows:
        local = clock.local(r.target_at)
        assert clock.in_owner_hours(r.target_at) and local.minute % 5 == 0
        assert r.format == "video" and r.tier == "free" and r.status == "open" and r.account_id == acc.id
    morning, evening = rows[0], rows[1]
    assert 13 <= clock.local(morning.target_at).hour < 15  # window 07:00–09:00 ET = 13:00–15:00 owner time
    assert 18 <= clock.local(evening.target_at).hour < 21
    start = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)  # 07:00 ET
    assert morning.deadline == start - timedelta(hours=3, minutes=25)


def test_rerun_does_not_duplicate_and_inactive_accounts_get_nothing(s: Session) -> None:
    account(s)
    account(s, state="warming", handle="other")
    assert plan.make_slots(s, AT) == 4
    assert plan.make_slots(s, AT) == 0
    assert plan.make_slots(s, AT + timedelta(days=1)) == 2  # next day — only the new day after tomorrow


def test_target_time_is_stable_but_varies_by_day(s: Session) -> None:
    acc = account(s)
    win = plan.windows(acc)[0]
    a = plan.target_time(acc, date(2026, 11, 27), 0, win)
    assert a == plan.target_time(acc, date(2026, 11, 27), 0, win)
    days = {plan.target_time(acc, date(2026, 11, d), 0, win).astimezone(UTC).time() for d in range(1, 11)}
    assert len(days) > 3


def test_ideas_needed_from_pass_rates(s: Session) -> None:
    account(s)
    plan.make_slots(s, AT)
    p = plan.pass_rates()
    assert round(p["frame"], 3) == round(1 - 0.16**3, 3)
    assert plan.ideas_needed(s, AT) == 17  # 4 slots ÷ (0.5 × 0.996 × 0.5)


def test_reserve_fills_open_slot(s: Session) -> None:
    acc = account(s)
    plan.make_slots(s, AT)
    job = Job(character_id=acc.character_id, recipe_id="video_by_example", recipe_version="v", status="done")
    s.add(job)
    s.flush()
    asset = Asset(
        character_id=acc.character_id, kind="video", path="x.mp4", job_id=job.id, final=True, status="approved"
    )
    s.add(asset)
    s.flush()
    assert plan.fill_from_reserve(s, AT) == 1
    first = slots(s)[0]
    assert (first.status, first.fill, first.asset_id) == ("assigned", "reuse", asset.id)
    assert plan.fill_from_reserve(s, AT) == 0  # one result — one slot


def test_window_passed_without_content_is_missed(s: Session) -> None:
    account(s)
    plan.make_slots(s, AT)
    later = slots(s)[0].target_at + timedelta(hours=3)
    assert plan.mark_missed(s, later) == 1
    assert slots(s)[0].status == "missed"

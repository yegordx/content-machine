"""A status changes only by the transition table; every transition goes to status_log."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import status
from core.models import Exemplar, StatusLog, Trend
from core.statuses import TRANSITIONS


def log_of(s: Session, entity: str, entity_id: str) -> list[tuple[str | None, str]]:
    q = select(StatusLog).where(StatusLog.entity == entity, StatusLog.entity_id == entity_id).order_by(StatusLog.id)
    return [(r.from_status, r.to_status) for r in s.scalars(q)]


def test_created_and_moves_are_logged(s: Session) -> None:
    ex = status.created(s, Exemplar(platform="tiktok", post_id="1", url="u"), "researcher")
    assert status.move(s, ex, "queued", "researcher")
    assert status.move(s, ex, "downloaded", "researcher", "downloaded")
    assert log_of(s, "exemplars", str(ex.id)) == [(None, "found"), ("found", "queued"), ("queued", "downloaded")]


def test_forbidden_transition_raises(s: Session) -> None:
    ex = status.created(s, Exemplar(platform="tiktok", post_id="2", url="u"), "researcher")
    with pytest.raises(status.TransitionError):
        status.move(s, ex, "in_library", "researcher")
    assert ex.status == "found"


def test_same_status_is_noop(s: Session) -> None:
    ex = status.created(s, Exemplar(platform="tiktok", post_id="3", url="u"), "researcher")
    assert status.move(s, ex, "found", "researcher") is False
    assert len(log_of(s, "exemplars", str(ex.id))) == 1


def test_trend_state_field(s: Session) -> None:
    t = status.created(s, Trend(kind="sound", key="tiktok:1"), "researcher")
    status.move(s, t, "rising", "researcher")
    assert t.state == "rising"
    assert log_of(s, "trends", str(t.id))[-1] == ("emerging", "rising")


def test_every_target_is_a_known_state() -> None:
    for table, tr in TRANSITIONS.items():
        for old, targets in tr.items():
            assert targets <= set(tr), f"{table}: {old} → {targets - set(tr)}"

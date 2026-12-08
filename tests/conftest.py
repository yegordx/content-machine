"""Tests use a separate *_test database. At the start of a run the schema is built by migrations from scratch; every
test runs in a transaction that is rolled back."""

from collections.abc import Iterator
from datetime import time

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from core.settings import ROOT, settings


def alembic_config(connection) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection"] = connection
    cfg.attributes["configure_logger"] = False
    return cfg


def migrate(engine: Engine, target: str = "head", down_first: bool = False) -> None:
    with engine.begin() as conn:
        cfg = alembic_config(conn)
        if down_first:
            command.downgrade(cfg, "base")
        command.upgrade(cfg, target)


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    url = settings().test_database_url
    assert url and url.endswith("_test"), "TEST_DATABASE_URL must point to a test database *_test"
    eng = create_engine(url)
    migrate(eng, down_first=True)
    yield eng
    eng.dispose()


@pytest.fixture
def s(engine: Engine) -> Iterator[Session]:
    conn = engine.connect()
    tx = conn.begin()
    sess = Session(bind=conn, join_transaction_mode="create_savepoint")
    yield sess
    sess.close()
    tx.rollback()
    conn.close()


@pytest.fixture(autouse=True)
def owner_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests run with a fixed owner time zone and hours (UTC+1 in winter, UTC+2 in summer; 12:00–21:00), whatever
    knowledge/settings.yaml says."""
    from core.knowledge import knowledge

    t = knowledge().settings.time
    monkeypatch.setattr(t, "owner_tz", "Europe/Berlin")
    monkeypatch.setattr(t.owner_hours, "start", time(12, 0))
    monkeypatch.setattr(t.owner_hours, "end", time(21, 0))


@pytest.fixture(autouse=True)
def owner_gates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gate tests run with the owner: the "no 👍" modes are switched on only by their own tests."""
    from core.knowledge import knowledge

    st = knowledge().settings
    monkeypatch.setitem(st.brain["ideas"], "auto_approve", False)
    monkeypatch.setitem(st.producer, "auto_gates", [])
    monkeypatch.setitem(st.producer, "video_gate_auto_after_posts", 0)


@pytest.fixture(autouse=True)
def collect_full(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Researcher collects in full (radar, sounds, scouting); minimal collection has its own test."""
    from core.knowledge import knowledge

    monkeypatch.setitem(knowledge().settings.researcher.model_extra, "minimal", False)  # not setattr: undo drops it


@pytest.fixture(autouse=True)
def cards_in_owner_hours(monkeypatch: pytest.MonkeyPatch) -> None:
    """Card tests wait for the owner's hours; "at once" has its own test."""
    from core.knowledge import knowledge

    monkeypatch.setitem(knowledge().settings.time.model_extra, "cards_anytime", False)

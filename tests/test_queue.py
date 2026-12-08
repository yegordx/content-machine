"""A queue on statuses: two processes do not take the same row (SKIP LOCKED)."""

from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from core import queue
from core.models import Exemplar


def test_two_workers_take_different_rows(engine: Engine) -> None:
    with Session(engine) as setup:
        rows = [Exemplar(platform="queue_test", post_id=str(i), url="u", status="queued") for i in range(4)]
        setup.add_all(rows)
        setup.commit()
    try:
        with Session(engine) as a, Session(engine) as b, Session(engine) as c:
            mine = queue.claim(a, Exemplar, "queued", limit=2, where=[Exemplar.platform == "queue_test"])
            theirs = queue.claim(b, Exemplar, "queued", limit=3, where=[Exemplar.platform == "queue_test"])
            assert len(mine) == 2 and len(theirs) == 2
            assert {e.id for e in mine}.isdisjoint({e.id for e in theirs})
            # all rows are taken by others — the third process leaves empty-handed instead of waiting
            assert queue.claim(c, Exemplar, "queued", limit=1, where=[Exemplar.platform == "queue_test"]) == []
            a.rollback()  # the process died before commit — its rows are available again
            assert len(queue.claim(c, Exemplar, "queued", limit=4, where=[Exemplar.platform == "queue_test"])) == 2
            b.rollback()
            c.rollback()
    finally:
        with Session(engine) as cleanup:
            cleanup.execute(delete(Exemplar).where(Exemplar.platform == "queue_test"))
            cleanup.commit()

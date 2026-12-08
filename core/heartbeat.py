"""Heartbeat of machine parts: a part marks itself alive in its loop (kv hb:<name>). `python -m core status` shows the
ages and the docker healthcheck (`python -m core alive <part> <minutes>`) marks a hanging part unhealthy. Written at
most once per EVERY seconds; a database error is ignored."""

import time
from datetime import datetime

from sqlalchemy.orm import Session

from core import clock, kv
from core.db import session

EVERY = 30.0
_last: dict[str, float] = {}


def beat(name: str) -> None:
    now = time.monotonic()
    if now - _last.get(name, -EVERY) < EVERY:
        return
    try:
        with session() as s:
            kv.put(s, f"hb:{name}", {"at": clock.now().isoformat()})
        _last[name] = now
    except Exception:  # noqa: BLE001 — database unavailable: the healthcheck sees it by itself
        pass


def age(s: Session, name: str, at: datetime | None = None) -> float | None:
    """How many seconds ago the part checked in; None — never."""
    v = kv.get(s, f"hb:{name}")
    return ((at or clock.now()) - datetime.fromisoformat(v["at"])).total_seconds() if v else None

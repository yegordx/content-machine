"""Working time of a module: deadlines like "stuck for more than 3 h", "gate without an answer for 3 days" count only
the time the module was working. A module pause (a fuse or the owner's word) and machine downtime (stopped, computer
off) do not move the timers.

Downtime is kept in kv `worktime:<module>` as a list of intervals [start, end]; an open interval has end None.
- pause: fuses.pause opens an interval, fuses.resume closes it;
- downtime: at the start of a loop the module looks at its last heartbeat (kv hb:<module>) — a gap longer than GAP_S
  becomes an interval [last heartbeat, start].

    worked(a, b) = (b − a) − Σ overlaps of downtime with [a, b]
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from core import clock, kv

GAP_S = 300.0  # the heartbeat is written every 30 s; a gap of more than 5 min — the machine was down
KEEP_DAYS = 30


def _key(module: str) -> str:
    return f"worktime:{module}"


def spans(s: Session, module: str) -> list[list[str | None]]:
    return list((kv.get(s, _key(module)) or {}).get("idle", []))


def _save(s: Session, module: str, idle: list[list[str | None]], at: datetime) -> None:
    edge = at - timedelta(days=KEEP_DAYS)
    keep = [x for x in idle if x[1] is None or datetime.fromisoformat(x[1]) >= edge]
    kv.put(s, _key(module), {"idle": keep})


def idle_from(s: Session, module: str, at: datetime | None = None, why: str = "pause") -> None:
    """Open a downtime interval (module pause). Already open — nothing."""
    at = at or clock.now()
    idle = spans(s, module)
    if any(x[1] is None for x in idle):
        return
    _save(s, module, [*idle, [at.isoformat(), None, why]], at)


def idle_until(s: Session, module: str, at: datetime | None = None) -> None:
    """Close the open downtime interval (pause lifted)."""
    at = at or clock.now()
    idle = spans(s, module)
    if any(x[1] is None for x in idle):
        _save(s, module, [[x[0], at.isoformat(), *x[2:]] if x[1] is None else x for x in idle], at)


def note_start(s: Session, module: str, at: datetime | None = None) -> float:
    """Start of a module loop: a heartbeat gap longer than GAP_S becomes downtime. Returns its length, s.
    A pause set before working time was tracked opens an interval from the pause moment."""
    at = at or clock.now()
    fuse = kv.get(s, f"fuse:{module}")
    if fuse and fuse.get("at") and not any(x[1] is None for x in spans(s, module)):
        idle_from(s, module, datetime.fromisoformat(fuse["at"]))
    hb = kv.get(s, f"hb:{module}")
    if not hb:
        return 0.0
    last = datetime.fromisoformat(hb["at"])
    gap = (at - last).total_seconds()
    if gap <= GAP_S:
        return 0.0
    _save(s, module, [*spans(s, module), [last.isoformat(), at.isoformat(), "down"]], at)
    return gap


def idle_seconds(s: Session, module: str, since: datetime, until: datetime) -> float:
    """How many seconds of [since, until] the module was down (paused or the machine was off). Intervals may overlap —
    they are counted as a union."""
    cut: list[tuple[datetime, datetime]] = []
    for x in spans(s, module):
        a = max(datetime.fromisoformat(x[0]), since)
        b = min(datetime.fromisoformat(x[1]) if x[1] else until, until)
        if b > a:
            cut.append((a, b))
    total, end = 0.0, since
    for a, b in sorted(cut):
        a = max(a, end)
        if b > a:
            total += (b - a).total_seconds()
            end = b
    return total


def worked(s: Session, module: str, since: datetime, until: datetime | None = None) -> float:
    """Working seconds of the module between since and until."""
    until = until or clock.now()
    return max((until - since).total_seconds() - idle_seconds(s, module, since, until), 0.0)


def state(s: Session, module: str) -> dict[str, Any]:
    return kv.get(s, _key(module)) or {"idle": []}

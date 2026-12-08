"""Status changes happen only here: the transition is checked against core.statuses and written to status_log in the
same transaction."""

from typing import Any

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from core.models import StatusLog
from core.statuses import FIELD, TRANSITIONS, allowed


class TransitionError(ValueError):
    """A transition outside the table is a code error, not a data error."""


def _table(obj: Any) -> str:
    table = obj.__tablename__
    if table not in TRANSITIONS:
        raise TransitionError(f"{table}: the entity has no transition table")
    return table


def entity_id(obj: Any) -> str:
    return ":".join(str(v) for v in inspect(obj).identity or ())


def created(s: Session, obj: Any, actor: str, reason: str | None = None) -> Any:
    """A new record: the initial status also goes to the transition log (from empty)."""
    table = _table(obj)
    s.add(obj)
    s.flush()
    s.add(
        StatusLog(
            entity=table,
            entity_id=entity_id(obj),
            from_status=None,
            to_status=getattr(obj, FIELD.get(table, "status")),
            actor=actor,
            reason=reason,
        )
    )
    return obj


def move(s: Session, obj: Any, new: str, actor: str, reason: str | None = None) -> bool:
    """Move the record to `new`. The same status does nothing and returns False."""
    table = _table(obj)
    field = FIELD.get(table, "status")
    old = getattr(obj, field)
    if old == new:
        return False
    if not allowed(table, old, new):
        raise TransitionError(f"{table} {entity_id(obj)}: transition {old} → {new} is not allowed")
    setattr(obj, field, new)
    s.add(StatusLog(entity=table, entity_id=entity_id(obj), from_status=old, to_status=new, actor=actor, reason=reason))
    s.flush()
    return True

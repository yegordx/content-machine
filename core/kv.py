"""Small working settings and states in the kv table (key → JSON): chat id, module pauses, heartbeats."""

import copy
from typing import Any

from sqlalchemy.orm import Session

from core.models import KV


def get(s: Session, key: str, lock: bool = False) -> dict[str, Any] | None:
    """lock=True — lock the row until the end of the transaction (values changed by parallel processes)."""
    row = s.get(KV, key, with_for_update=lock, populate_existing=lock)
    return copy.deepcopy(row.value) if row else None


def put(s: Session, key: str, value: dict[str, Any]) -> None:
    row = s.get(KV, key)
    if row:
        row.value = copy.deepcopy(value)  # a new object — otherwise SQLAlchemy does not notice the JSONB change
    else:
        s.add(KV(key=key, value=copy.deepcopy(value)))
    s.flush()


def delete(s: Session, key: str) -> None:
    if row := s.get(KV, key):
        s.delete(row)
        s.flush()

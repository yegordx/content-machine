"""Queues are statuses: a module takes rows in its input status with FOR UPDATE SKIP LOCKED, works and writes the
result and the next status in one transaction. No broker needed."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from core.statuses import FIELD


def claim(
    s: Session,
    model: Any,
    status: str,
    *,
    limit: int = 1,
    where: Sequence[ColumnElement[bool]] = (),
    order_by: Sequence[Any] = (),
) -> list[Any]:
    """Take up to `limit` rows in `status`. The rows stay locked until the end of the transaction; other processes skip
    them and take the next ones."""
    field = getattr(model, FIELD.get(model.__tablename__, "status"))
    pk = [getattr(model, c.key) for c in model.__mapper__.primary_key]
    q = (
        select(model)
        .where(field == status, *where)
        .order_by(*(order_by or pk))
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list(s.scalars(q))

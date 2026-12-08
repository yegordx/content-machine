"""Cost log: every paid external call is written here. Only the Researcher has daily limits; a day follows the owner's
time zone."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import clock
from core.models import Cost


def record(
    s: Session,
    module: str,
    service: str,
    usd: float | Decimal,
    units: float | Decimal = 0,
    unit: str = "",
    *,
    character_id: str | None = None,
    job_id: int | None = None,
    step_id: int | None = None,
    exemplar_id: int | None = None,
    meta: dict[str, Any] | None = None,
) -> Cost:
    cost = Cost(
        module=module,
        service=service,
        usd=Decimal(str(usd)),
        units=Decimal(str(units)),
        unit=unit,
        character_id=character_id,
        job_id=job_id,
        step_id=step_id,
        exemplar_id=exemplar_id,
        meta=meta or {},
    )
    s.add(cost)
    s.flush()
    return cost


def spent(
    s: Session,
    *,
    module: str | None = None,
    service: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    calibration: bool = True,
) -> Decimal:
    """Total costs for [since, until). calibration=False — without one-off experiments (meta.calibration)."""
    q = select(func.coalesce(func.sum(Cost.usd), 0))
    if module:
        q = q.where(Cost.module == module)
    if service:
        q = q.where(Cost.service == service)
    if since:
        q = q.where(Cost.created_at >= since)
    if until:
        q = q.where(Cost.created_at < until)
    if not calibration:
        q = q.where(~Cost.meta.has_key("calibration"))
    return Decimal(s.scalar(q))


def spent_today(
    s: Session, module: str | None = None, service: str | None = None, at: datetime | None = None
) -> Decimal:
    """Since the start of the owner's day; one-off experiments do not count toward the daily limit."""
    return spent(s, module=module, service=service, since=clock.day_start(at), calibration=False)


def within_limit(
    s: Session, limit_usd: float, module: str | None = None, service: str | None = None, at: datetime | None = None
) -> bool:
    return spent_today(s, module, service, at) < Decimal(str(limit_usd))

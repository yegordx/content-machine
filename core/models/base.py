"""Shared model base: types, constraint names, field helpers."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, MetaData, Numeric, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from core.statuses import FIELD, states

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map = {
        dict[str, Any]: JSONB,
        list[Any]: JSONB,
        int: BigInteger,
        datetime: DateTime(timezone=True),
        date: Date,
        Decimal: Numeric(12, 6),
    }


def created() -> Mapped[datetime]:
    return mapped_column(server_default=func.now())


def updated() -> Mapped[datetime]:
    return mapped_column(server_default=func.now(), onupdate=func.now())


def jdict() -> Mapped[dict[str, Any]]:
    return mapped_column(default=dict, server_default=text("'{}'::jsonb"))


def jlist() -> Mapped[list[Any]]:
    return mapped_column(default=list, server_default=text("'[]'::jsonb"))


def status(table: str, default: str) -> Mapped[str]:
    """A status field; allowed values come from core.statuses (checked in the database by status_check)."""
    assert default in states(table), f"{table}: initial status {default} is not in the transition table"
    return mapped_column(String(20), default=default, index=True)


def status_check(table: str) -> CheckConstraint:
    col = FIELD.get(table, "status")
    return choice(col, *states(table))


def choice(col: str, *values: str) -> CheckConstraint:
    listed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{col} IN ({listed})", name=col)

"""Postgres connection and sessions."""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from core.settings import settings


@lru_cache
def engine(url: str | None = None) -> Engine:
    url = url or settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not set in .env")
    return create_engine(url, pool_pre_ping=True)


@contextmanager
def session(url: str | None = None) -> Iterator[Session]:
    """A session that commits at the end and rolls back on error."""
    s = sessionmaker(engine(url), expire_on_commit=False)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()

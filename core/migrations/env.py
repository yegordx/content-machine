"""Alembic: schema migrations. The address comes from .env; another database: alembic -x url=... upgrade head.

Tests pass a ready connection through config.attributes["connection"].
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, create_engine

from core.models import Base
from core.settings import settings

config = context.config
if config.config_file_name and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


if (conn := config.attributes.get("connection")) is not None:
    run(conn)
else:
    url = context.get_x_argument(as_dictionary=True).get("url") or settings().database_url
    with create_engine(url).connect() as connection:
        run(connection)

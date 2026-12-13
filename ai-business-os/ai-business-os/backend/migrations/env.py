"""Alembic environment — async engine, autogenerate from app metadata."""
import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy import pool

from app.core.config import settings
from app.db.engine_options import engine_options_from_settings
from app.models.base import Base

import app.models  # noqa: F401  — registers every table with Base.metadata

config = context.config
# Same URL normalisation and connect args as the app engine (TLS mode,
# pooler-safe prepared statements), so migrations connect exactly as the app.
engine_options = engine_options_from_settings(settings)
# configparser treats "%" as interpolation; escape it (URL-encoded passwords).
config.set_main_option(
    "sqlalchemy.url",
    engine_options.url.render_as_string(hide_password=False).replace("%", "%%"),
)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(
        connection=connection, target_metadata=target_metadata, compare_type=True
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = create_async_engine(
        engine_options.url,
        connect_args=engine_options.connect_args,
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())

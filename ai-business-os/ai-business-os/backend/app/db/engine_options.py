"""Turn `DATABASE_URL` + DB_* settings into SQLAlchemy/asyncpg engine options.

Pure functions, no I/O, so they are unit-tested without a database
(`tests/test_engine_options.py`) and shared by the app engine
(`app.db.session`) and Alembic (`migrations/env.py`). Both must connect the
same way, or a migration could succeed where the app later fails.

Two provider realities this handles:

1. TLS. Managed Postgres providers (Render external URLs, Neon) hand out
   libpq-style URLs such as `...?sslmode=require&channel_binding=require`.
   asyncpg does not accept libpq keywords through SQLAlchemy's URL query:
   `?sslmode=require` fails at connect time with
   `TypeError: connect() got an unexpected keyword argument 'sslmode'`.
   So `sslmode` (and asyncpg's own `ssl`) is removed from the URL and passed
   as asyncpg's `ssl=` connect argument instead, which accepts the same mode
   names (disable, allow, prefer, require, verify-ca, verify-full).
   `channel_binding` has no asyncpg equivalent and is dropped; the TLS mode
   still applies. `DB_SSL_MODE`, when set, overrides whatever the URL says.

2. Transaction-mode connection poolers (PgBouncer `pool_mode=transaction`,
   e.g. a Neon `-pooler` endpoint). asyncpg prepares and caches named
   statements per connection; behind a transaction pooler the next
   statement may land on a different server connection, which fails with
   `prepared statement "__asyncpg_stmt_1__" does not exist` or
   `... already exists`. `DB_POOL_MODE=pgbouncer_transaction` disables both
   caches (asyncpg `statement_cache_size=0`, SQLAlchemy
   `prepared_statement_cache_size=0`) and gives every prepared statement a
   unique name, as SQLAlchemy's asyncpg dialect documentation prescribes for
   PgBouncer. The default, `direct`, keeps the caches (faster) and is the
   right choice for a direct (non-pooler) endpoint.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy.engine import URL, make_url

SslMode = Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]
PoolMode = Literal["direct", "pgbouncer_transaction"]

SSL_MODES: tuple[str, ...] = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")

# libpq-only query parameters asyncpg rejects. `ssl` is asyncpg's own name,
# folded into the same handling so there is exactly one source of the mode.
_SSL_QUERY_KEYS = ("sslmode", "ssl")
_DROPPED_QUERY_KEYS = ("channel_binding",)


@dataclass(frozen=True)
class EngineOptions:
    url: URL
    connect_args: dict[str, Any] = field(default_factory=dict)
    ssl_mode: str | None = None
    pool_mode: str = "direct"


def unique_statement_name() -> str:
    """Prepared-statement name that cannot collide across pooled sessions."""
    return f"__asyncpg_{uuid4().hex}__"


def build_engine_options(
    database_url: str,
    *,
    ssl_mode: str | None = None,
    pool_mode: str = "direct",
) -> EngineOptions:
    url = make_url(database_url)
    query = dict(url.query)

    url_ssl: str | None = None
    for key in _SSL_QUERY_KEYS:
        value = query.pop(key, None)
        if value is not None:
            # A repeated key arrives as a tuple; the last one wins, as in libpq.
            url_ssl = value[-1] if isinstance(value, tuple) else value
    for key in _DROPPED_QUERY_KEYS:
        query.pop(key, None)

    effective_ssl = ssl_mode or url_ssl
    if effective_ssl is not None and effective_ssl not in SSL_MODES:
        raise ValueError(
            f"Unsupported Postgres SSL mode {effective_ssl!r}; use one of {', '.join(SSL_MODES)}."
        )
    if pool_mode not in ("direct", "pgbouncer_transaction"):
        raise ValueError(f"Unsupported DB_POOL_MODE {pool_mode!r}; use direct or pgbouncer_transaction.")

    connect_args: dict[str, Any] = {}
    if effective_ssl is not None:
        connect_args["ssl"] = effective_ssl
    if pool_mode == "pgbouncer_transaction":
        connect_args["statement_cache_size"] = 0  # asyncpg's own cache
        connect_args["prepared_statement_cache_size"] = 0  # SQLAlchemy dialect cache
        connect_args["prepared_statement_name_func"] = unique_statement_name

    return EngineOptions(
        url=url.set(query=query),
        connect_args=connect_args,
        ssl_mode=effective_ssl,
        pool_mode=pool_mode,
    )


def engine_options_from_settings(settings: Any) -> EngineOptions:
    return build_engine_options(
        str(settings.DATABASE_URL),
        ssl_mode=settings.DB_SSL_MODE,
        pool_mode=settings.DB_POOL_MODE,
    )

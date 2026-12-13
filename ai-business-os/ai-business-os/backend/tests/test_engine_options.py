"""DATABASE_URL -> asyncpg connect options (TLS mode, transaction-pooler safety).

Pure unit tests; the end-to-end proof against a real PgBouncer in
transaction mode and a TLS-only Postgres is
deploy/render-free/verify/verify-db-modes.sh.
"""
import os

os.environ.setdefault("SECRET_KEY", "test-secret-key-must-be-32-chars-long!!")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")

import pytest  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.db.engine_options import (  # noqa: E402
    build_engine_options,
    engine_options_from_settings,
    unique_statement_name,
)

NEON_STYLE = (
    "postgresql://user:pw@ep-cool-name-123456-pooler.eu-central-1.aws.neon.tech/neondb"
    "?sslmode=require&channel_binding=require"
)


def test_plain_url_gets_no_connect_args():
    opts = build_engine_options("postgresql+asyncpg://u:p@db:5432/app")
    assert opts.connect_args == {}
    assert opts.ssl_mode is None
    assert opts.url.render_as_string(hide_password=False) == "postgresql+asyncpg://u:p@db:5432/app"


def test_libpq_sslmode_moves_from_url_to_asyncpg_ssl_arg():
    opts = build_engine_options("postgresql+asyncpg://u:p@db/app?sslmode=require")
    assert "sslmode" not in opts.url.query
    assert opts.connect_args == {"ssl": "require"}


def test_neon_connection_string_is_accepted_as_pasted():
    settings = Settings(DATABASE_URL=NEON_STYLE)  # type: ignore[call-arg,arg-type]
    opts = engine_options_from_settings(settings)
    assert opts.url.drivername == "postgresql+asyncpg"
    assert dict(opts.url.query) == {}  # sslmode and channel_binding both removed
    assert opts.connect_args["ssl"] == "require"


def test_asyncpg_style_ssl_param_is_handled_the_same_way():
    opts = build_engine_options("postgresql+asyncpg://u:p@db/app?ssl=verify-full")
    assert "ssl" not in opts.url.query
    assert opts.connect_args == {"ssl": "verify-full"}


def test_setting_overrides_url_ssl_mode():
    opts = build_engine_options("postgresql+asyncpg://u:p@db/app?sslmode=prefer", ssl_mode="verify-full")
    assert opts.connect_args["ssl"] == "verify-full"


def test_other_query_params_are_preserved():
    opts = build_engine_options("postgresql+asyncpg://u:p@db/app?sslmode=require&application_name=nexus")
    assert dict(opts.url.query) == {"application_name": "nexus"}


def test_unknown_ssl_mode_is_rejected():
    with pytest.raises(ValueError, match="SSL mode"):
        build_engine_options("postgresql+asyncpg://u:p@db/app?sslmode=on")


def test_unknown_pool_mode_is_rejected():
    with pytest.raises(ValueError, match="DB_POOL_MODE"):
        build_engine_options("postgresql+asyncpg://u:p@db/app", pool_mode="session")


def test_direct_mode_keeps_statement_caches():
    opts = build_engine_options("postgresql+asyncpg://u:p@db/app", pool_mode="direct")
    assert "statement_cache_size" not in opts.connect_args
    assert "prepared_statement_cache_size" not in opts.connect_args


def test_transaction_pooler_mode_disables_caches_and_uses_unique_names():
    opts = build_engine_options(NEON_STYLE.replace("postgresql://", "postgresql+asyncpg://"),
                                pool_mode="pgbouncer_transaction")
    assert opts.connect_args["statement_cache_size"] == 0
    assert opts.connect_args["prepared_statement_cache_size"] == 0
    name_func = opts.connect_args["prepared_statement_name_func"]
    assert name_func is unique_statement_name
    assert name_func() != name_func()
    assert opts.connect_args["ssl"] == "require"


def test_settings_defaults_are_backward_compatible():
    settings = Settings(DATABASE_URL="postgresql+asyncpg://u:p@db/app")  # type: ignore[call-arg,arg-type]
    assert settings.DB_SSL_MODE is None
    assert settings.DB_POOL_MODE == "direct"
    assert engine_options_from_settings(settings).connect_args == {}


def test_settings_reject_invalid_pool_mode():
    with pytest.raises(ValueError):
        Settings(DATABASE_URL="postgresql+asyncpg://u:p@db/app", DB_POOL_MODE="session")  # type: ignore[call-arg,arg-type]


def test_password_with_percent_encoding_survives_round_trip():
    opts = build_engine_options("postgresql+asyncpg://u:p%40ss%25w@db/app?sslmode=require")
    assert opts.url.password == "p@ss%w"

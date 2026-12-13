"""SEC-3 regression: refresh() must apply the same account and tenant checks
as login() and get_current_active_user().

Before the fix, refresh() loaded the user filtering only `deleted_at`, so a
suspended or deactivated user, or a user of a deactivated company, could keep
rotating refresh tokens. These tests run against the real PostgreSQL database
and fail on the pre-fix code (refresh succeeded and sessions stayed live).
"""
import os
import uuid

os.environ.setdefault("SECRET_KEY", "test-secret-key-must-be-32-chars-long!!")
os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://nexus:nexus@127.0.0.1:5432/nexus"
)

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy import delete, func, select, update  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

TEST_DB = os.environ.get("TEST_DATABASE_URL", os.environ["DATABASE_URL"])
pytestmark = pytest.mark.skipif(
    os.environ.get("SKIP_DB_TESTS") == "1", reason="database not available"
)

from app.core.exceptions import UnauthorizedError  # noqa: E402
from app.models import (  # noqa: E402
    AuditLog,
    AuthToken,
    Company,
    Permission,
    Role,
    Session,
    User,
    role_permissions,
    user_roles,
)
from app.models.enums import UserStatus  # noqa: E402
from app.schemas.auth import RefreshRequest, RegisterRequest  # noqa: E402
from app.services import auth_service  # noqa: E402

_EMAIL_DOMAIN = "refreshstatus.example.com"
_DENIED = "auth.refresh_denied_inactive_account"


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(TEST_DB, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as db:
        if not (await db.execute(select(Permission.id).limit(1))).first():
            from app.db.seed import all_permission_names

            for name in all_permission_names():
                db.add(Permission(name=name, description=name))
            await db.commit()
    yield session_factory
    async with session_factory() as db:
        user_ids = (
            await db.execute(select(User.id).where(User.email.like(f"%@{_EMAIL_DOMAIN}")))
        ).scalars().all()
        company_ids = (
            await db.execute(select(User.company_id).where(User.id.in_(user_ids)))
        ).scalars().all()
        role_ids = (
            await db.execute(select(Role.id).where(Role.company_id.in_(company_ids)))
        ).scalars().all()
        if company_ids:
            await db.execute(delete(AuditLog).where(AuditLog.company_id.in_(company_ids)))
        if user_ids:
            await db.execute(delete(Session).where(Session.user_id.in_(user_ids)))
            await db.execute(delete(AuthToken).where(AuthToken.user_id.in_(user_ids)))
            await db.execute(user_roles.delete().where(user_roles.c.user_id.in_(user_ids)))
        if role_ids:
            await db.execute(role_permissions.delete().where(role_permissions.c.role_id.in_(role_ids)))
            await db.execute(delete(Role).where(Role.id.in_(role_ids)))
        if user_ids:
            await db.execute(delete(User).where(User.id.in_(user_ids)))
        if company_ids:
            await db.execute(delete(Company).where(Company.id.in_(company_ids)))
        await db.commit()
    await engine.dispose()


async def _register(session_factory) -> tuple[uuid.UUID, str]:
    async with session_factory() as db:
        result = await auth_service.register(
            db,
            RegisterRequest(
                companyName="Refresh Status Co",
                firstName="Ada",
                lastName="Lovelace",
                email=f"status-{uuid.uuid4().hex[:8]}@{_EMAIL_DOMAIN}",
                password="Secret123x",
            ),
        )
        await db.commit()
        return uuid.UUID(str(result.user.id)), result.refresh_token


async def _live_sessions(session_factory, user_id: uuid.UUID) -> int:
    async with session_factory() as db:
        return (
            await db.execute(
                select(func.count()).select_from(Session).where(
                    Session.user_id == user_id, Session.revoked_at.is_(None)
                )
            )
        ).scalar_one()


async def _denied_records(session_factory, user_id: uuid.UUID) -> int:
    async with session_factory() as db:
        return (
            await db.execute(
                select(func.count()).select_from(AuditLog).where(
                    AuditLog.user_id == user_id, AuditLog.action == _DENIED
                )
            )
        ).scalar_one()


async def _refresh(session_factory, token: str):
    async with session_factory() as db:
        try:
            pair = await auth_service.refresh(db, RefreshRequest(refreshToken=token))
            await db.commit()
            return pair
        except Exception:
            await db.rollback()
            raise


async def _set_user(session_factory, user_id, **values):
    async with session_factory() as db:
        await db.execute(update(User).where(User.id == user_id).values(**values))
        await db.commit()


async def _set_company_of(session_factory, user_id, **values):
    async with session_factory() as db:
        company_id = (await db.execute(select(User.company_id).where(User.id == user_id))).scalar_one()
        await db.execute(update(Company).where(Company.id == company_id).values(**values))
        await db.commit()


async def test_active_user_can_still_refresh(factory):
    user_id, token = await _register(factory)
    pair = await _refresh(factory, token)
    assert pair.refresh_token and pair.refresh_token != token
    assert await _live_sessions(factory, user_id) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"status": UserStatus.SUSPENDED},
        {"is_active": False},
    ],
    ids=["suspended", "deactivated"],
)
async def test_inactive_user_cannot_refresh_and_loses_all_sessions(factory, change):
    user_id, token = await _register(factory)
    await _set_user(factory, user_id, **change)
    with pytest.raises(UnauthorizedError):
        await _refresh(factory, token)
    assert await _live_sessions(factory, user_id) == 0
    assert await _denied_records(factory, user_id) == 1


async def test_soft_deleted_user_cannot_refresh(factory):
    user_id, token = await _register(factory)
    async with factory() as db:
        await db.execute(update(User).where(User.id == user_id).values(deleted_at=func.now()))
        await db.commit()
    with pytest.raises(UnauthorizedError):
        await _refresh(factory, token)
    assert await _live_sessions(factory, user_id) == 0


@pytest.mark.parametrize(
    "change", [{"is_active": False}, {"deleted_at": func.now()}], ids=["deactivated", "deleted"]
)
async def test_user_of_inactive_company_cannot_refresh(factory, change):
    user_id, token = await _register(factory)
    await _set_company_of(factory, user_id, **change)
    with pytest.raises(UnauthorizedError):
        await _refresh(factory, token)
    assert await _live_sessions(factory, user_id) == 0


async def test_reactivated_user_cannot_resume_a_pre_suspension_session(factory):
    user_id, token = await _register(factory)
    await _set_user(factory, user_id, status=UserStatus.SUSPENDED)
    with pytest.raises(UnauthorizedError):
        await _refresh(factory, token)
    await _set_user(factory, user_id, status=UserStatus.ACTIVE)
    with pytest.raises(UnauthorizedError):
        await _refresh(factory, token)
    assert await _live_sessions(factory, user_id) == 0

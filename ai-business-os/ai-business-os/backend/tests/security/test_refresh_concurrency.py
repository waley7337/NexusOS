"""SEC-1 regression: concurrent refresh-token rotation must be atomic.

Before the fix, `auth_service.refresh()` read the session row, then set
`revoked_at` with an unconditional `UPDATE ... WHERE id = :id`. Two requests
carrying the same refresh token could both pass the read before either
committed; the second UPDATE waited for the first one's row lock, then
re-applied, and each request issued its own new session. One refresh token
forked into two independently usable sessions, and reuse detection never
fired (reproduced: 48 of 50 concurrent HTTP pairs both returned 200).

These tests run against the real PostgreSQL database, never mocks:

* `test_second_concurrent_refresh_is_rejected_without_forking` is
  deterministic: request A claims the row and holds its transaction open;
  request B is started and the test waits until PostgreSQL reports B blocked
  on a lock; A commits; B must then fail. It fails on the pre-fix code (B
  succeeds and two live sessions remain).
* `test_concurrent_http_refreshes_never_yield_two_sessions` drives the real
  ASGI app with genuinely concurrent requests.
* `test_late_replay_after_race_still_triggers_reuse_detection` proves the
  fix did not weaken theft detection.
"""
import asyncio
import os
import uuid

os.environ.setdefault("SECRET_KEY", "test-secret-key-must-be-32-chars-long!!")
os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://nexus:nexus@127.0.0.1:5432/nexus"
)

import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy import delete, func, select, text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

TEST_DB = os.environ.get("TEST_DATABASE_URL", os.environ["DATABASE_URL"])
pytestmark = pytest.mark.skipif(
    os.environ.get("SKIP_DB_TESTS") == "1", reason="database not available"
)

from app.core.exceptions import UnauthorizedError  # noqa: E402
from app.db.session import get_db  # noqa: E402
from app.main import app  # noqa: E402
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
from app.schemas.auth import RefreshRequest, RegisterRequest  # noqa: E402
from app.services import auth_service  # noqa: E402

_EMAIL_DOMAIN = "refreshrace.example.com"
_COMPROMISE = "auth.session_compromise_detected"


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
                companyName="Refresh Race Co",
                firstName="Ada",
                lastName="Lovelace",
                email=f"race-{uuid.uuid4().hex[:8]}@{_EMAIL_DOMAIN}",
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


async def _compromise_records(session_factory, user_id: uuid.UUID) -> int:
    async with session_factory() as db:
        return (
            await db.execute(
                select(func.count()).select_from(AuditLog).where(
                    AuditLog.user_id == user_id, AuditLog.action == _COMPROMISE
                )
            )
        ).scalar_one()


async def _wait_until_blocked_on_lock(session_factory, pid: int, timeout: float = 10.0) -> None:
    async with session_factory() as observer:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            row = (
                await observer.execute(
                    text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                    {"pid": pid},
                )
            ).first()
            if row is not None and row[0] == "Lock":
                return
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("request B never blocked on the session row lock")
            await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_second_concurrent_refresh_is_rejected_without_forking(factory):
    user_id, token = await _register(factory)

    async with factory() as db_a, factory() as db_b:
        # A rotates and keeps its transaction (and the row lock) open.
        pair_a = await auth_service.refresh(db_a, RefreshRequest(refreshToken=token))

        # B reads the row (still unrevoked from its point of view), then its
        # UPDATE must wait for A.
        pid_b = (await db_b.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        task_b = asyncio.create_task(
            auth_service.refresh(db_b, RefreshRequest(refreshToken=token))
        )
        await _wait_until_blocked_on_lock(factory, pid_b)

        await db_a.commit()
        with pytest.raises(UnauthorizedError):
            await task_b
        await db_b.rollback()

    assert pair_a.refresh_token != token
    assert await _live_sessions(factory, user_id) == 1
    # Losing a race is not theft: no global logout, no compromise record.
    assert await _compromise_records(factory, user_id) == 0

    # The winner's token keeps working.
    async with factory() as db:
        await auth_service.refresh(db, RefreshRequest(refreshToken=pair_a.refresh_token))
        await db.commit()
    assert await _live_sessions(factory, user_id) == 1


@pytest.mark.asyncio
async def test_concurrent_http_refreshes_never_yield_two_sessions(factory):
    user_id, token = await _register(factory)

    async def _db_override():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = _db_override
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for _ in range(20):
                a, b = await asyncio.gather(
                    client.post("/api/v1/auth/refresh", json={"refreshToken": token}),
                    client.post("/api/v1/auth/refresh", json={"refreshToken": token}),
                )
                statuses = sorted((a.status_code, b.status_code))
                # Never two winners. (A request that only starts after the
                # winner committed is indistinguishable from a replay and is
                # handled by reuse detection, which may revoke everything.)
                assert statuses != [200, 200], "one refresh token produced two sessions"
                winners = [r for r in (a, b) if r.status_code == 200]
                if not winners:
                    break
                token = winners[0].json()["data"]["refreshToken"]
                assert await _live_sessions(factory, user_id) <= 1
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert await _live_sessions(factory, user_id) <= 1


@pytest.mark.asyncio
async def test_late_replay_after_race_still_triggers_reuse_detection(factory):
    user_id, token = await _register(factory)

    async with factory() as db_a, factory() as db_b:
        pair_a = await auth_service.refresh(db_a, RefreshRequest(refreshToken=token))
        pid_b = (await db_b.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        task_b = asyncio.create_task(
            auth_service.refresh(db_b, RefreshRequest(refreshToken=token))
        )
        await _wait_until_blocked_on_lock(factory, pid_b)
        await db_a.commit()
        with pytest.raises(UnauthorizedError):
            await task_b
        await db_b.rollback()

    # Later, someone presents the original (rotated) token again: theft.
    async with factory() as db:
        with pytest.raises(UnauthorizedError):
            await auth_service.refresh(db, RefreshRequest(refreshToken=token))

    assert await _live_sessions(factory, user_id) == 0
    assert await _compromise_records(factory, user_id) == 1
    async with factory() as db:
        with pytest.raises(UnauthorizedError):
            await auth_service.refresh(db, RefreshRequest(refreshToken=pair_a.refresh_token))

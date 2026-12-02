from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.users import User, UserRole, WebLoginCode, WebSession
from app.services.auth_service import AuthService, AuthSettings, LoginCodeExpired
from app.services.login_rate_limiter import LoginRateLimiter


@pytest.mark.asyncio
async def test_concurrent_attempt_reservations_admit_only_five():
    limiter = LoginRateLimiter(max_failures=5, window_seconds=900)
    now = datetime(2026, 10, 23, tzinfo=UTC)
    results = await asyncio.gather(
        *(limiter.reserve_attempt("192.0.2.10", now=now) for _ in range(100))
    )
    assert results.count(None) == 5
    assert sum(value is not None for value in results) == 95


@pytest.mark.asyncio
async def test_active_client_budget_fails_closed_then_reclaims_expired_clients():
    limiter = LoginRateLimiter(max_failures=5, window_seconds=900, max_clients=2)
    now = datetime(2026, 10, 23, tzinfo=UTC)
    assert await limiter.reserve_attempt("client-a", now=now) is None
    assert await limiter.reserve_attempt("client-b", now=now) is None
    assert await limiter.reserve_attempt("client-c", now=now) is not None
    assert await limiter.reserve_attempt("client-c", now=now + timedelta(seconds=901)) is None


@pytest.mark.asyncio
async def test_success_clears_only_its_client_attempt_budget():
    limiter = LoginRateLimiter(max_failures=1, window_seconds=900)
    assert await limiter.reserve_attempt("client-a") is None
    assert await limiter.reserve_attempt("client-b") is None
    await limiter.clear("client-a")
    assert await limiter.reserve_attempt("client-a") is None
    assert await limiter.reserve_attempt("client-b") is not None


def _grant_select(statement):
    return isinstance(statement, Select) and any(
        item.get("entity") is WebLoginCode for item in statement.column_descriptions
    )


@pytest.mark.asyncio
async def test_login_route_reserves_budget_before_waiting_for_authentication():
    release_reads = asyncio.Event()
    five_reads = asyncio.Event()
    fifteen_finished = asyncio.Event()
    reads = 0
    finished = 0

    class DelayedReadSession(AsyncSession):
        async def execute(self, statement, *args, **kwargs):
            nonlocal reads
            result = await super().execute(statement, *args, **kwargs)
            if _grant_select(statement):
                reads += 1
                if reads >= 5:
                    five_reads.set()
                await release_reads.wait()
            return result

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, class_=DelayedReadSession, expire_on_commit=False)
    app = create_app(settings=Settings(_env_file=None), session_factory=sessions)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        def on_done(task):
            nonlocal finished
            finished += 1
            if finished >= 15:
                fifteen_finished.set()

        tasks = [asyncio.create_task(client.post("/login", data={"code": "000000"}))
                 for _ in range(20)]
        for task in tasks:
            task.add_done_callback(on_done)
        try:
            await asyncio.wait_for(five_reads.wait(), timeout=5)
            with suppress(TimeoutError):
                await asyncio.wait_for(fifteen_finished.wait(), timeout=2)
            admitted_before_release = reads
        finally:
            release_reads.set()
            await asyncio.gather(*tasks)
    await engine.dispose()
    assert admitted_before_release == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [UserRole.MEMBER, UserRole.READONLY])
async def test_configured_admin_id_keeps_its_explicitly_demoted_role(async_session, role):
    user = User(telegram_user_id=42, display_name="Audit user", role=role, is_active=True)
    async_session.add(user)
    await async_session.flush()
    service = AuthService(AuthSettings(secret_key="fake-secret", admin_ids={42}, allowed_ids={42}))
    grant = await service.create_login_grant(
        async_session, telegram_user_id=42, username=None, display_name="Audit user"
    )
    consumed = await service.consume_login_code(async_session, code=grant.code)
    assert consumed.role == role


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["code", "link"])
async def test_concurrent_grant_redemption_creates_exactly_one_session(tmp_path, kind):
    ready = asyncio.Event()
    readers = 0

    class SynchronizedGrantSession(AsyncSession):
        async def execute(self, statement, *args, **kwargs):
            nonlocal readers
            result = await super().execute(statement, *args, **kwargs)
            if _grant_select(statement):
                readers += 1
                if readers == 2:
                    ready.set()
                await asyncio.wait_for(ready.wait(), timeout=5)
            return result

    path = tmp_path / "concurrent-login.sqlite"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}", connect_args={"timeout": 10})
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    normal_sessions = async_sessionmaker(engine, expire_on_commit=False)
    service = AuthService(AuthSettings(secret_key="fake-secret", admin_ids=set(), allowed_ids={42}))
    async with normal_sessions() as session:
        session.add(User(telegram_user_id=42, display_name="Audit user", role=UserRole.MEMBER,
                         is_active=True))
        await session.flush()
        grant = await service.create_login_grant(
            session, telegram_user_id=42, username=None, display_name="Audit user"
        )
        await session.commit()
    sessions = async_sessionmaker(engine, class_=SynchronizedGrantSession, expire_on_commit=False)

    async def redeem():
        async with sessions() as session:
            try:
                if kind == "code":
                    user = await service.consume_login_code(session, code=grant.code)
                else:
                    user, _ = await service.consume_magic_link(session, token=grant.link_token)
                await service.create_web_session(session, user_id=user.id)
                await session.commit()
                return "accepted"
            except LoginCodeExpired:
                await session.rollback()
                return "rejected"

    results = await asyncio.wait_for(asyncio.gather(redeem(), redeem()), timeout=15)
    async with normal_sessions() as session:
        count = await session.scalar(select(func.count()).select_from(WebSession))
    await engine.dispose()
    assert sorted(results) == ["accepted", "rejected"]
    assert count == 1

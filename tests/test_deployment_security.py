from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from aiogram.enums import ChatType
from aiogram.types import Chat, Message
from aiogram.types import User as TelegramUser
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.bot.main import TelegramAccessMiddleware
from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings, LoginNotAllowed
from app.services.login_rate_limiter import LoginRateLimiter


def production_settings(**overrides) -> Settings:
    values = {
        "app_env": "production",
        "app_base_url": "https://recipes.example.test",
        "app_allowed_hosts_raw": "recipes.example.test",
        "secret_key": "s" * 48,
        "database_url": (
            "postgresql+psycopg://kbju:strong-database-password@postgres:5432/kbju"
        ),
        "trust_proxy_headers": True,
        "telegram_bot_token": "test-bot-token",
        "telegram_update_mode": "webhook",
        "telegram_webhook_url": "https://recipes.example.test/telegram/webhook",
        "telegram_webhook_secret": "w" * 40,
        "telegram_bot_username": "family_recipe_bot",
        "allowed_telegram_user_ids_raw": "42",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_production_polling_does_not_require_webhook_credentials():
    settings = production_settings(
        telegram_update_mode="polling",
        telegram_webhook_url=None,
        telegram_webhook_secret=None,
    )
    assert settings.app_env == "production"


@pytest.mark.parametrize("mode", ["polling", "webhook"])
@pytest.mark.parametrize(
    "unsafe",
    [
        {"secret_key": "change-me"},
        {"app_base_url": "http://recipes.example.test"},
        {"database_url": "sqlite+aiosqlite:///:memory:"},
        {"telegram_bot_token": None},
        {"allowed_telegram_user_ids_raw": ""},
        {"telegram_bot_username": None},
        {"trust_proxy_headers": False},
        {"forwarded_allow_ips": "*"},
    ],
)
def test_production_delivery_modes_preserve_common_security_checks(mode, unsafe):
    with pytest.raises(ValidationError, match="Invalid production configuration"):
        production_settings(telegram_update_mode=mode, **unsafe)


@pytest.mark.parametrize(
    "unsafe",
    [
        {"telegram_webhook_url": "http://recipes.example.test/telegram/webhook"},
        {"telegram_webhook_url": "https://unrelated.example.test/telegram/webhook"},
        {"telegram_webhook_secret": None},
        {"telegram_webhook_secret": "short"},
    ],
)
def test_production_webhook_requirements_remain_enforced(unsafe):
    with pytest.raises(ValidationError, match="TELEGRAM_WEBHOOK"):
        production_settings(**unsafe)


@pytest.mark.asyncio
async def test_production_polling_does_not_accept_webhook_posts():
    settings = production_settings(
        telegram_update_mode="polling", telegram_webhook_url=None,
        telegram_webhook_secret=None,
    )
    app = create_app(settings=settings, session_factory=object())
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://recipes.example.test"
    ) as client:
        response = await client.post("/telegram/webhook", json={"update_id": 123})
    assert response.status_code == 404


def test_production_configuration_rejects_unsafe_defaults():
    with pytest.raises(ValidationError, match="Invalid production configuration"):
        Settings(app_env="production")


def test_production_configuration_error_hides_secrets_in_logs():
    test_secret = "synthetic-long-secret-" * 3
    with pytest.raises(ValidationError) as caught:
        production_settings(secret_key=test_secret, trust_proxy_headers=False)

    assert test_secret not in str(caught.value)


def test_production_configuration_rejects_wildcard_proxy_trust():
    with pytest.raises(ValidationError, match="FORWARDED_ALLOW_IPS"):
        production_settings(forwarded_allow_ips="*")


def test_production_configuration_rejects_invalid_proxy_peer():
    with pytest.raises(ValidationError, match="FORWARDED_ALLOW_IPS"):
        production_settings(forwarded_allow_ips="127.0.0.1,not-an-address")


@pytest.mark.parametrize("peers", ["127.0.0.1", "127.0.0.1,172.29.0.1", "::1,10.0.0.0/24"])
def test_production_configuration_accepts_explicit_proxy_peers(peers):
    production_settings(forwarded_allow_ips=peers)


@pytest.mark.asyncio
async def test_login_rate_limiter_blocks_after_five_failures():
    limiter = LoginRateLimiter(max_failures=5, window_seconds=900)
    now = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
    for _ in range(4):
        await limiter.record_failure("192.0.2.10", now=now)
        assert await limiter.retry_after("192.0.2.10", now=now) is None
    await limiter.record_failure("192.0.2.10", now=now)
    assert await limiter.retry_after("192.0.2.10", now=now) == 901
    await limiter.clear("192.0.2.10")
    assert await limiter.retry_after("192.0.2.10", now=now) is None


@pytest.mark.asyncio
async def test_inactive_user_cannot_receive_or_consume_login_grant(async_session):
    service = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={42})
    )
    user = User(
        telegram_user_id=42,
        username="member",
        display_name="Member",
        role=UserRole.MEMBER,
        is_active=True,
    )
    async_session.add(user)
    await async_session.flush()
    grant = await service.create_login_grant(
        async_session,
        telegram_user_id=42,
        username="member",
        display_name="Member",
    )
    user.is_active = False
    await async_session.flush()

    with pytest.raises(LoginNotAllowed):
        await service.consume_login_code(async_session, code=grant.code)
    assert user.is_active is False

    with pytest.raises(LoginNotAllowed):
        await service.create_login_grant(
            async_session,
            telegram_user_id=42,
            username="member",
            display_name="Member",
        )


@pytest.mark.asyncio
async def test_production_headers_cookie_and_csrf_boundary():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = production_settings()
    auth = AuthService(AuthSettings.from_settings(settings))

    async with session_factory() as session:
        user = User(
            telegram_user_id=42,
            username="member",
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        session.add(user)
        await session.flush()
        session_token = await auth.create_web_session(session, user_id=user.id)
        login_grant = await auth.create_login_grant(
            session,
            telegram_user_id=42,
            username="member",
            display_name="Member",
        )
        await session.commit()

    app = create_app(settings=settings, session_factory=session_factory)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://recipes.example.test",
    ) as login_client:
        logged_in = await login_client.post(
            "/login",
            data={"code": login_grant.code, "next": "/"},
            follow_redirects=False,
        )
        assert logged_in.status_code == 303
        login_cookie = logged_in.headers["set-cookie"]
        assert "HttpOnly" in login_cookie
        assert "Secure" in login_cookie
        assert "SameSite=lax" in login_cookie
        assert "Path=/" in login_cookie

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://recipes.example.test",
        cookies={"kbju_session": session_token},
    ) as client:
        response = await client.get("/")
        assert response.status_code == 200
        assert response.headers["strict-transport-security"].startswith("max-age=")
        assert response.headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in response.headers["content-security-policy"]

        denied = await client.post("/logout", follow_redirects=False)
        assert denied.status_code == 403

        accepted = await client.post(
            "/logout",
            headers={"X-CSRF-Token": auth.csrf_token(session_token)},
            follow_redirects=False,
        )
        assert accepted.status_code == 303

    await engine.dispose()


@pytest.mark.asyncio
async def test_last_active_admin_cannot_demote_self():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        admin_telegram_user_ids_raw="42",
    )
    auth = AuthService(AuthSettings.from_settings(settings))
    async with session_factory() as session:
        admin = User(
            telegram_user_id=42,
            username="admin",
            display_name="Admin",
            role=UserRole.ADMIN,
            is_active=True,
        )
        session.add(admin)
        await session.flush()
        admin_id = admin.id
        session_token = await auth.create_web_session(session, user_id=admin.id)
        await session.commit()

    app = create_app(settings=settings, session_factory=session_factory)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
        cookies={"kbju_session": session_token},
    ) as client:
        response = await client.post(
            f"/admin/users/{admin_id}",
            data={"role": "member", "is_active": "true"},
        )
        assert response.status_code == 409

    await engine.dispose()


@pytest.mark.asyncio
async def test_telegram_access_is_private_and_readonly_is_non_mutating(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(allowed_telegram_user_ids_raw="42")
    async with session_factory() as session:
        session.add(
            User(
                telegram_user_id=42,
                username="reader",
                display_name="Reader",
                role=UserRole.READONLY,
                is_active=True,
            )
        )
        await session.commit()

    answer = AsyncMock()
    monkeypatch.setattr(Message, "answer", answer)
    handler = AsyncMock()
    middleware = TelegramAccessMiddleware(settings, session_factory=session_factory)
    telegram_user = TelegramUser(id=42, is_bot=False, first_name="Reader")

    group_message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=-100, type=ChatType.GROUP, title="Household"),
        from_user=telegram_user,
        text="/login",
    )
    await middleware(handler, group_message, {})
    handler.assert_not_awaited()
    assert "private chat" in answer.await_args.args[0]

    answer.reset_mock()
    private_mutation = Message(
        message_id=2,
        date=datetime.now(UTC),
        chat=Chat(id=42, type=ChatType.PRIVATE, first_name="Reader"),
        from_user=telegram_user,
        text="/new_recipe",
    )
    await middleware(handler, private_mutation, {})
    handler.assert_not_awaited()
    assert "readonly" in answer.await_args.args[0].casefold()

    answer.reset_mock()
    private_read = Message(
        message_id=3,
        date=datetime.now(UTC),
        chat=Chat(id=42, type=ChatType.PRIVATE, first_name="Reader"),
        from_user=telegram_user,
        text="/recipes",
    )
    await middleware(handler, private_read, {})
    handler.assert_awaited_once()
    answer.assert_not_awaited()

    handler.reset_mock()
    private_menu_read = Message(
        message_id=4,
        date=datetime.now(UTC),
        chat=Chat(id=42, type=ChatType.PRIVATE, first_name="Reader"),
        from_user=telegram_user,
        text="Open recipes in web",
    )
    await middleware(handler, private_menu_read, {})
    handler.assert_awaited_once()

    handler.reset_mock()
    answer.reset_mock()
    private_menu_mutation = Message(
        message_id=5,
        date=datetime.now(UTC),
        chat=Chat(id=42, type=ChatType.PRIVATE, first_name="Reader"),
        from_user=telegram_user,
        text="Create recipe",
    )
    await middleware(handler, private_menu_mutation, {})
    handler.assert_not_awaited()
    assert "readonly" in answer.await_args.args[0].casefold()
    await engine.dispose()

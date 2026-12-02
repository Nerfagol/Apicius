from datetime import UTC, datetime, timedelta

import pytest

from app.models.users import UserRole
from app.services.auth_service import AuthService, AuthSettings, LoginCodeExpired, LoginNotAllowed


@pytest.mark.asyncio
async def test_login_code_is_one_use(async_session):
    service = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids={10}, allowed_ids={10, 20})
    )
    code = await service.create_login_code(
        async_session,
        telegram_user_id=10,
        username="pavel",
        display_name="Pavel",
        now=datetime(2026, 7, 4, 12, 0, tzinfo=UTC),
    )

    user = await service.consume_login_code(
        async_session,
        code=code,
        now=datetime(2026, 7, 4, 12, 1, tzinfo=UTC),
    )

    assert user.telegram_user_id == 10
    assert user.role == UserRole.ADMIN

    with pytest.raises(LoginCodeExpired):
        await service.consume_login_code(
            async_session,
            code=code,
            now=datetime(2026, 7, 4, 12, 2, tzinfo=UTC),
        )


@pytest.mark.asyncio
async def test_rejects_user_not_in_allowlist(async_session):
    service = AuthService(AuthSettings(secret_key="test-secret", admin_ids={10}, allowed_ids={10}))

    with pytest.raises(LoginNotAllowed):
        await service.create_login_code(
            async_session,
            telegram_user_id=99,
            username="stranger",
            display_name="Stranger",
            now=datetime(2026, 7, 4, 12, 0, tzinfo=UTC),
        )


@pytest.mark.asyncio
async def test_rejects_expired_login_code(async_session):
    service = AuthService(
        AuthSettings(
            secret_key="test-secret", admin_ids=set(), allowed_ids={20}, code_ttl_seconds=60
        )
    )
    code = await service.create_login_code(
        async_session,
        telegram_user_id=20,
        username="member",
        display_name="Member",
        now=datetime(2026, 7, 4, 12, 0, tzinfo=UTC),
    )

    with pytest.raises(LoginCodeExpired):
        await service.consume_login_code(
            async_session,
            code=code,
            now=datetime(2026, 7, 4, 12, 0, tzinfo=UTC) + timedelta(seconds=61),
        )

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import Base
from app.models.telegram import TelegramJobStatus, TelegramUpdateInbox
from app.services.telegram_jobs import RETRY_DELAYS


def recovery_helper():
    path = Path("scripts/hold_telegram_backlog.py")
    spec = importlib.util.spec_from_file_location("hold_backlog", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.hold_pending_updates


@pytest.mark.asyncio
@pytest.mark.parametrize("storage_fails", [False, True])
async def test_offline_updates_are_durable_and_terminal_before_acknowledgement(storage_fails):
    hold = recovery_helper()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    update = SimpleNamespace(
        update_id=731,
        model_dump=lambda **kw: {"update_id": 731, "message": {"text": "synthetic"}},
    )

    async def get_updates(**kwargs):
        if "offset" not in kwargs:
            return [update]
        assert not storage_fails, "Acknowledged an update after failed storage"
        assert kwargs["offset"] == 732
        async with sessions() as session:
            saved = await session.scalar(select(TelegramUpdateInbox))
            assert saved.payload["update_id"] == 731
            assert saved.status == TelegramJobStatus.FAILED
            assert saved.attempts >= len(RETRY_DELAYS)
        return []

    bot = SimpleNamespace(
        delete_webhook=AsyncMock(), get_updates=AsyncMock(side_effect=get_updates)
    )
    try:
        if storage_fails:

            def broken_sessions():
                raise RuntimeError("synthetic storage failure")

            with pytest.raises(RuntimeError, match="storage failure"):
                await hold(bot, broken_sessions)
            assert bot.get_updates.await_count == 1
        else:
            assert await hold(bot, sessions) == 1
            assert await hold(bot, sessions) == 1
            async with sessions() as session:
                assert len((await session.scalars(select(TelegramUpdateInbox))).all()) == 1
        bot.delete_webhook.assert_awaited_with(drop_pending_updates=False)
    finally:
        await engine.dispose()

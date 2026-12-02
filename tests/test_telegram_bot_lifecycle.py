import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Bot, Dispatcher

from app.bot import main as bot_main
from app.config import Settings


@pytest.mark.parametrize("mode", ["polling", "webhook"])
async def test_delivery_owns_lease_before_configuration_and_drains_before_close(monkeypatch, mode):
    calls = []
    stop = asyncio.Event()
    polling_started = asyncio.Event()
    polling_stopped = asyncio.Event()
    bot = SimpleNamespace(
        session=SimpleNamespace(close=AsyncMock(side_effect=lambda: calls.append("closed")),
                                middleware=Mock()),
        set_webhook=AsyncMock(side_effect=lambda *a, **k: calls.append("webhook")),
        delete_webhook=AsyncMock(side_effect=lambda **k: calls.append("polling")),
    )
    polling_options = {}

    async def poll(*args, **kwargs):
        polling_options.update(kwargs)
        polling_started.set()
        try:
            await polling_stopped.wait()
        finally:
            calls.append("intake stopped")

    dispatcher = SimpleNamespace(
        update=SimpleNamespace(outer_middleware=lambda middleware: None),
        resolve_used_update_types=lambda: ["message"],
        start_polling=poll,
        stop_polling=AsyncMock(side_effect=polling_stopped.set),
    )

    @asynccontextmanager
    async def lease(factory):
        calls.append("lease acquired")
        try:
            yield SimpleNamespace(check=AsyncMock())
        finally:
            calls.append("lease released")

    class Worker:
        def __init__(self, **kwargs):
            pass

        async def run(self, *, process_inbox, stop_event, lease):
            assert process_inbox
            if mode == "polling":
                await polling_started.wait()
            stop.set()
            await stop_event.wait()
            await asyncio.sleep(0.02)
            calls.append("drained")

    monkeypatch.setattr(
        bot_main,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            telegram_bot_token="123:test",
            telegram_update_mode=mode,
            telegram_webhook_url="https://example.test/hook",
            telegram_webhook_secret="test",
        ),
    )
    monkeypatch.setattr(bot_main, "Bot", lambda token: bot)
    monkeypatch.setattr(bot_main, "build_dispatcher", AsyncMock(return_value=dispatcher))
    monkeypatch.setattr(bot_main, "TelegramJobWorker", Worker)
    monkeypatch.setattr(bot_main, "telegram_worker_lease", lease, raising=False)
    await asyncio.wait_for(bot_main.run_bot(stop_event=stop), 2)
    assert calls.index("lease acquired") < calls.index(mode)
    assert calls.index("drained") < calls.index("lease released") < calls.index("closed")
    if mode == "polling":
        assert calls.index("intake stopped") < calls.index("drained")
        assert polling_options["handle_as_tasks"] is False
        assert polling_options["durable_enqueue"] is True
        assert polling_options["handle_signals"] is False
        assert polling_options["close_bot_session"] is False


async def test_second_worker_cannot_reconfigure_delivery(monkeypatch):
    bot = SimpleNamespace(
        session=SimpleNamespace(close=AsyncMock(), middleware=Mock()),
        set_webhook=AsyncMock(),
        delete_webhook=AsyncMock(),
    )

    @asynccontextmanager
    async def rejected(factory):
        raise RuntimeError("Another Telegram worker owns the lease")
        yield

    monkeypatch.setattr(
        bot_main,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            telegram_bot_token="123:test",
        ),
    )
    monkeypatch.setattr(bot_main, "Bot", lambda token: bot)
    builder = AsyncMock()
    monkeypatch.setattr(bot_main, "build_dispatcher", builder)
    monkeypatch.setattr(bot_main, "telegram_worker_lease", rejected, raising=False)
    with pytest.raises(RuntimeError, match="owns the lease"):
        await bot_main.run_bot(stop_event=asyncio.Event())
    builder.assert_not_called()
    bot.delete_webhook.assert_not_called()
    bot.set_webhook.assert_not_called()
    bot.session.close.assert_awaited_once()


async def test_shutdown_stops_real_aiogram_intake_before_lease_release(monkeypatch):
    stop = asyncio.Event()
    intake_started = asyncio.Event()
    intake_stopped = asyncio.Event()
    before = asyncio.all_tasks()
    bot = Bot("123:test")
    dispatcher = Dispatcher()

    async def intake(*args, **kwargs):
        intake_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            intake_stopped.set()

    @asynccontextmanager
    async def lease(factory):
        yield SimpleNamespace(check=AsyncMock())
        assert intake_stopped.is_set(), "Intake survived release of the singleton lease"

    class Worker:
        def __init__(self, **kwargs):
            pass

        async def run(self, **kwargs):
            await intake_started.wait()
            stop.set()
            await asyncio.sleep(0.02)

    monkeypatch.setattr(
        bot_main,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            telegram_bot_token="123:test",
        ),
    )
    monkeypatch.setattr(bot_main, "Bot", lambda token: bot)
    monkeypatch.setattr(bot_main, "build_dispatcher", AsyncMock(return_value=dispatcher))
    monkeypatch.setattr(bot_main, "TelegramJobWorker", Worker)
    monkeypatch.setattr(bot_main, "telegram_worker_lease", lease)
    monkeypatch.setattr(bot, "delete_webhook", AsyncMock())
    monkeypatch.setattr(dispatcher, "_polling", intake)
    try:
        await asyncio.wait_for(bot_main.run_bot(stop_event=stop), 2)
        assert intake_stopped.is_set()
        assert not (asyncio.all_tasks() - before)
    finally:
        # Clean up leaked SDK tasks on the RED run as well.
        leaked = asyncio.all_tasks() - before
        for task in leaked:
            task.cancel()
        await asyncio.gather(*leaked, return_exceptions=True)


@pytest.mark.parametrize("startup_failure", [False, True])
async def test_polling_stop_handles_startup_races(monkeypatch, startup_failure):
    bot = Bot("123:test")
    dispatcher = Dispatcher()
    start_allowed = asyncio.Event()
    stop_attempted = asyncio.Event()
    before = asyncio.all_tasks()
    real_stop = dispatcher.stop_polling

    async def stop_polling():
        stop_attempted.set()
        await real_stop()

    async def startup(**kwargs):
        if startup_failure:
            await start_allowed.wait()
            raise ValueError("Synthetic startup failure")

    async def intake(**kwargs):
        await asyncio.Event().wait()

    async def start():
        if not startup_failure:
            await start_allowed.wait()
        await dispatcher.start_polling(bot, handle_signals=False, close_bot_session=False)

    dispatcher.startup.register(startup)
    monkeypatch.setattr(dispatcher, "_polling", intake)
    monkeypatch.setattr(dispatcher, "stop_polling", stop_polling)
    polling = asyncio.create_task(start())
    stopping = asyncio.create_task(bot_main._stop_telegram_polling(dispatcher, polling))
    try:
        await asyncio.wait_for(stop_attempted.wait(), 1)
        start_allowed.set()
        await asyncio.wait_for(stopping, 1)
        assert polling.done()
        assert (
            isinstance(polling.exception(), ValueError)
            if startup_failure
            else not polling.exception()
        )
        assert not (asyncio.all_tasks() - before)
    finally:
        leaked = asyncio.all_tasks() - before
        for task in leaked:
            task.cancel()
        await asyncio.gather(*leaked, return_exceptions=True)
        await bot.session.close()

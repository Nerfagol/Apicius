import asyncio
import uuid
from types import SimpleNamespace

import pytest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import app.bot.main as bot_main
from app.config import Settings
from app.integrations.fatsecret.client import FatSecretClientError


class FakeBot:
    async def set_my_commands(self, commands) -> None:
        self.commands = commands


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        return None

    async def commit(self) -> None:
        self.commits += 1


class FakeMessage:
    def __init__(self, reply_markup) -> None:
        self.reply_markup = reply_markup
        self.chat = SimpleNamespace(id=-100123)
        self.markup_edits = []

    async def edit_reply_markup(self, *, reply_markup=None):
        self.reply_markup = reply_markup
        self.markup_edits.append(reply_markup)
        return self

    async def answer(self, *args, **kwargs):
        raise AssertionError(
            f"FatSecret callbacks must not send follow-up messages: {args} {kwargs}"
        )


class FakeCallback:
    def __init__(self, *, user_id: int, data: str, message: FakeMessage | None) -> None:
        self.from_user = SimpleNamespace(id=user_id)
        self.data = data
        self.message = message
        self.answers = []

    async def answer(self, text=None, *, show_alert=False, **kwargs) -> None:
        self.answers.append(
            {"text": text, "show_alert": show_alert, "kwargs": kwargs}
        )


def _settings() -> Settings:
    return Settings(
        secret_key="test-secret",
        allowed_telegram_user_ids_raw="100",
    )


def _callback_handler(dispatcher, name: str):
    return next(
        handler.callback
        for handler in dispatcher.callback_query.handlers
        if handler.callback.__name__ == name
    )


def _direct_message(version_id: uuid.UUID) -> FakeMessage:
    return FakeMessage(
        bot_main.build_confirmed_keyboard(
            version_id,
            web_url=lambda path: f"https://example.test{path}",
        )
    )


@pytest.mark.asyncio
async def test_fatsecret_success_uses_private_alert_without_follow_up_message(
    monkeypatch,
) -> None:
    version_id = uuid.uuid4()

    class SuccessfulDiaryService:
        def __init__(self, *, settings) -> None:
            self.settings = settings

        async def add_version_to_diary(
            self, session, requested_version_id, *, telegram_user_id, meal
        ):
            assert requested_version_id == version_id
            assert telegram_user_id == 100
            return SimpleNamespace(meal=meal)

    monkeypatch.setattr(bot_main, "AsyncSessionFactory", lambda: FakeSession())
    monkeypatch.setattr(bot_main, "FatSecretDiaryService", SuccessfulDiaryService)
    dispatcher = await bot_main.build_dispatcher(_settings(), FakeBot())
    handler = _callback_handler(dispatcher, "add_to_fatsecret_diary")
    callback = FakeCallback(
        user_id=100,
        data=f"fs:a:{version_id}:l",
        message=_direct_message(version_id),
    )

    await handler(callback)

    assert callback.answers == [
        {
            "text": "Added 100 g to FatSecret: lunch, today.",
            "show_alert": True,
            "kwargs": {},
        }
    ]
    assert callback.message.markup_edits == []


@pytest.mark.asyncio
async def test_fatsecret_failure_is_actionable_alert_without_chat_message(
    monkeypatch,
) -> None:
    version_id = uuid.uuid4()

    class FailingDiaryService:
        def __init__(self, *, settings) -> None:
            self.settings = settings

        async def add_version_to_diary(self, *args, **kwargs):
            raise FatSecretClientError("FatSecret is not configured for this account")

    monkeypatch.setattr(bot_main, "AsyncSessionFactory", lambda: FakeSession())
    monkeypatch.setattr(bot_main, "FatSecretDiaryService", FailingDiaryService)
    dispatcher = await bot_main.build_dispatcher(_settings(), FakeBot())
    handler = _callback_handler(dispatcher, "add_to_fatsecret_diary")
    callback = FakeCallback(
        user_id=100,
        data=f"fs:a:{version_id}:b",
        message=_direct_message(version_id),
    )

    await handler(callback)

    assert len(callback.answers) == 1
    assert callback.answers[0]["show_alert"] is True
    assert "not configured" in callback.answers[0]["text"]


@pytest.mark.asyncio
async def test_concurrent_fatsecret_double_tap_runs_only_one_diary_request(
    monkeypatch,
) -> None:
    version_id = uuid.uuid4()
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    class BlockingDiaryService:
        def __init__(self, *, settings) -> None:
            self.settings = settings

        async def add_version_to_diary(self, session, requested_version_id, **kwargs):
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return SimpleNamespace(meal=kwargs["meal"])

    monkeypatch.setattr(bot_main, "AsyncSessionFactory", lambda: FakeSession())
    monkeypatch.setattr(bot_main, "FatSecretDiaryService", BlockingDiaryService)
    dispatcher = await bot_main.build_dispatcher(_settings(), FakeBot())
    handler = _callback_handler(dispatcher, "add_to_fatsecret_diary")
    first = FakeCallback(
        user_id=100,
        data=f"fs:a:{version_id}:d",
        message=_direct_message(version_id),
    )
    second = FakeCallback(
        user_id=100,
        data=f"fs:a:{version_id}:b",
        message=_direct_message(version_id),
    )

    first_task = asyncio.create_task(handler(first))
    await started.wait()
    await handler(second)
    release.set()
    await first_task

    assert calls == 1
    assert "already being added" in second.answers[0]["text"]
    assert second.answers[0]["show_alert"] is True


@pytest.mark.asyncio
async def test_legacy_add_button_upgrades_same_card_without_follow_up_message() -> None:
    version_id = uuid.uuid4()
    legacy = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Add to my FatSecret",
                    callback_data=f"recipe:fatsecret:{version_id}",
                )
            ]
        ]
    )
    message = FakeMessage(legacy)
    dispatcher = await bot_main.build_dispatcher(_settings(), FakeBot())
    handler = _callback_handler(dispatcher, "start_fatsecret_diary")
    callback = FakeCallback(
        user_id=100,
        data=f"recipe:fatsecret:{version_id}",
        message=message,
    )

    await handler(callback)

    assert len(message.markup_edits) == 1
    callbacks = {
        button.callback_data
        for row in message.reply_markup.inline_keyboard
        for button in row
        if button.callback_data
    }
    assert callbacks == {
        f"fs:a:{version_id}:b",
        f"fs:a:{version_id}:l",
        f"fs:a:{version_id}:d",
    }
    assert callback.answers[0]["show_alert"] is False


@pytest.mark.asyncio
async def test_unauthorized_fatsecret_callback_is_rejected_before_service_use() -> None:
    version_id = uuid.uuid4()
    dispatcher = await bot_main.build_dispatcher(_settings(), FakeBot())
    handler = _callback_handler(dispatcher, "add_to_fatsecret_diary")
    callback = FakeCallback(
        user_id=999,
        data=f"fs:a:{version_id}:l",
        message=_direct_message(version_id),
    )

    await handler(callback)

    assert callback.answers == [
        {"text": "Not allowed", "show_alert": True, "kwargs": {}}
    ]

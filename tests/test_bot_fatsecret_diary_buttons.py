import uuid

import pytest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import app.bot.main as bot_main
from app.services.telegram_jobs import TelegramJobWorker


def test_fatsecret_meal_keyboard_contains_meal_callbacks() -> None:
    helper = getattr(bot_main, "build_fatsecret_meal_keyboard", None)
    if helper is None:
        pytest.fail("bot_main.build_fatsecret_meal_keyboard is missing")
    version_id = uuid.uuid4()

    keyboard = helper(version_id)
    assert len(keyboard.inline_keyboard) == 2
    assert [button.callback_data for button in keyboard.inline_keyboard[0]] == [
        f"fs:a:{version_id}:b",
        f"fs:a:{version_id}:l",
        f"fs:a:{version_id}:d",
    ]
    assert [button.callback_data for button in keyboard.inline_keyboard[1]] == [
        f"fs:c:{version_id}"
    ]
    buttons = [button for row in keyboard.inline_keyboard for button in row]

    assert any(
        "Breakfast" in button.text and button.callback_data == f"fs:a:{version_id}:b"
        for button in buttons
    )
    assert any(
        "Lunch" in button.text and button.callback_data == f"fs:a:{version_id}:l"
        for button in buttons
    )
    assert any(
        "Dinner" in button.text and button.callback_data == f"fs:a:{version_id}:d"
        for button in buttons
    )
    assert any(
        "Cancel" in button.text and button.callback_data == f"fs:c:{version_id}"
        for button in buttons
    )


def test_fatsecret_meal_keyboard_callback_data_fits_telegram_limit() -> None:
    keyboard = bot_main.build_fatsecret_meal_keyboard(uuid.uuid4())
    buttons = [button for row in keyboard.inline_keyboard for button in row]

    assert all(button.callback_data is not None for button in buttons)
    assert all(len(button.callback_data.encode("utf-8")) <= 64 for button in buttons)


def test_fatsecret_temporary_messages_only_cleanup_in_configured_channel() -> None:
    helper = getattr(bot_main, "should_cleanup_fatsecret_diary_messages", None)
    if helper is None:
        pytest.fail("bot_main.should_cleanup_fatsecret_diary_messages is missing")

    assert helper(-100123, "-100123") is True
    assert helper(100123, "-100123") is False
    assert helper(-100123, None) is False


def test_legacy_fatsecret_button_upgrades_in_place_and_preserves_other_actions() -> None:
    version_id = uuid.uuid4()
    legacy = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Add to my FatSecret",
                    callback_data=f"recipe:fatsecret:{version_id}",
                ),
                InlineKeyboardButton(text="Open in Web", url="https://example.test/recipe"),
            ]
        ]
    )

    upgraded, changed = bot_main.upgrade_legacy_fatsecret_keyboard(legacy, version_id)

    assert changed is True
    assert upgraded is not None
    buttons = [button for row in upgraded.inline_keyboard for button in row]
    callbacks = {button.callback_data for button in buttons if button.callback_data}
    assert callbacks == {
        f"fs:a:{version_id}:b",
        f"fs:a:{version_id}:l",
        f"fs:a:{version_id}:d",
    }
    assert any(button.url == "https://example.test/recipe" for button in buttons)
    assert [button.callback_data for button in upgraded.inline_keyboard[0]] == [
        f"fs:a:{version_id}:b",
        f"fs:a:{version_id}:l",
        f"fs:a:{version_id}:d",
    ]
    assert upgraded.inline_keyboard[1][0].url == "https://example.test/recipe"


def test_only_historical_cancel_keyboard_is_a_standalone_picker() -> None:
    version_id = uuid.uuid4()
    historical = bot_main.build_fatsecret_meal_keyboard(version_id)
    direct = bot_main.build_confirmed_keyboard(
        version_id, web_url=lambda path: f"https://example.test{path}"
    )

    assert bot_main.is_standalone_fatsecret_picker(historical, version_id) is True
    assert bot_main.is_standalone_fatsecret_picker(direct, version_id) is False


def test_confirmed_background_sync_card_uses_direct_meal_actions() -> None:
    version_id = uuid.uuid4()
    worker = object.__new__(TelegramJobWorker)

    keyboard = worker._version_markup(
        version_id,
        session_id=uuid.uuid4(),
        confirmed=True,
        web_url="https://example.test/version",
    )

    callbacks = {
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    }
    assert {
        f"fs:a:{version_id}:b",
        f"fs:a:{version_id}:l",
        f"fs:a:{version_id}:d",
    }.issubset(callbacks)
    meal_row = next(
        row
        for row in keyboard.inline_keyboard
        if any((button.callback_data or "").startswith("fs:a:") for button in row)
    )
    assert [button.callback_data for button in meal_row] == [
        f"fs:a:{version_id}:b",
        f"fs:a:{version_id}:l",
        f"fs:a:{version_id}:d",
    ]
    assert f"recipe:fatsecret:{version_id}" not in callbacks

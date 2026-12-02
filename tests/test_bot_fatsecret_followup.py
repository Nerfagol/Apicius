import pytest

import app.bot.main as bot_main
from app.services.fatsecret_exporter import FatSecretExportResult


def test_fatsecret_export_followup_contains_open_button() -> None:
    text_helper = getattr(bot_main, "fatsecret_export_text", None)
    keyboard_helper = getattr(bot_main, "build_fatsecret_open_keyboard", None)
    if text_helper is None or keyboard_helper is None:
        pytest.fail("FatSecret export follow-up helpers are missing")
    result = FatSecretExportResult(
        fatsecret_food_id="123456",
        already_exported=True,
        food_name="Chicken v1",
        food_url="https://foods.fatsecret.com/food/chicken",
        diary_url="https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=123456",
        serving_id="serving-100g",
        serving_url="https://foods.fatsecret.com/food/chicken?portionid=100",
        region="GB",
        language="en",
    )

    text = text_helper(result)
    keyboard = keyboard_helper(result)
    buttons = [button for row in keyboard.inline_keyboard for button in row]

    assert "FatSecret export: already exists" in text
    assert "Food ID: 123456" in text
    assert "Region: GB" in text
    assert any(
        "Open in FatSecret" in button.text
        and button.url == "https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=123456"
        for button in buttons
    )


def test_fatsecret_export_followup_without_food_url_uses_diary_url() -> None:
    text_helper = getattr(bot_main, "fatsecret_export_text", None)
    keyboard_helper = getattr(bot_main, "build_fatsecret_open_keyboard", None)
    if text_helper is None or keyboard_helper is None:
        pytest.fail("FatSecret export follow-up helpers are missing")
    result = FatSecretExportResult(
        fatsecret_food_id="123456",
        already_exported=False,
        food_name="Chicken v1",
        region="GB",
        language="en",
    )

    text = text_helper(result)
    keyboard = keyboard_helper(result)
    buttons = [button for row in keyboard.inline_keyboard for button in row]

    assert "FatSecret did not return a direct URL" not in text
    assert any(
        button.url == "https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=123456"
        for button in buttons
    )

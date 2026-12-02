from decimal import Decimal

import pytest
from sqlalchemy import select

from app.bot.main import build_confirmed_keyboard, build_recent_recipes_presentation
from app.config import Settings
from app.models.foods import FoodItem, FoodSource, FoodState
from app.services.telegram_publisher import TelegramPublisher
from app.services.telegram_recipe_workflow import (
    TelegramRecipeWorkflow,
    TelegramRecipeWorkflowStatus,
)


class NoExternalFoodResults:
    async def search(self, query: str):
        return []


class SentMessage:
    message_id = 901


class FakeChannelSender:
    def __init__(self) -> None:
        self.messages = []

    async def send_message(self, *, chat_id, rich_message, reply_markup=None):
        self.messages.append(
            {"chat_id": chat_id, "rich_message": rich_message, "reply_markup": reply_markup}
        )
        return SentMessage()

    async def edit_message(self, *, chat_id, message_id, rich_message, reply_markup=None):
        raise AssertionError("A new recipe should create its first channel post")


def _settings() -> Settings:
    return Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        allowed_telegram_user_ids_raw="100",
        admin_telegram_user_ids_raw="100",
        app_base_url="http://testserver",
        gemini_api_key=None,
        enable_fatsecret_autocomplete=False,
        enable_open_food_facts_search=False,
        enable_usda_search=False,
        telegram_private_channel_id="@private_channel",
        telegram_bot_token="token",
    )


@pytest.mark.asyncio
async def test_complete_telegram_recipe_flow_from_text_to_recent_card_and_channel(
    async_session,
):
    chicken = FoodItem(
        canonical_name="chicken breast",
        state=FoodState.RAW,
        kcal_per_100g=Decimal("120"),
        protein_per_100g=Decimal("23"),
        fat_per_100g=Decimal("2.6"),
        carbs_per_100g=Decimal("0"),
        fiber_per_100g=Decimal("0"),
        source=FoodSource.SEED,
        confidence=Decimal("0.9"),
    )
    async_session.add(chicken)
    await async_session.flush()
    settings = _settings()
    workflow = TelegramRecipeWorkflow(
        settings, external_food_search=NoExternalFoodResults()
    )

    unresolved = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text=(
            "Title: BBQ chicken\n"
            "Ingredients:\n"
            "chicken breast 500 g\n"
            "Texan rub 20 g\n"
            "Final weight: 430 g\n"
            "Instructions:\n"
            "Heat the oven to 180 C.\n"
            "Cook for 35 minutes."
        ),
    )
    assert unresolved.status == TelegramRecipeWorkflowStatus.UNRESOLVED
    assert unresolved.unresolved_ingredients == ["Texan rub"]

    await workflow.start_label_upload(
        async_session,
        unresolved.session.id,
        telegram_user_id=100,
        ingredient_index=1,
    )
    review = await workflow.record_label_extraction(
        async_session,
        unresolved.session.id,
        telegram_user_id=100,
        telegram_file_id="label-file",
        local_path="data/uploads/label-file.jpg",
        extracted_json={
            "food_name": "TEXAN Inspired Seasoning Rub",
            "basis": "per_100g",
            "kcal_per_100g": "304",
            "protein_per_100g": "8.4",
            "fat_per_100g": "5.3",
            "carbs_per_100g": "51.4",
            "fiber_per_100g": "8.1",
            "sugar_per_100g": "22.9",
            "saturated_fat_per_100g": "0.7",
            "salt_per_100g": "20.25",
            "confidence": "0.95",
            "needs_review": False,
        },
    )
    assert review.status == TelegramRecipeWorkflowStatus.NEEDS_LABEL_REVIEW

    draft = await workflow.accept_label_food(
        async_session,
        unresolved.session.id,
        telegram_user_id=100,
    )
    assert draft.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert draft.version is not None
    assert draft.version.comment == "Heat the oven to 180 C.\nCook for 35 minutes."
    assert len(draft.version.ingredients) == 2

    confirmed = await workflow.confirm_session(
        async_session,
        unresolved.session.id,
        telegram_user_id=100,
    )
    assert confirmed.status == TelegramRecipeWorkflowStatus.CONFIRMED
    assert confirmed.version is not None

    private_keyboard = build_confirmed_keyboard(
        confirmed.version.id, web_url=lambda path: f"http://testserver{path}"
    )
    private_buttons = [
        button for row in private_keyboard.inline_keyboard for button in row
    ]
    private_actions = [button.text for button in private_buttons]
    assert any("Post to channel" in text for text in private_actions)
    assert {
        f"fs:a:{confirmed.version.id}:b",
        f"fs:a:{confirmed.version.id}:l",
        f"fs:a:{confirmed.version.id}:d",
    }.issubset({button.callback_data for button in private_buttons})
    assert any("Open in Web" in text for text in private_actions)

    recent_text, recent_keyboard = build_recent_recipes_presentation(
        [confirmed.version],
        open_all_url="http://testserver/recipes",
    )
    assert "<b>BBQ chicken</b>" in recent_text
    assert "· <i>v1</i>" in recent_text
    assert "kcal · P" in recent_text
    assert recent_keyboard is not None
    assert (
        recent_keyboard.inline_keyboard[0][0].callback_data
        == f"recipe:recent:{confirmed.version.id}"
    )

    sender = FakeChannelSender()
    published = await TelegramPublisher(settings=settings, sender=sender).post_version(
        async_session, confirmed.version.id
    )
    assert published.message_id == "901"
    assert "Heat the oven to 180 C." not in sender.messages[0]["rich_message"]["html"]
    assert "<table bordered compact>" in sender.messages[0]["rich_message"]["html"]
    assert "TEXAN Inspired Seasoning Rub" not in sender.messages[0]["rich_message"]["html"]
    channel_buttons = [
        button
        for row in sender.messages[0]["reply_markup"].inline_keyboard
        for button in row
    ]
    assert {
        f"fs:a:{confirmed.version.id}:b",
        f"fs:a:{confirmed.version.id}:l",
        f"fs:a:{confirmed.version.id}:d",
    }.issubset({button.callback_data for button in channel_buttons})
    assert any(button.text.endswith("Open in Web") for button in channel_buttons)

    foods = (await async_session.execute(select(FoodItem))).scalars().all()
    assert {food.canonical_name for food in foods} == {
        "chicken breast",
        "TEXAN Inspired Seasoning Rub",
    }

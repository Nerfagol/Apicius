import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup

import app.bot.main as bot_main
from app.config import Settings
from app.integrations.gemini.client import GeminiRecipeParserError
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.recipes import RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.models.telegram import TelegramRecipeSession, TelegramRecipeSessionState
from app.schemas.llm import ParsedRecipeIngredient, RecipeParseResult
from app.services.food_resolver import FoodCandidate
from app.services.telegram_recipe_workflow import (
    ClarificationRequest,
    TelegramRecipeWorkflowResult,
    TelegramRecipeWorkflowStatus,
)
from app.services.telegram_ui import food_choice_button_label


def _session(
    *,
    pending_data: dict | None = None,
    resolved_food_item_ids: dict | None = None,
) -> TelegramRecipeSession:
    parsed = RecipeParseResult(
        recipe_title="Test",
        final_weight_g=Decimal("100"),
        ingredients=[
            ParsedRecipeIngredient(
                raw_name="resolved ingredient",
                mass_g=Decimal("10"),
                unit_detected="g",
            ),
            ParsedRecipeIngredient(
                raw_name="missing ingredient",
                mass_g=Decimal("20"),
                unit_detected="g",
            ),
        ],
    )
    return TelegramRecipeSession(
        telegram_user_id=100,
        chat_id=500,
        state=TelegramRecipeSessionState.UNRESOLVED,
        raw_text="title: Test\nmissing ingredient 20\nfinal 100",
        parsed_json=parsed.model_dump(mode="json"),
        resolved_food_item_ids=resolved_food_item_ids,
        pending_data=pending_data,
    )


def test_bot_command_menu_lists_core_actions() -> None:
    commands = getattr(bot_main, "BOT_COMMANDS", [])

    command_names = {command.command for command in commands}

    assert {
        "start",
        "help",
        "login",
        "new_recipe",
        "recipes",
        "foods",
        "cancel",
    }.issubset(command_names)


def test_help_text_explains_commands_and_recovery_buttons() -> None:
    help_text = getattr(bot_main, "HELP_TEXT", "")

    assert "/new_recipe" in help_text
    assert "/login" in help_text
    assert "Try another name" in help_text
    assert "Search external sources" in help_text
    assert "Upload nutrition label" in help_text
    assert "Enter nutrition manually" in help_text
    assert "350 / 12 / 8 / 55" in help_text
    assert "kcal / protein / fat / carbs" in help_text
    assert "Edit as next version" in help_text


def test_home_menu_is_persistent_and_role_aware() -> None:
    member_menu = bot_main.build_home_menu(can_create=True)
    readonly_menu = bot_main.build_home_menu(can_create=False)

    member_labels = {button.text for row in member_menu.keyboard for button in row}
    readonly_labels = {button.text for row in readonly_menu.keyboard for button in row}

    assert member_menu.is_persistent is True
    assert member_menu.resize_keyboard is True
    assert bot_main.HOME_CREATE_RECIPE in member_labels
    assert bot_main.HOME_CREATE_RECIPE not in readonly_labels
    assert {
        bot_main.HOME_RECENT_RECIPES,
        bot_main.HOME_OPEN_WEB,
        bot_main.HOME_FOODS,
        bot_main.HOME_HELP,
    }.issubset(readonly_labels)


def test_output_only_destination_chat_matches_configured_numeric_chat_id() -> None:
    helper = getattr(bot_main, "is_output_only_destination_chat", None)
    if helper is None:
        pytest.fail("bot_main.is_output_only_destination_chat is missing")

    assert helper(-970647443, "-970647443") is True
    assert helper(-970647443, " -970647443 ") is True
    assert helper(53708134, "-970647443") is False
    assert helper(-970647443, None) is False
    assert helper(-970647443, "@recipe_channel") is False


def test_unresolved_result_from_session_prefers_pending_raw_name() -> None:
    helper = getattr(bot_main, "unresolved_result_from_session", None)
    if helper is None:
        pytest.fail("bot_main.unresolved_result_from_session is missing")
    session = _session(
        pending_data={"pending_ingredient_index": 1, "pending_raw_name": "missing ingredient"}
    )

    result = helper(session)

    assert result is not None
    assert result.status == TelegramRecipeWorkflowStatus.UNRESOLVED
    assert result.unresolved_ingredients == ["missing ingredient"]
    assert result.session is session


def test_unresolved_result_from_session_falls_back_to_first_unresolved_ingredient() -> None:
    helper = getattr(bot_main, "unresolved_result_from_session", None)
    if helper is None:
        pytest.fail("bot_main.unresolved_result_from_session is missing")
    session = _session(resolved_food_item_ids={"0": "food-id"})

    result = helper(session)

    assert result is not None
    assert result.unresolved_ingredients == ["missing ingredient"]


def test_unresolved_prompt_names_the_ingredient() -> None:
    result_helper = getattr(bot_main, "unresolved_result_from_session", None)
    prompt_helper = getattr(bot_main, "unresolved_prompt_text", None)
    if result_helper is None or prompt_helper is None:
        pytest.fail("unresolved prompt helpers are missing")
    session = _session(resolved_food_item_ids={"0": "food-id"})
    result = result_helper(session)
    assert result is not None

    prompt = prompt_helper(result)

    assert "missing ingredient" in prompt
    assert "Choose one option below" in prompt


def test_clarification_keyboard_is_compact_and_opens_recovery_menu() -> None:
    helper = getattr(bot_main, "build_clarification_keyboard", None)
    if helper is None:
        pytest.fail("bot_main.build_clarification_keyboard is missing")
    session = _session()
    session.id = uuid.uuid4()
    result = TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.NEEDS_CLARIFICATION,
        session=session,
        clarification=ClarificationRequest(
            ingredient_index=1,
            raw_name="seasoning",
            candidates=[
                FoodCandidate(
                    food_item_id="food-1",
                    canonical_name="generic seasoning",
                    emoji="🧂",
                    kcal_per_100g=Decimal("119.6"),
                    protein_per_100g=Decimal("23.04"),
                ),
            ],
        ),
    )

    keyboard = helper(result, web_url=lambda path: f"http://test{path}")
    buttons = [button for row in keyboard.inline_keyboard for button in row]

    assert len(keyboard.inline_keyboard) == 3
    assert any(
        button.text == "🧂 generic seasoning · 120 kcal · P 23.0 g"
        and button.callback_data == f"recipe:pick:{session.id}:1:0"
        for button in buttons
    )
    assert not any(button.text in {"Previous", "Next"} for button in buttons)
    assert any(
        "Other options" in button.text
        and button.callback_data == f"recipe:match:recovery:{session.id}"
        for button in buttons
    )
    assert any(
        button.text == "❌ Cancel" and button.callback_data == f"recipe:cancel:{session.id}"
        for button in buttons
    )


def test_clarification_keyboard_pages_ingredient_matches_both_directions() -> None:
    session = _session(
        pending_data={
            "local_candidate_ids": [f"food-{index}" for index in range(7)],
            "local_candidate_page": 1,
        }
    )
    session.id = uuid.uuid4()
    result = TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH,
        session=session,
        clarification=ClarificationRequest(
            ingredient_index=1,
            raw_name="seasoning",
            candidates=[
                FoodCandidate(
                    food_item_id=f"food-{index}",
                    canonical_name=f"seasoning {index}",
                )
                for index in range(3, 6)
            ],
        ),
    )

    keyboard = bot_main.build_clarification_keyboard(
        result, web_url=lambda path: f"http://test{path}"
    )
    buttons = [button for row in keyboard.inline_keyboard for button in row]

    assert any(
        button.text == "Previous"
        and button.callback_data == f"recipe:match:page:{session.id}:0"
        for button in buttons
    )
    assert any(
        button.text == "Next"
        and button.callback_data == f"recipe:match:page:{session.id}:2"
        for button in buttons
    )


def test_food_choice_button_truncates_only_name_and_preserves_nutrition() -> None:
    label = food_choice_button_label(
        "An exceptionally long food candidate name that cannot fit in a Telegram button",
        emoji="🥩",
        kcal_per_100g=Decimal("119.6"),
        protein_per_100g=Decimal("23.04"),
    )

    assert len(label) <= 64
    assert label.startswith("🥩 An exceptionally")
    assert "… · 120 kcal · P 23.0 g" in label


def test_callback_error_text_is_safe_for_telegram_alerts() -> None:
    message = bot_main.callback_error_text(ValueError("validation failed " * 100))

    assert len(message) <= bot_main.CALLBACK_ALERT_TEXT_LIMIT
    assert message.endswith("…")


@pytest.mark.asyncio
async def test_confirmation_delivery_replaces_the_visible_draft_card() -> None:
    class FakeMessage:
        def __init__(self) -> None:
            self.edits = []

        async def edit_text(self, text, *, reply_markup=None):
            self.edits.append((text, reply_markup))
            return self

        async def answer(self, text, *, reply_markup=None):
            raise AssertionError("Confirmation should edit the current card")

    message = FakeMessage()
    markup = bot_main.build_confirmed_keyboard(
        uuid.uuid4(), web_url=lambda path: f"http://test{path}"
    )

    delivered = await bot_main.deliver_workflow_message(
        message,
        "Confirmed locally.",
        reply_markup=markup,
        replace_current=True,
    )

    assert delivered is message
    assert message.edits == [("Confirmed locally.", markup)]


@pytest.mark.asyncio
async def test_follow_up_input_moves_workspace_below_input_before_retiring_old_card() -> None:
    events = []

    class FakeMessage:
        message_id = 123

        def __init__(self) -> None:
            self.chat = type("Chat", (), {"id": 500})()

        async def edit_text(self, *args, **kwargs):
            raise AssertionError("The user's follow-up message must not be edited")

        async def answer(self, text, **kwargs):
            events.append(("sent", text, kwargs))
            return type("Sent", (), {"message_id": 777})()

    class FakeBot:
        def __init__(self) -> None:
            self.deletes = []

        async def edit_message_text(self, **kwargs):
            raise AssertionError("An older workspace must not be edited above the input")

        async def delete_message(self, **kwargs):
            self.deletes.append(kwargs)
            events.append(("deleted", kwargs["message_id"]))

    async def track_before_retire(sent) -> None:
        events.append(("tracked", sent.message_id))

    recipe_session = _session()
    recipe_session.chat_id = 500
    recipe_session.active_message_id = 99
    bot = FakeBot()

    delivered = await bot_main.deliver_workflow_message(
        FakeMessage(),
        "Updated card",
        reply_markup=None,
        replace_current=True,
        bot=bot,
        recipe_session=recipe_session,
        parse_mode="HTML",
        before_retire=track_before_retire,
    )

    assert delivered.message_id == 777
    assert bot.deletes == [{"chat_id": 500, "message_id": 99}]
    assert events == [
        (
            "sent",
            "Updated card",
            {"reply_markup": None, "parse_mode": "HTML"},
        ),
        ("tracked", 777),
        ("deleted", 99),
    ]


@pytest.mark.asyncio
async def test_newer_loading_card_is_edited_in_place() -> None:
    class FakeMessage:
        message_id = 123

        def __init__(self) -> None:
            self.chat = type("Chat", (), {"id": 500})()
            self.answers = []

        async def edit_text(self, *args, **kwargs):
            raise AssertionError("The user's follow-up message must not be edited")

        async def answer(self, text, **kwargs):
            raise AssertionError("A loading card below the input should be edited in place")

    class FakeBot:
        def __init__(self) -> None:
            self.edits = []

        async def edit_message_text(self, **kwargs):
            self.edits.append(kwargs)
            return True

    recipe_session = _session()
    recipe_session.chat_id = 500
    recipe_session.active_message_id = 200
    message = FakeMessage()
    bot = FakeBot()

    delivered = await bot_main.deliver_workflow_message(
        message,
        "Replacement card",
        reply_markup=None,
        replace_current=True,
        bot=bot,
        recipe_session=recipe_session,
    )

    assert delivered.message_id == 200
    assert bot.edits == [
        {
            "chat_id": 500,
            "message_id": 200,
            "text": "Replacement card",
            "reply_markup": None,
        }
    ]


@pytest.mark.asyncio
async def test_retiring_old_workspace_deactivates_keyboard_when_delete_fails() -> None:
    class FakeBot:
        def __init__(self) -> None:
            self.deactivations = []

        async def delete_message(self, **kwargs):
            raise TelegramBadRequest(method=None, message="message can't be deleted")

        async def edit_message_reply_markup(self, **kwargs):
            self.deactivations.append(kwargs)

    bot = FakeBot()

    await bot_main.retire_workflow_message(bot, chat_id=500, message_id=99)

    assert bot.deactivations == [
        {"chat_id": 500, "message_id": 99, "reply_markup": None}
    ]


def test_confirmed_keyboard_contains_emoji_actions() -> None:
    helper = getattr(bot_main, "build_confirmed_keyboard", None)
    if helper is None:
        pytest.fail("bot_main.build_confirmed_keyboard is missing")
    version_id = uuid.uuid4()

    keyboard = helper(version_id, web_url=lambda path: f"http://test{path}")
    buttons = [button for row in keyboard.inline_keyboard for button in row]

    assert any(
        "Post to channel" in button.text
        and button.callback_data == f"recipe:post:{version_id}"
        for button in buttons
    )
    assert {
        f"fs:a:{version_id}:b",
        f"fs:a:{version_id}:l",
        f"fs:a:{version_id}:d",
    }.issubset({button.callback_data for button in buttons})
    assert not any(
        button.callback_data == f"recipe:fatsecret:{version_id}" for button in buttons
    )
    assert any(
        "Open in Web" in button.text
        and button.url == f"http://test/versions/{version_id}"
        for button in buttons
    )


def test_recent_recipes_use_compact_selection_buttons() -> None:
    version_id = uuid.uuid4()
    long_title = (
        "An unusually long chicken recipe title that needs truncating inside the compact "
        "Telegram recipe list presentation"
    )
    version = RecipeVersion(
        id=version_id,
        recipe_family_id=uuid.uuid4(),
        version_number=3,
        title=long_title,
        final_weight_g=Decimal("500"),
        total_kcal=Decimal("600"),
        total_protein_g=Decimal("115"),
        total_fat_g=Decimal("13"),
        total_carbs_g=Decimal("0"),
        total_fiber_g=Decimal("0"),
        kcal_per_100g=Decimal("119.6"),
        protein_per_100g=Decimal("23.04"),
        fat_per_100g=Decimal("2.6"),
        carbs_per_100g=Decimal("0"),
        fiber_per_100g=Decimal("0"),
        status=RecipeVersionStatus.CONFIRMED,
    )

    text, keyboard = bot_main.build_recent_recipes_presentation(
        [version],
        open_all_url="http://test/recipes?a=1&b=2",
    )

    assert "<b>Recent recipes</b>" in text
    assert "<i>Nutrition per 100 g</i>" in text
    assert f"recipe:recent:{version_id}" not in text
    assert long_title not in text
    assert "…</b>" in text
    assert "120 kcal · P 23.0 g · F 2.6 g · C 0.0 g" in text
    assert '<a href="http://test/recipes?a=1&amp;b=2">Open all recipes →</a>' in text
    assert keyboard is not None
    assert keyboard.inline_keyboard[0][0].callback_data == f"recipe:recent:{version_id}"


def test_recent_recipes_escape_dynamic_html() -> None:
    version_id = uuid.uuid4()
    family_id = uuid.uuid4()
    version = RecipeVersion(
        id=version_id,
        recipe_family_id=family_id,
        version_number=1,
        title="Fish & chips <family>",
        final_weight_g=Decimal("500"),
        total_kcal=Decimal("500"),
        total_protein_g=Decimal("50"),
        total_fat_g=Decimal("20"),
        total_carbs_g=Decimal("30"),
        total_fiber_g=Decimal("0"),
        kcal_per_100g=Decimal("100"),
        protein_per_100g=Decimal("10"),
        fat_per_100g=Decimal("4"),
        carbs_per_100g=Decimal("6"),
        fiber_per_100g=Decimal("0"),
        status=RecipeVersionStatus.CONFIRMED,
    )

    text, _ = bot_main.build_recent_recipes_presentation(
        [version],
        open_all_url="http://test/recipes",
        organization_by_family={
            family_id: (
                ["family <favourite>", "weeknight", "third"],
                ["Dinner & tea", "Quick", "Batch cook"],
            )
        },
    )

    assert "Fish &amp; chips &lt;family&gt;" in text
    assert "Fish & chips <family>" not in text
    assert "Dinner &amp; tea" in text
    assert "family &lt;favourite&gt;" in text
    assert "+2 more" in text
    assert "third" not in text


def test_edit_action_only_appears_on_selected_recipe_keyboard() -> None:
    version_id = uuid.uuid4()
    generic = bot_main.build_confirmed_keyboard(
        version_id, web_url=lambda path: f"http://test{path}"
    )
    selected = bot_main.build_selected_recipe_keyboard(
        version_id,
        web_url=lambda path: f"http://test{path}",
        can_edit=True,
    )
    readonly = bot_main.build_selected_recipe_keyboard(
        version_id,
        web_url=lambda path: f"http://test{path}",
        can_edit=False,
    )

    def callbacks(keyboard):
        return {
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
            if button.callback_data
        }

    edit_callback = f"recipe:ve:start:{version_id}"
    assert edit_callback not in callbacks(generic)
    assert edit_callback in callbacks(selected)
    assert edit_callback not in callbacks(readonly)
    assert f"recipe:post:{version_id}" not in callbacks(readonly)
    assert not any(
        callback and callback.startswith(f"fs:a:{version_id}:")
        for callback in callbacks(readonly)
    )


def test_version_editor_keyboard_exposes_planned_actions_with_safe_callbacks() -> None:
    session = _session(pending_data={"editor_mode": "menu"})
    session.id = uuid.uuid4()
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=2,
        parent_version_id=uuid.uuid4(),
        title="Chicken",
        final_weight_g=Decimal("430"),
        ingredients=[
            RecipeIngredient(
                raw_text="chicken breast",
                resolved_name="chicken breast",
                mass_g=Decimal("500"),
                sort_order=0,
            )
        ],
    )
    result = TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.VERSION_EDITOR,
        session=session,
        version=version,
        source_version_number=1,
    )

    keyboard = bot_main.build_version_editor_keyboard(
        result, web_url=lambda path: f"http://test{path}"
    )
    buttons = [button for row in keyboard.inline_keyboard for button in row]
    callbacks = {button.callback_data for button in buttons if button.callback_data}
    labels = {button.text for button in buttons}

    assert any("Add ingredient" in label for label in labels)
    assert "Final weight" in labels
    assert "Instructions" in labels
    assert "Use fresh description" in labels
    assert any("Review and confirm" in label for label in labels)
    assert any("Discard draft" in label for label in labels)
    assert f"recipe:ve:i:{session.id}:0" in callbacks
    assert any(
        button.url == f"http://test/versions/{version.id}?edit=1"
        for button in buttons
    )
    assert all(len(value.encode()) <= 64 for value in callbacks)


def test_version_editor_ingredient_offers_nutrition_revision_methods() -> None:
    session = _session(
        pending_data={
            "editor_mode": "ingredient",
            "editor_page": 0,
            "editor_ingredient_index": 0,
        }
    )
    session.id = uuid.uuid4()
    food = FoodItem(
        canonical_name="Fries and Wedges Seasoning",
        state=FoodState.PACKAGED,
        kcal_per_100g=Decimal("210"),
        protein_per_100g=Decimal("5"),
        fat_per_100g=Decimal("6"),
        carbs_per_100g=Decimal("7"),
        source=FoodSource.MANUAL,
        confidence=Decimal("1"),
    )
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=2,
        parent_version_id=uuid.uuid4(),
        title="Курица с картошечной приправой",
        final_weight_g=Decimal("430"),
        ingredients=[
            RecipeIngredient(
                raw_text="Fries and Wedges Seasoning",
                resolved_name="Fries and Wedges Seasoning",
                mass_g=Decimal("51"),
                sort_order=0,
                food_item=food,
            )
        ],
    )
    result = TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.VERSION_EDITOR,
        session=session,
        version=version,
        source_version_number=1,
    )

    text = bot_main.format_version_editor_text(result)
    keyboard = bot_main.build_version_editor_keyboard(
        result, web_url=lambda path: f"http://test{path}"
    )
    labels = {
        button.text for row in keyboard.inline_keyboard for button in row
    }
    callbacks = {
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    }

    assert "210 kcal" in text
    assert "P 5 g" in text
    assert "F 6 g" in text
    assert "C 7 g" in text
    assert "Change nutrition" in labels
    assert f"recipe:ve:nut:{session.id}:0" in callbacks

    session.pending_data = {
        "editor_mode": "nutrition",
        "editor_page": 0,
        "editor_ingredient_index": 0,
    }
    nutrition_keyboard = bot_main.build_version_editor_keyboard(
        result, web_url=lambda path: f"http://test{path}"
    )
    nutrition_labels = {
        button.text
        for row in nutrition_keyboard.inline_keyboard
        for button in row
    }
    nutrition_callbacks = {
        button.callback_data
        for row in nutrition_keyboard.inline_keyboard
        for button in row
        if button.callback_data
    }

    assert {"Enter values manually", "Upload new label", "Back"}.issubset(
        nutrition_labels
    )
    assert nutrition_callbacks == {
        f"recipe:nut:manual:{session.id}",
        f"recipe:nut:label:{session.id}",
        f"recipe:nut:cancel:{session.id}",
    }


def test_nutrition_revision_review_and_label_failure_controls() -> None:
    session_id = uuid.uuid4()
    pending = {
        "nutrition_revision_food_item_id": str(uuid.uuid4()),
        "nutrition_revision_original": {
            "name": "Seasoning",
            "kcal_per_100g": "300",
            "protein_per_100g": "5",
            "fat_per_100g": "4",
            "carbs_per_100g": "60",
        },
    }

    assert bot_main.nutrition_review_accept_label(pending) == (
        "Create nutrition revision"
    )
    assert bot_main.nutrition_review_accept_label({}) == "Create food"
    recovery = bot_main.build_nutrition_revision_recovery_keyboard(session_id)
    labels = {
        button.text for row in recovery.inline_keyboard for button in row
    }
    callbacks = {
        button.callback_data
        for row in recovery.inline_keyboard
        for button in row
        if button.callback_data
    }

    assert {"Retake photo", "Enter values manually", "Back"} == labels
    assert callbacks == {
        f"recipe:nut:label:{session_id}",
        f"recipe:nut:manual:{session_id}",
        f"recipe:nut:cancel:{session_id}",
    }


@pytest.mark.asyncio
async def test_nutrition_revision_callbacks_call_editor_workflow(monkeypatch) -> None:
    session_id = uuid.uuid4()
    calls = []
    recipe_session = _session(
        pending_data={
            "editor_mode": "nutrition",
            "editor_page": 0,
            "editor_ingredient_index": 0,
            "nutrition_revision_food_item_id": str(uuid.uuid4()),
            "nutrition_revision_ingredient_index": 0,
        }
    )
    recipe_session.id = session_id
    parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
    parsed.warnings.append(bot_main.VERSION_EDITOR_WARNING)
    recipe_session.parsed_json = parsed.model_dump(mode="json")
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=2,
        parent_version_id=uuid.uuid4(),
        title="Chicken",
        final_weight_g=Decimal("100"),
        kcal_per_100g=Decimal("100"),
        protein_per_100g=Decimal("10"),
        fat_per_100g=Decimal("2"),
        carbs_per_100g=Decimal("5"),
        ingredients=[
            RecipeIngredient(
                raw_text="chicken",
                resolved_name="chicken",
                mass_g=Decimal("100"),
                sort_order=0,
            )
        ],
    )

    class FakeWorkflow:
        async def start_editor_nutrition_revision(self, _session, target_id, **kwargs):
            calls.append(("start", target_id, kwargs["ingredient_index"]))
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.VERSION_EDITOR,
                session=recipe_session,
                version=version,
                source_version_number=1,
            )

        async def start_editor_nutrition_manual(self, _session, target_id, **kwargs):
            calls.append(("manual", target_id, kwargs["telegram_user_id"]))
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION,
                session=recipe_session,
                message="Send values per 100 g as kcal / protein / fat / carbs.",
            )

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

        async def get(self, *_args):
            return None

    class FakeBot:
        async def set_my_commands(self, _commands):
            return None

    class FakeMessage:
        message_id = 10
        chat = SimpleNamespace(
            id=500,
            type="private",
            username="member",
            full_name="Member",
        )

        async def edit_text(self, *_args, **_kwargs):
            return self

        async def answer(self, *_args, **_kwargs):
            return self

    class FakeCallback:
        def __init__(self, data):
            self.data = data
            self.message = FakeMessage()
            self.from_user = SimpleNamespace(id=100)
            self.answers = []

        async def answer(self, text=None, **kwargs):
            self.answers.append((text, kwargs))

    monkeypatch.setattr(bot_main, "TelegramRecipeWorkflow", lambda _settings: FakeWorkflow())
    monkeypatch.setattr(bot_main, "AsyncSessionFactory", lambda: FakeSession())
    monkeypatch.setattr(
        bot_main,
        "build_version_editor_keyboard",
        lambda *_args, **_kwargs: InlineKeyboardMarkup(inline_keyboard=[]),
    )
    dispatcher = await bot_main.build_dispatcher(
        Settings(
            secret_key="test-secret",
            allowed_telegram_user_ids_raw="100",
            app_base_url="http://testserver",
        ),
        FakeBot(),
    )
    handlers = {
        item.callback.__name__: item.callback
        for item in dispatcher.callback_query.handlers
    }

    await handlers["edit_recipe_as_next_version"](
        FakeCallback(f"recipe:ve:nut:{session_id}:0")
    )
    await handlers["choose_nutrition_revision_method"](
        FakeCallback(f"recipe:nut:manual:{session_id}")
    )

    assert calls == [("start", session_id, 0), ("manual", session_id, 100)]


@pytest.mark.asyncio
async def test_nutrition_revision_label_failure_keeps_recovery_actions(
    monkeypatch, tmp_path
) -> None:
    session_id = uuid.uuid4()
    food_id = uuid.uuid4()
    recipe_session = _session(
        pending_data={
            "editor_page": 0,
            "editor_ingredient_index": 0,
            "nutrition_revision_food_item_id": str(food_id),
            "nutrition_revision_ingredient_index": 0,
            "pending_ingredient_index": 0,
            "pending_raw_name": "seasoning",
        }
    )
    recipe_session.id = session_id
    recipe_session.state = TelegramRecipeSessionState.NEEDS_LABEL_PHOTO
    recipe_session.draft_recipe_version_id = uuid.uuid4()
    parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
    parsed.warnings.append(bot_main.VERSION_EDITOR_WARNING)
    recipe_session.parsed_json = parsed.model_dump(mode="json")

    class FailingParser:
        async def extract_nutrition_label(self, *_args, **_kwargs):
            raise GeminiRecipeParserError("temporarily unavailable")

    class FakeWorkflow:
        parser = FailingParser()

        async def active_session(self, _session, **_kwargs):
            return recipe_session

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def commit(self):
            return None

        async def get(self, *_args):
            return None

    class FakeBot:
        def __init__(self):
            self.edits = []

        async def set_my_commands(self, _commands):
            return None

        async def get_file(self, _file_id):
            return SimpleNamespace(file_path="label.jpg")

        async def download_file(self, _path, *, destination):
            destination.write(b"image")

        async def edit_message_text(self, **kwargs):
            self.edits.append(kwargs)
            return True

    class FakeMessage:
        message_id = 10
        chat = SimpleNamespace(
            id=500,
            type="private",
            username="member",
            full_name="Member",
        )
        from_user = SimpleNamespace(id=100)
        photo = [SimpleNamespace(file_id="file-1", file_unique_id="unique-1")]

        async def answer(self, *_args, **_kwargs):
            return SimpleNamespace(message_id=20)

    fake_bot = FakeBot()
    monkeypatch.setattr(bot_main, "TelegramRecipeWorkflow", lambda _settings: FakeWorkflow())
    monkeypatch.setattr(bot_main, "AsyncSessionFactory", lambda: FakeSession())
    dispatcher = await bot_main.build_dispatcher(
        Settings(
            secret_key="test-secret",
            allowed_telegram_user_ids_raw="100",
            app_base_url="http://testserver",
            upload_dir=str(tmp_path),
        ),
        fake_bot,
    )
    handler = next(
        item.callback
        for item in dispatcher.message.handlers
        if item.callback.__name__ == "label_photo"
    )

    await handler(FakeMessage())

    recovery_markup = fake_bot.edits[-1]["reply_markup"]
    labels = {
        button.text
        for row in recovery_markup.inline_keyboard
        for button in row
    }
    assert {"Retake photo", "Enter values manually", "Back"} == labels
    assert recipe_session.pending_data["nutrition_revision_food_item_id"] == str(
        food_id
    )
    assert recipe_session.draft_recipe_version_id is not None
    assert recipe_session.state == TelegramRecipeSessionState.NEEDS_LABEL_PHOTO


def test_version_editor_add_prompt_shows_name_mass_contract_and_label_next_step() -> None:
    session = _session(pending_data={"editor_mode": "add", "editor_page": 0})
    session.id = uuid.uuid4()
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=2,
        parent_version_id=uuid.uuid4(),
        title="Tomato soup",
        final_weight_g=Decimal("430"),
        ingredients=[
            RecipeIngredient(
                raw_text="tomato",
                resolved_name="tomato",
                mass_g=Decimal("500"),
                sort_order=0,
            )
        ],
    )
    result = TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.NEEDS_EDITOR_ADD,
        session=session,
        version=version,
        source_version_number=1,
    )

    text = bot_main.format_version_editor_text(result)

    assert "&lt;name&gt; &lt;mass&gt;" in text
    assert "Томатная эссенция 345 г" in text
    assert "Upload nutrition label" in text


def test_version_editor_keyboard_paginates_five_interactive_rows() -> None:
    session = _session(pending_data={"editor_mode": "menu", "editor_page": 1})
    session.id = uuid.uuid4()
    ingredients = [
        RecipeIngredient(
            raw_text=f"ingredient {index}",
            resolved_name=(
                f"An intentionally long ingredient name number {index} for truncation"
            ),
            mass_g=Decimal(str(100 + index)),
            sort_order=index,
        )
        for index in range(12)
    ]
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=2,
        parent_version_id=uuid.uuid4(),
        title="Large recipe",
        final_weight_g=Decimal("1200"),
        kcal_per_100g=Decimal("100"),
        protein_per_100g=Decimal("10"),
        fat_per_100g=Decimal("5"),
        carbs_per_100g=Decimal("8"),
        ingredients=ingredients,
    )
    result = TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.VERSION_EDITOR,
        session=session,
        version=version,
        source_version_number=1,
    )

    keyboard = bot_main.build_version_editor_keyboard(
        result, web_url=lambda path: f"http://test{path}"
    )
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    ]
    ingredient_callbacks = [
        value for value in callbacks if value.startswith("recipe:ve:i:")
    ]

    assert ingredient_callbacks == [
        f"recipe:ve:i:{session.id}:{index}" for index in range(5, 10)
    ]
    assert f"recipe:ve:p:{session.id}:0" in callbacks
    assert f"recipe:ve:p:{session.id}:1" in callbacks
    assert f"recipe:ve:p:{session.id}:2" in callbacks
    assert all(len(value.encode()) <= 64 for value in callbacks)
    text = bot_main.format_version_editor_text(result)
    assert "Ingredients 6–10 of 12" in text


@pytest.mark.parametrize(
    "mode",
    [
        "menu",
        "ingredient",
        "mass",
        "delete",
        "discard",
        "review",
        "instructions",
        "add",
        "weight",
        "fresh",
        "nutrition",
    ],
)
def test_version_editor_web_link_is_persistent_across_modes(mode: str) -> None:
    pending = {"editor_mode": mode, "editor_page": 0}
    if mode in {"ingredient", "mass", "delete", "nutrition"}:
        pending["editor_ingredient_index"] = 0
    session = _session(pending_data=pending)
    session.id = uuid.uuid4()
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=2,
        parent_version_id=uuid.uuid4(),
        title="Chicken",
        final_weight_g=Decimal("430"),
        ingredients=[
            RecipeIngredient(
                raw_text="chicken breast",
                resolved_name="chicken breast",
                mass_g=Decimal("500"),
                sort_order=0,
            ),
            RecipeIngredient(
                raw_text="olive oil",
                resolved_name="olive oil",
                mass_g=Decimal("20"),
                sort_order=1,
            ),
        ],
    )
    result = TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.VERSION_EDITOR,
        session=session,
        version=version,
        source_version_number=1,
    )

    keyboard = bot_main.build_version_editor_keyboard(
        result, web_url=lambda path: f"http://test{path}"
    )

    assert any(
        button.url == f"http://test/versions/{version.id}?edit=1"
        for row in keyboard.inline_keyboard
        for button in row
    )


def test_draft_keyboard_uses_progressive_workspace_actions() -> None:
    helper = getattr(bot_main, "build_draft_keyboard", None)
    if helper is None:
        pytest.fail("bot_main.build_draft_keyboard is missing")
    session = _session()
    session.id = uuid.uuid4()
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=1,
        title="Test",
        final_weight_g=Decimal("100"),
        total_kcal=Decimal("100"),
        total_protein_g=Decimal("10"),
        total_fat_g=Decimal("1"),
        total_carbs_g=Decimal("5"),
        total_fiber_g=Decimal("0"),
        kcal_per_100g=Decimal("100"),
        protein_per_100g=Decimal("10"),
        fat_per_100g=Decimal("1"),
        carbs_per_100g=Decimal("5"),
        fiber_per_100g=Decimal("0"),
        status=RecipeVersionStatus.DRAFT,
    )
    version.ingredients = [
        RecipeIngredient(raw_text="seasoning", resolved_name="old seasoning", mass_g=Decimal("10"))
    ]
    result = TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.DRAFT_READY,
        session=session,
        version=version,
    )

    keyboard = helper(result, web_url=lambda path: f"http://test{path}")
    buttons = [button for row in keyboard.inline_keyboard for button in row]

    callbacks = {button.callback_data for button in buttons if button.callback_data}
    assert f"recipe:confirm:{session.id}" in callbacks
    assert f"recipe:view:details:{session.id}" in callbacks
    assert f"recipe:view:ingredients:{session.id}" in callbacks
    assert f"recipe:cancel:{session.id}" in callbacks
    assert f"recipe:review:edit:{session.id}:0" not in callbacks


def test_ingredient_picker_exposes_individual_edits_and_back() -> None:
    session = _session()
    session.id = uuid.uuid4()
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=1,
        title="Test",
        final_weight_g=Decimal("100"),
        total_kcal=Decimal("100"),
        total_protein_g=Decimal("10"),
        total_fat_g=Decimal("1"),
        total_carbs_g=Decimal("5"),
        total_fiber_g=Decimal("0"),
        kcal_per_100g=Decimal("100"),
        protein_per_100g=Decimal("10"),
        fat_per_100g=Decimal("1"),
        carbs_per_100g=Decimal("5"),
        fiber_per_100g=Decimal("0"),
        status=RecipeVersionStatus.DRAFT,
    )
    version.ingredients = [
        RecipeIngredient(
            raw_text="seasoning", resolved_name="old seasoning", mass_g=Decimal("10")
        )
    ]
    result = TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.DRAFT_READY,
        session=session,
        version=version,
    )

    keyboard = bot_main.build_ingredient_picker_keyboard(result)
    callbacks = {
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    }

    assert f"recipe:review:edit:{session.id}:0" in callbacks
    assert f"recipe:view:summary:{session.id}" in callbacks

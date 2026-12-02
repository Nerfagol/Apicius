from __future__ import annotations

import asyncio
import io
import logging
import signal
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from decimal import ROUND_HALF_UP, Decimal
from html import escape
from pathlib import Path
from urllib.parse import urlencode, urlparse

from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import Settings, get_settings
from app.db import AsyncSessionFactory
from app.integrations.fatsecret.client import FatSecretClientError
from app.integrations.gemini.client import GeminiRecipeParserError
from app.models.food_reviews import (
    FoodReviewProposal,
    FoodReviewProposalStatus,
    FoodReviewRun,
    FoodReviewRunStatus,
)
from app.models.foods import FoodItem
from app.models.recipes import RecipeFamily, RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.models.telegram import (
    TelegramJobStatus,
    TelegramRecipeSession,
    TelegramRecipeSessionState,
)
from app.models.users import User, UserRole
from app.observability import configure_timing_logging, timed, timed_stage
from app.schemas.llm import NutritionLabelExtractResult, RecipeParseResult
from app.services.auth_service import AuthService, AuthSettings, LoginNotAllowed
from app.services.external_foods import ExternalFoodCandidate
from app.services.fatsecret_diary import FATSECRET_DIARY_MEALS, FatSecretDiaryService
from app.services.fatsecret_exporter import (
    FatSecretExportResult,
    fatsecret_diary_url,
)
from app.services.food_integrity import FoodIntegrityService
from app.services.food_review import FoodReviewService
from app.services.label_ocr_service import LabelOcrService
from app.services.manual_nutrition import ManualNutritionInput
from app.services.telegram_external_food_messages import (
    CREATE_LOCAL_FOOD_LABEL,
    NEXT_EXTERNAL_FOOD_LABEL,
    SKIP_EXTERNAL_FOOD_LABEL,
)
from app.services.telegram_inbox import TelegramInboxMiddleware
from app.services.telegram_jobs import TelegramJobWorker, enqueue_channel_publish
from app.services.telegram_label_messages import (
    ADD_IN_WEB_LABEL,
    CREATE_FOOD_LABEL,
    RETAKE_LABEL_PHOTO_LABEL,
    build_label_review,
    label_photo_upload_prompt,
)
from app.services.telegram_messages import format_recipe_version_message
from app.services.telegram_publisher import TelegramChannelNotConfigured
from app.services.telegram_recipe_workflow import (
    LOCAL_MATCH_PAGE_SIZE,
    VERSION_EDITOR_WARNING,
    TelegramRecipeWorkflow,
    TelegramRecipeWorkflowResult,
    TelegramRecipeWorkflowStatus,
)
from app.services.telegram_timing import TelegramRequestTimingMiddleware
from app.services.telegram_ui import (
    EMOJI_ALIAS,
    EMOJI_CANCEL,
    EMOJI_CONFIRM,
    EMOJI_EDIT,
    EMOJI_EXTERNAL,
    EMOJI_NEXT,
    EMOJI_PHOTO,
    EMOJI_POST,
    EMOJI_SEARCH,
    EMOJI_SKIP,
    EMOJI_WEB,
    build_fatsecret_meal_rows,
    button_label,
    food_choice_button_label,
)
from app.services.telegram_version_editor_ui import (
    build_version_editor_keyboard,
    editor_statuses,
    format_version_editor_text,
)
from app.services.telegram_worker_lease import telegram_worker_lease
from app.services.telegram_workspace import (
    TelegramWorkspacePresentation,
    cancelled_workspace_text,
    fit_workspace_html,
    format_external_food_workspace,
    format_label_nutrition_revision_workspace,
    format_label_workspace,
    format_manual_nutrition_workspace,
    format_nutrition_revision_workspace,
    format_recipe_workspace,
    html_text,
    loading_workspace_text,
    skipped_synonyms_from_warnings,
    workspace_prompt,
)

MANUAL_NUTRITION_LABEL = "Enter nutrition manually"
RETRY_MANUAL_NUTRITION_LABEL = "Enter again"
CALLBACK_ALERT_TEXT_LIMIT = 180


def nutrition_review_accept_label(
    pending: dict, *, default: str = CREATE_FOOD_LABEL
) -> str:
    return (
        "Create nutrition revision"
        if pending.get("nutrition_revision_food_item_id")
        else default
    )


def build_nutrition_revision_recovery_keyboard(
    session_id: uuid.UUID,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Retake photo",
                    callback_data=f"recipe:nut:label:{session_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Enter values manually",
                    callback_data=f"recipe:nut:manual:{session_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Back",
                    callback_data=f"recipe:nut:cancel:{session_id}",
                )
            ],
        ]
    )
RECENT_RECIPE_STATUSES = {
    RecipeVersionStatus.CONFIRMED,
    RecipeVersionStatus.POSTED,
    RecipeVersionStatus.FATSECRET_CREATED,
}
HOME_CREATE_RECIPE = "Create recipe"
HOME_RECENT_RECIPES = "Recent recipes"
HOME_OPEN_WEB = "Open recipes in web"
HOME_FOODS = "Food database"
HOME_HELP = "Help"
EXPIRED_SESSION_TEXT = (
    "This recipe session expired after a period of inactivity. Nothing new was "
    "confirmed. Choose Create recipe to start again, or open your saved recipes."
)


def build_home_menu(*, can_create: bool = True) -> ReplyKeyboardMarkup:
    rows: list[list[KeyboardButton]] = []
    if can_create:
        rows.append([KeyboardButton(text=HOME_CREATE_RECIPE)])
    rows.extend(
        [
            [
                KeyboardButton(text=HOME_RECENT_RECIPES),
                KeyboardButton(text=HOME_OPEN_WEB),
            ],
            [KeyboardButton(text=HOME_FOODS), KeyboardButton(text=HOME_HELP)],
        ]
    )
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Choose an action or send recipe text",
    )


def callback_error_text(exc: Exception) -> str:
    message = " ".join(str(exc).split()) or "This action could not be completed."
    if len(message) <= CALLBACK_ALERT_TEXT_LIMIT:
        return message
    return f"{message[: CALLBACK_ALERT_TEXT_LIMIT - 1].rstrip()}…"


@timed("telegram.retire")
async def retire_workflow_message(bot: Bot, *, chat_id: int, message_id: int) -> None:
    """Best-effort removal of an obsolete bot workspace without blocking the flow."""
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
        return
    except Exception as delete_exc:
        try:
            await bot.edit_message_reply_markup(
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=None,
            )
        except Exception as deactivate_exc:
            logging.warning(
                "Could not retire Telegram workspace message %s: delete=%s; deactivate=%s",
                message_id,
                delete_exc,
                deactivate_exc,
            )


@timed("telegram.deliver")
async def deliver_workflow_message(
    message: Message,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None,
    replace_current: bool,
    bot: Bot | None = None,
    recipe_session: TelegramRecipeSession | None = None,
    parse_mode: str | None = None,
    before_retire: Callable[[Message], Awaitable[None]] | None = None,
) -> Message:
    kwargs = {"reply_markup": reply_markup}
    if parse_mode is not None:
        kwargs["parse_mode"] = parse_mode
    target_message_id: int | None = None
    if replace_current:
        target_message_id = (
            recipe_session.active_message_id
            if recipe_session is not None
            else getattr(message, "message_id", 0)
        )
        incoming_message_id = getattr(message, "message_id", None)
        should_move_below_input = bool(
            bot is not None
            and recipe_session is not None
            and target_message_id is not None
            and incoming_message_id is not None
            and target_message_id < incoming_message_id
        )
        if should_move_below_input:
            sent = await message.answer(text, **kwargs)
            if before_retire is not None:
                await before_retire(sent)
            await retire_workflow_message(
                bot,
                chat_id=recipe_session.chat_id,
                message_id=target_message_id,
            )
            return sent
        if target_message_id is not None:
            try:
                if bot is not None and target_message_id != getattr(
                    message, "message_id", None
                ):
                    edited = await bot.edit_message_text(
                        chat_id=recipe_session.chat_id if recipe_session else message.chat.id,
                        message_id=target_message_id,
                        text=text,
                        **kwargs,
                    )
                    if isinstance(edited, Message):
                        return edited
                    return type(
                        "DeliveredWorkflowMessage",
                        (),
                        {"message_id": target_message_id},
                    )()
                return await message.edit_text(text, **kwargs)
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).casefold():
                    return type(
                        "DeliveredWorkflowMessage",
                        (),
                        {"message_id": target_message_id},
                    )()
    sent = await message.answer(text, **kwargs)
    if (
        replace_current
        and bot is not None
        and recipe_session is not None
        and target_message_id is not None
        and target_message_id != sent.message_id
    ):
        if before_retire is not None:
            await before_retire(sent)
        await retire_workflow_message(
            bot,
            chat_id=recipe_session.chat_id,
            message_id=target_message_id,
        )
    return sent


def build_recent_recipes_presentation(
    versions: list[RecipeVersion],
    *,
    open_all_url: str,
    organization_by_family: dict[uuid.UUID, tuple[list[str], list[str]]] | None = None,
) -> tuple[str, InlineKeyboardMarkup | None]:
    lines = ["<b>Recent recipes</b>", "<i>Nutrition per 100 g</i>"]
    for index, version in enumerate(versions, start=1):
        kcal = int(version.kcal_per_100g.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        protein = version.protein_per_100g.quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP
        )
        fat = version.fat_per_100g.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        carbs = version.carbs_per_100g.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        title = version.title
        display_title = title if len(title) <= 80 else f"{title[:79].rstrip()}…"
        tags, planning_labels = (organization_by_family or {}).get(
            version.recipe_family_id, ([], [])
        )
        compact_values = [*planning_labels[:2], *tags[:2]]
        hidden_count = max(0, len(planning_labels) - 2) + max(0, len(tags) - 2)
        metadata_line = " · ".join(escape(value) for value in compact_values)
        if hidden_count:
            metadata_line = f"{metadata_line} · +{hidden_count} more"
        lines.extend(
            [
                "",
                f"{index}. <b>{escape(display_title)}</b> · <i>v{version.version_number}</i>",
                f"   {kcal} kcal · P {protein} g · F {fat} g · C {carbs} g",
            ]
        )
        if metadata_line:
            lines.append(f"   🏷 {metadata_line}")
    if not versions:
        lines.extend(["", "No confirmed recipes yet."])
    lines.extend(
        [
            "",
            f'<a href="{escape(open_all_url, quote=True)}">Open all recipes →</a>',
        ]
    )
    rows = [
        [
            InlineKeyboardButton(
                text=(
                    f"{index}. {version.title[:43].rstrip()}"
                    f"{'…' if len(version.title) > 43 else ''} · v{version.version_number}"
                ),
                callback_data=f"recipe:recent:{version.id}",
            )
        ]
        for index, version in enumerate(versions, start=1)
    ]
    return (
        "\n".join(lines),
        InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
    )


def recipe_session_id_from_callback(data: str | None) -> uuid.UUID | None:
    if not data or not data.startswith("recipe:"):
        return None
    for value in data.split(":")[2:]:
        try:
            return uuid.UUID(value)
        except ValueError:
            continue
    return None


class CurrentRecipeCallbackMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if not isinstance(event, CallbackQuery):
            return await handler(event, data)
        session_id = recipe_session_id_from_callback(event.data)
        if session_id is None:
            return await handler(event, data)
        async with AsyncSessionFactory() as session:
            recipe_session = await session.get(TelegramRecipeSession, session_id)
        if recipe_session is None:
            return await handler(event, data)
        current_message_id = event.message.message_id if event.message else None
        read_only_view = bool(event.data and event.data.startswith("recipe:view:"))
        if recipe_session.state == TelegramRecipeSessionState.EXPIRED:
            async with AsyncSessionFactory() as session:
                user = (
                    await session.execute(
                        select(User).where(
                            User.telegram_user_id == event.from_user.id,
                            User.is_active.is_(True),
                        )
                    )
                ).scalar_one_or_none()
            can_create = user is None or user.role != UserRole.READONLY
            await event.answer(
                "This recipe session expired. Use the home menu to continue.",
                show_alert=True,
            )
            if event.message is not None:
                await event.message.answer(
                    EXPIRED_SESSION_TEXT,
                    reply_markup=build_home_menu(can_create=can_create),
                )
            return None
        if recipe_session.state in {
            TelegramRecipeSessionState.CONFIRMED,
            TelegramRecipeSessionState.CANCELLED,
            TelegramRecipeSessionState.ERROR,
            TelegramRecipeSessionState.SUPERSEDED,
        } and not (
            read_only_view
            and recipe_session.state == TelegramRecipeSessionState.CONFIRMED
        ) or (
            recipe_session.active_message_id is not None
            and recipe_session.active_message_id != current_message_id
        ):
            await event.answer("This action is no longer current.", show_alert=True)
            return None
        return await handler(event, data)


class TelegramAccessMiddleware(BaseMiddleware):
    """Apply private-chat, allowlist, active-user, and role policy before handlers."""

    READONLY_COMMANDS = {"start", "help", "login", "foods", "recipes"}
    READONLY_CALLBACK_PREFIXES = ("recipe:recent:", "recipe:view:")
    PRIVATE_CALLBACK_PREFIXES = (
        "foodreview:",
        "recipe:match:",
        "recipe:pick:",
        "recipe:review:",
        "recipe:suggest:",
        "recipe:external:",
        "recipe:manual:",
        "recipe:nut:",
        "recipe:alias:",
        "recipe:label:",
        "recipe:confirm:",
        "recipe:cancel:",
        "recipe:new:",
        "recipe:ve:",
    )

    def __init__(self, settings: Settings, session_factory=AsyncSessionFactory) -> None:
        self.settings = settings
        self.session_factory = session_factory

    async def __call__(self, handler, event, data):
        if isinstance(event, Message):
            if is_output_only_destination_chat(
                event.chat.id, self.settings.telegram_private_channel_id
            ):
                return None
            if event.chat.type != ChatType.PRIVATE:
                await event.answer(
                    "Open a private chat with this bot and send the command again."
                )
                return None
            telegram_user = event.from_user
            if telegram_user is None:
                return None
            user = await self._authorized_user(telegram_user.id)
            if user is False:
                await event.answer("This Telegram account is not allowed to use the app.")
                return None
            if isinstance(user, User) and user.role == UserRole.READONLY:
                command = self._message_command(event)
                if command not in self.READONLY_COMMANDS:
                    await event.answer(
                        "Your readonly account can browse recipes and foods but cannot change them."
                    )
                    return None
            return await handler(event, data)

        if isinstance(event, CallbackQuery):
            callback_data = event.data or ""
            if (
                event.message is not None
                and event.message.chat.type != ChatType.PRIVATE
                and callback_data.startswith(self.PRIVATE_CALLBACK_PREFIXES)
            ):
                await event.answer(
                    "Open a private chat with this bot and try again.", show_alert=True
                )
                return None
            user = await self._authorized_user(event.from_user.id)
            if user is False:
                await event.answer("Not allowed", show_alert=True)
                return None
            if (
                isinstance(user, User)
                and user.role == UserRole.READONLY
                and not callback_data.startswith(self.READONLY_CALLBACK_PREFIXES)
            ):
                await event.answer(
                    "Readonly accounts cannot perform this action.", show_alert=True
                )
                return None
        return await handler(event, data)

    async def _authorized_user(self, telegram_user_id: int) -> User | bool | None:
        if telegram_user_id not in self.settings.allowed_telegram_user_ids:
            return False
        async with self.session_factory() as session:
            user = (
                await session.execute(
                    select(User).where(User.telegram_user_id == telegram_user_id)
                )
            ).scalar_one_or_none()
        if user is not None and not user.is_active:
            return False
        return user

    @staticmethod
    def _message_command(message: Message) -> str | None:
        text = (message.text or "").strip()
        menu_actions = {
            HOME_CREATE_RECIPE.casefold(): "new_recipe",
            HOME_RECENT_RECIPES.casefold(): "recipes",
            HOME_OPEN_WEB.casefold(): "recipes",
            HOME_FOODS.casefold(): "foods",
            HOME_HELP.casefold(): "help",
        }
        if text.casefold() in menu_actions:
            return menu_actions[text.casefold()]
        if not text.startswith("/"):
            return None
        return text[1:].split(maxsplit=1)[0].split("@", maxsplit=1)[0].casefold()


BOT_COMMANDS = [
    BotCommand(command="start", description="Show bot status"),
    BotCommand(command="help", description="Show commands and recipe format"),
    BotCommand(command="login", description="Get a web login code"),
    BotCommand(command="new_recipe", description="Start recipe entry"),
    BotCommand(command="recipes", description="List recent recipes"),
    BotCommand(command="foods", description="Open the food database"),
    BotCommand(command="cancel", description="Cancel the active recipe flow"),
    BotCommand(command="resume", description="Resume the active recipe flow"),
    BotCommand(command="food_review", description="Open the monthly food review"),
    BotCommand(command="food_review_done", description="End food review discussion"),
]

START_TEXT = (
    "Family KBJU bot is running.\n"
    "Use the home menu below for the main actions.\n"
    "Create recipe starts a grams-only recipe flow, and Open recipes in web opens "
    "the full catalogue."
)

HELP_TEXT = (
    "Use the persistent home menu for Create recipe, recent recipes, the web "
    "catalogue, and foods.\n\n"
    "Commands:\n"
    "/login - get a one-time web UI login code\n"
    "/new_recipe - start recipe entry\n"
    "/recipes - list recent recipes\n"
    "/foods - open the food database\n"
    "/cancel - cancel the active recipe flow\n"
    "/resume - resume the active recipe flow\n"
    "/food_review - review monthly food integrity suggestions (admins)\n"
    "/food_review_done - end a food review discussion\n"
    "/help - show this message\n\n"
    "To create a new version of a saved recipe, use /recipes, select the recipe, "
    "then choose Edit as next version.\n\n"
    "Recipe format example:\n"
    "title: Chicken with oil\n"
    "chicken breast 500\n"
    "olive oil 20\n"
    "final 430\n\n"
    "Use grams only. If I cannot match an ingredient, use the buttons under the bot "
    "message: Try another name, Search external sources, Upload nutrition label, "
    "Enter nutrition manually, Add in Web, or Cancel.\n\n"
    "Manual nutrition format per 100 g is kcal / protein / fat / carbs, for example "
    "350 / 12 / 8 / 55."
)


def unresolved_ingredient_index_from_session(
    recipe_session: TelegramRecipeSession, parsed: RecipeParseResult | None = None
) -> int | None:
    if recipe_session.parsed_json is None:
        return None
    parsed = parsed or RecipeParseResult.model_validate(recipe_session.parsed_json)
    pending = recipe_session.pending_data or {}
    pending_index = pending.get("pending_ingredient_index")
    if pending_index is not None:
        try:
            index = int(pending_index)
        except (TypeError, ValueError):
            index = -1
        if 0 <= index < len(parsed.ingredients):
            return index

    pending_raw_name = pending.get("pending_raw_name")
    if pending_raw_name:
        for index, ingredient in enumerate(parsed.ingredients):
            if ingredient.raw_name == pending_raw_name:
                return index

    resolved_indexes = set((recipe_session.resolved_food_item_ids or {}).keys())
    for index, _ingredient in enumerate(parsed.ingredients):
        if str(index) not in resolved_indexes:
            return index
    return 0 if parsed.ingredients else None


def unresolved_result_from_session(
    recipe_session: TelegramRecipeSession,
) -> TelegramRecipeWorkflowResult | None:
    if recipe_session.parsed_json is None:
        return None
    parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
    ingredient_index = unresolved_ingredient_index_from_session(recipe_session, parsed)
    if ingredient_index is None:
        return None
    pending = recipe_session.pending_data or {}
    raw_name = pending.get("pending_raw_name") or parsed.ingredients[ingredient_index].raw_name
    return TelegramRecipeWorkflowResult(
        status=TelegramRecipeWorkflowStatus.UNRESOLVED,
        session=recipe_session,
        unresolved_ingredients=[raw_name],
    )


def unresolved_prompt_text(result: TelegramRecipeWorkflowResult) -> str:
    raw_name = result.unresolved_ingredients[0] if result.unresolved_ingredients else "unknown"
    return f"I still need to resolve ingredient: {raw_name}.\nChoose one option below:"


def is_output_only_destination_chat(
    chat_id: int, configured_destination_chat_id: str | None
) -> bool:
    if not configured_destination_chat_id:
        return False
    destination = configured_destination_chat_id.strip()
    if not destination or destination.startswith("@"):
        return False
    return str(chat_id) == destination


def _food_recovery_rows(
    result: TelegramRecipeWorkflowResult,
    *,
    ingredient_index: int,
    web_url,
) -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton(
                text=button_label("Try another name", EMOJI_EDIT),
                callback_data=f"recipe:match:retry:{result.session.id}:{ingredient_index}",
            ),
            InlineKeyboardButton(
                text=button_label("Search external sources", EMOJI_EXTERNAL),
                callback_data=f"recipe:external:start:{result.session.id}:{ingredient_index}",
            ),
        ],
        [
            InlineKeyboardButton(
                text=button_label("Upload nutrition label", EMOJI_PHOTO),
                callback_data=f"recipe:label:start:{result.session.id}:{ingredient_index}",
            ),
            InlineKeyboardButton(
                text=button_label(MANUAL_NUTRITION_LABEL, EMOJI_EDIT),
                callback_data=f"recipe:manual:start:{result.session.id}:{ingredient_index}",
            ),
        ],
        [
            InlineKeyboardButton(
                text=button_label("Resolve in Web", EMOJI_WEB),
                url=web_url(
                    f"/telegram/sessions/{result.session.id}/ingredients/"
                    f"{ingredient_index}/resolve"
                ),
            ),
            InlineKeyboardButton(
                text=button_label("Back", EMOJI_SKIP),
                callback_data=f"recipe:match:back:{result.session.id}",
            ),
        ],
        [
            InlineKeyboardButton(
                text=button_label("Cancel", EMOJI_CANCEL),
                callback_data=f"recipe:cancel:{result.session.id}",
            )
        ],
    ]


def build_clarification_keyboard(
    result: TelegramRecipeWorkflowResult, *, web_url
) -> InlineKeyboardMarkup:
    clarification = result.clarification
    assert clarification is not None
    pending = result.session.pending_data or {}
    candidate_count = len(pending.get("local_candidate_ids") or clarification.candidates)
    current_page = int(pending.get("local_candidate_page", 0))
    page_count = max(
        1,
        (candidate_count + LOCAL_MATCH_PAGE_SIZE - 1) // LOCAL_MATCH_PAGE_SIZE,
    )
    rows = []
    for index, candidate in enumerate(clarification.candidates[:3]):
        rows.append(
            [
                InlineKeyboardButton(
                    text=food_choice_button_label(
                        candidate.canonical_name,
                        emoji=candidate.emoji,
                        kcal_per_100g=candidate.kcal_per_100g,
                        protein_per_100g=candidate.protein_per_100g,
                    ),
                    callback_data=(
                        f"recipe:pick:{result.session.id}:"
                        f"{clarification.ingredient_index}:{index}"
                    ),
                )
            ]
        )
    navigation = []
    if current_page > 0:
        navigation.append(
            InlineKeyboardButton(
                text="Previous",
                callback_data=(
                    f"recipe:match:page:{result.session.id}:{current_page - 1}"
                ),
            )
        )
    if current_page + 1 < page_count:
        navigation.append(
            InlineKeyboardButton(
                text="Next",
                callback_data=(
                    f"recipe:match:page:{result.session.id}:{current_page + 1}"
                ),
            )
        )
    if navigation:
        rows.append(navigation)
    rows.append(
        [
            InlineKeyboardButton(
                text=button_label("Other options", EMOJI_SEARCH),
                callback_data=f"recipe:match:recovery:{result.session.id}",
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=button_label("Cancel", EMOJI_CANCEL),
                callback_data=f"recipe:cancel:{result.session.id}",
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_draft_keyboard(
    result: TelegramRecipeWorkflowResult, *, web_url, detailed: bool = False
) -> InlineKeyboardMarkup:
    version = result.version
    assert version is not None
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=button_label("Confirm recipe", EMOJI_CONFIRM),
                callback_data=f"recipe:confirm:{result.session.id}",
            ),
            InlineKeyboardButton(
                text=button_label(
                    "Back to summary" if detailed else "Review details",
                    EMOJI_SEARCH,
                ),
                callback_data=(
                    f"recipe:view:{'summary' if detailed else 'details'}:"
                    f"{result.session.id}"
                ),
            ),
        ],
        [
            InlineKeyboardButton(
                text=button_label("Edit ingredients", EMOJI_EDIT),
                callback_data=f"recipe:view:ingredients:{result.session.id}",
            )
        ],
        [
            InlineKeyboardButton(
                text=button_label("Open in Web", EMOJI_WEB),
                url=web_url(f"/versions/{version.id}"),
            ),
            InlineKeyboardButton(
                text=button_label("Cancel", EMOJI_CANCEL),
                callback_data=f"recipe:cancel:{result.session.id}",
            ),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_confirmed_keyboard(
    version_id: uuid.UUID,
    *,
    web_url,
    session_id: uuid.UUID | None = None,
    detailed: bool = False,
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=button_label("Post to channel", EMOJI_POST),
                callback_data=f"recipe:post:{version_id}",
            )
        ],
        *build_fatsecret_meal_rows(version_id),
        [
            InlineKeyboardButton(
                text=button_label("Open in Web", EMOJI_WEB),
                url=web_url(f"/versions/{version_id}"),
            )
        ],
    ]
    if session_id is not None:
        rows.insert(
            len(rows) - 1,
            [
                InlineKeyboardButton(
                    text=button_label(
                        "Back to summary" if detailed else "Review details",
                        EMOJI_SEARCH,
                    ),
                    callback_data=(
                        f"recipe:view:{'summary' if detailed else 'details'}:{session_id}"
                    ),
                )
            ],
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_selected_recipe_keyboard(
    version_id: uuid.UUID,
    *,
    web_url,
    can_edit: bool,
) -> InlineKeyboardMarkup:
    if not can_edit:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=button_label("Open in Web", EMOJI_WEB),
                        url=web_url(f"/versions/{version_id}"),
                    )
                ]
            ]
        )
    rows = list(build_confirmed_keyboard(version_id, web_url=web_url).inline_keyboard)
    rows.insert(
        0,
        [
            InlineKeyboardButton(
                text=button_label("Edit as next version", EMOJI_EDIT),
                callback_data=f"recipe:ve:start:{version_id}",
            )
        ],
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _legacy_build_version_editor_keyboard(
    result: TelegramRecipeWorkflowResult,
) -> InlineKeyboardMarkup:
    version = result.version
    assert version is not None
    session_id = result.session.id
    pending = result.session.pending_data or {}
    mode = pending.get("editor_mode", "menu")
    ingredient_index = pending.get("editor_ingredient_index")
    rows: list[list[InlineKeyboardButton]] = []

    if mode == "menu":
        for index, ingredient in enumerate(version.ingredients):
            name = ingredient.resolved_name or ingredient.raw_text
            mass = format(ingredient.mass_g.normalize(), "f")
            label = f"{index + 1}. {name[:38]} · {mass} g"
            rows.append(
                [
                    InlineKeyboardButton(
                        text=label[:64],
                        callback_data=f"recipe:ve:i:{session_id}:{index}",
                    )
                ]
            )
        rows.extend(
            [
                [
                    InlineKeyboardButton(
                        text=button_label("Add ingredient", EMOJI_EDIT),
                        callback_data=f"recipe:ve:add:{session_id}",
                    ),
                    InlineKeyboardButton(
                        text="Final weight",
                        callback_data=f"recipe:ve:w:{session_id}",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text="Instructions",
                        callback_data=f"recipe:ve:ins:{session_id}",
                    ),
                    InlineKeyboardButton(
                        text="Use fresh description",
                        callback_data=f"recipe:ve:fresh:{session_id}",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text=button_label("Review and confirm", EMOJI_CONFIRM),
                        callback_data=f"recipe:ve:review:{session_id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=button_label("Discard draft", EMOJI_CANCEL),
                        callback_data=f"recipe:ve:discard:{session_id}",
                    )
                ],
            ]
        )
    elif mode == "ingredient":
        assert ingredient_index is not None
        ingredient_actions = [
            InlineKeyboardButton(
                text="Change grams",
                callback_data=f"recipe:ve:m:{session_id}:{ingredient_index}",
            )
        ]
        if len(version.ingredients) > 1:
            ingredient_actions.append(
                InlineKeyboardButton(
                    text="Delete ingredient",
                    callback_data=f"recipe:ve:del:{session_id}:{ingredient_index}",
                )
            )
        rows = [
            ingredient_actions,
            [
                InlineKeyboardButton(
                    text="Back",
                    callback_data=f"recipe:ve:menu:{session_id}",
                )
            ],
        ]
    elif mode == "delete":
        rows = [
            [
                InlineKeyboardButton(
                    text="Delete ingredient",
                    callback_data=f"recipe:ve:delok:{session_id}",
                ),
                InlineKeyboardButton(
                    text="Keep ingredient",
                    callback_data=f"recipe:ve:menu:{session_id}",
                ),
            ]
        ]
    elif mode == "discard":
        rows = [
            [
                InlineKeyboardButton(
                    text="Discard draft",
                    callback_data=f"recipe:ve:drop:{session_id}",
                ),
                InlineKeyboardButton(
                    text="Keep editing",
                    callback_data=f"recipe:ve:menu:{session_id}",
                ),
            ]
        ]
    elif mode == "review":
        rows = [
            [
                InlineKeyboardButton(
                    text=button_label("Confirm new version", EMOJI_CONFIRM),
                    callback_data=f"recipe:confirm:{session_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Back to editor",
                    callback_data=f"recipe:ve:menu:{session_id}",
                )
            ],
        ]
    elif mode == "instructions":
        rows = [
            [
                InlineKeyboardButton(
                    text="Clear instructions",
                    callback_data=f"recipe:ve:clear:{session_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Back",
                    callback_data=f"recipe:ve:menu:{session_id}",
                )
            ],
        ]
    else:
        rows = [
            [
                InlineKeyboardButton(
                    text="Back to editor",
                    callback_data=f"recipe:ve:back:{session_id}",
                )
            ]
        ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_ingredient_picker_keyboard(
    result: TelegramRecipeWorkflowResult,
) -> InlineKeyboardMarkup:
    version = result.version
    assert version is not None
    rows = []
    for index, ingredient in enumerate(version.ingredients):
        name = ingredient.resolved_name or ingredient.raw_text
        label = f"{index + 1}. {name}"
        if len(label) > 58:
            label = f"{label[:57].rstrip()}…"
        rows.append(
            [
                InlineKeyboardButton(
                    text=button_label(label, EMOJI_EDIT),
                    callback_data=f"recipe:review:edit:{result.session.id}:{index}",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=button_label("Back to summary", EMOJI_SKIP),
                callback_data=f"recipe:view:summary:{result.session.id}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_fatsecret_meal_keyboard(version_id: uuid.UUID) -> InlineKeyboardMarkup:
    rows = build_fatsecret_meal_rows(version_id)
    rows.append(
        [
            InlineKeyboardButton(
                text=button_label("Cancel", EMOJI_CANCEL),
                callback_data=f"fs:c:{version_id}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def upgrade_legacy_fatsecret_keyboard(
    reply_markup: InlineKeyboardMarkup | None,
    version_id: uuid.UUID,
) -> tuple[InlineKeyboardMarkup | None, bool]:
    """Replace a historical two-step FatSecret button without moving its card."""
    if reply_markup is None:
        return None, False

    target_callback = f"recipe:fatsecret:{version_id}"
    upgraded_rows: list[list[InlineKeyboardButton]] = []
    changed = False
    for row in reply_markup.inline_keyboard:
        target_index = next(
            (
                index
                for index, button in enumerate(row)
                if button.callback_data == target_callback
            ),
            None,
        )
        if target_index is None:
            upgraded_rows.append(list(row))
            continue
        before = list(row[:target_index])
        after = list(row[target_index + 1 :])
        if before:
            upgraded_rows.append(before)
        upgraded_rows.extend(build_fatsecret_meal_rows(version_id))
        if after:
            upgraded_rows.append(after)
        changed = True

    if not changed:
        return reply_markup, False
    return InlineKeyboardMarkup(inline_keyboard=upgraded_rows), True


def is_standalone_fatsecret_picker(
    reply_markup: InlineKeyboardMarkup | None,
    version_id: uuid.UUID,
) -> bool:
    if reply_markup is None:
        return False
    cancel_callback = f"fs:c:{version_id}"
    return any(
        button.callback_data == cancel_callback
        for row in reply_markup.inline_keyboard
        for button in row
    )


FATSECRET_MEAL_CALLBACKS = {
    "b": "breakfast",
    "l": "lunch",
    "d": "dinner",
}


def should_cleanup_fatsecret_diary_messages(chat_id: int, private_channel_id: str | None) -> bool:
    return is_output_only_destination_chat(chat_id, private_channel_id)


async def delete_message_later(
    bot: Bot, chat_id: int, message_id: int, *, delay_seconds: int = 60
) -> None:
    await asyncio.sleep(delay_seconds)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as exc:
        logging.warning("Could not delete temporary FatSecret message: %s", exc)


def fatsecret_export_text(result: FatSecretExportResult) -> str:
    status = "already exists" if result.already_exported else "created"
    lines = [
        f"FatSecret export: {status}.",
        f"Food ID: {result.fatsecret_food_id}",
    ]
    if result.region:
        lines.append(f"Region: {result.region}")
    if not _fatsecret_open_url(result):
        lines.extend(
            [
                "FatSecret did not return a direct URL.",
                f"Search manually for: {result.food_name or result.fatsecret_food_id}",
            ]
        )
    return "\n".join(lines)


def build_fatsecret_open_keyboard(
    result: FatSecretExportResult,
) -> InlineKeyboardMarkup | None:
    url = _fatsecret_open_url(result)
    if not url:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=button_label("Open in FatSecret", EMOJI_WEB),
                    url=url,
                )
            ]
        ]
    )


def _fatsecret_open_url(result: FatSecretExportResult) -> str | None:
    return (
        result.diary_url
        or fatsecret_diary_url(result.fatsecret_food_id)
        or result.serving_url
        or result.food_url
    )


async def build_dispatcher(settings: Settings, bot: Bot) -> Dispatcher:
    await bot.set_my_commands(BOT_COMMANDS)
    dispatcher = Dispatcher()
    access_middleware = TelegramAccessMiddleware(settings)
    dispatcher.message.outer_middleware(access_middleware)
    dispatcher.callback_query.outer_middleware(access_middleware)
    dispatcher.callback_query.outer_middleware(CurrentRecipeCallbackMiddleware())
    workflow = TelegramRecipeWorkflow(settings)
    fatsecret_diary_inflight: set[tuple[int, uuid.UUID]] = set()

    @dispatcher.errors()
    async def handle_dispatch_error(event: ErrorEvent) -> bool:
        callback = event.update.callback_query
        if callback is not None and isinstance(event.exception, (ValueError, LookupError)):
            await callback.answer(callback_error_text(event.exception), show_alert=True)
            return True
        raise event.exception

    def web_url(path: str) -> str:
        return f"{settings.app_base_url.rstrip('/')}{path}"

    async def web_login_grant(message: Message, return_path: str):
        assert message.from_user is not None
        async with AsyncSessionFactory() as grant_session:
            grant = await AuthService(AuthSettings.from_settings(settings)).create_login_grant(
                grant_session,
                telegram_user_id=message.from_user.id,
                username=message.from_user.username,
                display_name=(
                    message.from_user.full_name
                    or message.from_user.username
                    or "Telegram user"
                ),
                return_path=return_path,
            )
            await grant_session.commit()
        return grant

    def magic_url(grant) -> str:
        return (
            f"{settings.app_base_url.rstrip('/')}/auth/telegram?"
            f"{urlencode({'token': grant.link_token})}"
        )

    def resolver_web_url(
        result: TelegramRecipeWorkflowResult, ingredient_index: int | None = None
    ) -> str:
        pending = result.session.pending_data or {}
        index = ingredient_index
        if index is None:
            index = int(pending.get("pending_ingredient_index", 0))
        return web_url(
            f"/telegram/sessions/{result.session.id}/ingredients/{index}/resolve"
        )

    def user_allowed(message: Message) -> bool:
        return (
            message.from_user is not None
            and message.from_user.id in settings.allowed_telegram_user_ids
        )

    async def deny_if_not_allowed(message: Message) -> bool:
        if user_allowed(message):
            return False
        await message.answer("This Telegram account is not allowed to use the recipe workflow.")
        return True

    async def home_menu_for(message: Message) -> ReplyKeyboardMarkup:
        assert message.from_user is not None
        async with AsyncSessionFactory() as menu_session:
            user = (
                await menu_session.execute(
                    select(User).where(
                        User.telegram_user_id == message.from_user.id,
                        User.is_active.is_(True),
                    )
                )
            ).scalar_one_or_none()
        return build_home_menu(can_create=user is None or user.role != UserRole.READONLY)

    async def food_review_admin(telegram_user_id: int) -> User | None:
        if telegram_user_id not in settings.admin_telegram_user_ids:
            return None
        async with AsyncSessionFactory() as review_session:
            return (
                await review_session.execute(
                    select(User).where(
                        User.telegram_user_id == telegram_user_id,
                        User.role == UserRole.ADMIN,
                        User.is_active.is_(True),
                    )
                )
            ).scalar_one_or_none()

    async def food_review_card(
        telegram_user_id: int,
        *,
        run_id: uuid.UUID | None = None,
        index: int = 0,
    ) -> tuple[str, InlineKeyboardMarkup | None]:
        async with AsyncSessionFactory() as review_session:
            admin = (
                await review_session.execute(
                    select(User).where(
                        User.telegram_user_id == telegram_user_id,
                        User.role == UserRole.ADMIN,
                        User.is_active.is_(True),
                    )
                )
            ).scalar_one_or_none()
            if admin is None:
                return "Food reviews are available to administrators only.", None
            if run_id is None:
                run = (
                    await review_session.execute(
                        select(FoodReviewRun)
                        .where(
                            FoodReviewRun.status.in_(
                                [FoodReviewRunStatus.COMPLETED, FoodReviewRunStatus.FAILED]
                            )
                        )
                        .order_by(FoodReviewRun.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
            else:
                run = await review_session.get(FoodReviewRun, run_id)
            if run is None:
                return "There is no monthly food review yet.", None
            return_path = f"/admin/food-reviews/{run.id}"
            grant = await AuthService(AuthSettings.from_settings(settings)).create_login_grant(
                review_session,
                telegram_user_id=telegram_user_id,
                username=admin.username,
                display_name=admin.display_name,
                return_path=return_path,
            )
            review_url = magic_url(grant)
            if run.status == FoodReviewRunStatus.FAILED:
                await review_session.commit()
                return (
                    f"Food review {run.period_key} failed.\n\n{run.error_message}\n\n"
                    "Deterministic candidates were retained and no changes were made.",
                    InlineKeyboardMarkup(
                        inline_keyboard=[
                            [InlineKeyboardButton(text="Retry in Web", url=review_url)]
                        ]
                    ),
                )
            proposals = (
                await review_session.execute(
                    select(FoodReviewProposal)
                    .where(FoodReviewProposal.run_id == run.id)
                    .order_by(FoodReviewProposal.created_at, FoodReviewProposal.id)
                )
            ).scalars().all()
            if not proposals:
                await review_session.commit()
                return (
                    f"Food review {run.period_key} has no proposals.",
                    InlineKeyboardMarkup(
                        inline_keyboard=[
                            [InlineKeyboardButton(text="Open report in Web", url=review_url)]
                        ]
                    ),
                )
            index = index % len(proposals)
            proposal = proposals[index]
            ids = {uuid.UUID(value) for value in proposal.source_food_ids}
            if proposal.suggested_target_id:
                ids.add(proposal.suggested_target_id)
            foods = (
                await review_session.execute(
                    select(FoodItem).where(FoodItem.id.in_(ids))
                )
            ).scalars().all()
            usage = await FoodIntegrityService().usage_map(
                review_session, [food.id for food in foods]
            )
            food_lines = []
            for food in foods:
                marker = "target" if food.id == proposal.suggested_target_id else "source"
                food_lines.append(
                    f"• {food.canonical_name} ({marker}) — "
                    f"{float(food.kcal_per_100g):.0f} kcal, "
                    f"P {float(food.protein_per_100g):.1f}, "
                    f"F {float(food.fat_per_100g):.1f}, "
                    f"C {float(food.carbs_per_100g):.1f}; "
                    f"used in {usage[food.id].recipe_versions} versions"
                )
            warnings = "; ".join(proposal.warnings) or "None"
            text = (
                f"Food review {run.period_key} · {index + 1}/{len(proposals)}\n"
                f"{proposal.kind.value.replace('_', ' ').title()} · "
                f"{proposal.status.value}\n"
                f"Confidence: {proposal.confidence:.0%}\n\n"
                f"{'\n'.join(food_lines) or 'Food records are no longer available.'}\n\n"
                f"Gemini: {proposal.reasoning}\n"
                f"Warnings: {warnings}"
            )
            rows = [
                [
                    InlineKeyboardButton(
                        text="Previous",
                        callback_data=f"foodreview:show:{run.id}:{index - 1}",
                    ),
                    InlineKeyboardButton(
                        text="Next",
                        callback_data=f"foodreview:show:{run.id}:{index + 1}",
                    ),
                ]
            ]
            if proposal.status == FoodReviewProposalStatus.PENDING:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text="Discuss",
                            callback_data=(
                                f"foodreview:discuss:{proposal.id}:{proposal.revision}"
                            ),
                        ),
                        InlineKeyboardButton(
                            text="Approve",
                            callback_data=(
                                f"foodreview:approve:{proposal.id}:{proposal.revision}"
                            ),
                        ),
                        InlineKeyboardButton(
                            text="Reject",
                            callback_data=(
                                f"foodreview:reject:{proposal.id}:{proposal.revision}"
                            ),
                        ),
                    ]
                )
            rows.extend(
                [
                    [InlineKeyboardButton(text="Open in Web", url=review_url)],
                    [
                        InlineKeyboardButton(
                            text="Close Review", callback_data="foodreview:close"
                        )
                    ],
                ]
            )
            await review_session.commit()
            return text, InlineKeyboardMarkup(inline_keyboard=rows)

    def is_output_only_message(message: Message) -> bool:
        return is_output_only_destination_chat(
            message.chat.id, settings.telegram_private_channel_id
        )

    def draft_keyboard(
        result: TelegramRecipeWorkflowResult, *, detailed: bool = False
    ) -> InlineKeyboardMarkup:
        return build_draft_keyboard(result, web_url=web_url, detailed=detailed)

    def confirmed_keyboard(
        version_id: uuid.UUID,
        *,
        session_id: uuid.UUID | None = None,
        detailed: bool = False,
    ) -> InlineKeyboardMarkup:
        return build_confirmed_keyboard(
            version_id,
            web_url=web_url,
            session_id=session_id,
            detailed=detailed,
        )

    def schedule_fatsecret_cleanup(message: Message) -> None:
        if should_cleanup_fatsecret_diary_messages(
            message.chat.id, settings.telegram_private_channel_id
        ):
            asyncio.create_task(
                delete_message_later(bot, message.chat.id, message.message_id)
            )

    def clarification_keyboard(result: TelegramRecipeWorkflowResult) -> InlineKeyboardMarkup:
        return build_clarification_keyboard(result, web_url=web_url)

    def food_match_keyboard(result: TelegramRecipeWorkflowResult) -> InlineKeyboardMarkup:
        clarification = result.clarification
        assert clarification is not None
        rows = []
        for index, candidate in enumerate(clarification.candidates):
            rows.append(
                [
                    InlineKeyboardButton(
                        text=food_choice_button_label(
                            candidate.canonical_name,
                            emoji=candidate.emoji,
                            kcal_per_100g=candidate.kcal_per_100g,
                            protein_per_100g=candidate.protein_per_100g,
                        ),
                        callback_data=(
                            f"recipe:suggest:{result.session.id}:"
                            f"{clarification.ingredient_index}:{index}"
                        ),
                    )
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    text=button_label("More matches", EMOJI_SEARCH),
                    callback_data=f"recipe:match:more:{result.session.id}",
                ),
                InlineKeyboardButton(
                    text=button_label("Other options", EMOJI_EDIT),
                    callback_data=f"recipe:match:recovery:{result.session.id}",
                ),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=button_label("Cancel", EMOJI_CANCEL),
                    callback_data=f"recipe:cancel:{result.session.id}",
                )
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def recovery_keyboard(result: TelegramRecipeWorkflowResult) -> InlineKeyboardMarkup:
        parsed = RecipeParseResult.model_validate(result.session.parsed_json)
        ingredient_index = unresolved_ingredient_index_from_session(result.session, parsed)
        if ingredient_index is None:
            ingredient_index = 0
        return InlineKeyboardMarkup(
            inline_keyboard=_food_recovery_rows(
                result,
                ingredient_index=ingredient_index,
                web_url=web_url,
            )
        )

    def unresolved_keyboard(result: TelegramRecipeWorkflowResult) -> InlineKeyboardMarkup:
        return recovery_keyboard(result)

    def alias_keyboard(result: TelegramRecipeWorkflowResult) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=button_label("Save synonym", EMOJI_ALIAS),
                        callback_data=f"recipe:alias:{result.session.id}:yes",
                    ),
                    InlineKeyboardButton(
                        text=button_label("Skip", EMOJI_SKIP),
                        callback_data=f"recipe:alias:{result.session.id}:no",
                    ),
                ]
            ]
        )

    def label_review_text(result: TelegramRecipeWorkflowResult) -> str:
        pending = result.session.pending_data or {}
        extraction = NutritionLabelExtractResult.model_validate(pending.get("pending_extraction"))
        fallback_name = pending.get("pending_raw_name", "Unknown")
        validation_message = None
        try:
            LabelOcrService.validate_required_nutrients(extraction)
        except ValueError as exc:
            validation_message = str(exc)
        if pending.get("nutrition_revision_food_item_id") and validation_message is None:
            return format_label_nutrition_revision_workspace(
                pending.get("nutrition_revision_original"), extraction
            )
        return format_label_workspace(
            extraction,
            fallback_name=fallback_name,
            validation_message=validation_message,
        )

    def label_review_keyboard(result: TelegramRecipeWorkflowResult) -> InlineKeyboardMarkup:
        pending = result.session.pending_data or {}
        extraction = NutritionLabelExtractResult.model_validate(pending.get("pending_extraction"))
        fallback_name = pending.get("pending_raw_name", "Unknown")
        review = build_label_review(extraction, fallback_name=fallback_name)
        rows = []
        if CREATE_FOOD_LABEL in review.action_labels:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=button_label(
                            nutrition_review_accept_label(pending), EMOJI_CONFIRM
                        ),
                        callback_data=f"recipe:label:accept:{result.session.id}",
                    )
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    text=button_label(RETAKE_LABEL_PHOTO_LABEL, EMOJI_PHOTO),
                    callback_data=f"recipe:label:reject:{result.session.id}",
                )
            ]
        )
        if pending.get("nutrition_revision_food_item_id"):
            rows.extend(
                [
                    [
                        InlineKeyboardButton(
                            text="Enter values manually",
                            callback_data=f"recipe:nut:manual:{result.session.id}",
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text="Back",
                            callback_data=f"recipe:nut:cancel:{result.session.id}",
                        )
                    ],
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    text=button_label(ADD_IN_WEB_LABEL, EMOJI_WEB),
                    url=resolver_web_url(result),
                )
            ]
        )
        return InlineKeyboardMarkup(
            inline_keyboard=rows
        )

    def external_food_review_text(result: TelegramRecipeWorkflowResult) -> str:
        pending = result.session.pending_data or {}
        candidates = pending.get("external_candidates") or []
        index = int(pending.get("external_candidate_index", 0))
        candidate = ExternalFoodCandidate.model_validate(candidates[index])
        return format_external_food_workspace(
            candidate,
            index=index,
            total=len(candidates),
            original_query=pending.get("search_query"),
            external_query=pending.get("external_search_query"),
        )

    def external_food_review_keyboard(result: TelegramRecipeWorkflowResult) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=button_label(CREATE_LOCAL_FOOD_LABEL, EMOJI_CONFIRM),
                        callback_data=f"recipe:external:accept:{result.session.id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=button_label(NEXT_EXTERNAL_FOOD_LABEL, EMOJI_NEXT),
                        callback_data=f"recipe:external:next:{result.session.id}",
                    ),
                    InlineKeyboardButton(
                        text=button_label(SKIP_EXTERNAL_FOOD_LABEL, EMOJI_SKIP),
                        callback_data=f"recipe:external:skip:{result.session.id}",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text=button_label(ADD_IN_WEB_LABEL, EMOJI_WEB),
                        url=resolver_web_url(result),
                    )
                ],
            ]
        )

    def manual_nutrition_review_text(result: TelegramRecipeWorkflowResult) -> str:
        pending = result.session.pending_data or {}
        manual = ManualNutritionInput.model_validate(pending.get("manual_nutrition"))
        if pending.get("nutrition_revision_food_item_id"):
            current = ManualNutritionInput.model_validate(
                pending.get("nutrition_revision_original")
            )
            return format_nutrition_revision_workspace(current, manual)
        return format_manual_nutrition_workspace(manual)

    def manual_nutrition_review_keyboard(
        result: TelegramRecipeWorkflowResult,
    ) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=button_label(
                            nutrition_review_accept_label(
                                result.session.pending_data or {},
                                default=CREATE_LOCAL_FOOD_LABEL,
                            ),
                            EMOJI_CONFIRM,
                        ),
                        callback_data=f"recipe:manual:accept:{result.session.id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=button_label(RETRY_MANUAL_NUTRITION_LABEL, EMOJI_EDIT),
                        callback_data=f"recipe:manual:retry:{result.session.id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=button_label(ADD_IN_WEB_LABEL, EMOJI_WEB),
                        url=resolver_web_url(result),
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=button_label("Back", EMOJI_CANCEL),
                        callback_data=f"recipe:nut:cancel:{result.session.id}",
                    )
                    if (result.session.pending_data or {}).get(
                        "nutrition_revision_food_item_id"
                    )
                    else InlineKeyboardButton(
                        text=button_label("Cancel", EMOJI_CANCEL),
                        callback_data=f"recipe:cancel:{result.session.id}",
                    )
                ],
            ]
        )

    def workflow_presentation(
        result: TelegramRecipeWorkflowResult,
        *,
        view: str = "summary",
        notice: str | None = None,
    ) -> TelegramWorkspacePresentation:
        parsed = (
            RecipeParseResult.model_validate(result.session.parsed_json)
            if result.session.parsed_json
            else None
        )
        total = len(parsed.ingredients) if parsed else None
        ingredient_index = unresolved_ingredient_index_from_session(
            result.session, parsed
        ) if parsed else None
        markup: InlineKeyboardMarkup | None = None
        is_version_editor = bool(
            parsed and VERSION_EDITOR_WARNING in parsed.warnings
        )

        def with_ingredient_progress(text: str) -> str:
            if ingredient_index is None or not total:
                return text
            return fit_workspace_html(
                f"<b>Recipe · Ingredient {ingredient_index + 1}/{total}</b>\n{text}"
            )

        if result.status == TelegramRecipeWorkflowStatus.ERROR:
            text = workspace_prompt(
                "Recipe could not be created",
                result.message or "Could not parse this recipe.",
            )
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_TITLE:
            text = workspace_prompt("New recipe", "Send the recipe title.")
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_FINAL_WEIGHT:
            text = workspace_prompt(
                "New recipe", "Send final cooked weight in grams."
            )
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_CLARIFICATION:
            clarification = result.clarification
            assert clarification is not None
            text = workspace_prompt(
                "Recipe",
                f"Which food should I use for '{clarification.raw_name}'?",
                ingredient_index=clarification.ingredient_index,
                ingredient_total=total,
            )
            markup = clarification_keyboard(result)
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH:
            clarification = result.clarification
            if clarification is None:
                text = workspace_prompt(
                    "Recipe",
                    result.message or "Send another name to search.",
                    ingredient_index=ingredient_index,
                    ingredient_total=total,
                )
            else:
                text = workspace_prompt(
                    "Recipe",
                    result.message
                    or f"Possible matches for '{clarification.raw_name}'. Does one fit?",
                    ingredient_index=clarification.ingredient_index,
                    ingredient_total=total,
                )
                markup = food_match_keyboard(result)
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW:
            text = with_ingredient_progress(external_food_review_text(result))
            markup = external_food_review_keyboard(result)
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION:
            pending = result.session.pending_data or {}
            text = workspace_prompt(
                "Manual nutrition",
                result.message
                or (
                    "Send values per 100 g as kcal / protein / fat / carbs. "
                    "Example: 350 / 12 / 8 / 55"
                ),
                ingredient_index=ingredient_index,
                ingredient_total=total,
            )
            if pending.get("nutrition_revision_food_item_id"):
                markup = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text="Upload new label",
                                callback_data=f"recipe:nut:label:{result.session.id}",
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text="Back",
                                callback_data=f"recipe:nut:cancel:{result.session.id}",
                            )
                        ],
                    ]
                )
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION_REVIEW:
            text = with_ingredient_progress(manual_nutrition_review_text(result))
            markup = manual_nutrition_review_keyboard(result)
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_ALIAS_DECISION:
            text = workspace_prompt(
                "Legacy synonym review",
                result.message or "Save this ingredient text as a synonym?",
                ingredient_index=ingredient_index,
                ingredient_total=total,
            )
            markup = alias_keyboard(result)
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_LABEL_PHOTO:
            pending = result.session.pending_data or {}
            text = workspace_prompt(
                "Nutrition label",
                label_photo_upload_prompt(pending.get("pending_raw_name")),
                ingredient_index=ingredient_index,
                ingredient_total=total,
            )
            if pending.get("nutrition_revision_food_item_id"):
                markup = build_nutrition_revision_recovery_keyboard(
                    result.session.id
                )
        elif result.status == TelegramRecipeWorkflowStatus.NEEDS_LABEL_REVIEW:
            text = with_ingredient_progress(label_review_text(result))
            markup = label_review_keyboard(result)
        elif result.status == TelegramRecipeWorkflowStatus.UNRESOLVED:
            names = ", ".join(result.unresolved_ingredients)
            body = (
                f"I still need to resolve: {names}. Choose another method."
                if len(result.unresolved_ingredients) == 1
                else f"I could not resolve: {names}. Choose another method."
            )
            if result.message:
                body = f"{result.message}\n{body}"
            text = workspace_prompt(
                "Recipe",
                body,
                ingredient_index=ingredient_index,
                ingredient_total=total,
            )
            markup = unresolved_keyboard(result)
        elif result.status in {
            TelegramRecipeWorkflowStatus.VERSION_EDITOR,
            TelegramRecipeWorkflowStatus.NEEDS_EDITOR_MASS,
            TelegramRecipeWorkflowStatus.NEEDS_EDITOR_ADD,
            TelegramRecipeWorkflowStatus.NEEDS_EDITOR_INSTRUCTIONS,
            TelegramRecipeWorkflowStatus.NEEDS_FRESH_DESCRIPTION,
        }:
            version = result.version
            assert version is not None
            pending = result.session.pending_data or {}
            mode = pending.get("editor_mode", "menu")
            selected_index = pending.get("editor_ingredient_index")
            source_label = (
                f"Editing from v{result.source_version_number}"
                if result.source_version_number is not None
                else "Editing from a saved version"
            )
            if mode == "review":
                text = (
                    f"<b>Review {html_text(version.title)} · New v"
                    f"{version.version_number}</b>\n{source_label}\n\n"
                    f"{format_recipe_workspace(version, confirmed=False, detailed=True)}"
                )
            elif mode in {"ingredient", "mass", "delete"} and selected_index is not None:
                ingredient = version.ingredients[int(selected_index)]
                name = ingredient.resolved_name or ingredient.raw_text
                mass = format(ingredient.mass_g.normalize(), "f")
                if mode == "ingredient":
                    body = f"{name} is currently {mass} g. Choose what to change."
                elif mode == "delete":
                    body = (
                        f"Delete {name} ({mass} g) from draft "
                        f"v{version.version_number}?"
                    )
                else:
                    body = (
                        f"{name} is currently {mass} g. Send the new positive "
                        "weight in grams, for example 450 g."
                    )
                if result.message:
                    body = f"{result.message}\n\n{body}"
                text = workspace_prompt(
                    f"{version.title} · Ingredient {int(selected_index) + 1}",
                    body,
                )
            elif mode == "add":
                text = workspace_prompt(
                    f"{version.title} · Add ingredient",
                    (
                        f"{result.message}\n\n" if result.message else ""
                    )
                    + "Send one ingredient and its weight in grams, for example olive oil 20 g.",
                )
            elif mode == "weight":
                text = workspace_prompt(
                    f"{version.title} · Final weight",
                    (
                        f"{result.message}\n\n" if result.message else ""
                    )
                    + (
                        "Send the positive final cooked weight in grams, "
                        "for example 430 g."
                    ),
                )
            elif mode == "instructions":
                text = workspace_prompt(
                    f"{version.title} · Instructions",
                    "Send the new cooking instructions, or clear them below.",
                )
            elif mode == "fresh":
                text = workspace_prompt(
                    f"{version.title} · Fresh description",
                    (
                        f"{result.message}\n\n" if result.message else ""
                    )
                    + (
                        "Send a complete recipe description. It will replace this "
                        "draft's ingredients, final weight, and instructions."
                    ),
                )
            elif mode == "discard":
                text = workspace_prompt(
                    f"{version.title} · Discard draft",
                    (
                        f"Discard unconfirmed v{version.version_number}? "
                        "The saved source version will not change."
                    ),
                )
            else:
                lines = [
                    f"<b>{html_text(version.title)} · Draft v{version.version_number}</b>",
                    source_label,
                    "",
                ]
                for index, ingredient in enumerate(version.ingredients, start=1):
                    name = ingredient.resolved_name or ingredient.raw_text
                    mass = format(ingredient.mass_g.normalize(), "f")
                    lines.append(f"{index}. {html_text(name)} — {mass} g")
                lines.extend(
                    [
                        (
                            "Final cooked weight — "
                            f"{format(version.final_weight_g.normalize(), 'f')} g"
                        ),
                        "",
                        "<b>Per 100 g</b> · "
                        f"{version.kcal_per_100g.quantize(Decimal('1'))} kcal · "
                        f"P {version.protein_per_100g.quantize(Decimal('0.1'))} g · "
                        f"F {version.fat_per_100g.quantize(Decimal('0.1'))} g · "
                        f"C {version.carbs_per_100g.quantize(Decimal('0.1'))} g",
                        "",
                        "Choose an ingredient or another change below.",
                    ]
                )
                text = "\n".join(lines)
            text = format_version_editor_text(result)
            markup = build_version_editor_keyboard(result, web_url=web_url)
        elif result.status in {
            TelegramRecipeWorkflowStatus.DRAFT_READY,
            TelegramRecipeWorkflowStatus.CONFIRMED,
        }:
            version = result.version
            assert version is not None
            detailed = view == "details"
            skipped = skipped_synonyms_from_warnings(parsed.warnings if parsed else [])
            text = format_recipe_workspace(
                version,
                confirmed=result.status == TelegramRecipeWorkflowStatus.CONFIRMED,
                detailed=detailed,
                skipped_synonyms=skipped,
            )
            if view == "ingredients" and result.status == TelegramRecipeWorkflowStatus.DRAFT_READY:
                text = workspace_prompt(
                    f"{version.title} · Edit ingredients",
                    "Choose the ingredient whose food match should change.",
                )
                markup = build_ingredient_picker_keyboard(result)
            elif result.status == TelegramRecipeWorkflowStatus.DRAFT_READY:
                markup = draft_keyboard(result, detailed=detailed)
            else:
                markup = confirmed_keyboard(
                    version.id,
                    session_id=result.session.id,
                    detailed=detailed,
                )
        else:
            text = workspace_prompt("Recipe", result.message or "Continue below.")

        if view == "recovery":
            raw_name = (
                result.unresolved_ingredients[0]
                if result.unresolved_ingredients
                else (result.session.pending_data or {}).get("pending_raw_name", "ingredient")
            )
            text = workspace_prompt(
                "Recipe · Other options",
                f"Choose how to resolve '{raw_name}'.",
                ingredient_index=ingredient_index,
                ingredient_total=total,
            )
            markup = recovery_keyboard(result)
        stable_editor_statuses = {*editor_statuses(), TelegramRecipeWorkflowStatus.CONFIRMED}
        if (
            is_version_editor
            and result.status not in stable_editor_statuses
            and not (result.session.pending_data or {}).get(
                "nutrition_revision_food_item_id"
            )
        ):
            back_row = [
                InlineKeyboardButton(
                    text="Back to editor",
                    callback_data=f"recipe:ve:back:{result.session.id}",
                ),
                InlineKeyboardButton(
                    text=button_label("Edit draft in Web", EMOJI_WEB),
                    url=web_url(
                        f"/versions/{result.session.draft_recipe_version_id}?edit=1"
                    ),
                ),
            ]
            rows = list(markup.inline_keyboard) if markup is not None else []
            rows.append(back_row)
            markup = InlineKeyboardMarkup(inline_keyboard=rows)
        if notice:
            text = f"⚠️ {html_text(notice)}\n\n{text}"
        return TelegramWorkspacePresentation(
            text=fit_workspace_html(text), reply_markup=markup
        )

    @timed("telegram.workspace_track")
    async def track_workspace_message(
        recipe_session: TelegramRecipeSession, message_id: int
    ) -> None:
        async with AsyncSessionFactory() as tracking_session:
            stored = await tracking_session.get(TelegramRecipeSession, recipe_session.id)
            if stored is not None:
                stored.active_message_id = message_id
                stored.message_revision += 1
                await tracking_session.commit()
        recipe_session.active_message_id = message_id

    async def deliver_tracked_workflow_message(
        message: Message,
        text: str,
        *,
        reply_markup: InlineKeyboardMarkup | None,
        replace_current: bool,
        recipe_session: TelegramRecipeSession,
        parse_mode: str | None = None,
    ) -> Message:
        tracked_before_retire = False

        async def persist_replacement(sent: Message) -> None:
            nonlocal tracked_before_retire
            await track_workspace_message(recipe_session, sent.message_id)
            tracked_before_retire = True

        sent = await deliver_workflow_message(
            message,
            text,
            reply_markup=reply_markup,
            replace_current=replace_current,
            bot=bot,
            recipe_session=recipe_session,
            parse_mode=parse_mode,
            before_retire=persist_replacement,
        )
        if not tracked_before_retire:
            await track_workspace_message(recipe_session, sent.message_id)
        return sent

    @timed("telegram.workflow_reply")
    async def answer_workflow_result(
        message: Message,
        result: TelegramRecipeWorkflowResult,
        *,
        replace_current: bool = True,
        view: str = "summary",
        notice: str | None = None,
    ) -> None:
        async def tracked_answer(
            text: str,
            *,
            reply_markup=None,
            parse_mode: str | None = None,
        ) -> Message:
            if reply_markup is not None:
                app_base = settings.app_base_url.rstrip("/")
                rebuilt_rows = []
                for row in reply_markup.inline_keyboard:
                    rebuilt_row = []
                    for button in row:
                        if button.url and button.url.startswith(app_base):
                            return_path = button.url.removeprefix(app_base) or "/"
                            async with AsyncSessionFactory() as grant_session:
                                grant = await AuthService(
                                    AuthSettings.from_settings(settings)
                                ).create_login_grant(
                                    grant_session,
                                    telegram_user_id=result.session.telegram_user_id,
                                    username=message.chat.username,
                                    display_name=(
                                        message.chat.full_name
                                        or message.chat.username
                                        or "Telegram user"
                                    ),
                                    return_path=return_path,
                                )
                                await grant_session.commit()
                            button = button.model_copy(
                                update={
                                    "url": (
                                        f"{app_base}/auth/telegram?"
                                        f"{urlencode({'token': grant.link_token})}"
                                    )
                                }
                            )
                        rebuilt_row.append(button)
                    rebuilt_rows.append(rebuilt_row)
                reply_markup = InlineKeyboardMarkup(inline_keyboard=rebuilt_rows)
            sent = await deliver_tracked_workflow_message(
                message,
                text,
                reply_markup=reply_markup,
                replace_current=replace_current,
                recipe_session=result.session,
                parse_mode=parse_mode,
            )
            return sent
        presentation = workflow_presentation(result, view=view, notice=notice)
        await tracked_answer(
            presentation.text,
            reply_markup=presentation.reply_markup,
            parse_mode=presentation.parse_mode,
        )

    async def recipe_card_result(
        session_id: uuid.UUID, *, telegram_user_id: int
    ) -> TelegramRecipeWorkflowResult:
        async with AsyncSessionFactory() as session:
            recipe_session = await session.get(TelegramRecipeSession, session_id)
            if recipe_session is None or recipe_session.telegram_user_id != telegram_user_id:
                raise ValueError("Recipe session was not found")
            if recipe_session.draft_recipe_version_id is None:
                raise ValueError("Recipe card is not ready")
            version = (
                await session.execute(
                    select(RecipeVersion)
                    .where(RecipeVersion.id == recipe_session.draft_recipe_version_id)
                    .options(
                        selectinload(RecipeVersion.ingredients).selectinload(
                            RecipeIngredient.food_item
                        )
                    )
                )
            ).scalar_one_or_none()
            if version is None:
                raise ValueError("Recipe version was not found")
            status = (
                TelegramRecipeWorkflowStatus.CONFIRMED
                if recipe_session.state == TelegramRecipeSessionState.CONFIRMED
                else TelegramRecipeWorkflowStatus.DRAFT_READY
            )
            return TelegramRecipeWorkflowResult(
                status=status,
                session=recipe_session,
                version=version,
            )

    async def show_cancelled_recipe_card(
        message: Message, recipe_session: TelegramRecipeSession
    ) -> None:
        await deliver_tracked_workflow_message(
            message,
            cancelled_workspace_text(),
            reply_markup=None,
            replace_current=True,
            recipe_session=recipe_session,
            parse_mode="HTML",
        )

    async def show_callback_loading(
        callback: CallbackQuery, action: str, *, acknowledgement: str
    ) -> None:
        await callback.answer(acknowledgement)
        if callback.message is None:
            return
        try:
            await callback.message.edit_text(
                loading_workspace_text(action),
                reply_markup=None,
                parse_mode="HTML",
            )
        except TelegramBadRequest:
            return

    async def show_message_loading(
        message: Message, recipe_session: TelegramRecipeSession, action: str
    ) -> None:
        try:
            await deliver_tracked_workflow_message(
                message,
                loading_workspace_text(action),
                reply_markup=None,
                replace_current=True,
                recipe_session=recipe_session,
                parse_mode="HTML",
            )
        except TelegramBadRequest:
            return

    @dispatcher.message(CommandStart())
    async def start(message: Message) -> None:
        if is_output_only_message(message):
            return
        await message.answer(START_TEXT, reply_markup=await home_menu_for(message))

    @dispatcher.message(Command("help"))
    @dispatcher.message(F.text == HOME_HELP)
    async def help_command(message: Message) -> None:
        if is_output_only_message(message):
            return
        await message.answer(HELP_TEXT, reply_markup=await home_menu_for(message))

    @dispatcher.message(Command("new_recipe"))
    @dispatcher.message(F.text == HOME_CREATE_RECIPE)
    async def new_recipe(message: Message) -> None:
        if is_output_only_message(message):
            return
        if await deny_if_not_allowed(message):
            return
        if message.from_user is not None:
            async with AsyncSessionFactory() as session:
                active = await workflow.active_session(
                    session, telegram_user_id=message.from_user.id
                )
            if active is not None:
                sent = await message.answer(
                    "You already have an active recipe. What would you like to do?",
                    reply_markup=InlineKeyboardMarkup(
                        inline_keyboard=[
                            [
                                InlineKeyboardButton(
                                    text="Continue current",
                                    callback_data=f"recipe:new:keep:{active.id}",
                                ),
                                InlineKeyboardButton(
                                    text="Start new",
                                    callback_data=f"recipe:new:prompt:{active.id}",
                                ),
                            ],
                            [
                                InlineKeyboardButton(
                                    text="Cancel",
                                    callback_data=f"recipe:cancel:{active.id}",
                                )
                            ],
                        ]
                    ),
                )
                await track_workspace_message(active, sent.message_id)
                return
        await message.answer(
            "Send the recipe text now. Example:\n"
            "title: Chicken\n"
            "chicken breast 500\n"
            "olive oil 20\n"
            "final 430"
        )

    @dispatcher.message(Command("foods"))
    @dispatcher.message(F.text == HOME_FOODS)
    async def foods(message: Message) -> None:
        if is_output_only_message(message):
            return
        if await deny_if_not_allowed(message):
            return
        assert message.from_user is not None
        grant = await web_login_grant(message, "/foods")
        await message.answer(
            "Open the food database.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=button_label("Open food database", EMOJI_WEB),
                            url=magic_url(grant),
                        )
                    ]
                ]
            ),
        )

    @dispatcher.message(Command("recipes"))
    @dispatcher.message(F.text == HOME_RECENT_RECIPES)
    async def recipes(message: Message) -> None:
        if is_output_only_message(message):
            return
        if await deny_if_not_allowed(message):
            return
        async with AsyncSessionFactory() as session:
            families = (
                await session.execute(
                    select(RecipeFamily)
                    .where(RecipeFamily.is_archived.is_(False))
                    .options(
                        selectinload(RecipeFamily.versions),
                        selectinload(RecipeFamily.tags),
                        selectinload(RecipeFamily.planning_labels),
                    )
                    .order_by(RecipeFamily.updated_at.desc())
                    .limit(10)
                )
            ).scalars().all()
            versions: list[RecipeVersion] = []
            for family in families:
                eligible = [
                    version
                    for version in family.versions
                    if version.status in RECENT_RECIPE_STATUSES
                ]
                if eligible:
                    versions.append(eligible[-1])
            organization_by_family = {
                family.id: (family.tag_names, family.planning_label_names)
                for family in families
            }
        grant = await web_login_grant(message, "/recipes")
        text, markup = build_recent_recipes_presentation(
            versions,
            open_all_url=magic_url(grant),
            organization_by_family=organization_by_family,
        )
        await message.answer(
            text,
            parse_mode="HTML",
            reply_markup=markup,
            disable_web_page_preview=True,
        )

    @dispatcher.message(F.text == HOME_OPEN_WEB)
    async def open_recipes_in_web(message: Message) -> None:
        if is_output_only_message(message):
            return
        if await deny_if_not_allowed(message):
            return
        grant = await web_login_grant(message, "/recipes")
        await message.answer(
            "Open the full recipe catalogue in the web app.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=button_label("Open recipes", EMOJI_WEB),
                            url=magic_url(grant),
                        )
                    ]
                ]
            ),
        )

    @dispatcher.message(Command("cancel"))
    async def cancel(message: Message) -> None:
        if is_output_only_message(message):
            return
        if await deny_if_not_allowed(message):
            return
        assert message.from_user is not None
        async with AsyncSessionFactory() as session:
            cancelled = await workflow.cancel_active_session(
                session, telegram_user_id=message.from_user.id
            )
            await session.commit()
        if cancelled is None:
            await message.answer("No active recipe session.")
        else:
            await show_cancelled_recipe_card(message, cancelled)

    @dispatcher.message(Command("login"))
    async def login(message: Message) -> None:
        if is_output_only_message(message):
            return
        if message.from_user is None:
            await message.answer("Could not identify your Telegram account.")
            return
        display_name = message.from_user.full_name or message.from_user.username or "Telegram user"
        auth_service = AuthService(AuthSettings.from_settings(settings))
        async with AsyncSessionFactory() as session:
            try:
                grant = await auth_service.create_login_grant(
                    session,
                    telegram_user_id=message.from_user.id,
                    username=message.from_user.username,
                    display_name=display_name,
                )
            except LoginNotAllowed:
                await message.answer("This Telegram account is not allowed to use the web UI.")
                return
            await session.commit()
        await message.answer(
            f"Login code: {grant.code}\n"
            f"Enter it at {settings.app_base_url}/login within "
            f"{settings.login_code_ttl_seconds // 60} minutes.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=button_label("Open web app", EMOJI_WEB),
                            url=(
                                f"{settings.app_base_url.rstrip('/')}/auth/telegram?"
                                f"{urlencode({'token': grant.link_token})}"
                            ),
                        )
                    ]
                ]
            ),
        )

    @dispatcher.message(Command("resume"))
    async def resume(message: Message) -> None:
        if is_output_only_message(message):
            return
        if await deny_if_not_allowed(message) or message.from_user is None:
            return
        async with AsyncSessionFactory() as session:
            active = await workflow.active_session(session, telegram_user_id=message.from_user.id)
            if active is None:
                latest = (
                    await session.execute(
                        select(TelegramRecipeSession)
                        .where(
                            TelegramRecipeSession.telegram_user_id
                            == message.from_user.id
                        )
                        .order_by(TelegramRecipeSession.updated_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if (
                    latest is not None
                    and latest.state == TelegramRecipeSessionState.EXPIRED
                ):
                    await message.answer(
                        EXPIRED_SESSION_TEXT,
                        reply_markup=await home_menu_for(message),
                    )
                else:
                    await message.answer(
                        "No active recipe session.",
                        reply_markup=await home_menu_for(message),
                    )
                return
            result = await workflow.resume_session(
                session, active.id, telegram_user_id=message.from_user.id
            )
            await session.commit()
        await answer_workflow_result(message, result)

    @dispatcher.message(Command("food_review"))
    async def food_review_command(message: Message) -> None:
        if is_output_only_message(message) or message.from_user is None:
            return
        text, markup = await food_review_card(message.from_user.id)
        await message.answer(text, reply_markup=markup)

    @dispatcher.message(Command("food_review_done"))
    async def food_review_done_command(message: Message) -> None:
        if is_output_only_message(message) or message.from_user is None:
            return
        async with AsyncSessionFactory() as review_session:
            closed = await FoodReviewService(settings).close_discussion(
                review_session, message.from_user.id
            )
            await review_session.commit()
        await message.answer(
            "Food review discussion closed." if closed else "No food review discussion is active."
        )

    @dispatcher.callback_query(F.data.startswith("foodreview:open:"))
    async def open_food_review(callback: CallbackQuery) -> None:
        if await food_review_admin(callback.from_user.id) is None:
            await callback.answer("Administrators only", show_alert=True)
            return
        _, _, run_id = callback.data.split(":")
        text, markup = await food_review_card(
            callback.from_user.id, run_id=uuid.UUID(run_id)
        )
        await callback.answer()
        if callback.message:
            await callback.message.edit_text(text, reply_markup=markup)

    @dispatcher.callback_query(F.data.startswith("foodreview:show:"))
    async def show_food_review_proposal(callback: CallbackQuery) -> None:
        if await food_review_admin(callback.from_user.id) is None:
            await callback.answer("Administrators only", show_alert=True)
            return
        _, _, run_id, index = callback.data.split(":")
        text, markup = await food_review_card(
            callback.from_user.id,
            run_id=uuid.UUID(run_id),
            index=int(index),
        )
        await callback.answer()
        if callback.message:
            await callback.message.edit_text(text, reply_markup=markup)

    @dispatcher.callback_query(F.data.startswith("foodreview:discuss:"))
    async def discuss_food_review(callback: CallbackQuery) -> None:
        if await food_review_admin(callback.from_user.id) is None:
            await callback.answer("Administrators only", show_alert=True)
            return
        _, _, proposal_id, revision = callback.data.split(":")
        async with AsyncSessionFactory() as review_session:
            proposal = await review_session.get(FoodReviewProposal, uuid.UUID(proposal_id))
            if (
                proposal is None
                or proposal.revision != int(revision)
                or proposal.status != FoodReviewProposalStatus.PENDING
            ):
                await callback.answer(
                    "This review action is no longer current.", show_alert=True
                )
                return
            await FoodReviewService(settings).start_discussion(
                review_session, proposal.id, callback.from_user.id
            )
            await review_session.commit()
        await callback.answer("Discussion started")
        if callback.message:
            await callback.message.answer(
                "Ask Gemini about this proposal. The discussion is limited to this card, "
                "expires after 30 minutes, and cannot execute changes. "
                "Use /food_review_done when finished."
            )

    @dispatcher.callback_query(F.data.startswith("foodreview:approve:"))
    async def approve_food_review(callback: CallbackQuery) -> None:
        if await food_review_admin(callback.from_user.id) is None:
            await callback.answer("Administrators only", show_alert=True)
            return
        _, _, proposal_id, revision = callback.data.split(":")
        async with AsyncSessionFactory() as review_session:
            proposal = await review_session.get(FoodReviewProposal, uuid.UUID(proposal_id))
            if (
                proposal is None
                or proposal.revision != int(revision)
                or proposal.status != FoodReviewProposalStatus.PENDING
            ):
                await callback.answer(
                    "This review action is no longer current.", show_alert=True
                )
                return
        await callback.answer("Final confirmation required")
        if callback.message:
            await callback.message.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text="Confirm change",
                                callback_data=(
                                    f"foodreview:confirm:{proposal_id}:{revision}"
                                ),
                            ),
                            InlineKeyboardButton(
                                text="Cancel",
                                callback_data=f"foodreview:cancel:{proposal_id}",
                            ),
                        ]
                    ]
                )
            )

    @dispatcher.callback_query(F.data.startswith("foodreview:confirm:"))
    async def confirm_food_review(callback: CallbackQuery) -> None:
        admin = await food_review_admin(callback.from_user.id)
        if admin is None:
            await callback.answer("Administrators only", show_alert=True)
            return
        _, _, proposal_id, revision = callback.data.split(":")
        async with AsyncSessionFactory() as review_session:
            proposal = await review_session.get(FoodReviewProposal, uuid.UUID(proposal_id))
            if proposal is None:
                await callback.answer(
                    "This review action is no longer current.", show_alert=True
                )
                return
            run_id = proposal.run_id
            try:
                await FoodReviewService(settings).execute_proposal(
                    review_session,
                    proposal.id,
                    expected_revision=int(revision),
                    actor=admin,
                )
                await review_session.commit()
            except (ValueError, LookupError, PermissionError) as exc:
                await review_session.rollback()
                await callback.answer(callback_error_text(exc), show_alert=True)
                return
        text, markup = await food_review_card(callback.from_user.id, run_id=run_id)
        await callback.answer("Catalog change completed")
        if callback.message:
            await callback.message.edit_text(text, reply_markup=markup)

    @dispatcher.callback_query(F.data.startswith("foodreview:reject:"))
    async def reject_food_review(callback: CallbackQuery) -> None:
        admin = await food_review_admin(callback.from_user.id)
        if admin is None:
            await callback.answer("Administrators only", show_alert=True)
            return
        _, _, proposal_id, revision = callback.data.split(":")
        async with AsyncSessionFactory() as review_session:
            proposal = await review_session.get(FoodReviewProposal, uuid.UUID(proposal_id))
            if proposal is None:
                await callback.answer(
                    "This review action is no longer current.", show_alert=True
                )
                return
            run_id = proposal.run_id
            try:
                await FoodReviewService(settings).reject_proposal(
                    review_session,
                    proposal.id,
                    expected_revision=int(revision),
                    actor=admin,
                )
                await review_session.commit()
            except (ValueError, LookupError, PermissionError) as exc:
                await review_session.rollback()
                await callback.answer(callback_error_text(exc), show_alert=True)
                return
        text, markup = await food_review_card(callback.from_user.id, run_id=run_id)
        await callback.answer("Proposal rejected")
        if callback.message:
            await callback.message.edit_text(text, reply_markup=markup)

    @dispatcher.callback_query(F.data.startswith("foodreview:cancel:"))
    async def cancel_food_review_confirmation(callback: CallbackQuery) -> None:
        _, _, proposal_id = callback.data.split(":")
        async with AsyncSessionFactory() as review_session:
            proposal = await review_session.get(FoodReviewProposal, uuid.UUID(proposal_id))
        if proposal is None:
            await callback.answer(
                "This review action is no longer current.", show_alert=True
            )
            return
        text, markup = await food_review_card(
            callback.from_user.id, run_id=proposal.run_id
        )
        await callback.answer("Cancelled")
        if callback.message:
            await callback.message.edit_text(text, reply_markup=markup)

    @dispatcher.callback_query(F.data == "foodreview:close")
    async def close_food_review(callback: CallbackQuery) -> None:
        async with AsyncSessionFactory() as review_session:
            await FoodReviewService(settings).close_discussion(
                review_session, callback.from_user.id
            )
            await review_session.commit()
        await callback.answer("Review closed")
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)

    @dispatcher.callback_query(F.data.startswith("recipe:recent:"))
    async def open_recent_recipe(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, version_id = callback.data.split(":")
        async with AsyncSessionFactory() as session:
            version = (
                await session.execute(
                    select(RecipeVersion)
                    .join(RecipeFamily)
                    .where(
                        RecipeVersion.id == uuid.UUID(version_id),
                        RecipeVersion.status.in_(RECENT_RECIPE_STATUSES),
                        RecipeFamily.is_archived.is_(False),
                    )
                    .options(
                        selectinload(RecipeVersion.ingredients).selectinload(
                            RecipeIngredient.food_item
                        ),
                        selectinload(RecipeVersion.family).selectinload(RecipeFamily.tags),
                        selectinload(RecipeVersion.family).selectinload(
                            RecipeFamily.planning_labels
                        ),
                    )
                )
            ).scalar_one_or_none()
            if version is None:
                await callback.answer("Recipe is no longer available", show_alert=True)
                return
            return_path = f"/versions/{version.id}"
            grant = await AuthService(
                AuthSettings.from_settings(settings)
            ).create_login_grant(
                session,
                telegram_user_id=callback.from_user.id,
                username=callback.from_user.username,
                display_name=(
                    callback.from_user.full_name
                    or callback.from_user.username
                    or "Telegram user"
                ),
                return_path=return_path,
            )
            user = (
                await session.execute(
                    select(User).where(
                        User.telegram_user_id == callback.from_user.id,
                        User.is_active.is_(True),
                    )
                )
            ).scalar_one_or_none()
            can_edit = user is None or user.role != UserRole.READONLY
            await session.commit()
        await callback.answer("Recipe opened")
        if callback.message:
            await callback.message.answer(
                format_recipe_version_message(
                    version,
                    tags=version.family.tag_names,
                    planning_labels=version.family.planning_label_names,
                ),
                reply_markup=build_selected_recipe_keyboard(
                    version.id,
                    web_url=lambda _path: magic_url(grant),
                    can_edit=can_edit,
                ),
            )

    @dispatcher.callback_query(F.data.startswith("recipe:ve:"))
    async def edit_recipe_as_next_version(callback: CallbackQuery) -> None:
        if callback.message is None:
            await callback.answer("Open this action in a private bot chat", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        if len(parts) < 4:
            await callback.answer("Unknown recipe editor action", show_alert=True)
            return
        action = parts[2]
        target_id = uuid.UUID(parts[3])

        async with AsyncSessionFactory() as session:
            try:
                if action in {"start", "swap"}:
                    active = await workflow.active_session(
                        session, telegram_user_id=callback.from_user.id
                    )
                    if active is not None and action == "start":
                        await callback.answer("Active recipe found")
                        await callback.message.edit_text(
                            workspace_prompt(
                                "Active recipe",
                                (
                                    "Continue the current workflow, or discard it and "
                                    "edit the selected recipe as a new version?"
                                ),
                            ),
                            reply_markup=InlineKeyboardMarkup(
                                inline_keyboard=[
                                    [
                                        InlineKeyboardButton(
                                            text="Continue current",
                                            callback_data=f"recipe:ve:keep:{target_id}",
                                        )
                                    ],
                                    [
                                        InlineKeyboardButton(
                                            text="Discard current and edit",
                                            callback_data=f"recipe:ve:swap:{target_id}",
                                        )
                                    ],
                                ]
                            ),
                            parse_mode="HTML",
                        )
                        return
                    if active is not None:
                        await workflow.discard_active_session(
                            session,
                            telegram_user_id=callback.from_user.id,
                            reason="replaced_by_version_editor",
                        )
                    result = await workflow.start_version_edit(
                        session,
                        target_id,
                        telegram_user_id=callback.from_user.id,
                        chat_id=callback.message.chat.id,
                        username=callback.from_user.username,
                        display_name=(
                            callback.from_user.full_name
                            or callback.from_user.username
                            or "Telegram user"
                        ),
                    )
                elif action == "keep":
                    active = await workflow.active_session(
                        session, telegram_user_id=callback.from_user.id
                    )
                    if active is None:
                        raise ValueError("The active recipe is no longer available")
                    result = await workflow.resume_session(
                        session,
                        active.id,
                        telegram_user_id=callback.from_user.id,
                    )
                elif action == "back":
                    result = await workflow.return_to_editor(
                        session, target_id, telegram_user_id=callback.from_user.id
                    )
                elif action == "nut":
                    result = await workflow.start_editor_nutrition_revision(
                        session,
                        target_id,
                        telegram_user_id=callback.from_user.id,
                        ingredient_index=int(parts[4]),
                    )
                elif action == "delok":
                    result = await workflow.delete_editor_ingredient(
                        session, target_id, telegram_user_id=callback.from_user.id
                    )
                elif action == "clear":
                    result = await workflow.set_editor_instructions(
                        session,
                        target_id,
                        telegram_user_id=callback.from_user.id,
                        text=None,
                    )
                elif action == "p":
                    result = await workflow.begin_editor_action(
                        session,
                        target_id,
                        telegram_user_id=callback.from_user.id,
                        mode="menu",
                        page=int(parts[4]),
                    )
                elif action == "drop":
                    cancelled = await workflow.abandon_version_edit(
                        session, target_id, telegram_user_id=callback.from_user.id
                    )
                    await session.commit()
                    await callback.answer("Draft discarded")
                    await show_cancelled_recipe_card(callback.message, cancelled)
                    return
                else:
                    mode_by_action = {
                        "menu": "menu",
                        "i": "ingredient",
                        "m": "mass",
                        "add": "add",
                        "w": "weight",
                        "ins": "instructions",
                        "fresh": "fresh",
                        "del": "delete",
                        "discard": "discard",
                        "review": "review",
                    }
                    mode = mode_by_action.get(action)
                    if mode is None:
                        raise ValueError("Unknown recipe editor action")
                    ingredient_index = int(parts[4]) if len(parts) > 4 else None
                    result = await workflow.begin_editor_action(
                        session,
                        target_id,
                        telegram_user_id=callback.from_user.id,
                        mode=mode,
                        ingredient_index=ingredient_index,
                    )
                await session.commit()
            except (LookupError, PermissionError, ValueError) as exc:
                await session.rollback()
                await callback.answer(callback_error_text(exc), show_alert=True)
                return
        await callback.answer("Updated")
        await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:nut:"))
    async def choose_nutrition_revision_method(callback: CallbackQuery) -> None:
        if callback.message is None:
            await callback.answer("Open this action in a private bot chat", show_alert=True)
            return
        _, _, action, session_id = callback.data.split(":")
        target_id = uuid.UUID(session_id)
        async with AsyncSessionFactory() as session:
            try:
                if action == "manual":
                    result = await workflow.start_editor_nutrition_manual(
                        session,
                        target_id,
                        telegram_user_id=callback.from_user.id,
                    )
                elif action == "label":
                    result = await workflow.start_editor_nutrition_label(
                        session,
                        target_id,
                        telegram_user_id=callback.from_user.id,
                    )
                elif action == "cancel":
                    result = await workflow.cancel_editor_nutrition_revision(
                        session,
                        target_id,
                        telegram_user_id=callback.from_user.id,
                    )
                else:
                    raise ValueError("Unknown nutrition correction action")
                await session.commit()
            except (LookupError, PermissionError, ValueError) as exc:
                await session.rollback()
                await callback.answer(callback_error_text(exc), show_alert=True)
                return
        await callback.answer("Updated")
        await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:view:"))
    async def change_recipe_card_view(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, view, session_id = callback.data.split(":")
        if view not in {"summary", "details", "ingredients"}:
            await callback.answer("Unknown recipe view", show_alert=True)
            return
        await callback.answer("Updated")
        try:
            result = await recipe_card_result(
                uuid.UUID(session_id), telegram_user_id=callback.from_user.id
            )
        except ValueError as exc:
            if callback.message:
                await callback.message.edit_text(
                    workspace_prompt("Recipe", callback_error_text(exc)),
                    parse_mode="HTML",
                )
            return
        if callback.message:
            await answer_workflow_result(callback.message, result, view=view)

    @dispatcher.callback_query(F.data.startswith("recipe:match:recovery:"))
    async def open_recipe_recovery_menu(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        await callback.answer("Other options")
        session_id = uuid.UUID(callback.data.rsplit(":", 1)[1])
        async with AsyncSessionFactory() as session:
            result = await workflow.resume_session(
                session, session_id, telegram_user_id=callback.from_user.id
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result, view="recovery")

    @dispatcher.callback_query(F.data.startswith("recipe:match:back:"))
    async def close_recipe_recovery_menu(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        await callback.answer("Back")
        session_id = uuid.UUID(callback.data.rsplit(":", 1)[1])
        async with AsyncSessionFactory() as session:
            result = await workflow.resume_session(
                session, session_id, telegram_user_id=callback.from_user.id
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:pick:"))
    async def pick_candidate(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, session_id, ingredient_index, candidate_index = callback.data.split(":")
        await callback.answer()
        async with AsyncSessionFactory() as session:
            result = await workflow.choose_candidate(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
                ingredient_index=int(ingredient_index),
                candidate_index=int(candidate_index),
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:review:edit:"))
    async def edit_review_ingredient(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id, ingredient_index = callback.data.split(":")
        await callback.answer("Editing ingredient")
        async with AsyncSessionFactory() as session:
            result = await workflow.start_review_ingredient_edit(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
                ingredient_index=int(ingredient_index),
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:suggest:"))
    async def pick_suggested_candidate(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, session_id, ingredient_index, candidate_index = callback.data.split(":")
        await callback.answer()
        async with AsyncSessionFactory() as session:
            result = await workflow.choose_suggested_candidate(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
                ingredient_index=int(ingredient_index),
                candidate_index=int(candidate_index),
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:match:more:"))
    async def more_food_matches(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id = callback.data.split(":")
        await callback.answer("More matches")
        async with AsyncSessionFactory() as session:
            result = await workflow.show_more_food_matches(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:match:page:"))
    async def change_food_match_page(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id, page = callback.data.split(":")
        async with AsyncSessionFactory() as session:
            result = await workflow.show_food_match_page(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
                page=int(page),
            )
            await session.commit()
        await callback.answer("Ingredient matches updated")
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:match:retry:"))
    async def retry_food_match_name(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id, ingredient_index = callback.data.split(":")
        await callback.answer()
        async with AsyncSessionFactory() as session:
            result = await workflow.start_retry_food_name(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
                ingredient_index=int(ingredient_index),
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:external:start:"))
    async def start_external_food_search(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id, ingredient_index = callback.data.split(":")
        await show_callback_loading(
            callback,
            "Translating and searching external foods…",
            acknowledgement="Searching…",
        )
        async with AsyncSessionFactory() as session:
            result = await workflow.start_external_food_search(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
                ingredient_index=int(ingredient_index),
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:external:accept:"))
    async def accept_external_food(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id = callback.data.split(":")
        await show_callback_loading(
            callback,
            "Creating the reviewed local food…",
            acknowledgement="Creating food…",
        )
        async with AsyncSessionFactory() as session:
            result = await workflow.accept_external_food(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:external:next:"))
    async def next_external_food(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id = callback.data.split(":")
        await show_callback_loading(
            callback,
            "Loading the next external option…",
            acknowledgement="Next option…",
        )
        async with AsyncSessionFactory() as session:
            result = await workflow.next_external_food_candidate(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:external:skip:"))
    async def skip_external_food(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id = callback.data.split(":")
        await callback.answer("Skipped")
        async with AsyncSessionFactory() as session:
            result = await workflow.skip_external_food(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:manual:start:"))
    async def start_manual_nutrition(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id, ingredient_index = callback.data.split(":")
        await callback.answer()
        async with AsyncSessionFactory() as session:
            result = await workflow.start_manual_nutrition(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
                ingredient_index=int(ingredient_index),
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:manual:accept:"))
    async def accept_manual_nutrition(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id = callback.data.split(":")
        await callback.answer("Creating food")
        async with AsyncSessionFactory() as session:
            result = await workflow.accept_manual_nutrition(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:manual:retry:"))
    async def retry_manual_nutrition(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id = callback.data.split(":")
        await callback.answer()
        async with AsyncSessionFactory() as session:
            result = await workflow.retry_manual_nutrition(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:alias:"))
    async def alias_decision(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, session_id, decision = callback.data.split(":")
        await callback.answer(
            "Synonym saved" if decision == "yes" else "Synonym skipped"
        )
        async with AsyncSessionFactory() as session:
            result = await workflow.answer_alias_decision(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
                save_alias=decision == "yes",
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:label:start:"))
    async def start_label_upload(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id, ingredient_index = callback.data.split(":")
        await callback.answer()
        async with AsyncSessionFactory() as session:
            result = await workflow.start_label_upload(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
                ingredient_index=int(ingredient_index),
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:label:accept:"))
    async def accept_label_food(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id = callback.data.split(":")
        await show_callback_loading(
            callback,
            "Creating the reviewed label food…",
            acknowledgement="Creating food…",
        )
        try:
            async with AsyncSessionFactory() as session:
                result = await workflow.accept_label_food(
                    session,
                    uuid.UUID(session_id),
                    telegram_user_id=callback.from_user.id,
                )
                await session.commit()
        except ValueError as exc:
            if callback.message:
                try:
                    async with AsyncSessionFactory() as session:
                        result = await workflow.resume_session(
                            session,
                            uuid.UUID(session_id),
                            telegram_user_id=callback.from_user.id,
                        )
                    await answer_workflow_result(
                        callback.message,
                        result,
                        notice=callback_error_text(exc),
                    )
                except ValueError:
                    pass
            return
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:label:reject:"))
    async def reject_label_food(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, _, session_id = callback.data.split(":")
        await callback.answer("Ready for retake")
        async with AsyncSessionFactory() as session:
            result = await workflow.reject_label_food(
                session,
                uuid.UUID(session_id),
                telegram_user_id=callback.from_user.id,
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:confirm:"))
    async def confirm_recipe(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, session_id = callback.data.split(":")
        await callback.answer("Confirming")
        async with AsyncSessionFactory() as session:
            result = await workflow.confirm_session(
                session, uuid.UUID(session_id), telegram_user_id=callback.from_user.id
            )
            await session.commit()
        if callback.message:
            await answer_workflow_result(callback.message, result, replace_current=True)

    @dispatcher.callback_query(F.data.startswith("recipe:cancel:"))
    async def cancel_recipe_callback(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        await callback.answer("Cancelling")
        async with AsyncSessionFactory() as session:
            cancelled = await workflow.cancel_active_session(
                session, telegram_user_id=callback.from_user.id
            )
            await session.commit()
        if callback.message and cancelled is not None:
            await show_cancelled_recipe_card(callback.message, cancelled)

    @dispatcher.callback_query(F.data.startswith("recipe:new:replace:"))
    async def replace_active_recipe(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        session_id = uuid.UUID(callback.data.rsplit(":", 1)[1])
        async with AsyncSessionFactory() as session:
            active = await session.get(TelegramRecipeSession, session_id)
            if (
                active is None
                or active.telegram_user_id != callback.from_user.id
                or active.state != TelegramRecipeSessionState.DRAFT_READY
            ):
                await callback.answer("This action is no longer current", show_alert=True)
                return
            replacement_text = (active.pending_data or {}).get("replacement_recipe_text")
            if not replacement_text:
                await callback.answer("The replacement recipe expired", show_alert=True)
                return
            result = await workflow.handle_recipe_text(
                session,
                telegram_user_id=callback.from_user.id,
                chat_id=callback.message.chat.id if callback.message else active.chat_id,
                username=callback.from_user.username,
                display_name=(
                    callback.from_user.full_name
                    or callback.from_user.username
                    or "Telegram user"
                ),
                text=replacement_text,
            )
            if callback.message:
                result.session.active_message_id = callback.message.message_id
            await session.commit()
        await callback.answer("Starting new recipe")
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:new:prompt:"))
    async def prompt_for_replacement_recipe(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        session_id = uuid.UUID(callback.data.rsplit(":", 1)[1])
        async with AsyncSessionFactory() as session:
            active = await session.get(TelegramRecipeSession, session_id)
            if active is None or active.telegram_user_id != callback.from_user.id:
                await callback.answer("This action is no longer current", show_alert=True)
                return
            active = await workflow.cancel_active_session(
                session,
                telegram_user_id=callback.from_user.id,
                reason="replaced_by_new_recipe",
            )
            if active is None:
                await callback.answer("This action is no longer current", show_alert=True)
                return
            active.state = TelegramRecipeSessionState.SUPERSEDED
            await session.commit()
        await callback.answer("Ready for a new recipe")
        if callback.message:
            await callback.message.edit_text(
                workspace_prompt(
                    "New recipe",
                    "Send the new recipe text now. The previous web draft was kept.",
                ),
                reply_markup=None,
                parse_mode="HTML",
            )

    @dispatcher.callback_query(F.data.startswith("recipe:new:keep:"))
    async def keep_active_recipe(callback: CallbackQuery) -> None:
        session_id = uuid.UUID(callback.data.rsplit(":", 1)[1])
        async with AsyncSessionFactory() as session:
            active = await session.get(TelegramRecipeSession, session_id)
            if active is None or active.telegram_user_id != callback.from_user.id:
                await callback.answer("This action is no longer current", show_alert=True)
                return
            pending = dict(active.pending_data or {})
            pending.pop("replacement_recipe_text", None)
            active.pending_data = pending or None
            result = await workflow.resume_session(
                session, active.id, telegram_user_id=callback.from_user.id
            )
            await session.commit()
        await callback.answer("Continuing current recipe")
        if callback.message:
            await answer_workflow_result(callback.message, result)

    @dispatcher.callback_query(F.data.startswith("recipe:post:"))
    async def post_to_channel(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, version_id = callback.data.split(":")
        try:
            async with AsyncSessionFactory() as session:
                if not settings.telegram_private_channel_id:
                    raise TelegramChannelNotConfigured("Channel is not configured")
                event = await enqueue_channel_publish(session, uuid.UUID(version_id))
                if event.status == TelegramJobStatus.FAILED:
                    event.status = TelegramJobStatus.PENDING
                    event.attempts = 0
                    event.next_attempt_at = None
                    event.last_error = None
                await session.commit()
        except (TelegramChannelNotConfigured, LookupError, ValueError) as exc:
            await callback.answer(callback_error_text(exc), show_alert=True)
            return
        await callback.answer("Queued for Telegram channel", show_alert=True)

    @dispatcher.callback_query(F.data.startswith("fs:a:"))
    async def add_to_fatsecret_diary(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        _, _, version_id, meal_key = callback.data.split(":")
        version_uuid = uuid.UUID(version_id)
        meal = FATSECRET_MEAL_CALLBACKS.get(meal_key)
        if meal is None:
            await callback.answer("Unknown meal", show_alert=True)
            return
        if meal not in FATSECRET_DIARY_MEALS:
            await callback.answer("Unknown meal", show_alert=True)
            return

        inflight_key = (callback.from_user.id, version_uuid)
        if inflight_key in fatsecret_diary_inflight:
            await callback.answer(
                "This recipe is already being added to FatSecret. Please wait.",
                show_alert=True,
            )
            return
        fatsecret_diary_inflight.add(inflight_key)
        try:
            service = FatSecretDiaryService(settings=settings)
            try:
                async with AsyncSessionFactory() as session:
                    result = await service.add_version_to_diary(
                        session,
                        version_uuid,
                        telegram_user_id=callback.from_user.id,
                        meal=meal,
                    )
                    await session.commit()
            except (FatSecretClientError, ValueError) as exc:
                await callback.answer(
                    callback_error_text(
                        ValueError(f"FatSecret diary entry failed: {exc}")
                    ),
                    show_alert=True,
                )
                return
        finally:
            fatsecret_diary_inflight.discard(inflight_key)

        await callback.answer(
            f"Added 100 g to FatSecret: {result.meal}, today.",
            show_alert=True,
        )
        if callback.message and is_standalone_fatsecret_picker(
            callback.message.reply_markup, version_uuid
        ):
            with suppress(TelegramBadRequest):
                await callback.message.edit_reply_markup(reply_markup=None)
            schedule_fatsecret_cleanup(callback.message)

    @dispatcher.callback_query(F.data.startswith("fs:c:"))
    async def cancel_fatsecret_diary(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        await callback.answer("Cancelled")
        if callback.message:
            with suppress(TelegramBadRequest):
                await callback.message.edit_reply_markup(reply_markup=None)
            schedule_fatsecret_cleanup(callback.message)

    @dispatcher.callback_query(F.data.startswith("recipe:fatsecret:"))
    async def start_fatsecret_diary(callback: CallbackQuery) -> None:
        if callback.from_user.id not in settings.allowed_telegram_user_ids:
            await callback.answer("Not allowed", show_alert=True)
            return
        if not callback.message:
            await callback.answer(
                "Open a current recipe card to choose a FatSecret meal.",
                show_alert=True,
            )
            return
        _, _, version_id = callback.data.split(":")
        upgraded_markup, changed = upgrade_legacy_fatsecret_keyboard(
            callback.message.reply_markup,
            uuid.UUID(version_id),
        )
        if not changed:
            await callback.answer(
                "Meal buttons are already available on this recipe card.",
                show_alert=True,
            )
            return
        try:
            await callback.message.edit_reply_markup(reply_markup=upgraded_markup)
        except TelegramBadRequest as exc:
            await callback.answer(callback_error_text(exc), show_alert=True)
            return
        await callback.answer("Choose Breakfast, Lunch, or Dinner on this card.")

    @dispatcher.message(F.photo)
    async def label_photo(message: Message) -> None:
        if is_output_only_message(message):
            return
        if await deny_if_not_allowed(message):
            return
        if message.from_user is None or not message.photo:
            return
        async with AsyncSessionFactory() as session:
            active = await workflow.active_session(session, telegram_user_id=message.from_user.id)
        if active is None or active.state != TelegramRecipeSessionState.NEEDS_LABEL_PHOTO:
            await message.answer("Photo upload is only supported while adding a nutrition label.")
            return

        await show_message_loading(message, active, "Reading the nutrition label…")

        photo = message.photo[-1]
        telegram_file = await bot.get_file(photo.file_id)
        buffer = io.BytesIO()
        with timed_stage("telegram.label_download"):
            await bot.download_file(telegram_file.file_path, destination=buffer)
        image_bytes = buffer.getvalue()
        upload_dir = Path(settings.upload_dir) / "telegram-labels"
        upload_dir.mkdir(parents=True, exist_ok=True)
        local_path = upload_dir / f"{active.id}-{photo.file_unique_id}.jpg"
        with timed_stage("label.telegram_store"):
            local_path.write_bytes(image_bytes)

        try:
            extraction = await workflow.parser.extract_nutrition_label(
                image_bytes, mime_type="image/jpeg"
            )
        except GeminiRecipeParserError as exc:
            result = TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.NEEDS_LABEL_PHOTO,
                session=active,
                message="Please upload another nutrition label photo.",
            )
            await answer_workflow_result(
                message,
                result,
                notice=f"Could not extract this label: {exc}",
            )
            return

        async with AsyncSessionFactory() as session:
            result = await workflow.record_label_extraction(
                session,
                active.id,
                telegram_user_id=message.from_user.id,
                telegram_file_id=photo.file_id,
                local_path=str(local_path),
                extracted_json=extraction.model_dump(mode="json"),
            )
            await session.commit()
        await answer_workflow_result(message, result)

    @dispatcher.message(F.text)
    async def recipe_text(message: Message) -> None:
        if is_output_only_message(message):
            return
        if await deny_if_not_allowed(message):
            return
        if message.from_user is None or message.text is None:
            return
        if await food_review_admin(message.from_user.id) is not None:
            async with AsyncSessionFactory() as review_session:
                try:
                    review_answer = await FoodReviewService(settings).discuss(
                        review_session,
                        telegram_user_id=message.from_user.id,
                        question=message.text,
                    )
                    await review_session.commit()
                except GeminiRecipeParserError as exc:
                    await review_session.rollback()
                    await message.answer(f"Gemini could not answer this review question: {exc}")
                    return
            if review_answer is not None:
                await message.answer(review_answer)
                return
        display_name = message.from_user.full_name or message.from_user.username or "Telegram user"
        notice: str | None = None
        await bot.send_chat_action(chat_id=message.chat.id, action="typing")
        async with AsyncSessionFactory() as session:
            active = await workflow.active_session(session, telegram_user_id=message.from_user.id)
            if active and active.state == TelegramRecipeSessionState.NEEDS_TITLE:
                result = await workflow.set_title(
                    session,
                    active.id,
                    telegram_user_id=message.from_user.id,
                    title=message.text,
                )
            elif active and active.state == TelegramRecipeSessionState.NEEDS_FINAL_WEIGHT:
                result = await workflow.set_final_weight(
                    session,
                    active.id,
                    telegram_user_id=message.from_user.id,
                    text=message.text,
                )
            elif active and active.state == TelegramRecipeSessionState.NEEDS_CLARIFICATION:
                result = await workflow.resume_session(
                    session, active.id, telegram_user_id=message.from_user.id
                )
                notice = "Choose one of the food buttons below."
            elif active and active.state == TelegramRecipeSessionState.NEEDS_FOOD_MATCH:
                pending = active.pending_data or {}
                if pending.get("match_mode") == "awaiting_retry_query":
                    await show_message_loading(
                        message, active, "Searching local and external foods…"
                    )
                    result = await workflow.search_retry_food_name(
                        session,
                        active.id,
                        telegram_user_id=message.from_user.id,
                        query=message.text,
                    )
                elif pending.get("match_mode") == "awaiting_manual_nutrition":
                    try:
                        result = await workflow.record_manual_nutrition(
                            session,
                            active.id,
                            telegram_user_id=message.from_user.id,
                            text=message.text,
                        )
                    except ValueError as exc:
                        result = TelegramRecipeWorkflowResult(
                            status=TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION,
                            session=active,
                        )
                        notice = (
                            f"{exc}\nSend values per 100 g as "
                            "kcal / protein / fat / carbs.\n"
                            "Example: 350 / 12 / 8 / 55"
                        )
                elif pending.get("match_mode") == "manual_nutrition_review":
                    result = TelegramRecipeWorkflowResult(
                        status=TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION_REVIEW,
                        session=active,
                    )
                    notice = "Review the manual nutrition values with the buttons."
                elif pending.get("match_mode") == "external_review":
                    result = TelegramRecipeWorkflowResult(
                        status=TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW,
                        session=active,
                    )
                    notice = "Review the external food with the buttons below."
                else:
                    result = await workflow.resume_session(
                        session, active.id, telegram_user_id=message.from_user.id
                    )
                    notice = "Choose one of the food-match buttons below."
            elif active and active.state == TelegramRecipeSessionState.NEEDS_ALIAS_DECISION:
                result = TelegramRecipeWorkflowResult(
                    status=TelegramRecipeWorkflowStatus.NEEDS_ALIAS_DECISION,
                    session=active,
                )
                notice = "Choose whether to save the synonym below."
            elif active and active.state == TelegramRecipeSessionState.NEEDS_LABEL_PHOTO:
                result = TelegramRecipeWorkflowResult(
                    status=TelegramRecipeWorkflowStatus.NEEDS_LABEL_PHOTO,
                    session=active,
                )
                notice = "Send a photo rather than text for this step."
            elif active and active.state == TelegramRecipeSessionState.NEEDS_LABEL_REVIEW:
                result = TelegramRecipeWorkflowResult(
                    status=TelegramRecipeWorkflowStatus.NEEDS_LABEL_REVIEW,
                    session=active,
                )
                notice = "Review the extracted values with the buttons below."
            elif active and active.state == TelegramRecipeSessionState.UNRESOLVED:
                result = await workflow.resume_session(
                    session,
                    active.id,
                    telegram_user_id=message.from_user.id,
                )
            elif (
                active
                and active.state == TelegramRecipeSessionState.DRAFT_READY
                and active.parsed_json
                and VERSION_EDITOR_WARNING
                in RecipeParseResult.model_validate(active.parsed_json).warnings
                and (active.pending_data or {}).get("editor_mode")
                in {"mass", "add", "weight", "instructions", "fresh"}
            ):
                editor_mode = (active.pending_data or {})["editor_mode"]
                if editor_mode == "mass":
                    result = await workflow.set_editor_ingredient_mass(
                        session,
                        active.id,
                        telegram_user_id=message.from_user.id,
                        text=message.text,
                    )
                elif editor_mode == "add":
                    result = await workflow.add_editor_ingredient(
                        session,
                        active.id,
                        telegram_user_id=message.from_user.id,
                        text=message.text,
                    )
                elif editor_mode == "weight":
                    result = await workflow.set_editor_final_weight(
                        session,
                        active.id,
                        telegram_user_id=message.from_user.id,
                        text=message.text,
                    )
                elif editor_mode == "instructions":
                    result = await workflow.set_editor_instructions(
                        session,
                        active.id,
                        telegram_user_id=message.from_user.id,
                        text=message.text,
                    )
                else:
                    await show_message_loading(
                        message, active, "Parsing replacement recipe…"
                    )
                    result = await workflow.replace_editor_from_text(
                        session,
                        active.id,
                        telegram_user_id=message.from_user.id,
                        text=message.text,
                    )
            elif active and active.state == TelegramRecipeSessionState.DRAFT_READY:
                pending = dict(active.pending_data or {})
                pending["replacement_recipe_text"] = message.text
                active.pending_data = pending
                await session.commit()
                await deliver_tracked_workflow_message(
                    message,
                    workspace_prompt(
                        "Active recipe draft",
                        "Start a new recipe or continue the current draft?",
                    ),
                    reply_markup=InlineKeyboardMarkup(
                        inline_keyboard=[
                            [
                                InlineKeyboardButton(
                                    text="Start new",
                                    callback_data=f"recipe:new:replace:{active.id}",
                                ),
                                InlineKeyboardButton(
                                    text="Continue current",
                                    callback_data=f"recipe:new:keep:{active.id}",
                                ),
                            ],
                            [
                                InlineKeyboardButton(
                                    text="Cancel",
                                    callback_data=f"recipe:cancel:{active.id}",
                                )
                            ],
                        ]
                    ),
                    replace_current=True,
                    recipe_session=active,
                    parse_mode="HTML",
                )
                return
            else:
                loading_message = await message.answer(
                    loading_workspace_text("Parsing recipe…"),
                    reply_markup=None,
                    parse_mode="HTML",
                )
                result = await workflow.handle_recipe_text(
                    session,
                    telegram_user_id=message.from_user.id,
                    chat_id=message.chat.id,
                    username=message.from_user.username,
                    display_name=display_name,
                    text=message.text,
                )
                result.session.active_message_id = loading_message.message_id
            await session.commit()
        await answer_workflow_result(message, result, notice=notice)

    return dispatcher


async def _stop_telegram_polling(dispatcher: Dispatcher, polling_task: asyncio.Task) -> None:
    while not polling_task.done():
        stop_request = asyncio.create_task(dispatcher.stop_polling())
        try:
            # Startup can fail before aiogram installs its stopped signal. In that
            # case the polling task finishing must also release this waiter.
            await asyncio.wait([stop_request, polling_task], return_when=asyncio.FIRST_COMPLETED)
            if polling_task.done():
                break
            try:
                stop_request.result()
            except RuntimeError:
                # A shutdown signal can arrive before start_polling takes its lock.
                await asyncio.sleep(0)
        finally:
            stop_request.cancel()
            await asyncio.gather(stop_request, return_exceptions=True)
    await asyncio.gather(polling_task, return_exceptions=True)


async def run_bot(*, stop_event: asyncio.Event | None = None) -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    configure_timing_logging(settings.log_level)
    if not settings.telegram_bot_token:
        logging.warning("TELEGRAM_BOT_TOKEN is not set; bot process is idle.")
        while True:
            await asyncio.sleep(3600)

    mode = settings.telegram_update_mode.strip().casefold()
    if mode not in {"polling", "webhook"}:
        raise ValueError("TELEGRAM_UPDATE_MODE must be 'polling' or 'webhook'")
    if mode == "webhook":
        webhook_url = settings.telegram_webhook_url or ""
        if urlparse(webhook_url).scheme != "https":
            raise ValueError("TELEGRAM_WEBHOOK_URL must be a public HTTPS URL")
        if not settings.telegram_webhook_secret:
            raise ValueError("TELEGRAM_WEBHOOK_SECRET is required in webhook mode")

    own_signals = stop_event is None
    stop_event = stop_event if stop_event is not None else asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_signals = []
    if own_signals:
        for signum in (signal.SIGINT, signal.SIGTERM):
            with suppress(NotImplementedError):
                loop.add_signal_handler(signum, stop_event.set)
                installed_signals.append(signum)
    bot = Bot(settings.telegram_bot_token)
    bot.session.middleware(TelegramRequestTimingMiddleware())
    try:
        async with telegram_worker_lease(AsyncSessionFactory) as lease:
            dispatcher = await build_dispatcher(settings, bot)
            dispatcher.update.outer_middleware(TelegramInboxMiddleware(AsyncSessionFactory))
            worker = TelegramJobWorker(
                settings=settings, bot=bot, dispatcher=dispatcher,
                session_factory=AsyncSessionFactory,
            )
            if mode == "webhook":
                await bot.set_webhook(
                    settings.telegram_webhook_url,
                    secret_token=settings.telegram_webhook_secret,
                    allowed_updates=dispatcher.resolve_used_update_types(),
                )
            else:
                await bot.delete_webhook(drop_pending_updates=False)
            worker_task = asyncio.create_task(worker.run(
                process_inbox=True, stop_event=stop_event, lease=lease,
            ))
            polling_task = None
            if mode == "polling":
                polling_task = asyncio.create_task(dispatcher.start_polling(
                    bot, handle_as_tasks=False, handle_signals=False,
                    close_bot_session=False, durable_enqueue=True,
                ))
            stopped = asyncio.create_task(stop_event.wait())
            tasks = [worker_task, stopped] + ([polling_task] if polling_task else [])
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                # Stop intake before draining. Keep both the bot HTTP session and
                # singleton lease alive until all in-flight work has finished.
                stop_event.set()
                stopped.cancel()
                if polling_task is not None:
                    await _stop_telegram_polling(dispatcher, polling_task)
                await asyncio.gather(stopped, return_exceptions=True)
                await worker_task
    finally:
        await bot.session.close()
        for signum in installed_signals:
            loop.remove_signal_handler(signum)


def main() -> None:
    asyncio.run(run_bot())


if __name__ == "__main__":
    main()

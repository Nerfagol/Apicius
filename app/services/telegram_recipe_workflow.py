from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.models.foods import FoodAlias, FoodItem, FoodSource, FoodState
from app.models.integrations import LabelPhoto, LabelPhotoStatus
from app.models.recipes import RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.models.telegram import TelegramRecipeSession, TelegramRecipeSessionState
from app.models.users import User, UserRole
from app.observability import timed
from app.schemas.llm import NutritionLabelExtractResult, ParsedRecipeIngredient, RecipeParseResult
from app.services.external_foods import ExternalFoodCandidate, ExternalFoodSearch
from app.services.fatsecret_food_import import FatSecretCandidateError, FatSecretFoodImportService
from app.services.food_matcher import FoodMatcher, FoodMatchStatus
from app.services.food_resolver import FoodCandidate, FoodResolutionStatus, FoodResolver
from app.services.food_revisions import (
    OPTIONAL_NUTRITION_FIELDS,
    FoodNutritionRevisionInput,
    FoodRevisionService,
)
from app.services.label_ocr_service import LabelFoodCreationInput
from app.services.manual_nutrition import ManualNutritionInput, parse_manual_nutrition
from app.services.recipe_service import RecipeIngredientInput, RecipeService
from app.services.recipe_text_parser import (
    RecipeParseError,
    RecipeTextParser,
    normalize_recipe_category,
    normalize_recipe_parse_result,
)
from app.services.telegram_messages import is_risky_generic_ingredient
from app.services.unit_guardrails import UnitGuardrail


class TelegramRecipeWorkflowStatus(StrEnum):
    NEEDS_TITLE = "needs_title"
    NEEDS_FINAL_WEIGHT = "needs_final_weight"
    NEEDS_CLARIFICATION = "needs_clarification"
    NEEDS_FOOD_MATCH = "needs_food_match"
    NEEDS_ALIAS_DECISION = "needs_alias_decision"
    NEEDS_LABEL_PHOTO = "needs_label_photo"
    NEEDS_LABEL_REVIEW = "needs_label_review"
    NEEDS_EXTERNAL_FOOD_REVIEW = "needs_external_food_review"
    NEEDS_MANUAL_NUTRITION = "needs_manual_nutrition"
    NEEDS_MANUAL_NUTRITION_REVIEW = "needs_manual_nutrition_review"
    UNRESOLVED = "unresolved"
    DRAFT_READY = "draft_ready"
    VERSION_EDITOR = "version_editor"
    NEEDS_EDITOR_MASS = "needs_editor_mass"
    NEEDS_EDITOR_ADD = "needs_editor_add"
    NEEDS_EDITOR_INSTRUCTIONS = "needs_editor_instructions"
    NEEDS_FRESH_DESCRIPTION = "needs_fresh_description"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    ERROR = "error"


@dataclass(frozen=True)
class ClarificationRequest:
    ingredient_index: int
    raw_name: str
    candidates: list[FoodCandidate]


@dataclass(frozen=True)
class TelegramRecipeWorkflowResult:
    status: TelegramRecipeWorkflowStatus
    session: TelegramRecipeSession
    version: RecipeVersion | None = None
    clarification: ClarificationRequest | None = None
    unresolved_ingredients: list[str] = field(default_factory=list)
    message: str | None = None
    source_version_number: int | None = None


TERMINAL_STATES = {
    TelegramRecipeSessionState.CONFIRMED,
    TelegramRecipeSessionState.CANCELLED,
    TelegramRecipeSessionState.ERROR,
    TelegramRecipeSessionState.SUPERSEDED,
    TelegramRecipeSessionState.EXPIRED,
}

LOCAL_MATCH_PAGE_SIZE = 3
LOCAL_MATCH_LIMIT = 25
VERSION_EDITOR_WARNING = "telegram_version_editor"
VERSION_EDITOR_PAGE_SIZE = 5
VERSION_EDITOR_CONTEXT_KEYS = (
    "editor_page",
    "editor_after_add",
    "editor_ingredient_index",
    "nutrition_revision_food_item_id",
    "nutrition_revision_ingredient_index",
    "nutrition_revision_original",
)
EDITOR_INGREDIENT_INPUT_RE = re.compile(
    r"^\s*(?P<name>.+?)\s+(?P<mass>\d+(?:[.,]\d+)?)"
    r"\s*(?P<unit>[\wа-яА-Я]+)?\s*\.?\s*$",
    re.IGNORECASE,
)
EDITOR_INGREDIENT_FORMAT_MESSAGE = (
    "Include the ingredient mass in grams, for example Томатная эссенция 345 г."
)


class TelegramRecipeWorkflow:
    def __init__(
        self,
        settings: Settings,
        parser: RecipeTextParser | None = None,
        external_food_search: ExternalFoodSearch | None = None,
        fatsecret_food_import_service: FatSecretFoodImportService | None = None,
    ) -> None:
        self.settings = settings
        self.parser = parser or RecipeTextParser(settings)
        self.external_food_search = external_food_search or ExternalFoodSearch(settings)
        self.fatsecret_food_import_service = (
            fatsecret_food_import_service or FatSecretFoodImportService(settings)
        )
        self.recipe_service = RecipeService()

    @timed("recipe.workflow")
    async def handle_recipe_text(
        self,
        session: AsyncSession,
        *,
        telegram_user_id: int,
        chat_id: int,
        username: str | None,
        display_name: str,
        text: str,
    ) -> TelegramRecipeWorkflowResult:
        self._ensure_allowed(telegram_user_id)
        user = await self._get_or_create_user(
            session, telegram_user_id=telegram_user_id, username=username, display_name=display_name
        )
        existing = await self.active_session(session, telegram_user_id=telegram_user_id)
        if existing is not None:
            await self._delete_editor_draft(session, existing)
            existing.state = TelegramRecipeSessionState.SUPERSEDED
            existing.cancellation_reason = "replaced_by_new_recipe"
            await session.flush()
        try:
            parsed = await self.parser.parse(text)
        except RecipeParseError as exc:
            recipe_session = TelegramRecipeSession(
                telegram_user_id=telegram_user_id,
                chat_id=chat_id,
                state=TelegramRecipeSessionState.ERROR,
                raw_text=text,
                error_message=str(exc),
            )
            session.add(recipe_session)
            await session.flush()
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.ERROR,
                session=recipe_session,
                message=str(exc),
            )

        recipe_session = TelegramRecipeSession(
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            state=TelegramRecipeSessionState.NEEDS_TITLE,
            raw_text=text,
            parsed_json=parsed.model_dump(mode="json"),
            resolved_food_item_ids={},
        )
        session.add(recipe_session)
        await session.flush()
        return await self._continue_session(session, recipe_session, user)

    async def active_session(
        self, session: AsyncSession, *, telegram_user_id: int
    ) -> TelegramRecipeSession | None:
        return (
            await session.execute(
                select(TelegramRecipeSession)
                .where(
                    TelegramRecipeSession.telegram_user_id == telegram_user_id,
                    TelegramRecipeSession.state.not_in(TERMINAL_STATES),
                )
                .order_by(TelegramRecipeSession.updated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def resume_session(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
    ) -> TelegramRecipeWorkflowResult:
        self._ensure_allowed(telegram_user_id)
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        user = await self._get_user(session, telegram_user_id)
        if user is None:
            user = await self._get_or_create_user(
                session,
                telegram_user_id=telegram_user_id,
                username=None,
                display_name="Telegram user",
            )
        if (
            recipe_session.state == TelegramRecipeSessionState.DRAFT_READY
            and await self._is_version_editor(session, recipe_session)
        ):
            return await self._editor_result(session, recipe_session)
        saved = await self._resume_saved_matches(session, recipe_session)
        if saved is not None:
            return saved
        return await self._continue_session(session, recipe_session, user)

    async def _resume_saved_matches(
        self, session: AsyncSession, recipe_session: TelegramRecipeSession
    ) -> TelegramRecipeWorkflowResult | None:
        if recipe_session.state not in {
            TelegramRecipeSessionState.NEEDS_FOOD_MATCH,
            TelegramRecipeSessionState.NEEDS_CLARIFICATION,
        }:
            return None
        pending = recipe_session.pending_data or {}
        index = pending.get("pending_ingredient_index")
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        if (
            not isinstance(index, int) or not 0 <= index < len(parsed.ingredients)
            or pending.get("pending_raw_name") != parsed.ingredients[index].raw_name
            or str(index) in (recipe_session.resolved_food_item_ids or {})
        ):
            return None
        if pending.get("match_mode") == "external_review":
            try:
                self._pending_external_candidate(recipe_session)
            except (ValueError, TypeError, KeyError):
                return None
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW,
                session=recipe_session,
                message="Review this external food candidate.",
            )
        shown_ids = pending.get("shown_local_candidate_ids") or []
        if pending.get("match_mode") != "local_candidates" or not shown_ids:
            return None
        candidates = await self._food_candidates_by_ids(session, shown_ids)
        if len(candidates) != len(shown_ids):
            return None
        return TelegramRecipeWorkflowResult(
            status=(
                TelegramRecipeWorkflowStatus.NEEDS_CLARIFICATION
                if recipe_session.state == TelegramRecipeSessionState.NEEDS_CLARIFICATION
                else TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH
            ),
            session=recipe_session,
            clarification=ClarificationRequest(
                ingredient_index=index, raw_name=pending["pending_raw_name"], candidates=candidates,
            ),
        )

    async def start_version_edit(
        self,
        session: AsyncSession,
        source_version_id: uuid.UUID,
        *,
        telegram_user_id: int,
        chat_id: int,
        username: str | None,
        display_name: str,
    ) -> TelegramRecipeWorkflowResult:
        self._ensure_allowed(telegram_user_id)
        user = await self._get_or_create_user(
            session,
            telegram_user_id=telegram_user_id,
            username=username,
            display_name=display_name,
        )
        if user.role == UserRole.READONLY:
            raise PermissionError("Readonly accounts cannot edit recipes")
        if await self.active_session(session, telegram_user_id=telegram_user_id) is not None:
            raise ValueError("Finish or discard the active recipe first")
        source = (
            await session.execute(
                select(RecipeVersion)
                .where(
                    RecipeVersion.id == source_version_id,
                    RecipeVersion.status.in_(
                        {
                            RecipeVersionStatus.CONFIRMED,
                            RecipeVersionStatus.POSTED,
                            RecipeVersionStatus.FATSECRET_CREATED,
                        }
                    ),
                )
                .options(
                    selectinload(RecipeVersion.ingredients),
                    selectinload(RecipeVersion.family),
                )
            )
        ).scalar_one_or_none()
        if source is None or source.family.is_archived:
            raise ValueError("Recipe version is not available for editing")
        draft = await self.recipe_service.duplicate_as_draft(session, source.id)
        source_ingredients = sorted(source.ingredients, key=lambda item: item.sort_order)
        draft_ingredients = sorted(draft.ingredients, key=lambda item: item.sort_order)
        upgraded_names = [
            source_item.resolved_name or source_item.raw_text
            for source_item, draft_item in zip(
                source_ingredients, draft_ingredients, strict=True
            )
            if source_item.food_item_id != draft_item.food_item_id
        ]
        upgrade_message = None
        if upgraded_names:
            label = "ingredient" if len(upgraded_names) == 1 else "ingredients"
            pronoun = "its" if len(upgraded_names) == 1 else "their"
            names = ", ".join(dict.fromkeys(upgraded_names))
            upgrade_message = (
                f"Updated {len(upgraded_names)} {label} to {pronoun} latest nutrition "
                f"revision: {names}."
            )
        recipe_session = TelegramRecipeSession(
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            state=TelegramRecipeSessionState.DRAFT_READY,
            draft_recipe_version_id=draft.id,
            pending_data={"editor_mode": "menu", "editor_page": 0},
        )
        session.add(recipe_session)
        await session.flush()
        await self._restore_editor_from_draft(session, recipe_session)
        return await self._editor_result(
            session, recipe_session, message=upgrade_message
        )

    async def begin_editor_action(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        mode: str,
        ingredient_index: int | None = None,
        page: int | None = None,
    ) -> TelegramRecipeWorkflowResult:
        allowed_modes = {
            "menu",
            "ingredient",
            "mass",
            "add",
            "instructions",
            "fresh",
            "weight",
            "delete",
            "discard",
            "review",
        }
        if mode not in allowed_modes:
            raise ValueError("Unknown recipe editor action")
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        if ingredient_index is not None and not 0 <= ingredient_index < len(parsed.ingredients):
            raise ValueError("Recipe ingredient was not found")
        page_count = max(
            1,
            (len(parsed.ingredients) + VERSION_EDITOR_PAGE_SIZE - 1)
            // VERSION_EDITOR_PAGE_SIZE,
        )
        current_page = int(
            (recipe_session.pending_data or {}).get("editor_page", 0)
        )
        if page is not None and not 0 <= page < page_count:
            raise ValueError("Unknown recipe editor page")
        editor_page = min(max(page if page is not None else current_page, 0), page_count - 1)
        recipe_session.state = TelegramRecipeSessionState.DRAFT_READY
        recipe_session.pending_data = {
            "editor_mode": mode,
            "editor_page": editor_page,
            **(
                {"editor_ingredient_index": ingredient_index}
                if ingredient_index is not None
                else {}
            ),
        }
        await session.flush()
        return await self._editor_result(session, recipe_session)

    async def start_editor_nutrition_revision(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        ingredient_index: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        if not 0 <= ingredient_index < len(parsed.ingredients):
            raise ValueError("Recipe ingredient was not found")
        food_item_id = (recipe_session.resolved_food_item_ids or {}).get(
            str(ingredient_index)
        )
        if food_item_id is None:
            raise ValueError("Recipe ingredient food was not found")
        food = await FoodRevisionService().latest_revision(
            session, uuid.UUID(str(food_item_id))
        )
        if str(food.id) != str(food_item_id):
            raise ValueError("Recipe ingredient uses an outdated food revision")
        recipe_session.state = TelegramRecipeSessionState.DRAFT_READY
        recipe_session.pending_data = self._editor_pending(
            recipe_session,
            editor_mode="nutrition",
            editor_ingredient_index=ingredient_index,
            nutrition_revision_ingredient_index=ingredient_index,
            nutrition_revision_food_item_id=str(food.id),
            nutrition_revision_original={
                "name": food.canonical_name,
                "kcal_per_100g": str(food.kcal_per_100g),
                "protein_per_100g": str(food.protein_per_100g),
                "fat_per_100g": str(food.fat_per_100g),
                "carbs_per_100g": str(food.carbs_per_100g),
                "fiber_per_100g": (
                    str(food.fiber_per_100g)
                    if food.fiber_per_100g is not None
                    else None
                ),
                "sugar_per_100g": (
                    str(food.sugar_per_100g)
                    if food.sugar_per_100g is not None
                    else None
                ),
                "saturated_fat_per_100g": (
                    str(food.saturated_fat_per_100g)
                    if food.saturated_fat_per_100g is not None
                    else None
                ),
                "salt_per_100g": (
                    str(food.salt_per_100g)
                    if food.salt_per_100g is not None
                    else None
                ),
                "sodium_mg_per_100g": (
                    str(food.sodium_mg_per_100g)
                    if food.sodium_mg_per_100g is not None
                    else None
                ),
            },
        )
        await session.flush()
        return await self._editor_result(session, recipe_session)

    async def start_editor_nutrition_manual(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        pending = recipe_session.pending_data or {}
        if pending.get("nutrition_revision_food_item_id") is None:
            raise ValueError("Choose Change nutrition before entering values")
        return await self.start_manual_nutrition(
            session,
            session_id,
            telegram_user_id=telegram_user_id,
            ingredient_index=int(pending["nutrition_revision_ingredient_index"]),
        )

    async def start_editor_nutrition_label(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        pending = recipe_session.pending_data or {}
        if pending.get("nutrition_revision_food_item_id") is None:
            raise ValueError("Choose Change nutrition before uploading a label")
        return await self.start_label_upload(
            session,
            session_id,
            telegram_user_id=telegram_user_id,
            ingredient_index=int(pending["nutrition_revision_ingredient_index"]),
        )

    async def cancel_editor_nutrition_revision(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        pending = recipe_session.pending_data or {}
        if "nutrition_revision_ingredient_index" not in pending:
            raise ValueError("No nutrition correction is in progress")
        ingredient_index = int(pending["nutrition_revision_ingredient_index"])
        recipe_session.state = TelegramRecipeSessionState.DRAFT_READY
        recipe_session.pending_data = self._editor_pending(
            recipe_session,
            editor_mode="ingredient",
            editor_ingredient_index=ingredient_index,
            editor_after_add=False,
        )
        await session.flush()
        return await self._editor_result(session, recipe_session)

    async def set_editor_ingredient_mass(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        text: str,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        pending = recipe_session.pending_data or {}
        if pending.get("editor_mode") != "mass":
            raise ValueError("Choose an ingredient before changing its weight")
        index = int(pending["editor_ingredient_index"])
        if re.search(r"(?<!\w)-\s*\d", text):
            return await self._editor_result(
                session,
                recipe_session,
                message="Send a positive weight in grams, for example 450 g.",
            )
        result = UnitGuardrail().check_line(text)
        if not result.is_allowed or result.mass_g is None or result.mass_g <= 0:
            return await self._editor_result(
                session,
                recipe_session,
                message="Send a positive weight in grams, for example 450 g.",
            )
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        parsed.ingredients[index].mass_g = result.mass_g
        recipe_session.parsed_json = parsed.model_dump(mode="json")
        recipe_session.pending_data = self._editor_pending(
            recipe_session, editor_mode="menu"
        )
        user = await self._require_user(session, telegram_user_id)
        return await self._continue_session(session, recipe_session, user)

    async def add_editor_ingredient(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        text: str,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        if (recipe_session.pending_data or {}).get("editor_mode") != "add":
            raise ValueError("Choose Add ingredient before sending an ingredient")
        if re.search(r"(?<!\w)-\s*\d", text):
            return await self._editor_result(
                session,
                recipe_session,
                message="Ingredient weight must be greater than zero.",
            )
        input_match = EDITOR_INGREDIENT_INPUT_RE.fullmatch(text)
        if input_match is None:
            return await self._editor_result(
                session,
                recipe_session,
                message=EDITOR_INGREDIENT_FORMAT_MESSAGE,
            )
        raw_name = input_match.group("name").strip(" -:\t")
        if not raw_name:
            return await self._editor_result(
                session,
                recipe_session,
                message=EDITOR_INGREDIENT_FORMAT_MESSAGE,
            )
        mass_text = input_match.group("mass")
        unit = input_match.group("unit") or ""
        unit_result = UnitGuardrail().check_line(f"{mass_text} {unit}".strip())
        if not unit_result.is_allowed or unit_result.mass_g is None:
            return await self._editor_result(
                session,
                recipe_session,
                message="Only grams are allowed",
            )
        ingredient = ParsedRecipeIngredient(
            raw_name=raw_name,
            mass_g=unit_result.mass_g,
            unit_detected=unit_result.unit_detected or "implicit_g",
            confidence=Decimal("1"),
        )
        if ingredient.mass_g <= 0:
            return await self._editor_result(
                session,
                recipe_session,
                message="Ingredient weight must be greater than zero.",
            )
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        parsed.ingredients.append(ingredient)
        recipe_session.parsed_json = parsed.model_dump(mode="json")
        recipe_session.pending_data = self._editor_pending(
            recipe_session,
            editor_mode="resolving_add",
            editor_after_add=True,
        )
        user = await self._require_user(session, telegram_user_id)
        return await self._continue_session(session, recipe_session, user)

    async def delete_editor_ingredient(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        pending = recipe_session.pending_data or {}
        if pending.get("editor_mode") != "delete":
            raise ValueError("Choose an ingredient before deleting it")
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        if len(parsed.ingredients) <= 1:
            raise ValueError("A recipe must keep at least one ingredient")
        index = int(pending["editor_ingredient_index"])
        parsed.ingredients.pop(index)
        old_resolved = dict(recipe_session.resolved_food_item_ids or {})
        recipe_session.resolved_food_item_ids = {
            str(new_index): old_resolved[str(old_index)]
            for new_index, old_index in enumerate(
                old_index for old_index in range(len(parsed.ingredients) + 1) if old_index != index
            )
            if str(old_index) in old_resolved
        }
        recipe_session.parsed_json = parsed.model_dump(mode="json")
        page_count = max(
            1,
            (len(parsed.ingredients) + VERSION_EDITOR_PAGE_SIZE - 1)
            // VERSION_EDITOR_PAGE_SIZE,
        )
        recipe_session.pending_data = self._editor_pending(
            recipe_session,
            editor_mode="menu",
            editor_page=min(
                int((recipe_session.pending_data or {}).get("editor_page", 0)),
                page_count - 1,
            ),
            editor_after_add=False,
        )
        user = await self._require_user(session, telegram_user_id)
        return await self._continue_session(session, recipe_session, user)

    async def set_editor_final_weight(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        text: str,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        if (recipe_session.pending_data or {}).get("editor_mode") != "weight":
            raise ValueError("Choose Final weight before sending a value")
        if re.search(r"(?<!\w)-\s*\d", text):
            return await self._editor_result(
                session,
                recipe_session,
                message="Send a positive final cooked weight in grams.",
            )
        result = UnitGuardrail().check_line(text)
        if not result.is_allowed or result.mass_g is None or result.mass_g <= 0:
            return await self._editor_result(
                session,
                recipe_session,
                message="Send a positive final cooked weight in grams.",
            )
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        parsed.final_weight_g = result.mass_g
        recipe_session.parsed_json = parsed.model_dump(mode="json")
        recipe_session.pending_data = self._editor_pending(
            recipe_session, editor_mode="menu"
        )
        user = await self._require_user(session, telegram_user_id)
        return await self._continue_session(session, recipe_session, user)

    async def set_editor_instructions(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        text: str | None,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        if (recipe_session.pending_data or {}).get("editor_mode") != "instructions":
            raise ValueError("Choose Instructions before sending text")
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        parsed.comment = text.strip() if text and text.strip() else None
        recipe_session.parsed_json = parsed.model_dump(mode="json")
        recipe_session.pending_data = self._editor_pending(
            recipe_session, editor_mode="menu"
        )
        user = await self._require_user(session, telegram_user_id)
        return await self._continue_session(session, recipe_session, user)

    async def replace_editor_from_text(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        text: str,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        if (recipe_session.pending_data or {}).get("editor_mode") != "fresh":
            raise ValueError("Choose Use fresh description before sending recipe text")
        try:
            parsed = normalize_recipe_parse_result(await self.parser.parse(text))
        except RecipeParseError as exc:
            return await self._editor_result(
                session, recipe_session, message=str(exc)
            )
        current = RecipeParseResult.model_validate(recipe_session.parsed_json)
        parsed.recipe_title = current.recipe_title
        parsed.recipe_category = current.recipe_category
        parsed.warnings = [
            *[warning for warning in parsed.warnings if warning != VERSION_EDITOR_WARNING],
            VERSION_EDITOR_WARNING,
        ]
        recipe_session.raw_text = text
        recipe_session.parsed_json = parsed.model_dump(mode="json")
        recipe_session.resolved_food_item_ids = {}
        recipe_session.pending_data = self._editor_pending(
            recipe_session,
            editor_mode="resolving_fresh",
            editor_after_add=False,
        )
        user = await self._require_user(session, telegram_user_id)
        return await self._continue_session(session, recipe_session, user)

    async def return_to_editor(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        await self._restore_editor_from_draft(session, recipe_session)
        return await self._editor_result(session, recipe_session)

    async def refresh_version_editor_session(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await session.get(TelegramRecipeSession, session_id)
        if recipe_session is None or not await self._is_version_editor(
            session, recipe_session
        ):
            raise ValueError("Recipe version editor was not found")
        await self._restore_editor_from_draft(session, recipe_session)
        return await self._editor_result(session, recipe_session)

    async def abandon_version_edit(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        reason: str = "cancelled",
    ) -> TelegramRecipeSession:
        recipe_session = await self._get_owned_editor_session(
            session, session_id, telegram_user_id
        )
        await self._delete_editor_draft(session, recipe_session)
        recipe_session.state = TelegramRecipeSessionState.CANCELLED
        recipe_session.cancellation_reason = reason
        recipe_session.pending_data = None
        await session.flush()
        return recipe_session

    async def set_title(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        title: str,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        parsed.recipe_title = title.strip()
        recipe_session.parsed_json = parsed.model_dump(mode="json")
        user = await self._get_user(session, telegram_user_id)
        return await self._continue_session(session, recipe_session, user)

    async def resolve_food_from_web(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        ingredient_index: int,
        food_item_id: uuid.UUID,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(
            session, session_id, telegram_user_id
        )
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        if ingredient_index < 0 or ingredient_index >= len(parsed.ingredients):
            raise ValueError("Recipe ingredient was not found")
        selected_food = await session.get(FoodItem, food_item_id)
        if selected_food is None or selected_food.is_archived:
            raise ValueError("Food was not found")
        user = await self._get_user(session, telegram_user_id)
        if user is None:
            raise ValueError("Telegram user was not found")
        return await self._resolve_food_and_maybe_prompt_alias(
            session,
            recipe_session,
            user=user,
            ingredient_index=ingredient_index,
            raw_name=parsed.ingredients[ingredient_index].raw_name,
            food_item_id=selected_food.id,
            food_name=selected_food.canonical_name,
        )

    async def choose_suggested_candidate(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        ingredient_index: int,
        candidate_index: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        ingredient = parsed.ingredients[ingredient_index]
        pending = dict(recipe_session.pending_data or {})
        raw_name = pending.get("pending_raw_name") or ingredient.raw_name
        if pending.get("match_mode") == "local_candidates":
            candidate = await self._saved_local_candidate(
                session, recipe_session, ingredient_index, candidate_index
            )
            suggestions = [candidate]
            candidate_index = 0
        else:
            suggestions = await self._shown_local_candidates(session, recipe_session)
        if not suggestions:
            candidates = await self._food_candidates(session)
            suggestions = await self._suggestions(session, ingredient.raw_name, candidates)
        try:
            candidate = suggestions[candidate_index]
        except IndexError as exc:
            raise ValueError("Unknown suggested food choice") from exc

        user = await self._get_user(session, telegram_user_id)
        return await self._resolve_food_and_maybe_prompt_alias(
            session,
            recipe_session,
            user=user,
            ingredient_index=ingredient_index,
            raw_name=raw_name,
            food_item_id=candidate.food_item_id,
            food_name=candidate.canonical_name,
        )

    async def start_review_ingredient_edit(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        ingredient_index: int,
    ) -> TelegramRecipeWorkflowResult:
        self._ensure_allowed(telegram_user_id)
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        if recipe_session.draft_recipe_version_id is None:
            raise ValueError("No draft recipe is ready to edit")
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        try:
            ingredient = parsed.ingredients[ingredient_index]
        except IndexError as exc:
            raise ValueError("Unknown ingredient") from exc
        candidates = await self._local_candidates_for_query(session, ingredient.raw_name)
        return await self._store_local_match_result(
            session,
            recipe_session,
            ingredient_index=ingredient_index,
            raw_name=ingredient.raw_name,
            search_query=ingredient.raw_name,
            candidates=candidates,
            message=(
                f"Editing ingredient: {ingredient.raw_name}. "
                "Choose a replacement or use another option."
            ),
        )

    async def show_more_food_matches(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        page = int(pending.get("local_candidate_page", 0)) + 1
        return await self.show_food_match_page(
            session,
            session_id,
            telegram_user_id=telegram_user_id,
            page=page,
        )

    async def show_food_match_page(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        page: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        if pending.get("match_mode") != "local_candidates":
            raise ValueError("Ingredient matches are no longer available")
        ingredient_index = int(pending["pending_ingredient_index"])
        raw_name = pending["pending_raw_name"]
        candidate_ids = list(pending.get("local_candidate_ids") or [])
        if page < 0:
            raise ValueError("Unknown ingredient match page")
        shown_ids = candidate_ids[
            page * LOCAL_MATCH_PAGE_SIZE : (page + 1) * LOCAL_MATCH_PAGE_SIZE
        ]
        if not shown_ids:
            raise ValueError("Unknown ingredient match page")
        candidates = await self._food_candidates_by_ids(session, shown_ids)
        if len(candidates) != len(shown_ids):
            raise ValueError("These matches have changed. Please refresh the matches.")
        pending["local_candidate_page"] = page
        pending["shown_local_candidate_ids"] = shown_ids
        recipe_session.pending_data = pending
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH,
            session=recipe_session,
            clarification=ClarificationRequest(
                ingredient_index=ingredient_index,
                raw_name=raw_name,
                candidates=candidates,
            ),
        )

    async def start_retry_food_name(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        ingredient_index: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        ingredient = parsed.ingredients[ingredient_index]
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session,
            {
                "match_mode": "awaiting_retry_query",
                "pending_ingredient_index": ingredient_index,
                "pending_raw_name": ingredient.raw_name,
            },
        )
        recipe_session.state = TelegramRecipeSessionState.NEEDS_FOOD_MATCH
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH,
            session=recipe_session,
            message="Send another name to search for this ingredient.",
        )

    async def search_retry_food_name(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        query: str,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        ingredient_index = int(pending["pending_ingredient_index"])
        raw_name = pending["pending_raw_name"]
        candidates = await self._local_candidates_for_query(session, query)
        if not candidates:
            return await self._start_external_food_search_for_ingredient(
                session,
                recipe_session,
                ingredient_index=ingredient_index,
                raw_name=raw_name,
                query=query,
                not_found_message="No external food candidates found.",
            )
        return await self._store_local_match_result(
            session,
            recipe_session,
            ingredient_index=ingredient_index,
            raw_name=raw_name,
            search_query=query,
            candidates=candidates,
        )

    async def start_external_food_search(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        ingredient_index: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        pending = dict(recipe_session.pending_data or {})
        ingredient = parsed.ingredients[ingredient_index]
        raw_name = pending.get("pending_raw_name") or ingredient.raw_name
        query = pending.get("search_query") or raw_name
        return await self._start_external_food_search_for_ingredient(
            session,
            recipe_session,
            ingredient_index=ingredient_index,
            raw_name=raw_name,
            query=query,
            not_found_message="No external food candidates found.",
        )

    async def next_external_food_candidate(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        candidates = pending.get("external_candidates") or []
        current = int(pending.get("external_candidate_index", 0))
        if current + 1 < len(candidates):
            pending["external_candidate_index"] = current + 1
            recipe_session.pending_data = pending
            await session.flush()
            message = "Review this external food candidate."
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW,
                session=recipe_session,
                message=message,
            )

        query = (
            pending.get("external_search_query")
            or pending.get("search_query")
            or pending["pending_raw_name"]
        )
        next_provider_index = pending.get("external_next_provider_index")
        if isinstance(next_provider_index, int):
            next_candidates, following_provider_index = await self._search_external_candidates(
                query, start_provider_index=next_provider_index
            )
            if next_candidates:
                pending["external_candidates"] = [
                    candidate.model_dump() for candidate in next_candidates
                ]
                pending["external_candidate_index"] = 0
                pending["external_next_provider_index"] = following_provider_index
                recipe_session.pending_data = pending
                await session.flush()
                return TelegramRecipeWorkflowResult(
                    status=TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW,
                    session=recipe_session,
                    message="Review this external food candidate.",
                )

        raw_name = pending["pending_raw_name"]
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session,
            {
                "match_mode": "external_empty",
                "pending_ingredient_index": int(pending["pending_ingredient_index"]),
                "pending_raw_name": raw_name,
                "search_query": pending.get("search_query") or raw_name,
                "external_search_query": query,
            },
        )
        recipe_session.state = TelegramRecipeSessionState.UNRESOLVED
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.UNRESOLVED,
            session=recipe_session,
            unresolved_ingredients=[raw_name],
            message="No more external candidates.",
        )

    async def skip_external_food(
        self, session: AsyncSession, session_id: uuid.UUID, *, telegram_user_id: int
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        raw_name = pending["pending_raw_name"]
        ingredient_index = int(pending["pending_ingredient_index"])
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session,
            {
                "match_mode": "external_skipped",
                "pending_ingredient_index": ingredient_index,
                "pending_raw_name": raw_name,
                "search_query": pending.get("search_query") or raw_name,
                "external_search_query": pending.get("external_search_query"),
            },
        )
        recipe_session.state = TelegramRecipeSessionState.UNRESOLVED
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.UNRESOLVED,
            session=recipe_session,
            unresolved_ingredients=[raw_name],
        )

    async def accept_external_food(
        self, session: AsyncSession, session_id: uuid.UUID, *, telegram_user_id: int
    ) -> TelegramRecipeWorkflowResult:
        self._ensure_allowed(telegram_user_id)
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        user = await self._get_user(session, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        candidate = self._pending_external_candidate(recipe_session)
        ingredient_index = int(pending["pending_ingredient_index"])
        raw_name = pending["pending_raw_name"]
        if candidate.source == FoodSource.FATSECRET:
            token = (candidate.provider_data or {}).get("candidate_token")
            if not token:
                raise ValueError("FatSecret candidate data is incomplete")
            try:
                fatsecret_candidate = self.fatsecret_food_import_service.unsign(token)
            except FatSecretCandidateError as exc:
                raise ValueError(str(exc)) from exc
            food = await self.fatsecret_food_import_service.resolve_food(
                session,
                fatsecret_candidate,
                created_by=user.id if user else None,
            )
        else:
            food = FoodItem(
                canonical_name=candidate.canonical_name,
                state=candidate.state,
                kcal_per_100g=candidate.kcal_per_100g,
                protein_per_100g=candidate.protein_per_100g,
                fat_per_100g=candidate.fat_per_100g,
                carbs_per_100g=candidate.carbs_per_100g,
                fiber_per_100g=candidate.fiber_per_100g,
                sugar_per_100g=candidate.sugar_per_100g,
                saturated_fat_per_100g=candidate.saturated_fat_per_100g,
                salt_per_100g=candidate.salt_per_100g,
                sodium_mg_per_100g=candidate.sodium_mg_per_100g,
                source=candidate.source,
                source_reference=candidate.source_reference,
                confidence=candidate.confidence,
                notes=(
                    f"Imported from {candidate.source.value} after Telegram review."
                    if candidate.brand_or_category is None
                    else (
                        f"Imported from {candidate.source.value} after Telegram review: "
                        f"{candidate.brand_or_category}."
                    )
                ),
                created_by=user.id if user else None,
            )
            session.add(food)
            await session.flush()
        return await self._resolve_food_and_maybe_prompt_alias(
            session,
            recipe_session,
            user=user,
            ingredient_index=ingredient_index,
            raw_name=raw_name,
            food_item_id=food.id,
            food_name=food.canonical_name,
        )

    async def start_manual_nutrition(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        ingredient_index: int,
    ) -> TelegramRecipeWorkflowResult:
        self._ensure_allowed(telegram_user_id)
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        pending = dict(recipe_session.pending_data or {})
        ingredient = parsed.ingredients[ingredient_index]
        raw_name = pending.get("pending_raw_name") or ingredient.raw_name
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session,
            {
                "match_mode": "awaiting_manual_nutrition",
                "pending_ingredient_index": ingredient_index,
                "pending_raw_name": raw_name,
            },
        )
        recipe_session.state = TelegramRecipeSessionState.NEEDS_FOOD_MATCH
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION,
            session=recipe_session,
            message=(
                "Send values per 100 g as kcal / protein / fat / carbs.\n"
                "Example: 350 / 12 / 8 / 55"
            ),
        )

    async def record_manual_nutrition(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        text: str,
    ) -> TelegramRecipeWorkflowResult:
        self._ensure_allowed(telegram_user_id)
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        if pending.get("match_mode") != "awaiting_manual_nutrition":
            raise ValueError("No manual nutrition entry is pending")
        raw_name = pending["pending_raw_name"]
        parsed = parse_manual_nutrition(text, fallback_name=raw_name)
        pending["match_mode"] = "manual_nutrition_review"
        pending["manual_nutrition"] = parsed.model_dump()
        recipe_session.pending_data = pending
        recipe_session.state = TelegramRecipeSessionState.NEEDS_FOOD_MATCH
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION_REVIEW,
            session=recipe_session,
            message=f"Review manual nutrition for {parsed.name}.",
        )

    async def retry_manual_nutrition(
        self, session: AsyncSession, session_id: uuid.UUID, *, telegram_user_id: int
    ) -> TelegramRecipeWorkflowResult:
        self._ensure_allowed(telegram_user_id)
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        ingredient_index = int(pending["pending_ingredient_index"])
        raw_name = pending["pending_raw_name"]
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session,
            {
                "match_mode": "awaiting_manual_nutrition",
                "pending_ingredient_index": ingredient_index,
                "pending_raw_name": raw_name,
            },
        )
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION,
            session=recipe_session,
            message=(
                "Send values per 100 g as kcal / protein / fat / carbs.\n"
                "Example: 350 / 12 / 8 / 55"
            ),
        )

    async def accept_manual_nutrition(
        self, session: AsyncSession, session_id: uuid.UUID, *, telegram_user_id: int
    ) -> TelegramRecipeWorkflowResult:
        self._ensure_allowed(telegram_user_id)
        recipe_session = await self._get_owned_session(
            session, session_id, telegram_user_id, lock=True
        )
        user = await self._get_user(session, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        if pending.get("match_mode") != "manual_nutrition_review":
            raise ValueError(
                "This manual nutrition review has already been handled. "
                "Continue with the latest bot message."
            )
        manual = ManualNutritionInput.model_validate(pending.get("manual_nutrition") or {})
        ingredient_index = int(pending["pending_ingredient_index"])
        raw_name = pending["pending_raw_name"]
        if pending.get("nutrition_revision_food_item_id") is not None:
            revised = await FoodRevisionService().create_revision(
                session,
                source_food_item_id=uuid.UUID(
                    pending["nutrition_revision_food_item_id"]
                ),
                nutrition=FoodNutritionRevisionInput(
                    kcal_per_100g=manual.kcal_per_100g,
                    protein_per_100g=manual.protein_per_100g,
                    fat_per_100g=manual.fat_per_100g,
                    carbs_per_100g=manual.carbs_per_100g,
                    source=FoodSource.MANUAL,
                    source_reference="telegram_manual_revision",
                    confidence=Decimal("0.700"),
                    notes="Created from a Telegram nutrition correction.",
                ),
                actor_id=user.id if user else None,
            )
            return await self._finish_editor_nutrition_revision(
                session,
                recipe_session,
                user=user,
                revised_food=revised,
                ingredient_index=ingredient_index,
            )
        food = FoodItem(
            canonical_name=manual.name,
            state=FoodState.PACKAGED,
            kcal_per_100g=manual.kcal_per_100g,
            protein_per_100g=manual.protein_per_100g,
            fat_per_100g=manual.fat_per_100g,
            carbs_per_100g=manual.carbs_per_100g,
            source=FoodSource.MANUAL,
            source_reference="telegram_manual",
            confidence=Decimal("0.700"),
            notes="Created from Telegram manual nutrition entry.",
            created_by=user.id if user else None,
        )
        session.add(food)
        await session.flush()
        return await self._resolve_food_and_maybe_prompt_alias(
            session,
            recipe_session,
            user=user,
            ingredient_index=ingredient_index,
            raw_name=raw_name,
            food_item_id=food.id,
            food_name=food.canonical_name,
        )

    async def answer_alias_decision(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        save_alias: bool,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        raw_name = pending.get("pending_raw_name")
        food_item_id = pending.get("pending_food_item_id")
        if raw_name is None or food_item_id is None:
            raise ValueError("No synonym decision is pending")
        if save_alias and not is_risky_generic_ingredient(raw_name):
            await self._save_alias(session, uuid.UUID(food_item_id), raw_name)
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session, {}
        )
        user = await self._get_user(session, telegram_user_id)
        return await self._continue_session(session, recipe_session, user)

    async def start_label_upload(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        ingredient_index: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        ingredient = parsed.ingredients[ingredient_index]
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session,
            {
                "pending_ingredient_index": ingredient_index,
                "pending_raw_name": ingredient.raw_name,
            },
        )
        recipe_session.state = TelegramRecipeSessionState.NEEDS_LABEL_PHOTO
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_LABEL_PHOTO,
            session=recipe_session,
            message=f"Please upload a nutrition label photo for '{ingredient.raw_name}'.",
        )

    async def record_label_extraction(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        telegram_file_id: str,
        local_path: str,
        extracted_json: dict,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        user = await self._get_user(session, telegram_user_id)
        extraction = NutritionLabelExtractResult.model_validate(extracted_json)
        label_photo = LabelPhoto(
            uploaded_by=user.id if user else None,
            telegram_file_id=telegram_file_id,
            local_path=local_path,
            extracted_json=extraction.model_dump(mode="json"),
            confidence=extraction.confidence,
            status=LabelPhotoStatus.NEEDS_REVIEW,
        )
        session.add(label_photo)
        await session.flush()
        pending = dict(recipe_session.pending_data or {})
        pending["pending_label_photo_id"] = str(label_photo.id)
        pending["pending_extraction"] = extraction.model_dump(mode="json")
        recipe_session.pending_data = pending
        recipe_session.state = TelegramRecipeSessionState.NEEDS_LABEL_REVIEW
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_LABEL_REVIEW,
            session=recipe_session,
            message="Please review the extracted label values.",
        )

    async def accept_label_food(
        self, session: AsyncSession, session_id: uuid.UUID, *, telegram_user_id: int
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(
            session, session_id, telegram_user_id, lock=True
        )
        if recipe_session.state != TelegramRecipeSessionState.NEEDS_LABEL_REVIEW:
            raise ValueError(
                "This label review has already been handled. Continue with the latest bot message."
            )
        user = await self._get_user(session, telegram_user_id)
        pending = dict(recipe_session.pending_data or {})
        extraction = NutritionLabelExtractResult.model_validate(pending.get("pending_extraction"))
        label_photo_id = uuid.UUID(pending["pending_label_photo_id"])
        ingredient_index = int(pending["pending_ingredient_index"])
        raw_name = pending["pending_raw_name"]
        creation = LabelFoodCreationInput.from_extraction(
            extraction,
            fallback_name=raw_name,
            source_reference=label_photo_id,
        )
        if pending.get("nutrition_revision_food_item_id") is not None:
            replace_optional_fields = frozenset(
                field_name
                for field_name in OPTIONAL_NUTRITION_FIELDS
                if getattr(extraction, field_name) is not None
            )
            revised = await FoodRevisionService().create_revision(
                session,
                source_food_item_id=uuid.UUID(
                    pending["nutrition_revision_food_item_id"]
                ),
                nutrition=FoodNutritionRevisionInput(
                    kcal_per_100g=creation.kcal_per_100g,
                    protein_per_100g=creation.protein_per_100g,
                    fat_per_100g=creation.fat_per_100g,
                    carbs_per_100g=creation.carbs_per_100g,
                    fiber_per_100g=creation.fiber_per_100g,
                    sugar_per_100g=creation.sugar_per_100g,
                    saturated_fat_per_100g=creation.saturated_fat_per_100g,
                    salt_per_100g=creation.salt_per_100g,
                    sodium_mg_per_100g=creation.sodium_mg_per_100g,
                    replace_optional_fields=replace_optional_fields,
                    source=FoodSource.LABEL_PHOTO,
                    source_reference=creation.source_reference,
                    confidence=creation.confidence,
                    notes="Created from a Telegram nutrition-label correction.",
                ),
                actor_id=user.id if user else None,
                label_photo_id=label_photo_id,
            )
            return await self._finish_editor_nutrition_revision(
                session,
                recipe_session,
                user=user,
                revised_food=revised,
                ingredient_index=ingredient_index,
            )
        food = FoodItem(
            canonical_name=creation.canonical_name,
            state=FoodState.PACKAGED,
            kcal_per_100g=creation.kcal_per_100g,
            protein_per_100g=creation.protein_per_100g,
            fat_per_100g=creation.fat_per_100g,
            carbs_per_100g=creation.carbs_per_100g,
            fiber_per_100g=creation.fiber_per_100g,
            sugar_per_100g=creation.sugar_per_100g,
            saturated_fat_per_100g=creation.saturated_fat_per_100g,
            salt_per_100g=creation.salt_per_100g,
            sodium_mg_per_100g=creation.sodium_mg_per_100g,
            source=FoodSource.LABEL_PHOTO,
            source_reference=creation.source_reference,
            confidence=creation.confidence,
            created_by=user.id if user else None,
        )
        session.add(food)
        await session.flush()
        label_photo = await session.get(LabelPhoto, label_photo_id)
        if label_photo is not None:
            label_photo.status = LabelPhotoStatus.ACCEPTED
            label_photo.linked_food_item_id = food.id
        return await self._resolve_food_and_maybe_prompt_alias(
            session,
            recipe_session,
            user=user,
            ingredient_index=ingredient_index,
            raw_name=raw_name,
            food_item_id=food.id,
            food_name=food.canonical_name,
        )

    async def reject_label_food(
        self, session: AsyncSession, session_id: uuid.UUID, *, telegram_user_id: int
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(
            session, session_id, telegram_user_id, lock=True
        )
        if recipe_session.state != TelegramRecipeSessionState.NEEDS_LABEL_REVIEW:
            raise ValueError(
                "This label review has already been handled. Continue with the latest bot message."
            )
        pending = dict(recipe_session.pending_data or {})
        label_photo_id = pending.get("pending_label_photo_id")
        if label_photo_id:
            label_photo = await session.get(LabelPhoto, uuid.UUID(label_photo_id))
            if label_photo is not None:
                label_photo.status = LabelPhotoStatus.REJECTED
        ingredient_index = int(pending["pending_ingredient_index"])
        raw_name = pending["pending_raw_name"]
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session,
            {
                "pending_ingredient_index": ingredient_index,
                "pending_raw_name": raw_name,
            },
        )
        recipe_session.state = TelegramRecipeSessionState.NEEDS_LABEL_PHOTO
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_LABEL_PHOTO,
            session=recipe_session,
            message=f"Upload another nutrition label photo for '{raw_name}'.",
        )

    async def _finish_editor_nutrition_revision(
        self,
        session: AsyncSession,
        recipe_session: TelegramRecipeSession,
        *,
        user: User | None,
        revised_food: FoodItem,
        ingredient_index: int,
    ) -> TelegramRecipeWorkflowResult:
        if user is None:
            raise ValueError("Telegram user was not found")
        pending = recipe_session.pending_data or {}
        source_food_item_id = pending.get("nutrition_revision_food_item_id")
        if source_food_item_id is None:
            raise ValueError("No nutrition correction is in progress")
        resolved = dict(recipe_session.resolved_food_item_ids or {})
        recipe_session.resolved_food_item_ids = {
            index: (
                str(revised_food.id)
                if str(food_id) == str(source_food_item_id)
                else str(food_id)
            )
            for index, food_id in resolved.items()
        }
        recipe_session.pending_data = self._editor_pending(
            recipe_session,
            editor_mode="menu",
            editor_after_add=False,
        )
        await self._continue_session(session, recipe_session, user)
        recipe_session.pending_data = self._editor_pending(
            recipe_session,
            editor_mode="ingredient",
            editor_ingredient_index=ingredient_index,
            editor_after_add=False,
        )
        await session.flush()
        return await self._editor_result(
            session,
            recipe_session,
            message=(
                f"Created a new nutrition revision for {revised_food.canonical_name}."
            ),
        )

    async def set_final_weight(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        text: str,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        result = UnitGuardrail().check_line(text)
        if not result.is_allowed or result.mass_g is None:
            recipe_session.state = TelegramRecipeSessionState.NEEDS_FINAL_WEIGHT
            await session.flush()
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.NEEDS_FINAL_WEIGHT,
                session=recipe_session,
                message=result.message,
            )
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        parsed.final_weight_g = result.mass_g
        recipe_session.parsed_json = parsed.model_dump(mode="json")
        user = await self._get_user(session, telegram_user_id)
        return await self._continue_session(session, recipe_session, user)

    async def choose_candidate(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        *,
        telegram_user_id: int,
        ingredient_index: int,
        candidate_index: int,
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        pending = dict(recipe_session.pending_data or {})
        if pending.get("match_mode") == "local_candidates":
            candidate = await self._saved_local_candidate(
                session, recipe_session, ingredient_index, candidate_index
            )
            candidates = [candidate]
            candidate_index = 0
        else:
            all_candidates = await self._food_candidates(session)
            resolution = FoodResolver(all_candidates).resolve(
                parsed.ingredients[ingredient_index].raw_name
            )
            if resolution.status != FoodResolutionStatus.NEEDS_CLARIFICATION:
                raise ValueError("Ingredient is not waiting for clarification")
            candidates = resolution.candidates
        try:
            candidate = candidates[candidate_index]
        except IndexError as exc:
            raise ValueError("Unknown clarification choice") from exc
        user = await self._get_user(session, telegram_user_id)
        return await self._resolve_food_and_maybe_prompt_alias(
            session,
            recipe_session,
            user=user,
            ingredient_index=ingredient_index,
            raw_name=pending.get("pending_raw_name")
            or parsed.ingredients[ingredient_index].raw_name,
            food_item_id=candidate.food_item_id,
            food_name=candidate.canonical_name,
        )

    async def confirm_session(
        self, session: AsyncSession, session_id: uuid.UUID, *, telegram_user_id: int
    ) -> TelegramRecipeWorkflowResult:
        recipe_session = await self._get_owned_session(session, session_id, telegram_user_id)
        if recipe_session.draft_recipe_version_id is None:
            raise ValueError("No draft recipe is ready to confirm")
        version = await self.recipe_service.confirm_version(
            session, recipe_session.draft_recipe_version_id
        )
        version = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.id == version.id)
                .options(
                    selectinload(RecipeVersion.ingredients).selectinload(
                        RecipeIngredient.food_item
                    )
                )
            )
        ).scalar_one()
        recipe_session.state = TelegramRecipeSessionState.CONFIRMED
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.CONFIRMED,
            session=recipe_session,
            version=version,
        )

    async def cancel_active_session(
        self, session: AsyncSession, *, telegram_user_id: int, reason: str = "cancelled"
    ) -> TelegramRecipeSession | None:
        recipe_session = await self.active_session(session, telegram_user_id=telegram_user_id)
        if recipe_session is None:
            return None
        await self._delete_editor_draft(session, recipe_session)
        recipe_session.state = TelegramRecipeSessionState.CANCELLED
        recipe_session.cancellation_reason = reason
        await session.flush()
        return recipe_session

    async def discard_active_session(
        self,
        session: AsyncSession,
        *,
        telegram_user_id: int,
        reason: str = "cancelled",
    ) -> TelegramRecipeSession | None:
        recipe_session = await self.active_session(
            session, telegram_user_id=telegram_user_id
        )
        if recipe_session is None:
            return None
        if recipe_session.draft_recipe_version_id is not None:
            version = await session.get(
                RecipeVersion, recipe_session.draft_recipe_version_id
            )
            if version is not None and version.status == RecipeVersionStatus.DRAFT:
                version_id = version.id
                family_id = version.recipe_family_id
                recipe_session.draft_recipe_version_id = None
                await session.flush()
                await self.recipe_service.delete_version(
                    session, version_id, recipe_family_id=family_id
                )
        recipe_session.state = TelegramRecipeSessionState.CANCELLED
        recipe_session.cancellation_reason = reason
        recipe_session.pending_data = None
        await session.flush()
        return recipe_session

    @timed("recipe.continue")
    async def _continue_session(
        self, session: AsyncSession, recipe_session: TelegramRecipeSession, user: User
    ) -> TelegramRecipeWorkflowResult:
        parsed = normalize_recipe_parse_result(
            RecipeParseResult.model_validate(recipe_session.parsed_json)
        )
        recipe_session.parsed_json = parsed.model_dump(mode="json")
        if not parsed.recipe_title:
            recipe_session.state = TelegramRecipeSessionState.NEEDS_TITLE
            await session.flush()
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.NEEDS_TITLE,
                session=recipe_session,
                message="Please send a recipe title.",
            )
        if not parsed.ingredients:
            message = "Please send at least one ingredient in grams."
            recipe_session.state = TelegramRecipeSessionState.ERROR
            recipe_session.error_message = message
            await session.flush()
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.ERROR,
                session=recipe_session,
                message=message,
            )
        if parsed.final_weight_g is None:
            recipe_session.state = TelegramRecipeSessionState.NEEDS_FINAL_WEIGHT
            await session.flush()
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.NEEDS_FINAL_WEIGHT,
                session=recipe_session,
                message="Please send final cooked weight in grams.",
            )

        candidates = await self._food_candidates(session)
        resolved = dict(recipe_session.resolved_food_item_ids or {})
        unresolved: list[str] = []
        inputs: list[RecipeIngredientInput] = []

        for index, ingredient in enumerate(parsed.ingredients):
            resolved_id = resolved.get(str(index))
            if resolved_id is None:
                resolution = FoodMatcher(candidates).match(ingredient.raw_name)
                if resolution.status == FoodMatchStatus.RESOLVED:
                    resolved_id = resolution.food_item_id
                    resolved[str(index)] = resolved_id
                elif resolution.status == FoodMatchStatus.NEEDS_CLARIFICATION:
                    recipe_session.state = TelegramRecipeSessionState.NEEDS_CLARIFICATION
                    recipe_session.resolved_food_item_ids = resolved
                    candidate_ids = [
                        candidate.food_item_id for candidate in resolution.candidates
                    ]
                    recipe_session.pending_data = self._pending_with_editor_context(
                        recipe_session,
                        {
                            "match_mode": "local_candidates",
                            "pending_ingredient_index": index,
                            "pending_raw_name": ingredient.raw_name,
                            "search_query": ingredient.raw_name,
                            "local_candidate_ids": candidate_ids,
                            "shown_local_candidate_ids": candidate_ids[
                                :LOCAL_MATCH_PAGE_SIZE
                            ],
                            "local_candidate_page": 0,
                        },
                    )
                    await session.flush()
                    return TelegramRecipeWorkflowResult(
                        status=TelegramRecipeWorkflowStatus.NEEDS_CLARIFICATION,
                        session=recipe_session,
                        clarification=ClarificationRequest(
                            ingredient_index=index,
                            raw_name=ingredient.raw_name,
                            candidates=resolution.candidates,
                        ),
                    )
                elif resolution.status == FoodMatchStatus.SUGGESTED:
                    suggestions = await self._local_candidates_for_query(
                        session, ingredient.raw_name
                    )
                    return await self._store_local_match_result(
                        session,
                        recipe_session,
                        ingredient_index=index,
                        raw_name=ingredient.raw_name,
                        search_query=ingredient.raw_name,
                        candidates=suggestions,
                    )
                else:
                    pending = recipe_session.pending_data or {}
                    if pending.get("match_mode") in {
                        "external_empty",
                        "external_skipped",
                        "external_translation_unavailable",
                    }:
                        unresolved.append(ingredient.raw_name)
                        continue
                    return await self._start_external_food_search_for_ingredient(
                        session,
                        recipe_session,
                        ingredient_index=index,
                        raw_name=ingredient.raw_name,
                        query=ingredient.raw_name,
                        not_found_message="No external food candidates found.",
                    )
            inputs.append(
                RecipeIngredientInput(
                    food_item_id=uuid.UUID(resolved_id),
                    raw_text=ingredient.raw_name,
                    mass_g=ingredient.mass_g,
                )
            )

        recipe_session.resolved_food_item_ids = resolved
        if unresolved:
            recipe_session.state = TelegramRecipeSessionState.UNRESOLVED
            await session.flush()
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.UNRESOLVED,
                session=recipe_session,
                unresolved_ingredients=unresolved,
            )

        if recipe_session.draft_recipe_version_id:
            version = await self.recipe_service.update_draft_version(
                session,
                recipe_session.draft_recipe_version_id,
                final_weight_g=parsed.final_weight_g,
                cooking_instructions=parsed.comment,
                ingredients=inputs,
            )
        else:
            version = await self.recipe_service.create_family_with_draft_version(
                session,
                title=parsed.recipe_title,
                category=normalize_recipe_category(parsed.recipe_category),
                final_weight_g=parsed.final_weight_g,
                ingredients=inputs,
                comment=parsed.comment,
                created_by=user.id,
            )
            recipe_session.draft_recipe_version_id = version.id

        recipe_session.state = TelegramRecipeSessionState.DRAFT_READY
        if version.parent_version_id is not None:
            pending = recipe_session.pending_data or {}
            if pending.get("editor_after_add"):
                editor_page = max(
                    0,
                    (len(version.ingredients) - 1) // VERSION_EDITOR_PAGE_SIZE,
                )
            else:
                page_count = max(
                    1,
                    (len(version.ingredients) + VERSION_EDITOR_PAGE_SIZE - 1)
                    // VERSION_EDITOR_PAGE_SIZE,
                )
                editor_page = min(
                    int(pending.get("editor_page", 0)), page_count - 1
                )
            recipe_session.pending_data = {
                "editor_mode": "menu",
                "editor_page": editor_page,
            }
        await session.flush()
        await session.refresh(version, attribute_names=["ingredients"])
        if version.parent_version_id is not None:
            return await self._editor_result(session, recipe_session)
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.DRAFT_READY,
            session=recipe_session,
            version=version,
        )

    async def _editor_result(
        self,
        session: AsyncSession,
        recipe_session: TelegramRecipeSession,
        *,
        message: str | None = None,
    ) -> TelegramRecipeWorkflowResult:
        if recipe_session.draft_recipe_version_id is None:
            raise ValueError("Recipe editor draft was not found")
        version = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.id == recipe_session.draft_recipe_version_id)
                .options(
                    selectinload(RecipeVersion.ingredients).selectinload(
                        RecipeIngredient.food_item
                    ),
                    selectinload(RecipeVersion.family),
                )
            )
        ).scalar_one_or_none()
        if version is None or version.parent_version_id is None:
            raise ValueError("Recipe editor draft was not found")
        source_version_number = (
            await session.execute(
                select(RecipeVersion.version_number).where(
                    RecipeVersion.id == version.parent_version_id
                )
            )
        ).scalar_one_or_none()
        mode = (recipe_session.pending_data or {}).get("editor_mode", "menu")
        status_by_mode = {
            "mass": TelegramRecipeWorkflowStatus.NEEDS_EDITOR_MASS,
            "add": TelegramRecipeWorkflowStatus.NEEDS_EDITOR_ADD,
            "instructions": TelegramRecipeWorkflowStatus.NEEDS_EDITOR_INSTRUCTIONS,
            "fresh": TelegramRecipeWorkflowStatus.NEEDS_FRESH_DESCRIPTION,
        }
        return TelegramRecipeWorkflowResult(
            status=status_by_mode.get(mode, TelegramRecipeWorkflowStatus.VERSION_EDITOR),
            session=recipe_session,
            version=version,
            message=message,
            source_version_number=source_version_number,
        )

    async def _get_owned_editor_session(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        telegram_user_id: int,
    ) -> TelegramRecipeSession:
        recipe_session = await self._get_owned_session(
            session, session_id, telegram_user_id
        )
        if not await self._is_version_editor(session, recipe_session):
            raise ValueError("Recipe version editor was not found")
        return recipe_session

    async def _is_version_editor(
        self, session: AsyncSession, recipe_session: TelegramRecipeSession
    ) -> bool:
        if recipe_session.draft_recipe_version_id is None:
            return False
        parent_version_id = (
            await session.execute(
                select(RecipeVersion.parent_version_id).where(
                    RecipeVersion.id == recipe_session.draft_recipe_version_id
                )
            )
        ).scalar_one_or_none()
        return parent_version_id is not None

    async def _restore_editor_from_draft(
        self, session: AsyncSession, recipe_session: TelegramRecipeSession
    ) -> None:
        if recipe_session.draft_recipe_version_id is None:
            raise ValueError("Recipe editor draft was not found")
        version = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.id == recipe_session.draft_recipe_version_id)
                .options(
                    selectinload(RecipeVersion.ingredients),
                    selectinload(RecipeVersion.family),
                )
            )
        ).scalar_one_or_none()
        if version is None or version.parent_version_id is None:
            raise ValueError("Recipe editor draft was not found")
        self._set_parse_from_version(
            recipe_session, version, category=version.family.category
        )
        recipe_session.state = TelegramRecipeSessionState.DRAFT_READY
        page_count = max(
            1,
            (len(version.ingredients) + VERSION_EDITOR_PAGE_SIZE - 1)
            // VERSION_EDITOR_PAGE_SIZE,
        )
        recipe_session.pending_data = {
            "editor_mode": "menu",
            "editor_page": min(
                int((recipe_session.pending_data or {}).get("editor_page", 0)),
                page_count - 1,
            ),
        }
        await session.flush()

    @staticmethod
    def _editor_pending(
        recipe_session: TelegramRecipeSession,
        *,
        editor_mode: str | None = None,
        editor_page: int | None = None,
        editor_after_add: bool | None = None,
        **values,
    ) -> dict:
        current = recipe_session.pending_data or {}
        pending = dict(values)
        if editor_mode is not None:
            pending["editor_mode"] = editor_mode
        pending["editor_page"] = (
            editor_page
            if editor_page is not None
            else int(current.get("editor_page", 0))
        )
        after_add = (
            editor_after_add
            if editor_after_add is not None
            else bool(current.get("editor_after_add", False))
        )
        if after_add:
            pending["editor_after_add"] = True
        return pending

    @staticmethod
    def _pending_with_editor_context(
        recipe_session: TelegramRecipeSession, values: dict
    ) -> dict:
        pending = dict(values)
        current = recipe_session.pending_data or {}
        for key in VERSION_EDITOR_CONTEXT_KEYS:
            if key in current:
                pending[key] = current[key]
        return pending

    @staticmethod
    def _set_parse_from_version(
        recipe_session: TelegramRecipeSession,
        version: RecipeVersion,
        *,
        category: str,
    ) -> None:
        ingredients = sorted(version.ingredients, key=lambda item: item.sort_order)
        recipe_session.parsed_json = RecipeParseResult(
            language="unknown",
            ingredients=[
                ParsedRecipeIngredient(
                    raw_name=ingredient.raw_text or ingredient.resolved_name or "ingredient",
                    mass_g=ingredient.mass_g,
                    unit_detected="g",
                )
                for ingredient in ingredients
            ],
            final_weight_g=version.final_weight_g,
            recipe_title=version.title,
            recipe_category=category,
            comment=version.comment,
            warnings=[VERSION_EDITOR_WARNING],
        ).model_dump(mode="json")
        recipe_session.resolved_food_item_ids = {
            str(index): str(ingredient.food_item_id)
            for index, ingredient in enumerate(ingredients)
            if ingredient.food_item_id is not None
        }

    async def _delete_editor_draft(
        self, session: AsyncSession, recipe_session: TelegramRecipeSession
    ) -> None:
        if recipe_session.draft_recipe_version_id is None:
            return
        version = await session.get(
            RecipeVersion, recipe_session.draft_recipe_version_id
        )
        if (
            version is None
            or version.parent_version_id is None
            or version.status != RecipeVersionStatus.DRAFT
        ):
            return
        version_id = version.id
        family_id = version.recipe_family_id
        recipe_session.draft_recipe_version_id = None
        await session.flush()
        await self.recipe_service.delete_version(
            session, version_id, recipe_family_id=family_id
        )

    async def _require_user(
        self, session: AsyncSession, telegram_user_id: int
    ) -> User:
        user = await self._get_user(session, telegram_user_id)
        if user is None:
            raise ValueError("Telegram user was not found")
        return user

    async def _resolve_food_and_maybe_prompt_alias(
        self,
        session: AsyncSession,
        recipe_session: TelegramRecipeSession,
        *,
        user: User | None,
        ingredient_index: int,
        raw_name: str,
        food_item_id: uuid.UUID | str,
        food_name: str,
    ) -> TelegramRecipeWorkflowResult:
        resolved = dict(recipe_session.resolved_food_item_ids or {})
        resolved[str(ingredient_index)] = str(food_item_id)
        recipe_session.resolved_food_item_ids = resolved
        if user is None:
            raise ValueError("Telegram user not found")

        food = await session.get(FoodItem, uuid.UUID(str(food_item_id)))
        if food is None or food.is_archived:
            raise ValueError("Selected food was not found")
        normalized_raw = " ".join(raw_name.casefold().split())
        normalized_food = " ".join(food_name.casefold().split())
        existing_aliases = (
            await session.execute(select(FoodAlias.alias).where(FoodAlias.food_item_id == food.id))
        ).scalars()
        already_known = normalized_raw == normalized_food or normalized_raw in {
            " ".join(alias.casefold().split()) for alias in existing_aliases
        }
        unsafe = food.is_ambiguous or is_risky_generic_ingredient(raw_name)
        if normalized_raw and normalized_raw != normalized_food and unsafe:
            parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
            warning = f"synonym_skipped:{raw_name}"
            if warning not in parsed.warnings:
                parsed.warnings.append(warning)
                recipe_session.parsed_json = parsed.model_dump(mode="json")
        elif normalized_raw and not already_known:
            await self._save_alias(session, food.id, raw_name)

        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session, {}
        )
        await session.flush()
        return await self._continue_session(session, recipe_session, user)

    @timed("food.catalogue")
    async def _food_candidates(self, session: AsyncSession) -> list[FoodCandidate]:
        foods = (
            await session.execute(
                select(FoodItem)
                .where(FoodItem.is_archived.is_(False))
                .options(selectinload(FoodItem.aliases))
                .order_by(FoodItem.canonical_name)
            )
        ).scalars()
        return [
            FoodCandidate(
                food_item_id=str(food.id),
                canonical_name=food.canonical_name,
                aliases=[alias.alias for alias in food.aliases],
                is_ambiguous=food.is_ambiguous,
                default_aliases=[alias.alias for alias in food.aliases if alias.is_default],
                ambiguous_aliases=[
                    alias.alias for alias in food.aliases if alias.is_ambiguous
                ],
                emoji=food.emoji,
                kcal_per_100g=food.kcal_per_100g,
                protein_per_100g=food.protein_per_100g,
            )
            for food in foods
        ]

    async def _suggestions(
        self, session: AsyncSession, raw_name: str, candidates: list[FoodCandidate] | None = None
    ) -> list[FoodCandidate]:
        candidates = candidates or await self._food_candidates(session)
        result = FoodMatcher(candidates).match(raw_name)
        if result.status != FoodMatchStatus.SUGGESTED:
            return []
        return await self._rank_suggestions(raw_name, result.suggestions)

    @timed("food.local_candidates")
    async def _local_candidates_for_query(
        self, session: AsyncSession, query: str
    ) -> list[FoodCandidate]:
        candidates = await self._food_candidates(session)
        by_id = {candidate.food_item_id: candidate for candidate in candidates}
        result = FoodMatcher(candidates, suggestion_limit=LOCAL_MATCH_LIMIT).match(query)
        if result.status == FoodMatchStatus.RESOLVED and result.food_item_id:
            candidate = by_id.get(result.food_item_id)
            return [candidate] if candidate is not None else []
        if result.status == FoodMatchStatus.NEEDS_CLARIFICATION:
            return result.candidates[:LOCAL_MATCH_LIMIT]
        if result.status == FoodMatchStatus.SUGGESTED:
            return await self._rank_suggestions(query, result.suggestions)
        return []

    async def _store_local_match_result(
        self,
        session: AsyncSession,
        recipe_session: TelegramRecipeSession,
        *,
        ingredient_index: int,
        raw_name: str,
        search_query: str,
        candidates: list[FoodCandidate],
        message: str | None = None,
    ) -> TelegramRecipeWorkflowResult:
        candidate_ids = [candidate.food_item_id for candidate in candidates]
        shown_ids = candidate_ids[:LOCAL_MATCH_PAGE_SIZE]
        recipe_session.state = TelegramRecipeSessionState.NEEDS_FOOD_MATCH
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session,
            {
                "match_mode": "local_candidates",
                "pending_ingredient_index": ingredient_index,
                "pending_raw_name": raw_name,
                "search_query": search_query,
                "local_candidate_ids": candidate_ids,
                "shown_local_candidate_ids": shown_ids,
                "local_candidate_page": 0,
            },
        )
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH,
            session=recipe_session,
            clarification=ClarificationRequest(
                ingredient_index=ingredient_index,
                raw_name=raw_name,
                candidates=candidates[:LOCAL_MATCH_PAGE_SIZE],
            ),
            message=message,
        )

    @timed("food.external_workflow")
    async def _start_external_food_search_for_ingredient(
        self,
        session: AsyncSession,
        recipe_session: TelegramRecipeSession,
        *,
        ingredient_index: int,
        raw_name: str,
        query: str,
        not_found_message: str,
    ) -> TelegramRecipeWorkflowResult:
        external_query = await self._translate_external_search_query(query)
        if external_query is None:
            recipe_session.pending_data = self._pending_with_editor_context(
                recipe_session,
                {
                    "match_mode": "external_translation_unavailable",
                    "pending_ingredient_index": ingredient_index,
                    "pending_raw_name": raw_name,
                    "search_query": query,
                },
            )
            recipe_session.state = TelegramRecipeSessionState.UNRESOLVED
            await session.flush()
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.UNRESOLVED,
                session=recipe_session,
                unresolved_ingredients=[raw_name],
                message=(
                    "I could not translate this ingredient for the US food search. "
                    "Try another name in English, upload a nutrition label, or enter "
                    "nutrition manually."
                ),
            )
        candidates, next_provider_index = await self._search_external_candidates(
            external_query, start_provider_index=0
        )
        if not candidates:
            recipe_session.pending_data = self._pending_with_editor_context(
                recipe_session,
                {
                    "match_mode": "external_empty",
                    "pending_ingredient_index": ingredient_index,
                    "pending_raw_name": raw_name,
                    "search_query": query,
                    "external_search_query": external_query,
                },
            )
            recipe_session.state = TelegramRecipeSessionState.UNRESOLVED
            await session.flush()
            return TelegramRecipeWorkflowResult(
                status=TelegramRecipeWorkflowStatus.UNRESOLVED,
                session=recipe_session,
                unresolved_ingredients=[raw_name],
                message=not_found_message,
            )
        recipe_session.pending_data = self._pending_with_editor_context(
            recipe_session,
            {
                "match_mode": "external_review",
                "pending_ingredient_index": ingredient_index,
                "pending_raw_name": raw_name,
                "search_query": query,
                "external_search_query": external_query,
                "external_candidates": [
                    candidate.model_dump() for candidate in candidates
                ],
                "external_candidate_index": 0,
                "external_next_provider_index": next_provider_index,
            },
        )
        recipe_session.state = TelegramRecipeSessionState.NEEDS_FOOD_MATCH
        await session.flush()
        return TelegramRecipeWorkflowResult(
            status=TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW,
            session=recipe_session,
            message="Review this external food candidate.",
        )

    async def _translate_external_search_query(self, query: str) -> str | None:
        translator = getattr(self.parser, "external_food_search_query", None)
        if not callable(translator):
            return query
        return await translator(query)

    async def _search_external_candidates(
        self, query: str, *, start_provider_index: int
    ) -> tuple[list[ExternalFoodCandidate], int | None]:
        search_next = getattr(self.external_food_search, "search_next", None)
        if callable(search_next):
            batch = await search_next(query, start_provider_index=start_provider_index)
            return batch.candidates, batch.next_provider_index
        if start_provider_index > 0:
            return [], None
        return await self.external_food_search.search(query), None

    async def _shown_local_candidates(
        self, session: AsyncSession, recipe_session: TelegramRecipeSession
    ) -> list[FoodCandidate]:
        pending = recipe_session.pending_data or {}
        shown_ids = list(pending.get("shown_local_candidate_ids") or [])
        if not shown_ids:
            return []
        return await self._food_candidates_by_ids(session, shown_ids)

    async def _saved_local_candidate(
        self, session: AsyncSession, recipe_session: TelegramRecipeSession,
        ingredient_index: int, candidate_index: int,
    ) -> FoodCandidate:
        pending = recipe_session.pending_data or {}
        shown_ids = pending.get("shown_local_candidate_ids") or []
        if (
            pending.get("pending_ingredient_index") != ingredient_index
            or not 0 <= candidate_index < len(shown_ids)
        ):
            raise ValueError("This ingredient choice is no longer available")
        candidates = await self._food_candidates_by_ids(session, [shown_ids[candidate_index]])
        if not candidates:
            raise ValueError("This food is no longer available. Please refresh the matches.")
        return candidates[0]

    async def _food_candidates_by_ids(
        self, session: AsyncSession, food_item_ids: list[str]
    ) -> list[FoodCandidate]:
        by_id = {
            candidate.food_item_id: candidate
            for candidate in await self._food_candidates(session)
        }
        return [by_id[food_item_id] for food_item_id in food_item_ids if food_item_id in by_id]

    def _pending_external_candidate(
        self, recipe_session: TelegramRecipeSession
    ) -> ExternalFoodCandidate:
        pending = recipe_session.pending_data or {}
        candidates = pending.get("external_candidates") or []
        index = int(pending.get("external_candidate_index", 0))
        try:
            raw_candidate = candidates[index]
        except IndexError as exc:
            raise ValueError("No external food candidate is pending") from exc
        return ExternalFoodCandidate.model_validate(raw_candidate)

    async def _rank_suggestions(
        self, raw_name: str, suggestions: list[FoodCandidate]
    ) -> list[FoodCandidate]:
        ranked_ids = await self.parser.rank_food_matches(raw_name, suggestions)
        if not ranked_ids:
            return suggestions
        by_id = {candidate.food_item_id: candidate for candidate in suggestions}
        ranked = [by_id[food_item_id] for food_item_id in ranked_ids if food_item_id in by_id]
        remaining = [
            candidate for candidate in suggestions if candidate.food_item_id not in ranked_ids
        ]
        return [*ranked, *remaining]

    async def _save_alias(
        self, session: AsyncSession, food_item_id: uuid.UUID, raw_name: str
    ) -> None:
        alias = " ".join(raw_name.strip().split())
        if not alias:
            return
        existing = (
            await session.execute(
                select(FoodAlias).where(
                    FoodAlias.food_item_id == food_item_id,
                    FoodAlias.alias == alias,
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(FoodAlias(food_item_id=food_item_id, alias=alias))
            await session.flush()

    async def _get_or_create_user(
        self,
        session: AsyncSession,
        *,
        telegram_user_id: int,
        username: str | None,
        display_name: str,
    ) -> User:
        user = await self._get_user(session, telegram_user_id)
        role = (
            UserRole.ADMIN
            if telegram_user_id in self.settings.admin_telegram_user_ids
            else UserRole.MEMBER
        )
        if user is None:
            user = User(
                telegram_user_id=telegram_user_id,
                username=username,
                display_name=display_name,
                role=role,
                is_active=True,
            )
            session.add(user)
        else:
            user.username = username
            user.display_name = display_name
            if role == UserRole.ADMIN:
                user.role = UserRole.ADMIN
            user.is_active = True
        await session.flush()
        return user

    async def _get_user(self, session: AsyncSession, telegram_user_id: int) -> User | None:
        return (
            await session.execute(select(User).where(User.telegram_user_id == telegram_user_id))
        ).scalar_one_or_none()

    async def _get_owned_session(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
        telegram_user_id: int,
        *,
        lock: bool = False,
    ) -> TelegramRecipeSession:
        if lock:
            recipe_session = (
                await session.execute(
                    select(TelegramRecipeSession)
                    .where(TelegramRecipeSession.id == session_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
        else:
            recipe_session = await session.get(TelegramRecipeSession, session_id)
        if recipe_session is None or recipe_session.telegram_user_id != telegram_user_id:
            raise ValueError("Recipe session not found")
        if recipe_session.state in TERMINAL_STATES:
            raise ValueError("This Telegram action is no longer current")
        return recipe_session

    def _ensure_allowed(self, telegram_user_id: int) -> None:
        if telegram_user_id not in self.settings.allowed_telegram_user_ids:
            raise PermissionError("Telegram user is not in the allowlist")


def parse_decimal_text(value: str) -> Decimal:
    try:
        return Decimal(value.strip().replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError("Expected a number") from exc

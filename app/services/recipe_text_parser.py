from __future__ import annotations

import asyncio
import re
from decimal import Decimal

from app.config import Settings
from app.integrations.gemini.client import (
    GeminiRecipeParser,
    GeminiRecipeParserError,
    GeminiRecipeProviderError,
    recipe_validation_codes,
)
from app.models.recipes import DEFAULT_RECIPE_CATEGORY, RECIPE_CATEGORY_OPTIONS
from app.observability import timed, timed_stage
from app.schemas.llm import NutritionLabelExtractResult, ParsedRecipeIngredient, RecipeParseResult
from app.services.food_resolver import FoodCandidate
from app.services.recipe_text_format import (
    COMMENT_PREFIXES,
    COOKING_CUE_RE,
    EXPLICIT_GRAM_QUANTITY_RE,
    FINAL_WEIGHT_CUE_RE,
    INGREDIENT_SECTION_HEADERS,
    INSTRUCTION_SECTION_HEADERS,
    TITLE_PREFIXES,
    is_final_weight_marker,
)
from app.services.unit_guardrails import NUMBER_RE, UnitGuardrail


class RecipeParseError(ValueError):
    pass


FREEFORM_FORMAT_MESSAGE = (
    "I could not separate ingredients from cooking instructions without Gemini. "
    "Use sections such as:\nIngredients:\nchicken 500 g\noil 20 g\n"
    "Final weight: 430 g\nInstructions:\nSeason and cook until done."
)
UNRELIABLE_NARRATIVE_MESSAGE = (
    "I could not reliably separate this narrative recipe into ingredients and cooking "
    "instructions. Please resend it in this format:\n"
    "Ингредиенты:\nнежирная говядина 1172 г\nприправа 80 г\nмасло 6 г\n"
    "Итоговый вес: 1343 г\n"
    "Приготовление:\nПоджарить при 120 °C, затем тушить 3 часа."
)
CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)

INVALID_GEMINI_RETRY_HINT = (
    "The previous response was invalid or did not match the JSON schema. Parse the original "
    "recipe again. Return every explicitly gram-weighted food before the cooking method as a "
    "separate ingredient; keep unweighted foods mentioned only during cooking in comment. "
    "Every ingredient object must include unit_detected."
)


def normalize_recipe_parse_result(parsed: RecipeParseResult) -> RecipeParseResult:
    ingredients: list[ParsedRecipeIngredient] = []
    final_weight_g = parsed.final_weight_g
    for ingredient in parsed.ingredients:
        if is_final_weight_marker(ingredient.raw_name):
            if final_weight_g is None:
                final_weight_g = ingredient.mass_g
            continue
        ingredients.append(ingredient)
    return parsed.model_copy(
        update={
            "ingredients": ingredients,
            "final_weight_g": final_weight_g,
            "recipe_category": normalize_recipe_category(parsed.recipe_category),
        }
    )


def normalize_recipe_category(value: str | None) -> str:
    candidate = " ".join((value or "").strip().split()).casefold()
    categories = {category.casefold(): category for category in RECIPE_CATEGORY_OPTIONS}
    return categories.get(candidate, DEFAULT_RECIPE_CATEGORY)


class FallbackRecipeTextParser:
    def parse(self, text: str) -> RecipeParseResult:
        ingredients: list[ParsedRecipeIngredient] = []
        title: str | None = None
        comment: str | None = None
        final_weight_g: Decimal | None = None
        warnings: list[str] = []
        instruction_lines: list[str] = []
        active_section: str | None = None
        guardrail = UnitGuardrail()

        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                if active_section == "instructions" and instruction_lines:
                    instruction_lines.append("")
                continue
            lower = line.casefold()
            section_name, section_value = _section_heading(line)
            if section_name == "ingredients":
                active_section = "ingredients"
                if not section_value:
                    continue
                line = section_value
                lower = line.casefold()
            if section_name == "instructions":
                active_section = "instructions"
                if section_value:
                    instruction_lines.append(section_value)
                continue
            if any(lower.startswith(prefix) for prefix in TITLE_PREFIXES):
                title = line.split(":", 1)[1].strip() or None
                continue
            if any(lower.startswith(prefix) for prefix in COMMENT_PREFIXES):
                active_section = "instructions"
                inline_comment = line.split(":", 1)[1].strip() or None
                if inline_comment:
                    instruction_lines.append(inline_comment)
                continue

            matches = list(NUMBER_RE.finditer(line))
            if matches:
                possible_name = line[: matches[-1].start()].strip(" -:\t")
                if is_final_weight_marker(possible_name):
                    _, unit_result = self._parse_line_name_and_mass(line, guardrail)
                    if not unit_result.is_allowed:
                        raise RecipeParseError("Only grams are allowed")
                    final_weight_g = unit_result.mass_g
                    continue
            if active_section == "instructions":
                instruction_lines.append(line)
                continue

            if not matches:
                raise RecipeParseError(FREEFORM_FORMAT_MESSAGE)

            name, unit_result = self._parse_line_name_and_mass(line, guardrail)
            if not unit_result.is_allowed:
                raise RecipeParseError("Only grams are allowed")

            if not name:
                warnings.append(f"Ignored line without ingredient name: {line}")
                continue
            ingredients.append(
                ParsedRecipeIngredient(
                    raw_name=name,
                    mass_g=unit_result.mass_g or Decimal("0"),
                    unit_detected=unit_result.unit_detected or "implicit_g",
                    confidence=Decimal("1"),
                )
            )

        if not ingredients:
            raise RecipeParseError("Recipe text must contain at least one ingredient")

        if instruction_lines:
            while instruction_lines and not instruction_lines[-1]:
                instruction_lines.pop()
            comment = "\n".join(instruction_lines)

        return RecipeParseResult(
            language="unknown",
            ingredients=ingredients,
            final_weight_g=final_weight_g,
            recipe_title=title,
            comment=comment,
            warnings=warnings,
        )

    def _parse_line_name_and_mass(self, line: str, guardrail: UnitGuardrail):
        matches = list(NUMBER_RE.finditer(line))
        if not matches:
            raise RecipeParseError("Each ingredient line must include grams")
        match = matches[-1]
        unit_result = guardrail.check_line(line)
        name = line[: match.start()].strip(" -:\t")
        return name, unit_result


class RecipeTextParser:
    def __init__(self, settings: Settings, gemini_parser: GeminiRecipeParser | None = None) -> None:
        self.settings = settings
        self.fallback = FallbackRecipeTextParser()
        self.gemini_parser = gemini_parser or GeminiRecipeParser(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model_text,
            vision_model=settings.gemini_model_vision,
            recipe_timeout_seconds=settings.gemini_recipe_timeout_seconds,
            ranking_timeout_seconds=settings.gemini_ranking_timeout_seconds,
            translation_timeout_seconds=settings.gemini_translation_timeout_seconds,
            classification_timeout_seconds=settings.gemini_classification_timeout_seconds,
            label_timeout_seconds=settings.gemini_label_timeout_seconds,
        )

    @timed("recipe.parse")
    async def parse(self, text: str) -> RecipeParseResult:
        if not self.settings.gemini_api_key:
            return self._safe_fallback(text)
        try:
            # The correction request shares the original budget; it cannot reset the clock.
            async with asyncio.timeout(self.settings.gemini_recipe_timeout_seconds):
                return await self._parse_with_correction(text)
        except (TimeoutError, GeminiRecipeProviderError) as exc:
            return self._safe_fallback(text, cause=GeminiRecipeParserError(str(exc)))

    async def _parse_with_correction(self, text: str) -> RecipeParseResult:
        hint = None
        for attempt in range(2):
            with timed_stage("recipe.attempt", attempt=attempt + 1) as event:
                try:
                    kwargs = {"correction_hint": hint} if hint else {}
                    parsed = normalize_recipe_parse_result(
                        await self.gemini_parser.parse_recipe_text(text, **kwargs)
                    )
                    _validate_ingredient_units(parsed)
                except GeminiRecipeProviderError:
                    raise
                except GeminiRecipeParserError as exc:
                    event["outcome"] = "invalid"
                    event["validation_codes"] = recipe_validation_codes(exc)
                    if attempt:
                        return self._safe_fallback(text, cause=exc)
                    hint = INVALID_GEMINI_RETRY_HINT
                    continue
                with timed_stage("recipe.semantic_validation") as validation:
                    issues = _semantic_parse_issues(text, parsed)
                    validation["count"] = len(issues)
                    if issues:
                        validation["outcome"] = "invalid"
                        event["outcome"] = "invalid"
                        event["reason"] = "semantic_validation"
                if not issues:
                    return parsed
                if attempt:
                    raise RecipeParseError(UNRELIABLE_NARRATIVE_MESSAGE)
                hint = "\n".join(f"- {issue}" for issue in issues)
        raise RecipeParseError(UNRELIABLE_NARRATIVE_MESSAGE)

    @timed("recipe.fallback")
    def _safe_fallback(
        self, text: str, *, cause: GeminiRecipeParserError | None = None
    ) -> RecipeParseResult:
        """Use deterministic parsing only when its result is structurally plausible."""
        try:
            parsed = normalize_recipe_parse_result(self.fallback.parse(text))
        except RecipeParseError as exc:
            if cause is None:
                raise
            raise RecipeParseError(UNRELIABLE_NARRATIVE_MESSAGE) from exc
        if _semantic_parse_issues(text, parsed):
            message = UNRELIABLE_NARRATIVE_MESSAGE if cause else FREEFORM_FORMAT_MESSAGE
            raise RecipeParseError(message) from cause
        return parsed

    @timed("food.rank")
    async def rank_food_matches(self, raw_name: str, candidates: list[FoodCandidate]) -> list[str]:
        if not self.settings.gemini_api_key or not candidates:
            return []
        payload = [
            {
                "food_item_id": candidate.food_item_id,
                "canonical_name": candidate.canonical_name,
                "aliases": candidate.aliases,
            }
            for candidate in candidates
        ]
        try:
            result = await self.gemini_parser.rank_food_matches(raw_name, payload)
        except GeminiRecipeParserError:
            return []
        return [suggestion.food_item_id for suggestion in result.suggestions]

    @timed("food.translate")
    async def external_food_search_query(self, query: str) -> str | None:
        """Translate Cyrillic only for external providers, never for the saved recipe."""
        normalized = " ".join(query.strip().split())
        if not normalized:
            return None
        if not CYRILLIC_RE.search(normalized):
            return normalized
        if not self.settings.gemini_api_key:
            return None
        try:
            translated = await self.gemini_parser.translate_food_search_query(normalized)
        except GeminiRecipeParserError:
            return None
        translated = " ".join(translated.strip().split())
        if not translated or CYRILLIC_RE.search(translated):
            return None
        return translated[:120]

    @timed("label.extract")
    async def extract_nutrition_label(
        self, image_bytes: bytes, *, mime_type: str
    ) -> NutritionLabelExtractResult:
        if not self.settings.gemini_api_key:
            raise GeminiRecipeParserError("GEMINI_API_KEY is not configured")
        return await self.gemini_parser.extract_nutrition_label(image_bytes, mime_type=mime_type)


def _section_heading(line: str) -> tuple[str | None, str | None]:
    heading, separator, value = line.partition(":")
    normalized = " ".join(heading.casefold().strip().split())
    if normalized in INGREDIENT_SECTION_HEADERS:
        return "ingredients", value.strip() if separator else None
    if normalized in INSTRUCTION_SECTION_HEADERS:
        return "instructions", value.strip() if separator else None
    return None, None


@timed("recipe.units_validation")
def _validate_ingredient_units(parsed: RecipeParseResult) -> None:
    guardrail = UnitGuardrail()
    for ingredient in parsed.ingredients:
        unit = ingredient.unit_detected.strip().casefold()
        if unit == "implicit_g":
            continue
        result = guardrail.check_line(f"{ingredient.mass_g} {unit}")
        if not result.is_allowed:
            raise RecipeParseError(
                f"Only grams are allowed for ingredients; '{ingredient.raw_name}' used {unit}."
            )


def _semantic_parse_issues(source_text: str, parsed: RecipeParseResult) -> list[str]:
    """Reject structurally implausible LLM output before food matching starts."""
    issues: list[str] = []
    explicit_gram_quantities = list(EXPLICIT_GRAM_QUANTITY_RE.finditer(source_text))
    ingredient_quantity_count = sum(
        not FINAL_WEIGHT_CUE_RE.search(source_text[max(0, match.start() - 50) : match.start()])
        for match in explicit_gram_quantities
    )

    if (
        ingredient_quantity_count >= 2
        and len(parsed.ingredients) < ingredient_quantity_count
    ):
        issues.append(
            f"The source has {ingredient_quantity_count} explicit ingredient gram quantities, "
            f"but only {len(parsed.ingredients)} ingredients were extracted."
        )

    for ingredient in parsed.ingredients:
        raw_name = ingredient.raw_name.strip()
        if EXPLICIT_GRAM_QUANTITY_RE.search(raw_name):
            issues.append(
                f"Ingredient name '{raw_name}' still contains a gram quantity or unit."
            )
        if len(raw_name) > 120:
            issues.append("An ingredient name contains an entire sentence instead of a food name.")
        elif len(raw_name) > 60 and COOKING_CUE_RE.search(raw_name):
            issues.append(
                f"Ingredient name '{raw_name}' contains cooking instructions instead of only food."
            )

    if (
        len(parsed.ingredients) == 1
        and parsed.final_weight_g is not None
        and parsed.ingredients[0].mass_g == parsed.final_weight_g
        and ingredient_quantity_count >= 2
    ):
        issues.append("The only ingredient was assigned the final cooked weight.")

    if (
        len(COOKING_CUE_RE.findall(source_text)) >= 2
        and not (parsed.comment or "").strip()
    ):
        issues.append("Cooking actions were present in the source but no instructions were saved.")

    return issues

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from contextlib import suppress

import httpx
from pydantic import ValidationError

from app.models.foods import FOOD_CATEGORY_OPTIONS
from app.models.recipes import RECIPE_CATEGORY_OPTIONS
from app.observability import timed_stage
from app.schemas.food_review import (
    GeminiFoodReviewDiscussionResult,
    GeminiFoodReviewResult,
)
from app.schemas.llm import (
    FoodClassificationResult,
    FoodMatchSuggestionResult,
    NutritionLabelExtractResult,
    RecipeParseResult,
)
from app.services.recipe_text_format import structured_gram_units
from app.services.unit_guardrails import (
    ALLOWED_GRAM_UNITS,
    DISALLOWED_UNITS,
    NUMBER_RE,
    ambiguous_implicit_mass_prefix,
)


class GeminiRecipeParserError(ValueError):
    pass


class GeminiRecipeProviderError(GeminiRecipeParserError):
    """An unavailable provider must not trigger a JSON-correction retry."""


class GeminiRecipeParserTimeout(GeminiRecipeProviderError):
    pass


REVERSED_GRAM_QUANTITY_RE = re.compile(
    rf"(?<!\w)(?:{'|'.join(sorted(map(re.escape, ALLOWED_GRAM_UNITS), key=len, reverse=True))})"
    r"\s*\d+(?:[.,]\d+)?(?!\w)",
    re.IGNORECASE,
)


RECIPE_PARSE_PROMPT = "\n".join(
    [
        "You parse household recipe ingredient lists in Russian, English, or mixed language.",
        "Return only valid JSON matching the provided schema.",
        "Do not calculate nutrition.",
        "Do not infer nutrition values.",
        "Extract ingredient names and masses.",
        "Each ingredient raw_name must contain only the food name, without its quantity, "
        "unit, cooking verb, temperature, time, or surrounding sentence.",
        "For every Russian ingredient, return raw_name in its natural nominative dictionary "
        "form. Normalize the noun and any agreeing adjectives: for example, 'нежирной "
        "говядины' becomes 'нежирная говядина', 'приправу' becomes 'приправа', "
        "'масла' becomes 'масло', and 'куриной грудки' becomes 'куриная грудка'.",
        "Keep the natural nominative plural for plural-only food names such as 'сливки'.",
        "Preserve brand and product names, percentages, and meaningful qualifiers such as "
        "raw, cooked, smoked, lean, or low-fat. Never add a qualifier absent from the input.",
        "A gram unit can appear before or after its number: treat both '80 grams' and "
        "'grams 80' (including Russian '80 грамм' and 'грамм 80') as ingredient masses.",
        "Separate the ingredient list from the cooking method, even when the user pastes a "
        "complete recipe without explicit section labels.",
        "Preserve cooking instructions in their original order and line breaks in comment.",
        "Do not treat step numbers, temperatures, cooking times, oven settings, or quantities "
        "mentioned only in the cooking method as ingredient masses.",
        "Extract only ingredient quantities explicitly present in the recipe; never invent or "
        "estimate a missing ingredient mass.",
        "Only grams are allowed.",
        "Every ingredient MUST include unit_detected as a string, never null or omitted.",
        "If a number has no unit but appears in an ingredient list, assume grams and set "
        'unit_detected to "implicit_g".',
        "comment MUST be a single string with newline-separated instructions, or null; "
        "never return an array or object for comment.",
        "If the user uses ml, pieces, spoons, cups, eggs, slices, or vague quantities, "
        "keep the detected unit in unit_detected and add a warning.",
        'Detect final cooked weight from phrases such as "itogo", "Итого", "итог", '
        '"всего", "выход", "вес готового блюда", "yield", "final", or "final weight".',
        "Never include these total/final-weight marker phrases as ingredients.",
        "In Russian narrative recipes, a trailing result such as 'потом взвесили и "
        "получилось 1343' is the final cooked weight in grams, not an ingredient.",
        "Example: 'говядины 1172 грамма ... добавили приправу грамм 80 и масла 6 "
        "грамм ... получилось 1343' means three ingredients (beef 1172 g, seasoning "
        "80 g, oil 6 g), final_weight_g 1343, and the cooking actions belong in comment.",
        "Example: 'Куриная грудка 500 г, кабачок 200 г, перец 150 г, лук 100 г, "
        "сливки 200 г и масло 10 г. Курицу и овощи нарезал ... добавил сливки, "
        "соль, перец и чеснок. Тушил 15 минут. Готовая масса блюда — 950 г' means "
        "exactly six ingredients from the first sentence and final_weight_g 950. "
        "The later salt, pepper, and garlic have no gram masses, so they belong only "
        "to comment and must not become ingredients.",
        "If final cooked weight is absent, set final_weight_g to null.",
        "Do not resolve ambiguous ingredients.",
        "Assign recipe_category for the finished dish using exactly one value from the "
        f"controlled list: {', '.join(RECIPE_CATEGORY_OPTIONS)}.",
        "Classify the finished dish, not its individual ingredients. Choose the category "
        "that best describes how the dish is served; use Other only when no listed "
        "category fits.",
    ]
)

RECIPE_PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {
            "type": "string",
            "enum": ["recipe_input_parse"],
            "description": "Always recipe_input_parse.",
        },
        "language": {
            "type": "string",
            "enum": ["ru", "en", "mixed", "unknown"],
            "description": "Detected language of the recipe text.",
        },
        "ingredients": {
            "type": "array",
            "description": "Ingredients from the recipe text.",
            "items": {
                "type": "object",
                "properties": {
                    "raw_name": {
                        "type": "string",
                        "description": (
                            "Canonical ingredient name without quantity; Russian names use "
                            "their natural nominative dictionary form."
                        ),
                    },
                    "mass_g": {
                        "type": "number",
                        "description": "Ingredient mass in grams.",
                    },
                    "unit_detected": {
                        "type": "string",
                        "description": (
                            "Detected unit, for example g, gram, implicit_g, ml, cup, spoon."
                        ),
                    },
                    "confidence": {
                        "type": "number",
                        "description": "Parsing confidence from 0 to 1.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                },
                "required": ["raw_name", "mass_g", "unit_detected"],
            },
        },
        "final_weight_g": {
            "type": ["number", "null"],
            "description": "Final cooked recipe weight in grams, or null if missing.",
        },
        "recipe_title": {
            "type": ["string", "null"],
            "description": "Recipe title, or null if missing.",
        },
        "recipe_category": {
            "type": "string",
            "enum": RECIPE_CATEGORY_OPTIONS,
            "description": "Controlled category for the finished dish.",
        },
        "comment": {
            "type": ["string", "null"],
            "description": "Cooking instructions or comments, or null if missing.",
        },
        "warnings": {
            "type": "array",
            "description": "Parsing warnings, especially rejected non-gram units.",
            "items": {"type": "string"},
        },
    },
    "required": ["ingredients", "recipe_category"],
}

FOOD_MATCH_PROMPT = "\n".join(
    [
        "You rank local food database candidates for a parsed recipe ingredient.",
        "Return only JSON matching the provided schema.",
        "Use only candidate food_item_id values provided in the input.",
        "Do not invent food IDs.",
        "Do not calculate nutrition.",
        "If no candidate is plausible, return an empty suggestions list.",
    ]
)

FOOD_MATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["food_match_suggestions"]},
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "food_item_id": {"type": "string"},
                    "score": {"type": "number", "minimum": 0, "maximum": 1},
                    "reason": {"type": ["string", "null"]},
                },
                "required": ["food_item_id", "score"],
            },
        },
    },
    "required": ["suggestions"],
}

FOOD_SEARCH_TRANSLATION_PROMPT = "\n".join(
    [
        "Translate one Russian or mixed-language food ingredient name into concise English "
        "for a US food-database search.",
        "Return only valid JSON matching the provided schema.",
        "Use the exact top-level field name search_query.",
        "Return a food search term, not a sentence or explanation.",
        "Preserve meaningful qualifiers such as lean, raw, cooked, smoked, low-fat, and "
        "brand names.",
        "The input normally uses the Russian nominative form, but manually renamed foods and "
        "older saved sessions may still contain grammatical inflection.",
        "In either case, use the normal US food name and remove grammatical inflection.",
        "Do not add quantities, units, nutrition values, brands, or preparation details that "
        "are not present in the input.",
    ]
)

FOOD_SEARCH_TRANSLATION_SCHEMA = {
    "type": "object",
    "properties": {
        "search_query": {
            "type": "string",
            "description": "Concise English food search term.",
        }
    },
    "required": ["search_query"],
}

FOOD_CLASSIFICATION_PROMPT = "\n".join(
    [
        "Classify one household food for a local nutrition catalog.",
        "Return only JSON matching the provided schema.",
        "Choose exactly one category from the supplied controlled category list.",
        "Choose one concise food emoji that represents the item.",
        "Do not calculate or change nutrition values.",
    ]
)

FOOD_CLASSIFICATION_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["food_classification"]},
        "category": {"type": "string", "enum": FOOD_CATEGORY_OPTIONS},
        "emoji": {"type": "string"},
    },
    "required": ["category", "emoji"],
}

NUTRITION_LABEL_PROMPT = "\n".join(
    [
        "You extract nutrition data from a nutrition label photo.",
        "Return only JSON matching the provided schema.",
        "Use these exact top-level fields: food_name, basis, serving_size_g, "
        "kcal_per_100g, protein_per_100g, fat_per_100g, carbs_per_100g, "
        "fiber_per_100g, sugar_per_100g, saturated_fat_per_100g, salt_per_100g, "
        "sodium_mg_per_100g, confidence, needs_review, warnings, source_note.",
        "Inspect all visible nutrition text blocks before choosing values.",
        "Use best-effort OCR for visible numeric values, even when the photo is slightly "
        "soft, curved, or glared.",
        "Set needs_review to true and add warnings for uncertainty, but do not set a "
        "nutrient to null when the number is reasonably legible.",
        "Only set a nutrient to null if its number is completely hidden or unreadable.",
        "Prefer explicit per-100g nutrition blocks over large per-serving Nutrition Facts panels.",
        "Use the per-100g block even when a per-serving panel is larger or more prominent.",
        "Common per-100g headings include Nutritional value per 100g, nutrition per 100 g, "
        "Wartosc odzywcza w 100 g produktu, Wartość odżywcza w 100 g produktu, "
        "Valor nutricional por 100g, and valor nutricional por 100 g.",
        "Map Energy kcal to kcal_per_100g, Protein to protein_per_100g, Fat to "
        "fat_per_100g, Carbohydrate to carbs_per_100g, of which sugars to sugar_per_100g, "
        "of which saturates to saturated_fat_per_100g, and Salt to salt_per_100g.",
        "Parse comma decimals as decimal points.",
        "If the label gives both per 100 g and per-serving values, use per 100 g.",
        "If only per-serving values are visible, set basis to per_serving and include "
        "serving_size_g if visible.",
        "If per-100g and per-serving blocks conflict, use the readable per-100g block, "
        "set needs_review to true, and add a warning.",
        "Do not calculate sodium from salt; set sodium_mg_per_100g to null unless an "
        "explicit sodium per-100g value is visible.",
        "Do not invent missing values.",
        "If a value is unreadable, set it to null and add a warning.",
        "If the photo is blurry, glared, cropped, curved, or the text is too small, "
        "set needs_review to true and add a warning asking for a closer flat photo.",
        "If confidence is below 0.85, set needs_review to true.",
        "Do not estimate nutrition from food appearance.",
        "Set source_note to a short explanation of which visible text block was used.",
    ]
)

NUTRITION_LABEL_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["nutrition_label_extract"]},
        "food_name": {"type": ["string", "null"]},
        "basis": {"type": "string", "enum": ["per_100g", "per_serving"]},
        "serving_size_g": {"type": ["number", "null"]},
        "kcal_per_100g": {"type": ["number", "null"]},
        "protein_per_100g": {"type": ["number", "null"]},
        "fat_per_100g": {"type": ["number", "null"]},
        "carbs_per_100g": {"type": ["number", "null"]},
        "fiber_per_100g": {"type": ["number", "null"]},
        "sugar_per_100g": {"type": ["number", "null"]},
        "saturated_fat_per_100g": {"type": ["number", "null"]},
        "salt_per_100g": {"type": ["number", "null"]},
        "sodium_mg_per_100g": {"type": ["number", "null"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "needs_review": {"type": "boolean"},
        "warnings": {"type": "array", "items": {"type": "string"}},
        "source_note": {"type": ["string", "null"]},
    },
    "required": [
        "basis",
        "kcal_per_100g",
        "protein_per_100g",
        "fat_per_100g",
        "carbs_per_100g",
        "confidence",
    ],
}


FOOD_BANK_REVIEW_PROMPT = "\n".join(
    [
        "You are an external reviewer for a household food nutrition catalog.",
        "Review only the supplied deterministic candidate groups.",
        "Every proposal must refer to foods from exactly one candidate group; "
        "never combine groups.",
        "Return only JSON matching the supplied schema.",
        "Use only food IDs present in the candidate groups and never invent nutrition values.",
        "Recommend archive only when a food is a likely duplicate of, or materially similar to, "
        "another food in its candidate group.",
        "Never use low usage, zero usage, or inactivity as a reason to archive.",
        "Do not claim external validation. Recommend archive rather than direct deletion.",
        "Prefer a well-used, reviewed food as a merge target and warn when nutrition differs.",
        "Use no_action when evidence is insufficient.",
    ]
)

FOOD_BANK_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["food_bank_review"]},
        "proposals": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": [
                            "exact_duplicate_merge",
                            "semantic_duplicate_merge",
                            "archive_candidate",
                            "alias_conflict",
                            "metadata_review",
                            "nutrition_review",
                            "no_action",
                        ],
                    },
                    "source_food_ids": {"type": "array", "items": {"type": "string"}},
                    "suggested_target_id": {"type": ["string", "null"]},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "reasoning": {"type": "string"},
                    "evidence": {"type": "object"},
                    "warnings": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "kind",
                    "source_food_ids",
                    "confidence",
                    "reasoning",
                    "evidence",
                    "warnings",
                ],
            },
        },
    },
    "required": ["proposals"],
}

FOOD_REVIEW_DISCUSSION_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["food_review_discussion"]},
        "answer": {"type": "string"},
        "revised_reasoning": {"type": ["string", "null"]},
        "revised_confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
    },
    "required": ["answer"],
}


class GeminiRecipeParser:
    def __init__(
        self,
        *,
        api_key: str | None,
        model: str,
        vision_model: str | None = None,
        client_factory=None,
        recipe_timeout_seconds: float = 30,
        ranking_timeout_seconds: float = 5,
        translation_timeout_seconds: float = 10,
        classification_timeout_seconds: float = 5,
        label_timeout_seconds: float = 45,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.vision_model = vision_model or model
        self.client_factory = client_factory or self._default_client_factory
        self.recipe_timeout_seconds = recipe_timeout_seconds
        self.ranking_timeout_seconds = ranking_timeout_seconds
        self.translation_timeout_seconds = translation_timeout_seconds
        self.classification_timeout_seconds = classification_timeout_seconds
        self.label_timeout_seconds = label_timeout_seconds

    def _default_client_factory(self, api_key: str):
        from google import genai

        return genai.Client(api_key=api_key)

    async def _interaction(self, operation: str, *, timeout_seconds: float, **kwargs):
        with timed_stage(f"gemini.{operation}", model=kwargs.get("model")) as event:
            started = time.monotonic()
            outcome = "error"
            client = None
            try:
                async with asyncio.timeout(timeout_seconds):
                    client = self.client_factory(self.api_key)
                    result = await client.aio.interactions.create(timeout=timeout_seconds, **kwargs)
                    outcome = "success"
                    return result
            except (TimeoutError, httpx.TimeoutException) as exc:
                outcome = "timeout"
                raise GeminiRecipeParserTimeout(
                    "Gemini request timed out. Please try again."
                ) from exc
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            except Exception as exc:
                raise GeminiRecipeProviderError(
                    "Gemini is temporarily unavailable. Please try again."
                ) from exc
            finally:
                if client is not None:
                    try:
                        with suppress(Exception):
                            await client.aio.aclose()
                    finally:
                        with suppress(Exception):
                            client.close()
                logging.getLogger(__name__).info(
                    "Gemini operation=%s model=%s elapsed_ms=%d outcome=%s",
                    operation, kwargs.get("model"), (time.monotonic() - started) * 1000, outcome,
                )
                event["outcome"] = outcome

    async def parse_recipe_text(
        self, text: str, *, correction_hint: str | None = None
    ) -> RecipeParseResult:
        if not self.api_key:
            raise GeminiRecipeParserError("GEMINI_API_KEY is not configured")
        try:
            correction = (
                f"\n\nA previous parse was rejected. Correct these structural problems:\n"
                f"{correction_hint}"
                if correction_hint
                else ""
            )
            interaction = await self._interaction(
                "recipe_parse", timeout_seconds=self.recipe_timeout_seconds,
                model=self.model,
                input=f"{RECIPE_PARSE_PROMPT}{correction}\n\nRecipe text:\n{text}",
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": RECIPE_PARSE_SCHEMA,
                },
            )
            return _validate_response(interaction.output_text, source_text=text)
        except GeminiRecipeParserError:
            raise
        except Exception as exc:
            raise GeminiRecipeParserError(str(exc)) from exc

    async def rank_food_matches(
        self, raw_name: str, candidates: list[dict]
    ) -> FoodMatchSuggestionResult:
        if not self.api_key:
            raise GeminiRecipeParserError("GEMINI_API_KEY is not configured")
        allowed_ids = {str(candidate["food_item_id"]) for candidate in candidates}
        try:
            interaction = await self._interaction(
                "food_ranking", timeout_seconds=self.ranking_timeout_seconds,
                model=self.model,
                input=(
                    f"{FOOD_MATCH_PROMPT}\n\n"
                    f"Ingredient: {raw_name}\n"
                    f"Candidates JSON:\n{json.dumps(candidates, ensure_ascii=False)}"
                ),
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": FOOD_MATCH_SCHEMA,
                },
            )
            data = _json_object(interaction.output_text)
            data.setdefault("type", "food_match_suggestions")
            result = FoodMatchSuggestionResult.model_validate(data)
            result.suggestions = [
                suggestion
                for suggestion in result.suggestions
                if suggestion.food_item_id in allowed_ids
            ]
            return result
        except GeminiRecipeParserError:
            raise
        except Exception as exc:
            raise GeminiRecipeParserError(str(exc)) from exc

    async def translate_food_search_query(self, query: str) -> str:
        if not self.api_key:
            raise GeminiRecipeParserError("GEMINI_API_KEY is not configured")
        try:
            interaction = await self._interaction(
                "search_translation", timeout_seconds=self.translation_timeout_seconds,
                model=self.model,
                input=f"{FOOD_SEARCH_TRANSLATION_PROMPT}\n\nIngredient:\n{query}",
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": FOOD_SEARCH_TRANSLATION_SCHEMA,
                },
            )
            data = _json_object(interaction.output_text)
            translated = " ".join(
                str(
                    data.get("search_query")
                    or data.get("food_search_term")
                    or data.get("query")
                    or data.get("translation")
                    or ""
                ).split()
            )
            if not translated:
                raise GeminiRecipeParserError("Gemini returned an empty food search translation")
            return translated
        except GeminiRecipeParserError:
            raise
        except Exception as exc:
            raise GeminiRecipeParserError(str(exc)) from exc

    async def classify_food(
        self,
        *,
        canonical_name: str,
        food_type: str,
        subcategories: list[str],
    ) -> FoodClassificationResult:
        if not self.api_key:
            raise GeminiRecipeParserError("GEMINI_API_KEY is not configured")
        try:
            interaction = await self._interaction(
                "food_classification", timeout_seconds=self.classification_timeout_seconds,
                model=self.model,
                input=(
                    f"{FOOD_CLASSIFICATION_PROMPT}\n\n"
                    f"Food: {canonical_name}\n"
                    f"Type: {food_type}\n"
                    f"Subcategories: {json.dumps(subcategories, ensure_ascii=False)}\n"
                    f"Allowed categories: {json.dumps(FOOD_CATEGORY_OPTIONS)}"
                ),
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": FOOD_CLASSIFICATION_SCHEMA,
                },
            )
            data = _json_object(interaction.output_text)
            data.setdefault("type", "food_classification")
            return FoodClassificationResult.model_validate(data)
        except GeminiRecipeParserError:
            raise
        except Exception as exc:
            raise GeminiRecipeParserError(str(exc)) from exc

    async def extract_nutrition_label(
        self, image_bytes: bytes, *, mime_type: str
    ) -> NutritionLabelExtractResult:
        if not self.api_key:
            raise GeminiRecipeParserError("GEMINI_API_KEY is not configured")
        try:
            interaction = await self._interaction(
                "label_extract", timeout_seconds=self.label_timeout_seconds,
                model=self.vision_model,
                input=[
                    {"type": "text", "text": NUTRITION_LABEL_PROMPT},
                    {
                        "type": "image",
                        "mime_type": mime_type,
                        "data": base64.b64encode(image_bytes).decode("ascii"),
                    },
                ],
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": NUTRITION_LABEL_SCHEMA,
                },
            )
            data = _json_object(interaction.output_text)
            _normalize_nutrition_label_data(data)
            return NutritionLabelExtractResult.model_validate(data)
        except GeminiRecipeParserError:
            raise
        except Exception as exc:
            raise GeminiRecipeParserError(str(exc)) from exc

    async def review_food_candidates(
        self,
        candidate_groups: list[dict],
        *,
        model: str | None = None,
    ) -> GeminiFoodReviewResult:
        """Ask Gemini to review a bounded, privacy-filtered set of candidates."""
        if not self.api_key:
            raise GeminiRecipeParserError("GEMINI_API_KEY is not configured")
        allowed_ids = {
            str(food["id"])
            for group in candidate_groups
            for food in group.get("foods", [])
        }
        try:
            client = self.client_factory(self.api_key)
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=model or self.model,
                contents=(
                    f"{FOOD_BANK_REVIEW_PROMPT}\n\n"
                    f"Candidate groups JSON:\n"
                    f"{json.dumps(candidate_groups, ensure_ascii=False)}"
                ),
                config={
                    "response_mime_type": "application/json",
                    "response_json_schema": FOOD_BANK_REVIEW_SCHEMA,
                },
            )
            data = _food_review_json_object(response.text)
            data.setdefault("type", "food_bank_review")
            result = GeminiFoodReviewResult.model_validate(data)
            for proposal in result.proposals:
                referenced_ids = set(proposal.source_food_ids)
                if proposal.suggested_target_id:
                    referenced_ids.add(proposal.suggested_target_id)
                if not referenced_ids or not referenced_ids <= allowed_ids:
                    raise GeminiRecipeParserError(
                        "Gemini food review referenced an unknown food ID"
                    )
            return result
        except GeminiRecipeParserError:
            raise
        except Exception as exc:
            raise GeminiRecipeParserError(str(exc)) from exc

    async def discuss_food_review(
        self,
        *,
        proposal: dict,
        food_details: list[dict],
        history: list[dict],
        question: str,
        model: str | None = None,
    ) -> GeminiFoodReviewDiscussionResult:
        """Discuss only one persisted proposal; the answer is never executable."""
        if not self.api_key:
            raise GeminiRecipeParserError("GEMINI_API_KEY is not configured")
        prompt = "\n".join(
            [
                "Explain the current food-review proposal using only supplied data.",
                "Do not introduce other foods or produce executable instructions.",
                "You may revise reasoning or confidence, but a human confirmation is required.",
            ]
        )
        try:
            client = self.client_factory(self.api_key)
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=model or self.model,
                contents=(
                    f"{prompt}\n\nProposal JSON:\n{json.dumps(proposal, ensure_ascii=False)}"
                    f"\n\nFood details JSON:\n{json.dumps(food_details, ensure_ascii=False)}"
                    f"\n\nDiscussion history JSON:\n{json.dumps(history, ensure_ascii=False)}"
                    f"\n\nQuestion:\n{question}"
                ),
                config={
                    "response_mime_type": "application/json",
                    "response_json_schema": FOOD_REVIEW_DISCUSSION_SCHEMA,
                },
            )
            data = _json_object(response.text)
            data.setdefault("type", "food_review_discussion")
            return GeminiFoodReviewDiscussionResult.model_validate(data)
        except GeminiRecipeParserError:
            raise
        except Exception as exc:
            raise GeminiRecipeParserError(str(exc)) from exc


def recipe_validation_codes(error: Exception) -> list[str]:
    """Only schema field names and known error types; never Pydantic input/msg/ctx."""
    cause = error
    for _ in range(4):
        if isinstance(cause, ValidationError):
            fields = {"ingredients", "raw_name", "mass_g", "unit_detected", "confidence",
                      "type", "language", "final_weight_g", "recipe_title",
                      "recipe_category", "comment", "warnings"}
            types = {"missing", "string_type", "list_type", "dict_type", "literal_error",
                     "decimal_parsing", "decimal_type", "finite_number", "model_type"}
            codes = set()
            for detail in cause.errors(include_input=False, include_context=False,
                                       include_url=False):
                field = next((x for x in reversed(detail["loc"]) if x in fields), "response")
                kind = detail["type"] if detail["type"] in types else "invalid_value"
                codes.add(f"{field}.{kind}")
            return sorted(codes)[:8]
        if isinstance(cause, json.JSONDecodeError):
            return ["response.invalid_json"]
        if cause.__cause__ is None:
            break
        cause = cause.__cause__
    return ["response.invalid_schema"]


def _validate_response(output_text: str, *, source_text: str = "") -> RecipeParseResult:
    with timed_stage("recipe.response_validation") as event:
        try:
            return _normalize_recipe_response(output_text, source_text=source_text)
        except Exception as exc:
            event["validation_codes"] = recipe_validation_codes(exc)
            raise


def _normalize_recipe_response(output_text: str, *, source_text: str) -> RecipeParseResult:
    data = _json_object(output_text)
    data.setdefault("type", "recipe_input_parse")
    data.setdefault("language", "unknown")
    data.setdefault("recipe_category", None)
    data.setdefault("warnings", [])
    ingredients = data.get("ingredients", [])
    source_units = structured_gram_units(source_text, ingredients)
    infer_gram_units = _can_restore_missing_gram_units(source_text, ingredients)
    for index, ingredient in enumerate(ingredients):
        if isinstance(ingredient, dict):
            ingredient.setdefault("confidence", 1)
            if "raw_name" not in ingredient and "name" in ingredient:
                ingredient["raw_name"] = ingredient["name"]
            if ingredient.get("unit_detected") is None:
                if source_units:
                    ingredient["unit_detected"] = source_units[index]
                elif infer_gram_units:
                    ingredient["unit_detected"] = "g"
    comment = data.get("comment")
    if isinstance(comment, list) and all(isinstance(line, str) for line in comment):
        data["comment"] = "\n".join(comment)
    return RecipeParseResult.model_validate(data)


def _can_restore_missing_gram_units(source_text: str, ingredients: object) -> bool:
    """Recover provider-omitted units only when the source is unambiguously gram-based."""
    if not source_text or not isinstance(ingredients, list) or not ingredients:
        return False
    if not any(
        isinstance(ingredient, dict) and not ingredient.get("unit_detected")
        for ingredient in ingredients
    ):
        return False

    # Final-weight grams must not conceal a preceding implicit amount with a
    # volume/uncertainty marker, even when the old explicit-unit count is enough.
    for line in source_text.splitlines():
        matches = list(NUMBER_RE.finditer(line))
        if matches:
            last = matches[-1]
            if not last.group("unit") and ambiguous_implicit_mass_prefix(line[:last.start()]):
                return False

    explicit_gram_count = 0
    has_disallowed_unit = False
    for match in NUMBER_RE.finditer(source_text):
        unit = (match.group("unit") or "").casefold()
        if unit in ALLOWED_GRAM_UNITS:
            explicit_gram_count += 1
        elif unit in DISALLOWED_UNITS:
            has_disallowed_unit = True
    explicit_gram_count += len(REVERSED_GRAM_QUANTITY_RE.findall(source_text))

    return not has_disallowed_unit and explicit_gram_count >= len(ingredients)


def _normalize_nutrition_label_data(data: dict) -> None:
    data.setdefault("type", "nutrition_label_extract")
    data.setdefault("basis", "per_100g")
    data.setdefault("needs_review", True)
    data.setdefault("warnings", [])
    if not isinstance(data["warnings"], list):
        data["warnings"] = [str(data["warnings"])]

    basis = data.get("basis")
    if isinstance(basis, str):
        normalized = basis.casefold().replace("_", " ").replace("-", " ")
        normalized = " ".join(normalized.split())
        if normalized in {"per 100g", "per 100 g", "100g", "100 g"}:
            data["basis"] = "per_100g"
        elif normalized in {"per serving", "serving", "per serve"}:
            data["basis"] = "per_serving"
    elif basis is None:
        data["basis"] = "per_100g"

    confidence = data.get("confidence")
    if isinstance(confidence, str):
        normalized_confidence = confidence.strip().casefold()
        confidence_map = {
            "high": "0.85",
            "medium": "0.65",
            "moderate": "0.65",
            "low": "0.35",
        }
        data["confidence"] = confidence_map.get(normalized_confidence, confidence)

    explanatory_text = " ".join(
        [
            str(data.get("source_note") or ""),
            " ".join(str(warning) for warning in data["warnings"]),
        ]
    ).casefold()
    if data.get("sodium_mg_per_100g") is not None and any(
        phrase in explanatory_text
        for phrase in (
            "calculated from salt",
            "converted from salt",
            "calculated sodium",
            "sodium content calculated",
        )
    ):
        data["sodium_mg_per_100g"] = None
        data["warnings"].append(
            "Ignoring calculated sodium; only explicit label values are stored."
        )


def _json_object(output_text: str) -> dict:
    data = json.loads(_strip_json_code_fence(output_text))
    if not isinstance(data, dict):
        raise GeminiRecipeParserError("Gemini response must be a JSON object")
    return data


def _food_review_json_object(output_text: str) -> dict:
    """Normalize harmless Gemini envelope variations for food reviews only."""
    data = json.loads(_strip_json_code_fence(output_text))
    if isinstance(data, str):
        data = json.loads(_strip_json_code_fence(data))
    if isinstance(data, list):
        return {"type": "food_bank_review", "proposals": data}
    if isinstance(data, dict) and "kind" in data and "proposals" not in data:
        return {"type": "food_bank_review", "proposals": [data]}
    if not isinstance(data, dict):
        raise GeminiRecipeParserError(
            "Gemini food review response must be a JSON object or proposal list"
        )
    return data


def _strip_json_code_fence(output_text: str) -> str:
    stripped = output_text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()

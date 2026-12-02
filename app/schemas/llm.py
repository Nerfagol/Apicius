from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class ParsedRecipeIngredient(BaseModel):
    raw_name: str = Field(
        min_length=1,
        description=(
            "Canonical ingredient name used for display and matching; Russian names are in "
            "their natural nominative dictionary form when parsed by Gemini."
        ),
    )
    mass_g: Decimal
    unit_detected: str
    confidence: Decimal = Decimal("1")


class RecipeParseResult(BaseModel):
    type: Literal["recipe_input_parse"] = "recipe_input_parse"
    language: Literal["ru", "en", "mixed", "unknown"] = "unknown"
    ingredients: list[ParsedRecipeIngredient]
    final_weight_g: Decimal | None = None
    recipe_title: str | None = None
    recipe_category: str | None = Field(
        default=None,
        description="Controlled category for the finished recipe.",
    )
    comment: str | None = None
    warnings: list[str] = Field(default_factory=list)


class FoodMatchSuggestion(BaseModel):
    food_item_id: str
    score: Decimal = Field(ge=0, le=1)
    reason: str | None = None


class FoodMatchSuggestionResult(BaseModel):
    type: Literal["food_match_suggestions"] = "food_match_suggestions"
    suggestions: list[FoodMatchSuggestion] = Field(default_factory=list)


class FoodClassificationResult(BaseModel):
    type: Literal["food_classification"] = "food_classification"
    category: str
    emoji: str


class NutritionLabelExtractResult(BaseModel):
    type: Literal["nutrition_label_extract"] = "nutrition_label_extract"
    food_name: str | None = None
    basis: Literal["per_100g", "per_serving"] = "per_100g"
    serving_size_g: Decimal | None = None
    kcal_per_100g: Decimal | None = None
    protein_per_100g: Decimal | None = None
    fat_per_100g: Decimal | None = None
    carbs_per_100g: Decimal | None = None
    fiber_per_100g: Decimal | None = None
    sugar_per_100g: Decimal | None = None
    saturated_fat_per_100g: Decimal | None = None
    salt_per_100g: Decimal | None = None
    sodium_mg_per_100g: Decimal | None = None
    confidence: Decimal = Field(default=Decimal("0"), ge=0, le=1)
    needs_review: bool = True
    warnings: list[str] = Field(default_factory=list)
    source_note: str | None = None

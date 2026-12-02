from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from app.schemas.llm import NutritionLabelExtractResult

REQUIRED_NUTRIENTS = (
    "kcal_per_100g",
    "protein_per_100g",
    "fat_per_100g",
    "carbs_per_100g",
)


@dataclass(frozen=True)
class LabelFoodCreationInput:
    canonical_name: str
    source_reference: str
    kcal_per_100g: Decimal
    protein_per_100g: Decimal
    fat_per_100g: Decimal
    carbs_per_100g: Decimal
    fiber_per_100g: Decimal | None
    sugar_per_100g: Decimal | None
    saturated_fat_per_100g: Decimal | None
    salt_per_100g: Decimal | None
    sodium_mg_per_100g: Decimal | None
    confidence: Decimal

    @classmethod
    def from_extraction(
        cls,
        extraction: NutritionLabelExtractResult,
        *,
        fallback_name: str,
        source_reference: str | uuid.UUID,
    ) -> LabelFoodCreationInput:
        LabelOcrService.validate_required_nutrients(extraction)
        return cls(
            canonical_name=(extraction.food_name or fallback_name).strip(),
            source_reference=str(source_reference),
            kcal_per_100g=extraction.kcal_per_100g or Decimal("0"),
            protein_per_100g=extraction.protein_per_100g or Decimal("0"),
            fat_per_100g=extraction.fat_per_100g or Decimal("0"),
            carbs_per_100g=extraction.carbs_per_100g or Decimal("0"),
            fiber_per_100g=extraction.fiber_per_100g,
            sugar_per_100g=extraction.sugar_per_100g,
            saturated_fat_per_100g=extraction.saturated_fat_per_100g,
            salt_per_100g=extraction.salt_per_100g,
            sodium_mg_per_100g=extraction.sodium_mg_per_100g,
            confidence=extraction.confidence,
        )


class LabelOcrService:
    @staticmethod
    def validate_required_nutrients(extraction: NutritionLabelExtractResult) -> None:
        if extraction.basis == "per_serving" and extraction.serving_size_g is None:
            raise ValueError("Per-serving labels require serving size in grams")
        missing = [
            field_name
            for field_name in REQUIRED_NUTRIENTS
            if getattr(extraction, field_name) is None
        ]
        if missing:
            raise ValueError(f"Nutrition label is missing required values: {', '.join(missing)}")

    @staticmethod
    def needs_review(extraction: NutritionLabelExtractResult) -> bool:
        return (
            extraction.needs_review
            or extraction.confidence < Decimal("0.85")
            or bool(extraction.warnings)
        )

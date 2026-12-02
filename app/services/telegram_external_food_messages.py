from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.models.foods import FoodSource
from app.services.external_foods import ExternalFoodCandidate

CREATE_LOCAL_FOOD_LABEL = "Create local food"
NEXT_EXTERNAL_FOOD_LABEL = "Next external option"
SKIP_EXTERNAL_FOOD_LABEL = "Skip"

SOURCE_LABELS = {
    FoodSource.FATSECRET: "FatSecret",
    FoodSource.OPEN_FOOD_FACTS: "Open Food Facts",
    FoodSource.USDA: "USDA FoodData Central",
}


@dataclass(frozen=True)
class ExternalFoodReviewPresentation:
    text: str
    action_labels: tuple[str, ...]


def build_external_food_review(
    candidate: ExternalFoodCandidate, *, index: int, total: int
) -> ExternalFoodReviewPresentation:
    source_label = SOURCE_LABELS.get(candidate.source, candidate.source.value)
    lines = [
        f"External food candidate {index + 1}/{total}",
        f"Source: {source_label}",
        f"Name: {candidate.canonical_name}",
    ]
    if candidate.brand_or_category:
        lines.append(f"Brand/category: {candidate.brand_or_category}")
    if candidate.serving_description:
        lines.append(f"Source serving: {candidate.serving_description}")
    lines.extend(
        [
            f"kcal/100g: {_format_decimal(candidate.kcal_per_100g)}",
            f"protein/100g: {_format_decimal(candidate.protein_per_100g)}",
            f"fat/100g: {_format_decimal(candidate.fat_per_100g)}",
            f"carbs/100g: {_format_decimal(candidate.carbs_per_100g)}",
        ]
    )
    if candidate.fiber_per_100g is not None:
        lines.append(f"fiber/100g: {_format_decimal(candidate.fiber_per_100g)}")
    if candidate.sugar_per_100g is not None:
        lines.append(f"sugar/100g: {_format_decimal(candidate.sugar_per_100g)}")
    if candidate.saturated_fat_per_100g is not None:
        lines.append(f"saturated fat/100g: {_format_decimal(candidate.saturated_fat_per_100g)}")
    if candidate.salt_per_100g is not None:
        lines.append(f"salt/100g: {_format_decimal(candidate.salt_per_100g)}")
    if candidate.sodium_mg_per_100g is not None:
        lines.append(f"sodium mg/100g: {_format_decimal(candidate.sodium_mg_per_100g)}")
    lines.extend(
        [
            f"Confidence: {_format_decimal(candidate.confidence)}",
            f"Source ref: {candidate.source_reference}",
        ]
    )
    return ExternalFoodReviewPresentation(
        text="\n".join(lines),
        action_labels=(CREATE_LOCAL_FOOD_LABEL, NEXT_EXTERNAL_FOOD_LABEL, SKIP_EXTERNAL_FOOD_LABEL),
    )


def _format_decimal(value: Decimal) -> str:
    return format(value.normalize(), "f")

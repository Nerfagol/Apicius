from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class ManualNutritionInput:
    name: str
    kcal_per_100g: Decimal
    protein_per_100g: Decimal
    fat_per_100g: Decimal
    carbs_per_100g: Decimal

    def model_dump(self) -> dict[str, str]:
        return {
            "name": self.name,
            "kcal_per_100g": str(self.kcal_per_100g),
            "protein_per_100g": str(self.protein_per_100g),
            "fat_per_100g": str(self.fat_per_100g),
            "carbs_per_100g": str(self.carbs_per_100g),
        }

    @classmethod
    def model_validate(cls, data: dict[str, str]) -> ManualNutritionInput:
        return cls(
            name=data["name"],
            kcal_per_100g=_parse_non_negative_decimal(data["kcal_per_100g"]),
            protein_per_100g=_parse_non_negative_decimal(data["protein_per_100g"]),
            fat_per_100g=_parse_non_negative_decimal(data["fat_per_100g"]),
            carbs_per_100g=_parse_non_negative_decimal(data["carbs_per_100g"]),
        )


def parse_manual_nutrition(text: str, *, fallback_name: str) -> ManualNutritionInput:
    name = " ".join(fallback_name.split())
    nutrition_text = text.strip()
    if "|" in nutrition_text:
        raw_name, nutrition_text = nutrition_text.split("|", 1)
        parsed_name = " ".join(raw_name.split())
        if parsed_name:
            name = parsed_name

    parts = [part.strip() for part in nutrition_text.split("/")]
    if len(parts) != 4:
        raise ValueError(
            "Use format: kcal / protein / fat / carbs, for example 350 / 12 / 8 / 55"
        )

    kcal, protein, fat, carbs = (_parse_non_negative_decimal(part) for part in parts)
    if not name:
        raise ValueError("Food name is required")
    return ManualNutritionInput(
        name=name,
        kcal_per_100g=kcal,
        protein_per_100g=protein,
        fat_per_100g=fat,
        carbs_per_100g=carbs,
    )


def _parse_non_negative_decimal(value: str) -> Decimal:
    try:
        parsed = Decimal(value.strip().replace(",", "."))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Nutrition values must be numbers") from exc
    if parsed < 0:
        raise ValueError("Nutrition values must be non-negative")
    return parsed

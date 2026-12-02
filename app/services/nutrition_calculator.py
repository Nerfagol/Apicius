from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

FOUR_PLACES = Decimal("0.0001")
ONE_PLACE = Decimal("0.1")


class NutritionCalculatorError(ValueError):
    pass


class MissingNutrientError(NutritionCalculatorError):
    pass


class InvalidFinalWeightError(NutritionCalculatorError):
    pass


@dataclass(frozen=True)
class IngredientNutrition:
    raw_text: str
    mass_g: Decimal
    kcal_per_100g: Decimal | None
    protein_per_100g: Decimal | None
    fat_per_100g: Decimal | None
    carbs_per_100g: Decimal | None
    fiber_per_100g: Decimal | None = None


@dataclass(frozen=True)
class IngredientContribution:
    raw_text: str
    kcal: Decimal
    protein_g: Decimal
    fat_g: Decimal
    carbs_g: Decimal
    fiber_g: Decimal | None


@dataclass(frozen=True)
class DisplayNutrition:
    total_kcal: int
    total_protein_g: Decimal
    total_fat_g: Decimal
    total_carbs_g: Decimal
    total_fiber_g: Decimal | None
    kcal_per_100g: int
    protein_per_100g: Decimal
    fat_per_100g: Decimal
    carbs_per_100g: Decimal
    fiber_per_100g: Decimal | None


@dataclass(frozen=True)
class RecipeNutrition:
    contributions: list[IngredientContribution]
    total_kcal: Decimal
    total_protein_g: Decimal
    total_fat_g: Decimal
    total_carbs_g: Decimal
    total_fiber_g: Decimal | None
    kcal_per_100g: Decimal
    protein_per_100g: Decimal
    fat_per_100g: Decimal
    carbs_per_100g: Decimal
    fiber_per_100g: Decimal | None
    display: DisplayNutrition


def _decimal(value: Decimal | int | float | str | None, field_name: str) -> Decimal:
    if value is None:
        raise MissingNutrientError(f"Missing required nutrient: {field_name}")
    return Decimal(str(value))


def _q4(value: Decimal) -> Decimal:
    return value.quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def _q1(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return value.quantize(ONE_PLACE, rounding=ROUND_HALF_UP)


def _round_int(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


class NutritionCalculator:
    def calculate(
        self, *, ingredients: list[IngredientNutrition], final_weight_g: Decimal
    ) -> RecipeNutrition:
        final_weight = Decimal(str(final_weight_g))
        if final_weight <= 0:
            raise InvalidFinalWeightError("final_weight_g must be greater than zero")
        if not ingredients:
            raise NutritionCalculatorError("At least one ingredient is required")

        contributions: list[IngredientContribution] = []
        total_kcal = Decimal("0")
        total_protein = Decimal("0")
        total_fat = Decimal("0")
        total_carbs = Decimal("0")
        total_fiber: Decimal | None = Decimal("0")

        for ingredient in ingredients:
            mass_factor = Decimal(str(ingredient.mass_g)) / Decimal("100")
            kcal = _q4(mass_factor * _decimal(ingredient.kcal_per_100g, "kcal"))
            protein = _q4(mass_factor * _decimal(ingredient.protein_per_100g, "protein"))
            fat = _q4(mass_factor * _decimal(ingredient.fat_per_100g, "fat"))
            carbs = _q4(mass_factor * _decimal(ingredient.carbs_per_100g, "carbs"))
            fiber = None
            if ingredient.fiber_per_100g is not None:
                fiber = _q4(mass_factor * Decimal(str(ingredient.fiber_per_100g)))
            else:
                total_fiber = None

            total_kcal += kcal
            total_protein += protein
            total_fat += fat
            total_carbs += carbs
            if total_fiber is not None and fiber is not None:
                total_fiber += fiber

            contributions.append(
                IngredientContribution(
                    raw_text=ingredient.raw_text,
                    kcal=kcal,
                    protein_g=protein,
                    fat_g=fat,
                    carbs_g=carbs,
                    fiber_g=fiber,
                )
            )

        kcal_per_100g = _q4(total_kcal / final_weight * Decimal("100"))
        protein_per_100g = _q4(total_protein / final_weight * Decimal("100"))
        fat_per_100g = _q4(total_fat / final_weight * Decimal("100"))
        carbs_per_100g = _q4(total_carbs / final_weight * Decimal("100"))
        fiber_per_100g = (
            _q4(total_fiber / final_weight * Decimal("100")) if total_fiber is not None else None
        )

        return RecipeNutrition(
            contributions=contributions,
            total_kcal=_q4(total_kcal),
            total_protein_g=_q4(total_protein),
            total_fat_g=_q4(total_fat),
            total_carbs_g=_q4(total_carbs),
            total_fiber_g=_q4(total_fiber) if total_fiber is not None else None,
            kcal_per_100g=kcal_per_100g,
            protein_per_100g=protein_per_100g,
            fat_per_100g=fat_per_100g,
            carbs_per_100g=carbs_per_100g,
            fiber_per_100g=fiber_per_100g,
            display=DisplayNutrition(
                total_kcal=_round_int(total_kcal),
                total_protein_g=_q1(total_protein),
                total_fat_g=_q1(total_fat),
                total_carbs_g=_q1(total_carbs),
                total_fiber_g=_q1(total_fiber) if total_fiber is not None else None,
                kcal_per_100g=_round_int(kcal_per_100g),
                protein_per_100g=_q1(protein_per_100g),
                fat_per_100g=_q1(fat_per_100g),
                carbs_per_100g=_q1(carbs_per_100g),
                fiber_per_100g=_q1(fiber_per_100g),
            ),
        )

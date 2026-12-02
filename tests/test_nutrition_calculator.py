from decimal import Decimal

import pytest

from app.services.nutrition_calculator import (
    IngredientNutrition,
    InvalidFinalWeightError,
    MissingNutrientError,
    NutritionCalculator,
)


def test_calculates_totals_and_per_100g_for_cooked_weight_change():
    result = NutritionCalculator().calculate(
        ingredients=[
            IngredientNutrition(
                raw_text="chicken breast",
                mass_g=Decimal("1213"),
                kcal_per_100g=Decimal("120"),
                protein_per_100g=Decimal("23"),
                fat_per_100g=Decimal("2.6"),
                carbs_per_100g=Decimal("0"),
                fiber_per_100g=Decimal("0"),
            ),
            IngredientNutrition(
                raw_text="olive oil",
                mass_g=Decimal("19"),
                kcal_per_100g=Decimal("884"),
                protein_per_100g=Decimal("0"),
                fat_per_100g=Decimal("100"),
                carbs_per_100g=Decimal("0"),
                fiber_per_100g=Decimal("0"),
            ),
            IngredientNutrition(
                raw_text="spices",
                mass_g=Decimal("49"),
                kcal_per_100g=Decimal("0"),
                protein_per_100g=Decimal("0"),
                fat_per_100g=Decimal("0"),
                carbs_per_100g=Decimal("0"),
                fiber_per_100g=Decimal("0"),
            ),
        ],
        final_weight_g=Decimal("1080"),
    )

    assert result.total_kcal == Decimal("1623.5600")
    assert result.total_protein_g == Decimal("278.9900")
    assert result.total_fat_g == Decimal("50.5380")
    assert result.kcal_per_100g == Decimal("150.3296")
    assert result.protein_per_100g == Decimal("25.8324")
    assert result.display.kcal_per_100g == 150
    assert result.display.protein_per_100g == Decimal("25.8")
    assert result.contributions[1].fat_g == Decimal("19.0000")


def test_rejects_missing_required_nutrients():
    with pytest.raises(MissingNutrientError, match="kcal"):
        NutritionCalculator().calculate(
            ingredients=[
                IngredientNutrition(
                    raw_text="unknown",
                    mass_g=Decimal("100"),
                    kcal_per_100g=None,
                    protein_per_100g=Decimal("1"),
                    fat_per_100g=Decimal("1"),
                    carbs_per_100g=Decimal("1"),
                )
            ],
            final_weight_g=Decimal("100"),
        )


def test_rejects_non_positive_final_weight():
    with pytest.raises(InvalidFinalWeightError):
        NutritionCalculator().calculate(
            ingredients=[
                IngredientNutrition(
                    raw_text="water",
                    mass_g=Decimal("100"),
                    kcal_per_100g=Decimal("0"),
                    protein_per_100g=Decimal("0"),
                    fat_per_100g=Decimal("0"),
                    carbs_per_100g=Decimal("0"),
                )
            ],
            final_weight_g=Decimal("0"),
        )

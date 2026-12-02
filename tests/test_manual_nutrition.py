from decimal import Decimal

import pytest

from app.services.manual_nutrition import parse_manual_nutrition


def test_manual_nutrition_parser_accepts_macro_slash_format() -> None:
    parsed = parse_manual_nutrition("126/20.7/4.8/0", fallback_name="Lean Diced Beef")

    assert parsed.name == "Lean Diced Beef"
    assert parsed.kcal_per_100g == Decimal("126")
    assert parsed.fat_per_100g == Decimal("4.8")
    assert parsed.carbs_per_100g == Decimal("0")
    assert parsed.protein_per_100g == Decimal("20.7")


def test_manual_nutrition_parser_accepts_optional_name_override() -> None:
    parsed = parse_manual_nutrition(
        "Tesco Lean Diced Beef | 126/20.7/4.8/0",
        fallback_name="Lean Diced Beef",
    )

    assert parsed.name == "Tesco Lean Diced Beef"
    assert parsed.kcal_per_100g == Decimal("126")
    assert parsed.protein_per_100g == Decimal("20.7")


@pytest.mark.parametrize(
    "text",
    [
        "126/4.8/0",
        "126/protein/fat/0",
        "126/20.7/-4.8/0",
    ],
)
def test_manual_nutrition_parser_rejects_invalid_values(text: str) -> None:
    with pytest.raises(ValueError):
        parse_manual_nutrition(text, fallback_name="Lean Diced Beef")

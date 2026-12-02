from decimal import Decimal

import pytest

from app.schemas.llm import NutritionLabelExtractResult
from app.services.label_ocr_service import LabelFoodCreationInput, LabelOcrService


def test_label_extraction_requires_core_nutrients():
    extraction = NutritionLabelExtractResult(
        food_name="Protein bar",
        basis="per_100g",
        kcal_per_100g=Decimal("400"),
        protein_per_100g=Decimal("30"),
        fat_per_100g=None,
        carbs_per_100g=Decimal("40"),
        confidence=Decimal("0.95"),
    )

    with pytest.raises(ValueError, match="fat_per_100g"):
        LabelOcrService.validate_required_nutrients(extraction)


def test_per_serving_label_requires_serving_size_g():
    extraction = NutritionLabelExtractResult(
        food_name="Protein bar",
        basis="per_serving",
        serving_size_g=None,
        kcal_per_100g=Decimal("200"),
        protein_per_100g=Decimal("10"),
        fat_per_100g=Decimal("5"),
        carbs_per_100g=Decimal("25"),
        confidence=Decimal("0.95"),
    )

    with pytest.raises(ValueError, match="serving size"):
        LabelOcrService.validate_required_nutrients(extraction)


def test_low_confidence_label_needs_review():
    extraction = NutritionLabelExtractResult(
        food_name="Protein bar",
        basis="per_100g",
        kcal_per_100g=Decimal("400"),
        protein_per_100g=Decimal("30"),
        fat_per_100g=Decimal("12"),
        carbs_per_100g=Decimal("40"),
        confidence=Decimal("0.50"),
    )

    assert LabelOcrService.needs_review(extraction) is True


def test_label_with_warnings_needs_review():
    extraction = NutritionLabelExtractResult(
        food_name="Protein bar",
        basis="per_100g",
        kcal_per_100g=Decimal("400"),
        protein_per_100g=Decimal("30"),
        fat_per_100g=Decimal("12"),
        carbs_per_100g=Decimal("40"),
        confidence=Decimal("0.95"),
        needs_review=False,
        warnings=["Conflicting per-serving and per-100g blocks were visible."],
    )

    assert LabelOcrService.needs_review(extraction) is True


def test_label_food_creation_input_uses_extracted_name_or_raw_text():
    extraction = NutritionLabelExtractResult(
        food_name=None,
        basis="per_100g",
        kcal_per_100g=Decimal("400"),
        protein_per_100g=Decimal("30"),
        fat_per_100g=Decimal("12"),
        carbs_per_100g=Decimal("40"),
        confidence=Decimal("0.95"),
    )

    creation = LabelFoodCreationInput.from_extraction(
        extraction,
        fallback_name="unknown bar",
        source_reference="label-photo-id",
    )

    assert creation.canonical_name == "unknown bar"
    assert creation.source_reference == "label-photo-id"
    assert creation.kcal_per_100g == Decimal("400")

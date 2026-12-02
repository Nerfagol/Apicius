from decimal import Decimal

from app.models.foods import FoodSource, FoodState
from app.services.external_foods import ExternalFoodCandidate
from app.services.telegram_external_food_messages import (
    CREATE_LOCAL_FOOD_LABEL,
    NEXT_EXTERNAL_FOOD_LABEL,
    SKIP_EXTERNAL_FOOD_LABEL,
    build_external_food_review,
)


def test_external_food_review_shows_source_and_nutrition():
    candidate = ExternalFoodCandidate(
        source=FoodSource.OPEN_FOOD_FACTS,
        source_reference="openfoodfacts:123",
        canonical_name="Prymat Seasoning",
        brand_or_category="Prymat / Seasonings",
        state=FoodState.PACKAGED,
        kcal_per_100g=Decimal("174"),
        protein_per_100g=Decimal("6.3"),
        fat_per_100g=Decimal("5.2"),
        carbs_per_100g=Decimal("19"),
        fiber_per_100g=None,
        sugar_per_100g=Decimal("6.4"),
        saturated_fat_per_100g=Decimal("0.7"),
        salt_per_100g=Decimal("51.1"),
        sodium_mg_per_100g=None,
        confidence=Decimal("0.850"),
    )

    review = build_external_food_review(candidate, index=0, total=2)

    assert "External food candidate 1/2" in review.text
    assert "Open Food Facts" in review.text
    assert "Prymat Seasoning" in review.text
    assert "kcal/100g: 174" in review.text
    assert "protein/100g: 6.3" in review.text
    assert "Source ref: openfoodfacts:123" in review.text
    assert review.action_labels == (
        CREATE_LOCAL_FOOD_LABEL,
        NEXT_EXTERNAL_FOOD_LABEL,
        SKIP_EXTERNAL_FOOD_LABEL,
    )


def test_fatsecret_review_shows_brand_category_serving_and_full_nutrition():
    candidate = ExternalFoodCandidate(
        source=FoodSource.FATSECRET,
        source_reference="fatsecret:123:serving-40",
        canonical_name="Acme — Protein oats",
        brand_or_category="Acme / Breakfast, Grains",
        state=FoodState.PACKAGED,
        kcal_per_100g=Decimal("380"),
        protein_per_100g=Decimal("13"),
        fat_per_100g=Decimal("7"),
        carbs_per_100g=Decimal("68"),
        fiber_per_100g=Decimal("10"),
        sugar_per_100g=Decimal("2.5"),
        saturated_fat_per_100g=Decimal("1"),
        salt_per_100g=None,
        sodium_mg_per_100g=Decimal("5"),
        confidence=Decimal("0.8"),
        serving_description="1 bowl (40 g)",
    )

    text = build_external_food_review(candidate, index=0, total=1).text

    assert "Source: FatSecret" in text
    assert "Brand/category: Acme / Breakfast, Grains" in text
    assert "Source serving: 1 bowl (40 g)" in text
    assert "fiber/100g: 10" in text
    assert "sugar/100g: 2.5" in text
    assert "saturated fat/100g: 1" in text
    assert "sodium mg/100g: 5" in text

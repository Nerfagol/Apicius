import uuid
from decimal import Decimal

from app.models.foods import FoodSource, FoodState
from app.models.recipes import RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.schemas.llm import NutritionLabelExtractResult
from app.services.external_foods import ExternalFoodCandidate
from app.services.manual_nutrition import ManualNutritionInput
from app.services.telegram_workspace import (
    WORKSPACE_MESSAGE_LIMIT,
    fit_workspace_html,
    format_external_food_workspace,
    format_label_nutrition_revision_workspace,
    format_label_workspace,
    format_nutrition_revision_workspace,
    format_recipe_workspace,
)


def test_nutrition_revision_review_labels_old_and_proposed_values() -> None:
    current = ManualNutritionInput(
        name="Seasoning",
        kcal_per_100g=Decimal("100"),
        protein_per_100g=Decimal("2"),
        fat_per_100g=Decimal("3"),
        carbs_per_100g=Decimal("4"),
    )
    proposed = ManualNutritionInput(
        name="Seasoning",
        kcal_per_100g=Decimal("210"),
        protein_per_100g=Decimal("5"),
        fat_per_100g=Decimal("6"),
        carbs_per_100g=Decimal("7"),
    )

    text = format_nutrition_revision_workspace(current, proposed)

    assert "Current · 100 kcal · P 2 g · F 3 g · C 4 g" in text
    assert "Proposed · 210 kcal · P 5 g · F 6 g · C 7 g" in text


def test_label_nutrition_revision_review_shows_optional_values_that_will_change() -> None:
    current = {
        "name": "Seasoning",
        "kcal_per_100g": "100",
        "protein_per_100g": "2",
        "fat_per_100g": "3",
        "carbs_per_100g": "4",
        "fiber_per_100g": "8",
        "sugar_per_100g": "11",
        "saturated_fat_per_100g": None,
        "salt_per_100g": "1.2",
        "sodium_mg_per_100g": None,
    }
    extraction = NutritionLabelExtractResult(
        food_name="Seasoning",
        kcal_per_100g=Decimal("210"),
        protein_per_100g=Decimal("5"),
        fat_per_100g=Decimal("6"),
        carbs_per_100g=Decimal("7"),
        fiber_per_100g=Decimal("9"),
        sugar_per_100g=Decimal("10"),
        salt_per_100g=Decimal("1.5"),
    )

    text = format_label_nutrition_revision_workspace(current, extraction)

    assert "Fiber · Current 8 g → Proposed 9 g" in text
    assert "Sugar · Current 11 g → Proposed 10 g" in text
    assert "Salt · Current 1.2 g → Proposed 1.5 g" in text


def _recipe(ingredient_count: int = 8) -> RecipeVersion:
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=1,
        title="Beef <stew> & sauce",
        final_weight_g=Decimal("1343"),
        total_kcal=Decimal("1520"),
        total_protein_g=Decimal("220"),
        total_fat_g=Decimal("55"),
        total_carbs_g=Decimal("30"),
        total_fiber_g=Decimal("4"),
        kcal_per_100g=Decimal("113.18"),
        protein_per_100g=Decimal("16.38"),
        fat_per_100g=Decimal("4.1"),
        carbs_per_100g=Decimal("2.23"),
        fiber_per_100g=Decimal("0.3"),
        comment="1. Cook at 120 C for 3 hours.\n2. Rest & serve.",
        status=RecipeVersionStatus.DRAFT,
    )
    version.ingredients = [
        RecipeIngredient(
            raw_text=f"ingredient <{index}>",
            resolved_name=f"resolved & food {index}",
            mass_g=Decimal("100"),
            kcal_contribution=Decimal("120"),
            sort_order=index,
        )
        for index in range(ingredient_count)
    ]
    return version


def test_draft_summary_is_short_escaped_and_progressively_disclosed() -> None:
    text = format_recipe_workspace(
        _recipe(),
        confirmed=False,
        detailed=False,
        skipped_synonyms=["sauce <generic>"],
    )

    assert len(text.splitlines()) <= 18
    assert "ingredient &lt;5&gt;" in text
    assert "ingredient &lt;6&gt;" not in text
    assert "…and 2 more" in text
    assert "Beef &lt;stew&gt; &amp; sauce" in text
    assert "sauce &lt;generic&gt;" in text
    assert "Instructions captured" in text


def test_detail_view_contains_all_mappings_calories_and_instructions() -> None:
    text = format_recipe_workspace(
        _recipe(), confirmed=False, detailed=True, skipped_synonyms=[]
    )

    assert "ingredient &lt;7&gt; → resolved &amp; food 7" in text
    assert "120 kcal" in text
    assert "Cook at 120 C for 3 hours." in text
    assert "Rest &amp; serve." in text
    assert len(text) <= WORKSPACE_MESSAGE_LIMIT


def test_compact_external_review_retains_all_available_metadata() -> None:
    candidate = ExternalFoodCandidate(
        source=FoodSource.FATSECRET,
        source_reference="fatsecret:<food>:serving",
        canonical_name="Brand <protein> oats",
        brand_or_category="Acme & family",
        state=FoodState.PACKAGED,
        kcal_per_100g=Decimal("380"),
        protein_per_100g=Decimal("13"),
        fat_per_100g=Decimal("7"),
        carbs_per_100g=Decimal("68"),
        fiber_per_100g=Decimal("8"),
        sugar_per_100g=Decimal("4"),
        saturated_fat_per_100g=Decimal("1.2"),
        salt_per_100g=Decimal("0.3"),
        sodium_mg_per_100g=Decimal("120"),
        confidence=Decimal("0.86"),
        serving_description="1 bowl (40 g)",
    )

    text = format_external_food_workspace(
        candidate,
        index=0,
        total=2,
        original_query="овсянка",
        external_query="oats",
    )

    for expected in (
        "FatSecret",
        "Brand &lt;protein&gt; oats",
        "Acme &amp; family",
        "1 bowl (40 g)",
        "380 kcal",
        "P 13 g",
        "Fiber 8 g",
        "Sugar 4 g",
        "Sat fat 1.2 g",
        "Salt 0.3 g",
        "Sodium 120 mg",
        "86%",
        "fatsecret:&lt;food&gt;:serving",
        "овсянка → oats",
    ):
        assert expected in text


def test_label_review_retains_all_nutrients_source_and_confidence() -> None:
    extraction = NutritionLabelExtractResult(
        food_name="Rub & spice",
        serving_size_g=Decimal("25"),
        kcal_per_100g=Decimal("304"),
        protein_per_100g=Decimal("8.4"),
        fat_per_100g=Decimal("5.3"),
        carbs_per_100g=Decimal("51.4"),
        fiber_per_100g=Decimal("8.1"),
        sugar_per_100g=Decimal("22.9"),
        saturated_fat_per_100g=Decimal("0.7"),
        salt_per_100g=Decimal("20.25"),
        sodium_mg_per_100g=Decimal("8100"),
        confidence=Decimal("0.95"),
        source_note="Typical values <table>",
    )

    text = format_label_workspace(extraction, fallback_name="seasoning")

    for expected in (
        "Rub &amp; spice",
        "Serving · 25 g",
        "304 kcal",
        "P 8.4 g",
        "Fiber 8.1 g",
        "Sugar 22.9 g",
        "Sat fat 0.7 g",
        "Salt 20.25 g",
        "Sodium 8100 mg",
        "95%",
        "Typical values &lt;table&gt;",
    ):
        assert expected in text


def test_fit_workspace_html_enforces_safe_message_budget() -> None:
    text = "\n".join(f"<b>line {index}</b>" for index in range(1000))

    fitted = fit_workspace_html(text)

    assert len(fitted) <= WORKSPACE_MESSAGE_LIMIT
    assert fitted.endswith("Open in Web for remaining details.")

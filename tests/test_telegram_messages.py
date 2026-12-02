import uuid
from decimal import Decimal

import pytest

import app.services.telegram_messages as telegram_messages
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.recipes import RecipeIngredient, RecipeVersion, RecipeVersionStatus


def _version(*, raw_text: str = "chicken breast") -> RecipeVersion:
    version = RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=uuid.uuid4(),
        version_number=1,
        title="Test recipe",
        final_weight_g=Decimal("430"),
        comment="Cook until done.",
        total_kcal=Decimal("650"),
        total_protein_g=Decimal("105"),
        total_fat_g=Decimal("12"),
        total_carbs_g=Decimal("30"),
        total_fiber_g=Decimal("0"),
        kcal_per_100g=Decimal("151.1628"),
        protein_per_100g=Decimal("24.4186"),
        fat_per_100g=Decimal("2.7907"),
        carbs_per_100g=Decimal("6.9767"),
        fiber_per_100g=Decimal("0"),
        status=RecipeVersionStatus.DRAFT,
    )
    version.ingredients = [
        RecipeIngredient(
            raw_text=raw_text,
            resolved_name="Chicken breast raw",
            mass_g=Decimal("500"),
            kcal_contribution=Decimal("600"),
            protein_contribution_g=Decimal("100"),
            fat_contribution_g=Decimal("10"),
            carbs_contribution_g=Decimal("0"),
        ),
        RecipeIngredient(
            raw_text="olive oil",
            resolved_name="Olive oil",
            mass_g=Decimal("20"),
            kcal_contribution=Decimal("50"),
            protein_contribution_g=Decimal("0"),
            fat_contribution_g=Decimal("2"),
            carbs_contribution_g=Decimal("0"),
        ),
    ]
    version.ingredients[0].food_item = FoodItem(
        canonical_name="Chicken breast raw",
        emoji="🐔",
        state=FoodState.RAW,
        kcal_per_100g=Decimal("120"),
        protein_per_100g=Decimal("20"),
        fat_per_100g=Decimal("2"),
        carbs_per_100g=Decimal("0"),
        source=FoodSource.SEED,
        confidence=Decimal("0.900"),
    )
    return version


def test_format_recipe_preview_shows_review_table_and_total_calories() -> None:
    message = telegram_messages.format_recipe_preview(_version())

    assert "Review recipe before confirming" in message
    assert "Ingredient review:" in message
    assert "1. chicken breast -> Chicken breast raw" in message
    assert "500 g" in message
    assert "120 kcal/100g" in message
    assert "600 kcal" in message
    assert "Total recipe: 650 kcal" in message
    assert "Final per 100 g: 151 kcal" in message
    assert "Protein: 24.4 g" in message
    assert "Cooking instructions:" in message


def test_format_recipe_preview_marks_generic_terms_for_review() -> None:
    message = telegram_messages.format_recipe_preview(_version(raw_text="приправа"))

    assert "needs check" in message
    assert "приправа -> Chicken breast raw" in message


def test_format_recipe_version_message_uses_emoji_sections_and_preserves_numbers() -> None:
    message = telegram_messages.format_recipe_version_message(_version())

    assert "🍽️ Test recipe v1" in message
    assert "⚖️ Final cooked weight: 430 g" in message
    assert "📊 Per 100 g" in message
    assert "🔥 151 kcal" in message
    assert "💪 Protein: 24.4 g" in message
    assert "🫒 Fat: 2.8 g" in message
    assert "🍞 Carbs: 7.0 g" in message
    assert "🌾 Fiber: 0.0 g" in message
    assert "🧾 Ingredients" in message
    assert "🐔 Chicken breast raw: 500 g" in message
    assert "🍽️ Olive oil: 20 g" in message
    assert "🍳 Cooking instructions:" in message


def test_format_recipe_version_message_converts_instruction_source() -> None:
    version = _version()
    version.comment = "## Prep\n**Mix** _gently_\n- Salt"

    message = telegram_messages.format_recipe_version_message(version)

    assert "Prep" in message
    assert "Mix gently" in message
    assert "\u2022 Salt" in message
    assert "**Mix**" not in message
    assert "<strong>" not in message


def test_format_recipe_version_message_shows_family_organization() -> None:
    message = telegram_messages.format_recipe_version_message(
        _version(),
        tags=["Family favourite", "Weeknight"],
        planning_labels=["Dinner", "Quick"],
    )

    assert "🗓 Planning: Dinner, Quick" in message
    assert "🏷 Tags: Family favourite, Weeknight" in message


def test_format_recipe_version_message_respects_telegram_limit() -> None:
    version = _version()
    version.comment = "Long instruction " * 600

    message = telegram_messages.format_recipe_version_message(
        version,
        tags=["Family favourite"],
        planning_labels=["Dinner"],
    )

    assert len(message) <= telegram_messages.TELEGRAM_MESSAGE_LIMIT
    assert len(message) > 4000
    assert "Planning: Dinner" in message
    assert "Tags: Family favourite" in message
    assert message.endswith("…")


def test_risky_generic_ingredient_detection_uses_whole_terms() -> None:
    helper = getattr(telegram_messages, "is_risky_generic_ingredient", None)
    if helper is None:
        pytest.fail("telegram_messages.is_risky_generic_ingredient is missing")

    assert helper("приправа для курицы")
    assert helper("golden crispy seasoning")
    assert not helper("chicken breast")
    assert not helper("passion fruit")


def test_channel_rich_table_is_compact_and_keeps_private_details() -> None:
    version = _version()
    payload = telegram_messages.format_recipe_channel_message(version)
    assert set(payload) == {"html"}
    html = payload["html"]
    assert "<h2>🍽️ Test recipe</h2>" in html
    assert "v1" in html
    assert "Cooked weight: 430 g" in html
    assert "<table bordered compact>" in html
    assert "<th>Nutrition</th><th>Per 100 g</th>" in html
    for name, value in [
        ("🔥 Energy", "151 kcal"),
        ("💪 Protein", "24.4 g"),
        ("🫒 Fat", "2.8 g"),
        ("🍞 Carbs", "7.0 g"),
        ("🌾 Fibre", "0.0 g"),
    ]:
        assert f'<td>{name}</td><td align="right">{value}</td>' in html
    assert "Ingredients" not in html
    assert "Chicken breast raw" not in html
    assert "Cook until done." not in html
    private = telegram_messages.format_recipe_version_message(version)
    assert "Chicken breast raw" in private
    assert "Cook until done." in private


@pytest.mark.parametrize("fibre", [None, Decimal("0"), Decimal("1.25")])
def test_channel_rich_table_optional_fibre_and_half_up_rounding(fibre) -> None:
    version = _version()
    version.fiber_per_100g = fibre
    version.kcal_per_100g = Decimal("151.5")
    version.protein_per_100g = Decimal("24.45")
    html = telegram_messages.format_recipe_channel_message(version)["html"]
    assert "152 kcal" in html
    assert "24.5 g" in html
    assert ("<td>🌾 Fibre</td>" in html) is (fibre is not None)
    if fibre is not None:
        assert f"{fibre.quantize(Decimal('0.1'), rounding='ROUND_HALF_UP')} g" in html


def test_channel_rich_table_escapes_user_text_and_preserves_revision() -> None:
    version = _version()
    version.title = "<b>Курица & rice</b>"
    version.content_revision = 2
    html = telegram_messages.format_recipe_channel_message(
        version,
        tags=["<i>Family</i>"],
        planning_labels=["Dinner & lunch"],
    )["html"]
    assert "&lt;b&gt;Курица &amp; rice&lt;/b&gt;</h2>" in html
    assert "v1.2" in html
    assert "Tags: &lt;i&gt;Family&lt;/i&gt;" in html
    assert "Planning: Dinner &amp; lunch" in html


def test_channel_photo_is_embedded_inside_same_rich_message():
    with_photo = telegram_messages.format_recipe_channel_message(_version(), has_photo=True)["html"]
    assert '<img src="tg://photo?id=recipe_cover"/>' in with_photo
    assert with_photo.index("<h2>") < with_photo.index("<img") < with_photo.index("<table")
    assert "<img" not in telegram_messages.format_recipe_channel_message(_version())["html"]

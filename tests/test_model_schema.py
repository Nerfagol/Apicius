from decimal import Decimal

import pytest

from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.integrations import FatSecretDiaryEntry, FatSecretUserFoodExport
from app.models.recipes import DEFAULT_RECIPE_CATEGORY, RecipeFamily
from app.models.telegram import TelegramRecipeSession


def test_telegram_recipe_session_state_column_has_headroom_for_new_states():
    state_type = TelegramRecipeSession.__table__.c.state.type

    assert state_type.length >= 32


def test_food_item_has_category_and_emoji_columns():
    columns = FoodItem.__table__.c

    assert "category" in columns
    assert "emoji" in columns


def test_food_item_has_optional_unique_successor_reference():
    column = FoodItem.__table__.c.superseded_by_food_item_id

    assert column.nullable is True
    assert column.index is True
    assert column.unique is True


def test_recipe_family_has_indexed_category_column():
    columns = RecipeFamily.__table__.c

    assert "category" in columns
    assert columns.category.index is True


def test_recipe_family_has_one_optional_cover_image_contract():
    columns = RecipeFamily.__table__.c

    assert columns.cover_image_path.nullable is True
    assert columns.cover_image_source.nullable is True
    assert columns.cover_image_updated_at.nullable is True


def test_fatsecret_diary_models_have_expected_columns():
    user_export_columns = FatSecretUserFoodExport.__table__.c
    diary_columns = FatSecretDiaryEntry.__table__.c

    assert "telegram_user_id" in user_export_columns
    assert "recipe_version_id" in user_export_columns
    assert "fatsecret_food_id" in user_export_columns
    assert "serving_id" in user_export_columns
    assert "fatsecret_food_entry_id" in diary_columns
    assert "amount_g" in diary_columns
    assert "date_int" in diary_columns


@pytest.mark.asyncio
async def test_food_item_category_and_emoji_defaults(async_session):
    food = FoodItem(
        canonical_name="test default food",
        state=FoodState.RAW,
        kcal_per_100g=Decimal("1"),
        protein_per_100g=Decimal("1"),
        fat_per_100g=Decimal("1"),
        carbs_per_100g=Decimal("1"),
        source=FoodSource.SEED,
        confidence=Decimal("0.900"),
    )
    async_session.add(food)
    await async_session.flush()
    await async_session.refresh(food)

    assert food.category == "Other"
    assert food.emoji == "🍽️"


@pytest.mark.asyncio
async def test_recipe_family_category_defaults_to_other(async_session):
    family = RecipeFamily(title="Default category")
    async_session.add(family)
    await async_session.flush()
    await async_session.refresh(family)

    assert family.category == DEFAULT_RECIPE_CATEGORY

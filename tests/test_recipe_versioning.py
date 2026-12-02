from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models.foods import FoodSource
from app.models.recipes import RecipeFamily, RecipeVersion, RecipeVersionStatus
from app.services.food_revisions import FoodNutritionRevisionInput, FoodRevisionService
from app.services.recipe_service import RecipeIngredientInput, RecipeService


@pytest.mark.asyncio
async def test_copy_latest_recipe_preserves_saved_nutrition(async_session, seed_food_item):
    service = RecipeService()
    oat = await seed_food_item("Oats", kcal=400, protein=12, fat=8, carbs=60)
    water = await seed_food_item("Water", kcal=0, protein=0, fat=0, carbs=0)
    first = await service.create_family_with_draft_version(
        async_session,
        title="Porridge",
        category="Pasta & grains",
        final_weight_g=Decimal("100"),
        ingredients=[RecipeIngredientInput(oat.id, "old oats", Decimal("100"))],
        comment="First instructions",
    )
    await service.confirm_version(async_session, first.id)
    latest = await service.save_as_new_version(
        async_session,
        first.id,
        final_weight_g=Decimal("250"),
        ingredients=[
            RecipeIngredientInput(water.id, "water", Decimal("200")),
            RecipeIngredientInput(oat.id, "oats", Decimal("50")),
        ],
        cooking_instructions=None,
    )
    # A historical snapshot can differ from current food data after a food merge.
    oat.kcal_per_100g = Decimal("500")
    oat.is_archived = True
    await async_session.flush()
    source_family = await async_session.get(RecipeFamily, first.recipe_family_id)
    source_family.title = "Breakfast porridge"
    source_family.is_archived = True
    source_family.cover_image_path = "porridge.webp"
    await async_session.flush()

    copied = await service.copy_latest_recipe(
        async_session, source_family.id, created_by=None
    )
    copy_family = await async_session.scalar(
        select(RecipeFamily)
        .where(RecipeFamily.id == copied.recipe_family_id)
        .options(selectinload(RecipeFamily.versions).selectinload(RecipeVersion.ingredients))
    )

    assert copy_family.id != source_family.id
    assert copied.title == copy_family.title == "Copy of Breakfast porridge"
    assert copy_family.category == "Pasta & grains"
    assert copy_family.is_archived is False
    assert copy_family.cover_image_path is None
    assert [version.id for version in copy_family.versions] == [copied.id]
    assert copied.version_number == 1
    assert copied.parent_version_id is None
    assert copied.content_revision == 0
    assert copied.status == RecipeVersionStatus.CONFIRMED
    assert copied.final_weight_g == Decimal("250")
    assert copied.comment is None
    assert copied.total_kcal == Decimal("200")
    assert copied.kcal_per_100g == Decimal("80")
    assert [
        (row.food_item_id, row.raw_text, row.mass_g, row.kcal_contribution)
        for row in copied.ingredients
    ] == [
        (water.id, "water", Decimal("200"), Decimal("0")),
        (oat.id, "oats", Decimal("50"), Decimal("200")),
    ]
    assert latest.version_number == 2
    assert copied.ingredients[1].id != latest.ingredients[1].id
    assert source_family.cover_image_path == "porridge.webp"
    assert source_family.is_archived is True


@pytest.mark.asyncio
async def test_duplicate_as_draft_uses_latest_food_revision(
    async_session, seed_food_item
):
    service = RecipeService()
    chicken = await seed_food_item(
        "chicken breast", kcal=120, protein=23, fat=2.6, carbs=0
    )
    confirmed = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("100"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id,
                raw_text="chicken breast",
                mass_g=Decimal("100"),
            )
        ],
    )
    await service.confirm_version(async_session, confirmed.id)
    original_kcal = confirmed.kcal_per_100g
    revised = await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=chicken.id,
        nutrition=FoodNutritionRevisionInput(
            kcal_per_100g=Decimal("240"),
            protein_per_100g=Decimal("30"),
            fat_per_100g=Decimal("8"),
            carbs_per_100g=Decimal("1"),
            source=FoodSource.MANUAL,
        ),
        actor_id=None,
    )

    draft = await service.duplicate_as_draft(async_session, confirmed.id)
    await async_session.refresh(confirmed, attribute_names=["ingredients"])
    await async_session.refresh(draft, attribute_names=["ingredients"])

    assert confirmed.ingredients[0].food_item_id == chicken.id
    assert confirmed.kcal_per_100g == original_kcal == Decimal("120")
    assert draft.ingredients[0].food_item_id == revised.id
    assert draft.kcal_per_100g == Decimal("240")


@pytest.mark.asyncio
async def test_save_as_new_version_uses_latest_food_revision(
    async_session, seed_food_item
):
    service = RecipeService()
    original_food = await seed_food_item(
        "chicken breast", kcal=120, protein=23, fat=2.6, carbs=0
    )
    v1 = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("100"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=original_food.id,
                raw_text="chicken breast",
                mass_g=Decimal("100"),
            )
        ],
    )
    await service.confirm_version(async_session, v1.id)
    second_food = await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=original_food.id,
        nutrition=FoodNutritionRevisionInput(
            kcal_per_100g=Decimal("180"),
            protein_per_100g=Decimal("25"),
            fat_per_100g=Decimal("5"),
            carbs_per_100g=Decimal("1"),
            source=FoodSource.MANUAL,
        ),
        actor_id=None,
    )
    latest_food = await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=second_food.id,
        nutrition=FoodNutritionRevisionInput(
            kcal_per_100g=Decimal("240"),
            protein_per_100g=Decimal("30"),
            fat_per_100g=Decimal("8"),
            carbs_per_100g=Decimal("1"),
            source=FoodSource.MANUAL,
        ),
        actor_id=None,
    )

    v2 = await service.save_as_new_version(
        async_session,
        v1.id,
        final_weight_g=Decimal("100"),
        cooking_instructions=None,
        ingredients=[
            RecipeIngredientInput(
                food_item_id=original_food.id,
                raw_text="chicken breast",
                mass_g=Decimal("100"),
            )
        ],
    )
    await async_session.refresh(v1, attribute_names=["ingredients"])
    await async_session.refresh(v2, attribute_names=["ingredients"])

    assert v1.ingredients[0].food_item_id == original_food.id
    assert v1.kcal_per_100g == Decimal("120")
    assert v2.ingredients[0].food_item_id == latest_food.id
    assert v2.kcal_per_100g == Decimal("240")


@pytest.mark.asyncio
async def test_create_family_v1_duplicate_and_confirm_v2(async_session, seed_food_item):
    service = RecipeService()
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0
    )
    oil = await seed_food_item("olive oil", kcal=884, protein=0, fat=100, carbs=0)

    v1 = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
            ),
            RecipeIngredientInput(food_item_id=oil.id, raw_text="oil", mass_g=Decimal("10")),
        ],
        comment="first",
    )
    await service.confirm_version(async_session, v1.id)

    v2 = await service.duplicate_as_draft(async_session, v1.id)
    v2.final_weight_g = Decimal("450")
    v2.comment = "second"
    await service.recalculate_version(async_session, v2.id)
    await service.confirm_version(async_session, v2.id)

    versions = (
        (
            await async_session.execute(
                select(RecipeVersion).where(RecipeVersion.recipe_family_id == v1.recipe_family_id)
            )
        )
        .scalars()
        .all()
    )

    assert [version.version_number for version in versions] == [1, 2]
    assert versions[0].status == RecipeVersionStatus.CONFIRMED
    assert versions[0].final_weight_g == Decimal("500.00")
    assert versions[0].comment == "first"
    assert versions[1].status == RecipeVersionStatus.CONFIRMED
    assert versions[1].parent_version_id == v1.id
    assert versions[1].final_weight_g == Decimal("450.00")
    assert versions[1].kcal_per_100g != versions[0].kcal_per_100g


@pytest.mark.asyncio
async def test_update_draft_replaces_ingredients_and_preserves_confirmed_parent(
    async_session, seed_food_item
):
    service = RecipeService()
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0
    )
    oil = await seed_food_item("olive oil", kcal=884, protein=0, fat=100, carbs=0)

    v1 = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
            )
        ],
        comment="Original instructions",
    )
    await service.confirm_version(async_session, v1.id)
    await async_session.refresh(v1)
    original_v1_kcal = v1.kcal_per_100g
    original_v1_updated_at = v1.updated_at

    v2 = await service.duplicate_as_draft(async_session, v1.id)
    updated = await service.update_draft_version(
        async_session,
        v2.id,
        final_weight_g=Decimal("450"),
        cooking_instructions="Brown chicken, then rest before slicing.",
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken breast", mass_g=Decimal("450")
            ),
            RecipeIngredientInput(food_item_id=oil.id, raw_text="olive oil", mass_g=Decimal("20")),
        ],
    )

    assert updated.status == RecipeVersionStatus.DRAFT
    assert updated.comment == "Brown chicken, then rest before slicing."
    assert updated.final_weight_g == Decimal("450")
    assert [ingredient.raw_text for ingredient in updated.ingredients] == [
        "chicken breast",
        "olive oil",
    ]
    assert [ingredient.mass_g for ingredient in updated.ingredients] == [
        Decimal("450"),
        Decimal("20"),
    ]
    assert updated.kcal_per_100g != original_v1_kcal
    assert updated.updated_at is not None

    versions = (
        (
            await async_session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.recipe_family_id == v1.recipe_family_id)
                .order_by(RecipeVersion.version_number)
            )
        )
        .scalars()
        .all()
    )
    assert versions[0].comment == "Original instructions"
    assert versions[0].kcal_per_100g == original_v1_kcal
    assert versions[0].updated_at == original_v1_updated_at


@pytest.mark.asyncio
async def test_update_confirmed_version_is_rejected(async_session, seed_food_item):
    service = RecipeService()
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0
    )
    v1 = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
            )
        ],
        comment="Original instructions",
    )
    await service.confirm_version(async_session, v1.id)

    with pytest.raises(ValueError, match="draft"):
        await service.update_draft_version(
            async_session,
            v1.id,
            final_weight_g=Decimal("450"),
            cooking_instructions="Changed",
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("450")
                )
            ],
        )


@pytest.mark.asyncio
async def test_delete_middle_version_renumbers_and_relinks_children(async_session, seed_food_item):
    service = RecipeService()
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0
    )
    v1 = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
            )
        ],
    )
    v2 = await service.duplicate_as_draft(async_session, v1.id)
    v3 = await service.duplicate_as_draft(async_session, v2.id)

    family_deleted = await service.delete_version(
        async_session, v2.id, recipe_family_id=v1.recipe_family_id
    )
    await async_session.commit()

    versions = (
        (
            await async_session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.recipe_family_id == v1.recipe_family_id)
                .order_by(RecipeVersion.version_number)
            )
        )
        .scalars()
        .all()
    )
    assert family_deleted is False
    assert [version.id for version in versions] == [v1.id, v3.id]
    assert [version.version_number for version in versions] == [1, 2]
    assert versions[1].parent_version_id == v1.id


@pytest.mark.asyncio
async def test_delete_last_version_removes_recipe_family(async_session, seed_food_item):
    service = RecipeService()
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0
    )
    version = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
            )
        ],
    )

    family_deleted = await service.delete_version(
        async_session, version.id, recipe_family_id=version.recipe_family_id
    )
    await async_session.commit()

    assert family_deleted is True
    assert await async_session.get(RecipeFamily, version.recipe_family_id) is None
    assert await async_session.get(RecipeVersion, version.id) is None


@pytest.mark.asyncio
async def test_update_confirmed_version_tracks_only_real_content_revisions(
    async_session, seed_food_item
):
    service = RecipeService()
    chicken = await seed_food_item("chicken", kcal=120, protein=23, fat=2.6, carbs=0)
    ingredients = [
        RecipeIngredientInput(
            food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
        )
    ]
    version = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=ingredients,
        comment="Cook gently.",
    )
    await service.confirm_version(async_session, version.id)

    unchanged = await service.update_current_version(
        async_session,
        version.id,
        final_weight_g=Decimal("500"),
        cooking_instructions="Cook gently.",
        ingredients=ingredients,
    )
    original_kcal_per_100g = unchanged.version.kcal_per_100g
    changed = await service.update_current_version(
        async_session,
        version.id,
        final_weight_g=Decimal("450"),
        cooking_instructions="Cook gently.",
        ingredients=ingredients,
    )

    assert unchanged.changed is False
    assert changed.changed is True
    assert changed.version.content_revision == 1
    assert changed.version.status == RecipeVersionStatus.CONFIRMED
    assert changed.version.kcal_per_100g > original_kcal_per_100g


@pytest.mark.asyncio
async def test_save_from_older_version_creates_latest_confirmed_child(
    async_session, seed_food_item
):
    service = RecipeService()
    chicken = await seed_food_item("chicken", kcal=120, protein=23, fat=2.6, carbs=0)
    ingredients = [
        RecipeIngredientInput(
            food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
        )
    ]
    v1 = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=ingredients,
    )
    await service.confirm_version(async_session, v1.id)
    v2 = await service.save_as_new_version(
        async_session,
        v1.id,
        final_weight_g=Decimal("480"),
        cooking_instructions=None,
        ingredients=ingredients,
    )
    v3 = await service.save_as_new_version(
        async_session,
        v1.id,
        final_weight_g=Decimal("460"),
        cooking_instructions=None,
        ingredients=ingredients,
    )

    assert (v2.version_number, v3.version_number) == (2, 3)
    assert v3.parent_version_id == v1.id
    assert v3.content_revision == 0
    assert v3.status == RecipeVersionStatus.CONFIRMED


@pytest.mark.asyncio
async def test_version_titles_are_historical_while_family_metadata_tracks_latest_save(
    async_session, seed_food_item
):
    service = RecipeService()
    chicken = await seed_food_item("chicken", kcal=120, protein=23, fat=2.6, carbs=0)
    ingredients = [
        RecipeIngredientInput(
            food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
        )
    ]
    v1 = await service.create_family_with_draft_version(
        async_session,
        title="Chicken traybake",
        category="Meat dishes",
        final_weight_g=Decimal("500"),
        ingredients=ingredients,
    )
    await service.confirm_version(async_session, v1.id)

    v2 = await service.save_as_new_version(
        async_session,
        v1.id,
        title="Lemon chicken traybake",
        category="Sides",
        final_weight_g=Decimal("480"),
        cooking_instructions="Add lemon.",
        ingredients=ingredients,
    )
    corrected = await service.update_current_version(
        async_session,
        v2.id,
        title="Lemon and herb chicken",
        category="Meat dishes",
        final_weight_g=Decimal("480"),
        cooking_instructions="Add lemon.",
        ingredients=ingredients,
    )

    versions = (
        await async_session.execute(
            select(RecipeVersion)
            .where(RecipeVersion.recipe_family_id == v1.recipe_family_id)
            .order_by(RecipeVersion.version_number)
        )
    ).scalars().all()
    family = await async_session.get(RecipeFamily, v1.recipe_family_id)

    assert [version.title for version in versions] == [
        "Chicken traybake",
        "Lemon and herb chicken",
    ]
    assert corrected.changed is True
    assert corrected.version.content_revision == 1
    assert family.title == "Lemon and herb chicken"
    assert family.category == "Meat dishes"

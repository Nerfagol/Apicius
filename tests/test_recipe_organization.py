from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.models.recipes import (
    RecipeFamily,
    RecipeFamilyPlanningLabel,
    RecipeTag,
    recipe_family_tags,
)
from app.services.recipe_organization import (
    RecipeOrganizationService,
    normalize_planning_labels,
    normalize_recipe_tags,
    split_tag_input,
)
from app.services.recipe_service import RecipeIngredientInput, RecipeService


def test_tag_normalization_is_case_insensitive_ordered_and_preserves_first_spelling():
    assert split_tag_input("  Weeknight,\nkid friendly, WEEKnight, ") == [
        "  Weeknight",
        "kid friendly",
        " WEEKnight",
    ]
    assert normalize_recipe_tags(["  Weeknight ", "kid   friendly", "WEEKnight"]) == [
        ("kid friendly", "kid friendly"),
        ("weeknight", "Weeknight"),
    ]


def test_tag_and_planning_label_validation_limits():
    with pytest.raises(ValueError, match="32 characters"):
        normalize_recipe_tags(["x" * 33])
    with pytest.raises(ValueError, match="no more than 8"):
        normalize_recipe_tags([f"tag {index}" for index in range(9)])
    with pytest.raises(ValueError, match="valid meal-planning"):
        normalize_planning_labels(["Dinner", "Tomorrow"])
    assert normalize_planning_labels(["Quick", "Dinner", "Quick"]) == ["Dinner", "Quick"]


@pytest.mark.asyncio
async def test_recipe_service_stores_shared_organization_and_reuses_tags(
    async_session, seed_food_item
):
    food = await seed_food_item("carrot", kcal=41, protein=0.9, fat=0.2, carbs=10)
    service = RecipeService()
    first = await service.create_family_with_draft_version(
        async_session,
        title="Carrot soup",
        final_weight_g=Decimal("500"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=food.id,
                raw_text="carrot",
                mass_g=Decimal("500"),
            )
        ],
        tags=["Weeknight", "family favourite"],
        planning_labels=["Dinner", "Quick"],
    )
    second = await service.create_family_with_draft_version(
        async_session,
        title="Carrot salad",
        final_weight_g=Decimal("400"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=food.id,
                raw_text="carrot",
                mass_g=Decimal("400"),
            )
        ],
        tags=["WEEKnight"],
        planning_labels=["Lunch"],
    )
    await async_session.flush()

    families = (
        (
            await async_session.execute(
                select(RecipeFamily)
                .where(RecipeFamily.id.in_([first.recipe_family_id, second.recipe_family_id]))
                .options(
                    selectinload(RecipeFamily.tags),
                    selectinload(RecipeFamily.planning_labels),
                )
            )
        )
        .scalars()
        .all()
    )
    by_title = {family.title: family for family in families}
    assert by_title["Carrot soup"].tag_names == ["family favourite", "Weeknight"]
    assert by_title["Carrot soup"].planning_label_names == ["Dinner", "Quick"]
    assert by_title["Carrot salad"].tag_names == ["Weeknight"]
    assert await async_session.scalar(select(func.count()).select_from(RecipeTag)) == 2

    organization = await RecipeOrganizationService().replace(
        async_session,
        by_title["Carrot soup"],
        tags=["Freezer", "weeknight"],
        planning_labels=["Batch cook", "Freezer-friendly"],
    )
    assert organization.tags == ("Freezer", "Weeknight")
    assert organization.planning_labels == ("Batch cook", "Freezer-friendly")
    assert (
        await async_session.scalar(
            select(func.count())
            .select_from(recipe_family_tags)
            .where(recipe_family_tags.c.recipe_family_id == first.recipe_family_id)
        )
    ) == 2
    assert (
        await async_session.scalar(
            select(func.count())
            .select_from(RecipeFamilyPlanningLabel)
            .where(RecipeFamilyPlanningLabel.recipe_family_id == first.recipe_family_id)
        )
    ) == 2

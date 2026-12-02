from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models.foods import FoodAlias, FoodItem, FoodSource, FoodState
from app.models.integrations import LabelPhoto, LabelPhotoStatus
from app.services.food_integrity import FoodIntegrityService
from app.services.food_revisions import (
    FoodNutritionRevisionInput,
    FoodRevisionService,
)


def food(name: str = "Seasoning") -> FoodItem:
    return FoodItem(
        canonical_name=name,
        language="en",
        category="Seasonings & Condiments",
        emoji="🧂",
        state=FoodState.PACKAGED,
        kcal_per_100g=Decimal("100"),
        protein_per_100g=Decimal("2"),
        fat_per_100g=Decimal("3"),
        carbs_per_100g=Decimal("4"),
        fiber_per_100g=Decimal("1"),
        sugar_per_100g=Decimal("0.5"),
        source=FoodSource.MANUAL,
        source_reference="original",
        confidence=Decimal("0.900"),
    )


def correction(**values) -> FoodNutritionRevisionInput:
    payload = {
        "kcal_per_100g": Decimal("210"),
        "protein_per_100g": Decimal("5"),
        "fat_per_100g": Decimal("6"),
        "carbs_per_100g": Decimal("7"),
        "source": FoodSource.MANUAL,
        "source_reference": "telegram_manual_revision",
        "confidence": Decimal("0.700"),
        "notes": "Created from reviewed Telegram nutrition correction.",
        **values,
    }
    return FoodNutritionRevisionInput(**payload)


@pytest.mark.asyncio
async def test_create_revision_preserves_source_and_moves_aliases(async_session):
    source = food()
    source.aliases.append(FoodAlias(alias="fries seasoning", is_default=True))
    async_session.add(source)
    await async_session.flush()

    revised = await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=source.id,
        nutrition=correction(),
        actor_id=None,
    )
    await async_session.refresh(revised, attribute_names=["aliases"])

    assert source.kcal_per_100g == Decimal("100")
    assert source.protein_per_100g == Decimal("2")
    assert source.superseded_by_food_item_id == revised.id
    assert source.is_archived is True
    assert revised.canonical_name == "Seasoning"
    assert revised.kcal_per_100g == Decimal("210")
    assert revised.fiber_per_100g == Decimal("1")
    assert revised.sugar_per_100g == Decimal("0.5")
    assert [alias.alias for alias in revised.aliases] == ["fries seasoning"]


@pytest.mark.asyncio
async def test_label_revision_replaces_only_extracted_optional_values(async_session):
    source = food()
    photo = LabelPhoto(status=LabelPhotoStatus.NEEDS_REVIEW)
    async_session.add_all([source, photo])
    await async_session.flush()

    revised = await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=source.id,
        nutrition=correction(
            fiber_per_100g=Decimal("3.5"),
            sugar_per_100g=None,
            replace_optional_fields=frozenset({"fiber_per_100g"}),
            source=FoodSource.LABEL_PHOTO,
            source_reference=str(photo.id),
        ),
        actor_id=None,
        label_photo_id=photo.id,
    )

    assert revised.fiber_per_100g == Decimal("3.5")
    assert revised.sugar_per_100g == Decimal("0.5")
    assert revised.source == FoodSource.LABEL_PHOTO
    assert photo.status == LabelPhotoStatus.ACCEPTED
    assert photo.linked_food_item_id == revised.id


@pytest.mark.asyncio
async def test_latest_revision_follows_linear_chain(async_session):
    first = food("Revision 1")
    async_session.add(first)
    await async_session.flush()
    second = await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=first.id,
        nutrition=correction(),
        actor_id=None,
    )
    third = await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=second.id,
        nutrition=correction(),
        actor_id=None,
    )

    latest = await FoodRevisionService().latest_revision(async_session, first.id)
    mapped = await FoodRevisionService().latest_revision_ids(
        async_session, [first.id, second.id, third.id]
    )

    assert latest.id == third.id
    assert mapped == {first.id: third.id, second.id: third.id, third.id: third.id}


@pytest.mark.asyncio
async def test_revision_rejects_stale_reviewed_source(async_session):
    source = food()
    async_session.add(source)
    await async_session.flush()
    await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=source.id,
        nutrition=correction(),
        actor_id=None,
    )

    with pytest.raises(ValueError, match="already been superseded"):
        await FoodRevisionService().create_revision(
            async_session,
            source_food_item_id=source.id,
            nutrition=correction(),
            actor_id=None,
        )

    assert len((await async_session.execute(select(FoodItem))).scalars().all()) == 2


@pytest.mark.asyncio
async def test_latest_revision_rejects_archived_food_without_successor(async_session):
    source = food()
    source.is_archived = True
    async_session.add(source)
    await async_session.flush()

    with pytest.raises(ValueError, match="archived without a successor"):
        await FoodRevisionService().latest_revision(async_session, source.id)


@pytest.mark.asyncio
async def test_latest_revision_rejects_cycle(async_session):
    source = food()
    async_session.add(source)
    await async_session.flush()
    source.superseded_by_food_item_id = source.id
    source.is_archived = True
    await async_session.flush()

    with pytest.raises(ValueError, match="cycle"):
        await FoodRevisionService().latest_revision(async_session, source.id)


@pytest.mark.asyncio
async def test_superseded_food_cannot_be_restored(async_session):
    source = food()
    async_session.add(source)
    await async_session.flush()
    await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=source.id,
        nutrition=correction(),
        actor_id=None,
    )

    with pytest.raises(ValueError, match="superseded"):
        await FoodIntegrityService().restore(async_session, source.id)

    assert source.is_archived is True


@pytest.mark.asyncio
async def test_revision_chain_members_cannot_be_archived_deleted_or_merged(
    async_session,
):
    source = food()
    merge_target = food("Other seasoning")
    async_session.add_all([source, merge_target])
    await async_session.flush()
    latest = await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=source.id,
        nutrition=correction(),
        actor_id=None,
    )
    integrity = FoodIntegrityService()

    with pytest.raises(ValueError, match="revision chain"):
        await integrity.archive(async_session, latest.id, actor_id=None)
    with pytest.raises(ValueError, match="revision chain"):
        await integrity.delete_unused(async_session, source.id)
    with pytest.raises(ValueError, match="revision chain"):
        await integrity.merge(
            async_session,
            source_ids=[latest.id],
            target_id=merge_target.id,
            actor_id=None,
        )

    assert source.superseded_by_food_item_id == latest.id
    assert latest.is_archived is False

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.foods import FoodItem, FoodSource
from app.models.integrations import LabelPhoto, LabelPhotoStatus

OPTIONAL_NUTRITION_FIELDS = frozenset(
    {
        "fiber_per_100g",
        "sugar_per_100g",
        "saturated_fat_per_100g",
        "salt_per_100g",
        "sodium_mg_per_100g",
    }
)


@dataclass(frozen=True)
class FoodNutritionRevisionInput:
    kcal_per_100g: Decimal
    protein_per_100g: Decimal
    fat_per_100g: Decimal
    carbs_per_100g: Decimal
    fiber_per_100g: Decimal | None = None
    sugar_per_100g: Decimal | None = None
    saturated_fat_per_100g: Decimal | None = None
    salt_per_100g: Decimal | None = None
    sodium_mg_per_100g: Decimal | None = None
    replace_optional_fields: frozenset[str] = frozenset()
    source: FoodSource = FoodSource.MANUAL
    source_reference: str | None = None
    confidence: Decimal = Decimal("0.700")
    notes: str | None = None

    def __post_init__(self) -> None:
        unknown = self.replace_optional_fields - OPTIONAL_NUTRITION_FIELDS
        if unknown:
            raise ValueError(f"Unknown optional nutrition fields: {', '.join(sorted(unknown))}")
        values = (
            self.kcal_per_100g,
            self.protein_per_100g,
            self.fat_per_100g,
            self.carbs_per_100g,
            *(
                getattr(self, field_name)
                for field_name in self.replace_optional_fields
            ),
        )
        if any(value is not None and value < 0 for value in values):
            raise ValueError("Nutrition values must be non-negative")


class FoodRevisionService:
    async def latest_revision(
        self,
        session: AsyncSession,
        food_item_id: uuid.UUID,
        *,
        lock: bool = False,
        allow_archived_terminal: bool = False,
    ) -> FoodItem:
        visited: set[uuid.UUID] = set()
        current_id = food_item_id
        while True:
            if current_id in visited:
                raise ValueError("Food revision chain contains a cycle")
            visited.add(current_id)
            query = select(FoodItem).where(FoodItem.id == current_id)
            if lock:
                query = query.with_for_update()
            food = (await session.execute(query)).scalar_one_or_none()
            if food is None:
                raise ValueError("Food revision was not found")
            if food.superseded_by_food_item_id is None:
                if food.is_archived and not allow_archived_terminal:
                    raise ValueError("Food is archived without a successor")
                return food
            current_id = food.superseded_by_food_item_id

    async def latest_revision_ids(
        self,
        session: AsyncSession,
        food_item_ids: list[uuid.UUID],
        *,
        allow_archived_terminal: bool = False,
    ) -> dict[uuid.UUID, uuid.UUID]:
        result: dict[uuid.UUID, uuid.UUID] = {}
        for food_item_id in dict.fromkeys(food_item_ids):
            result[food_item_id] = (
                await self.latest_revision(
                    session,
                    food_item_id,
                    allow_archived_terminal=allow_archived_terminal,
                )
            ).id
        return result

    async def create_revision(
        self,
        session: AsyncSession,
        *,
        source_food_item_id: uuid.UUID,
        nutrition: FoodNutritionRevisionInput,
        actor_id: uuid.UUID | None,
        label_photo_id: uuid.UUID | None = None,
    ) -> FoodItem:
        source = (
            await session.execute(
                select(FoodItem)
                .where(FoodItem.id == source_food_item_id)
                .options(selectinload(FoodItem.aliases))
                .with_for_update()
            )
        ).scalar_one_or_none()
        if source is None:
            raise ValueError("Food revision source was not found")
        if source.superseded_by_food_item_id is not None:
            raise ValueError("Food has already been superseded")
        if source.is_archived:
            raise ValueError("Archived food cannot be revised")

        label_photo: LabelPhoto | None = None
        if label_photo_id is not None:
            label_photo = await session.get(LabelPhoto, label_photo_id)
            if label_photo is None:
                raise ValueError("Nutrition label photo was not found")
            if label_photo.status != LabelPhotoStatus.NEEDS_REVIEW:
                raise ValueError("Nutrition label review has already been handled")

        optional_values = {
            field_name: (
                getattr(nutrition, field_name)
                if field_name in nutrition.replace_optional_fields
                else getattr(source, field_name)
            )
            for field_name in OPTIONAL_NUTRITION_FIELDS
        }
        revised = FoodItem(
            canonical_name=source.canonical_name,
            language=source.language,
            category=source.category,
            emoji=source.emoji,
            state=source.state,
            kcal_per_100g=nutrition.kcal_per_100g,
            protein_per_100g=nutrition.protein_per_100g,
            fat_per_100g=nutrition.fat_per_100g,
            carbs_per_100g=nutrition.carbs_per_100g,
            **optional_values,
            source=nutrition.source,
            source_reference=nutrition.source_reference,
            confidence=nutrition.confidence,
            is_ambiguous=source.is_ambiguous,
            notes=nutrition.notes,
            created_by=actor_id,
        )
        session.add(revised)
        await session.flush()

        for alias in source.aliases:
            alias.food_item_id = revised.id
        source.is_archived = True
        source.archived_at = datetime.now(UTC)
        source.archived_by = actor_id
        source.superseded_by_food_item_id = revised.id

        if label_photo is not None:
            label_photo.status = LabelPhotoStatus.ACCEPTED
            label_photo.linked_food_item_id = revised.id

        await session.flush()
        return revised

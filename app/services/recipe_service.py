from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.models.foods import FoodItem
from app.models.recipes import (
    DEFAULT_RECIPE_CATEGORY,
    RECIPE_CATEGORY_OPTIONS,
    RecipeFamily,
    RecipeIngredient,
    RecipeVersion,
    RecipeVersionStatus,
)
from app.services.food_revisions import FoodRevisionService
from app.services.nutrition_calculator import IngredientNutrition, NutritionCalculator
from app.services.recipe_organization import RecipeOrganizationService


@dataclass(frozen=True)
class RecipeIngredientInput:
    food_item_id: uuid.UUID
    raw_text: str
    mass_g: Decimal


@dataclass(frozen=True)
class RecipeSaveResult:
    version: RecipeVersion
    changed: bool


class ConfirmedVersionEditError(ValueError):
    pass


class RecipeService:
    def __init__(self, calculator: NutritionCalculator | None = None) -> None:
        self.calculator = calculator or NutritionCalculator()

    async def create_family_with_draft_version(
        self,
        session: AsyncSession,
        *,
        title: str,
        final_weight_g: Decimal,
        ingredients: list[RecipeIngredientInput],
        comment: str | None = None,
        created_by: uuid.UUID | None = None,
        category: str = DEFAULT_RECIPE_CATEGORY,
        tags: list[str] | None = None,
        planning_labels: list[str] | None = None,
    ) -> RecipeVersion:
        if category not in RECIPE_CATEGORY_OPTIONS:
            raise ValueError("Invalid recipe category")
        family = RecipeFamily(title=title, category=category, created_by=created_by)
        session.add(family)
        await session.flush()
        await RecipeOrganizationService().replace(
            session,
            family,
            tags=tags or [],
            planning_labels=planning_labels or [],
            touch_family=False,
        )
        version = RecipeVersion(
            recipe_family_id=family.id,
            version_number=1,
            title=title,
            final_weight_g=final_weight_g,
            comment=comment,
            total_kcal=Decimal("0"),
            total_protein_g=Decimal("0"),
            total_fat_g=Decimal("0"),
            total_carbs_g=Decimal("0"),
            total_fiber_g=Decimal("0"),
            kcal_per_100g=Decimal("0"),
            protein_per_100g=Decimal("0"),
            fat_per_100g=Decimal("0"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            status=RecipeVersionStatus.DRAFT,
            created_by=created_by,
        )
        session.add(version)
        await session.flush()
        for index, ingredient in enumerate(ingredients):
            session.add(
                RecipeIngredient(
                    recipe_version_id=version.id,
                    food_item_id=ingredient.food_item_id,
                    raw_text=ingredient.raw_text,
                    mass_g=ingredient.mass_g,
                    sort_order=index,
                )
            )
        await session.flush()
        await self.recalculate_version(session, version.id)
        await session.refresh(version)
        return version

    async def copy_latest_recipe(
        self,
        session: AsyncSession,
        family_id: uuid.UUID,
        *,
        created_by: uuid.UUID | None,
    ) -> RecipeVersion:
        result = await session.execute(
            select(RecipeFamily, RecipeVersion)
            .join(RecipeFamily.versions)
            .where(RecipeFamily.id == family_id)
            .order_by(RecipeVersion.version_number.desc())
            .limit(1)
            .options(joinedload(RecipeVersion.ingredients))
        )
        row = result.unique().one_or_none()
        if row is None:
            raise LookupError("Recipe has no saved version to copy")
        family, source = row
        title = f"Copy of {family.title}"
        # Use the saved snapshots even when the linked foods' nutrition has since changed.
        copied = RecipeVersion(
            family=RecipeFamily(title=title, category=family.category, created_by=created_by),
            version_number=1,
            title=title,
            final_weight_g=source.final_weight_g,
            comment=source.comment,
            total_kcal=source.total_kcal,
            total_protein_g=source.total_protein_g,
            total_fat_g=source.total_fat_g,
            total_carbs_g=source.total_carbs_g,
            total_fiber_g=source.total_fiber_g,
            kcal_per_100g=source.kcal_per_100g,
            protein_per_100g=source.protein_per_100g,
            fat_per_100g=source.fat_per_100g,
            carbs_per_100g=source.carbs_per_100g,
            fiber_per_100g=source.fiber_per_100g,
            status=RecipeVersionStatus.CONFIRMED,
            created_by=created_by,
            ingredients=[
                self._copy_ingredient(ingredient, food_item_id=ingredient.food_item_id)
                for ingredient in source.ingredients
            ],
        )
        session.add(copied)
        await session.flush()
        return copied

    async def duplicate_as_draft(
        self, session: AsyncSession, source_version_id: uuid.UUID
    ) -> RecipeVersion:
        source = await self._get_version_with_ingredients(session, source_version_id)
        await session.execute(
            select(RecipeFamily)
            .where(RecipeFamily.id == source.recipe_family_id)
            .with_for_update()
        )
        result = await session.execute(
            select(func.max(RecipeVersion.version_number)).where(
                RecipeVersion.recipe_family_id == source.recipe_family_id
            )
        )
        next_version = (result.scalar_one() or 0) + 1
        source_food_ids = [
            ingredient.food_item_id
            for ingredient in source.ingredients
            if ingredient.food_item_id is not None
        ]
        latest_food_ids = await FoodRevisionService().latest_revision_ids(
            session, source_food_ids
        )
        duplicate = RecipeVersion(
            recipe_family_id=source.recipe_family_id,
            version_number=next_version,
            parent_version_id=source.id,
            title=source.title,
            final_weight_g=source.final_weight_g,
            comment=source.comment,
            total_kcal=source.total_kcal,
            total_protein_g=source.total_protein_g,
            total_fat_g=source.total_fat_g,
            total_carbs_g=source.total_carbs_g,
            total_fiber_g=source.total_fiber_g,
            kcal_per_100g=source.kcal_per_100g,
            protein_per_100g=source.protein_per_100g,
            fat_per_100g=source.fat_per_100g,
            carbs_per_100g=source.carbs_per_100g,
            fiber_per_100g=source.fiber_per_100g,
            status=RecipeVersionStatus.DRAFT,
            created_by=source.created_by,
            ingredients=[
                self._copy_ingredient(
                    ingredient,
                    food_item_id=latest_food_ids.get(
                        ingredient.food_item_id, ingredient.food_item_id
                    ),
                )
                for ingredient in source.ingredients
            ],
        )
        session.add(duplicate)
        await session.flush()
        duplicate = await self.recalculate_version(session, duplicate.id)
        await session.refresh(duplicate, attribute_names=["ingredients"])
        return duplicate

    async def update_draft_version(
        self,
        session: AsyncSession,
        version_id: uuid.UUID,
        *,
        final_weight_g: Decimal,
        cooking_instructions: str | None,
        ingredients: list[RecipeIngredientInput],
        title: str | None = None,
        category: str | None = None,
    ) -> RecipeVersion:
        version = await self._get_version_with_ingredients(session, version_id)
        if version.status != RecipeVersionStatus.DRAFT:
            raise ConfirmedVersionEditError("Only draft versions can be edited")
        if not ingredients:
            raise ValueError("A draft version must have at least one ingredient")

        resolved_title, resolved_category = await self._resolve_metadata(
            session, version, title=title, category=category
        )
        version.title = resolved_title
        version.final_weight_g = final_weight_g
        version.comment = cooking_instructions
        version.ingredients = [
            RecipeIngredient(
                food_item_id=ingredient.food_item_id,
                raw_text=ingredient.raw_text,
                mass_g=ingredient.mass_g,
                sort_order=index,
            )
            for index, ingredient in enumerate(ingredients)
        ]
        await session.flush()
        updated = await self.recalculate_version(session, version.id)
        updated.updated_at = datetime.now(UTC)
        await self._sync_family_metadata(
            session,
            version.recipe_family_id,
            title=resolved_title,
            category=resolved_category,
        )
        return updated

    async def update_current_version(
        self,
        session: AsyncSession,
        version_id: uuid.UUID,
        *,
        final_weight_g: Decimal,
        cooking_instructions: str | None,
        ingredients: list[RecipeIngredientInput],
        title: str | None = None,
        category: str | None = None,
    ) -> RecipeSaveResult:
        version = await self._get_version_with_ingredients(session, version_id)
        if version.status not in {RecipeVersionStatus.DRAFT, RecipeVersionStatus.CONFIRMED}:
            raise ValueError("Only draft or confirmed recipe versions can be edited")
        if not ingredients:
            raise ValueError("A recipe version must have at least one ingredient")

        resolved_title, resolved_category = await self._resolve_metadata(
            session, version, title=title, category=category
        )
        family_metadata_changed = await self._family_metadata_changed(
            session,
            version.recipe_family_id,
            title=resolved_title,
            category=resolved_category,
        )
        changed = self._content_changed(
            version,
            title=resolved_title,
            final_weight_g=final_weight_g,
            cooking_instructions=cooking_instructions,
            ingredients=ingredients,
        )
        was_confirmed = version.status == RecipeVersionStatus.CONFIRMED
        if changed:
            self._replace_content(
                version,
                title=resolved_title,
                final_weight_g=final_weight_g,
                cooking_instructions=cooking_instructions,
                ingredients=ingredients,
            )
            if was_confirmed:
                version.content_revision += 1
            await session.flush()
            version = await self.recalculate_version(session, version.id)
            version.updated_at = datetime.now(UTC)
        if not was_confirmed:
            version.status = RecipeVersionStatus.CONFIRMED
            version.updated_at = datetime.now(UTC)
        await self._sync_family_metadata(
            session,
            version.recipe_family_id,
            title=resolved_title,
            category=resolved_category,
        )
        await session.flush()
        return RecipeSaveResult(
            version=version, changed=changed or family_metadata_changed
        )

    async def save_as_new_version(
        self,
        session: AsyncSession,
        source_version_id: uuid.UUID,
        *,
        final_weight_g: Decimal,
        cooking_instructions: str | None,
        ingredients: list[RecipeIngredientInput],
        title: str | None = None,
        category: str | None = None,
    ) -> RecipeVersion:
        source = await self._get_version_with_ingredients(session, source_version_id)
        if source.status != RecipeVersionStatus.CONFIRMED:
            raise ValueError("Confirm this working copy before creating a new version")
        if not ingredients:
            raise ValueError("A recipe version must have at least one ingredient")

        resolved_title, resolved_category = await self._resolve_metadata(
            session, source, title=title, category=category
        )
        await session.execute(
            select(RecipeFamily)
            .where(RecipeFamily.id == source.recipe_family_id)
            .with_for_update()
        )
        result = await session.execute(
            select(func.max(RecipeVersion.version_number)).where(
                RecipeVersion.recipe_family_id == source.recipe_family_id
            )
        )
        next_version = (result.scalar_one() or 0) + 1
        latest_food_ids = await FoodRevisionService().latest_revision_ids(
            session,
            [ingredient.food_item_id for ingredient in ingredients],
            allow_archived_terminal=True,
        )
        version = RecipeVersion(
            recipe_family_id=source.recipe_family_id,
            version_number=next_version,
            content_revision=0,
            parent_version_id=source.id,
            title=resolved_title,
            final_weight_g=final_weight_g,
            comment=cooking_instructions,
            total_kcal=Decimal("0"),
            total_protein_g=Decimal("0"),
            total_fat_g=Decimal("0"),
            total_carbs_g=Decimal("0"),
            total_fiber_g=Decimal("0"),
            kcal_per_100g=Decimal("0"),
            protein_per_100g=Decimal("0"),
            fat_per_100g=Decimal("0"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            status=RecipeVersionStatus.CONFIRMED,
            created_by=source.created_by,
            ingredients=[
                RecipeIngredient(
                    food_item_id=latest_food_ids[ingredient.food_item_id],
                    raw_text=ingredient.raw_text,
                    mass_g=ingredient.mass_g,
                    sort_order=index,
                )
                for index, ingredient in enumerate(ingredients)
            ],
        )
        session.add(version)
        await session.flush()
        version = await self.recalculate_version(session, version.id)
        await self._sync_family_metadata(
            session,
            source.recipe_family_id,
            title=resolved_title,
            category=resolved_category,
        )
        await session.refresh(version)
        return version

    async def recalculate_version(
        self, session: AsyncSession, version_id: uuid.UUID
    ) -> RecipeVersion:
        version = await self._get_version_with_ingredients(session, version_id)
        calculator_inputs: list[IngredientNutrition] = []
        calculation_ingredients = [
            ingredient for ingredient in version.ingredients if ingredient.include_in_calculation
        ]
        food_items = await self._load_food_items(
            session, [ingredient.food_item_id for ingredient in calculation_ingredients]
        )

        for ingredient in calculation_ingredients:
            food = food_items[ingredient.food_item_id]
            ingredient.resolved_name = food.canonical_name
            calculator_inputs.append(
                IngredientNutrition(
                    raw_text=ingredient.raw_text,
                    mass_g=ingredient.mass_g,
                    kcal_per_100g=food.kcal_per_100g,
                    protein_per_100g=food.protein_per_100g,
                    fat_per_100g=food.fat_per_100g,
                    carbs_per_100g=food.carbs_per_100g,
                    fiber_per_100g=food.fiber_per_100g,
                )
            )

        result = self.calculator.calculate(
            ingredients=calculator_inputs, final_weight_g=version.final_weight_g
        )
        version.total_kcal = result.total_kcal
        version.total_protein_g = result.total_protein_g
        version.total_fat_g = result.total_fat_g
        version.total_carbs_g = result.total_carbs_g
        version.total_fiber_g = result.total_fiber_g
        version.kcal_per_100g = result.kcal_per_100g
        version.protein_per_100g = result.protein_per_100g
        version.fat_per_100g = result.fat_per_100g
        version.carbs_per_100g = result.carbs_per_100g
        version.fiber_per_100g = result.fiber_per_100g

        for ingredient, contribution in zip(
            calculation_ingredients, result.contributions, strict=True
        ):
            ingredient.kcal_contribution = contribution.kcal
            ingredient.protein_contribution_g = contribution.protein_g
            ingredient.fat_contribution_g = contribution.fat_g
            ingredient.carbs_contribution_g = contribution.carbs_g
            ingredient.fiber_contribution_g = contribution.fiber_g

        await session.flush()
        return version

    async def confirm_version(self, session: AsyncSession, version_id: uuid.UUID) -> RecipeVersion:
        version = await self.recalculate_version(session, version_id)
        version.status = RecipeVersionStatus.CONFIRMED
        await session.flush()
        return version

    async def delete_version(
        self,
        session: AsyncSession,
        version_id: uuid.UUID,
        *,
        recipe_family_id: uuid.UUID,
    ) -> bool:
        result = await session.execute(
            select(RecipeVersion)
            .where(RecipeVersion.id == version_id)
            .options(selectinload(RecipeVersion.family).selectinload(RecipeFamily.versions))
        )
        version = result.scalar_one_or_none()
        if version is None or version.recipe_family_id != recipe_family_id:
            raise LookupError("Recipe version was not found in this recipe family")

        family = version.family
        remaining_versions = [
            candidate for candidate in family.versions if candidate.id != version.id
        ]
        children = (
            await session.execute(
                select(RecipeVersion).where(RecipeVersion.parent_version_id == version.id)
            )
        ).scalars()
        for child in children:
            child.parent_version_id = version.parent_version_id
        await session.flush()

        deleted_number = version.version_number
        await session.delete(version)
        await session.flush()

        for successor in sorted(
            (
                candidate
                for candidate in remaining_versions
                if candidate.version_number > deleted_number
            ),
            key=lambda candidate: candidate.version_number,
        ):
            successor.version_number -= 1
            await session.flush()

        if not remaining_versions:
            await session.execute(delete(RecipeFamily).where(RecipeFamily.id == family.id))
            await session.flush()
            return True

        family.updated_at = datetime.now(UTC)
        await session.flush()
        return False

    @staticmethod
    def _copy_ingredient(
        ingredient: RecipeIngredient, *, food_item_id: uuid.UUID | None
    ) -> RecipeIngredient:
        return RecipeIngredient(
            food_item_id=food_item_id,
            raw_text=ingredient.raw_text,
            resolved_name=ingredient.resolved_name,
            mass_g=ingredient.mass_g,
            kcal_contribution=ingredient.kcal_contribution,
            protein_contribution_g=ingredient.protein_contribution_g,
            fat_contribution_g=ingredient.fat_contribution_g,
            carbs_contribution_g=ingredient.carbs_contribution_g,
            fiber_contribution_g=ingredient.fiber_contribution_g,
            include_in_calculation=ingredient.include_in_calculation,
            needs_clarification=ingredient.needs_clarification,
            clarification_reason=ingredient.clarification_reason,
            sort_order=ingredient.sort_order,
        )

    async def _get_version_with_ingredients(
        self, session: AsyncSession, version_id: uuid.UUID
    ) -> RecipeVersion:
        result = await session.execute(
            select(RecipeVersion)
            .where(RecipeVersion.id == version_id)
            .options(selectinload(RecipeVersion.ingredients).selectinload(RecipeIngredient.food_item))
        )
        return result.scalar_one()

    async def _load_food_items(
        self, session: AsyncSession, food_item_ids: list[uuid.UUID | None]
    ) -> dict[uuid.UUID, FoodItem]:
        ids = [food_item_id for food_item_id in food_item_ids if food_item_id is not None]
        result = await session.execute(select(FoodItem).where(FoodItem.id.in_(ids)))
        return {food.id: food for food in result.scalars()}

    @staticmethod
    def _content_changed(
        version: RecipeVersion,
        *,
        title: str,
        final_weight_g: Decimal,
        cooking_instructions: str | None,
        ingredients: list[RecipeIngredientInput],
    ) -> bool:
        if (
            version.title != title
            or version.final_weight_g != final_weight_g
            or version.comment != cooking_instructions
        ):
            return True
        if len(version.ingredients) != len(ingredients):
            return True
        return any(
            existing.food_item_id != incoming.food_item_id
            or existing.raw_text != incoming.raw_text
            or existing.mass_g != incoming.mass_g
            for existing, incoming in zip(version.ingredients, ingredients, strict=True)
        )

    @staticmethod
    def _replace_content(
        version: RecipeVersion,
        *,
        title: str,
        final_weight_g: Decimal,
        cooking_instructions: str | None,
        ingredients: list[RecipeIngredientInput],
    ) -> None:
        version.title = title
        version.final_weight_g = final_weight_g
        version.comment = cooking_instructions
        version.ingredients = [
            RecipeIngredient(
                food_item_id=ingredient.food_item_id,
                raw_text=ingredient.raw_text,
                mass_g=ingredient.mass_g,
                sort_order=index,
            )
            for index, ingredient in enumerate(ingredients)
        ]

    @staticmethod
    async def _resolve_metadata(
        session: AsyncSession,
        version: RecipeVersion,
        *,
        title: str | None,
        category: str | None,
    ) -> tuple[str, str]:
        family = await session.get(RecipeFamily, version.recipe_family_id)
        if family is None:
            raise ValueError("Recipe family was not found")
        resolved_title = version.title if title is None else title.strip()
        resolved_category = family.category if category is None else category
        if not resolved_title:
            raise ValueError("Enter a recipe name")
        if resolved_category not in RECIPE_CATEGORY_OPTIONS:
            raise ValueError("Invalid recipe category")
        return resolved_title, resolved_category

    @staticmethod
    async def _sync_family_metadata(
        session: AsyncSession,
        family_id: uuid.UUID,
        *,
        title: str,
        category: str,
    ) -> None:
        family = await session.get(RecipeFamily, family_id)
        if family is None:
            raise ValueError("Recipe family was not found")
        family.title = title
        family.category = category
        family.updated_at = datetime.now(UTC)
        await session.flush()

    @staticmethod
    async def _family_metadata_changed(
        session: AsyncSession,
        family_id: uuid.UUID,
        *,
        title: str,
        category: str,
    ) -> bool:
        family = await session.get(RecipeFamily, family_id)
        if family is None:
            raise ValueError("Recipe family was not found")
        return family.title != title or family.category != category

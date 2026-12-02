from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.foods import FoodItem
from app.models.recipes import RecipeFamily, RecipeVersion

HOUSEHOLD_EXPORT_SCHEMA_VERSION = 1


def _decimal(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


def _datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def household_export_filename(generated_at: datetime) -> str:
    if generated_at.tzinfo is None:
        generated_at = generated_at.replace(tzinfo=UTC)
    return f"family-kbju-household-{generated_at.astimezone(UTC):%Y%m%d-%H%M%S}.json"


class HouseholdExportService:
    async def build(
        self,
        session: AsyncSession,
        *,
        generated_at: datetime | None = None,
    ) -> dict[str, object]:
        export_time = generated_at or datetime.now(UTC)
        foods = (
            await session.execute(
                select(FoodItem)
                .options(selectinload(FoodItem.aliases))
                .order_by(FoodItem.canonical_name, FoodItem.id)
            )
        ).scalars().all()
        families = (
            await session.execute(
                select(RecipeFamily)
                .options(
                    selectinload(RecipeFamily.versions).selectinload(
                        RecipeVersion.ingredients
                    ),
                    selectinload(RecipeFamily.tags),
                    selectinload(RecipeFamily.planning_labels),
                )
                .order_by(RecipeFamily.title, RecipeFamily.id)
            )
        ).scalars().all()

        return {
            "schema_version": HOUSEHOLD_EXPORT_SCHEMA_VERSION,
            "generated_at": _datetime(export_time),
            "scope": "portable_household_data",
            "excluded": [
                "users",
                "web_sessions",
                "login_codes",
                "provider_credentials",
                "telegram_messages_and_jobs",
                "integration_audit_records",
            ],
            "counts": {
                "foods": len(foods),
                "recipe_families": len(families),
                "recipe_versions": sum(len(family.versions) for family in families),
            },
            "foods": [self._food(food) for food in foods],
            "recipe_families": [self._family(family) for family in families],
        }

    @staticmethod
    def _food(food: FoodItem) -> dict[str, object]:
        return {
            "id": str(food.id),
            "canonical_name": food.canonical_name,
            "language": food.language,
            "category": food.category,
            "emoji": food.emoji,
            "state": food.state.value,
            "nutrition_per_100g": {
                "kcal": _decimal(food.kcal_per_100g),
                "protein_g": _decimal(food.protein_per_100g),
                "fat_g": _decimal(food.fat_per_100g),
                "carbs_g": _decimal(food.carbs_per_100g),
                "fiber_g": _decimal(food.fiber_per_100g),
                "sugar_g": _decimal(food.sugar_per_100g),
                "saturated_fat_g": _decimal(food.saturated_fat_per_100g),
                "salt_g": _decimal(food.salt_per_100g),
                "sodium_mg": _decimal(food.sodium_mg_per_100g),
            },
            "source": food.source.value,
            "source_reference": food.source_reference,
            "fatsecret_food_id": food.fatsecret_food_id,
            "fatsecret_serving_id": food.fatsecret_serving_id,
            "confidence": _decimal(food.confidence),
            "is_ambiguous": food.is_ambiguous,
            "is_archived": food.is_archived,
            "superseded_by_food_item_id": (
                str(food.superseded_by_food_item_id)
                if food.superseded_by_food_item_id
                else None
            ),
            "notes": food.notes,
            "aliases": [
                {
                    "alias": alias.alias,
                    "language": alias.language,
                    "is_default": alias.is_default,
                    "is_ambiguous": alias.is_ambiguous,
                }
                for alias in sorted(
                    food.aliases,
                    key=lambda item: (item.normalized_alias, str(item.id)),
                )
            ],
            "created_at": _datetime(food.created_at),
            "updated_at": _datetime(food.updated_at),
        }

    @staticmethod
    def _family(family: RecipeFamily) -> dict[str, object]:
        return {
            "id": str(family.id),
            "title": family.title,
            "category": family.category,
            "tags": family.tag_names,
            "planning_labels": family.planning_label_names,
            "description": family.description,
            "is_archived": family.is_archived,
            "created_at": _datetime(family.created_at),
            "updated_at": _datetime(family.updated_at),
            "versions": [HouseholdExportService._version(version) for version in family.versions],
        }

    @staticmethod
    def _version(version: RecipeVersion) -> dict[str, object]:
        return {
            "id": str(version.id),
            "version_number": version.version_number,
            "content_revision": version.content_revision,
            "parent_version_id": (
                str(version.parent_version_id) if version.parent_version_id else None
            ),
            "title": version.title,
            "status": version.status.value,
            "final_weight_g": _decimal(version.final_weight_g),
            "cooking_instructions": version.comment,
            "recipe_totals": {
                "kcal": _decimal(version.total_kcal),
                "protein_g": _decimal(version.total_protein_g),
                "fat_g": _decimal(version.total_fat_g),
                "carbs_g": _decimal(version.total_carbs_g),
                "fiber_g": _decimal(version.total_fiber_g),
            },
            "nutrition_per_100g": {
                "kcal": _decimal(version.kcal_per_100g),
                "protein_g": _decimal(version.protein_per_100g),
                "fat_g": _decimal(version.fat_per_100g),
                "carbs_g": _decimal(version.carbs_per_100g),
                "fiber_g": _decimal(version.fiber_per_100g),
            },
            "ingredients": [
                {
                    "food_item_id": (
                        str(ingredient.food_item_id) if ingredient.food_item_id else None
                    ),
                    "raw_text": ingredient.raw_text,
                    "resolved_name": ingredient.resolved_name,
                    "mass_g": _decimal(ingredient.mass_g),
                    "contributions": {
                        "kcal": _decimal(ingredient.kcal_contribution),
                        "protein_g": _decimal(ingredient.protein_contribution_g),
                        "fat_g": _decimal(ingredient.fat_contribution_g),
                        "carbs_g": _decimal(ingredient.carbs_contribution_g),
                        "fiber_g": _decimal(ingredient.fiber_contribution_g),
                    },
                    "include_in_calculation": ingredient.include_in_calculation,
                    "needs_clarification": ingredient.needs_clarification,
                    "clarification_reason": ingredient.clarification_reason,
                    "sort_order": ingredient.sort_order,
                }
                for ingredient in version.ingredients
            ],
            "created_at": _datetime(version.created_at),
            "updated_at": _datetime(version.updated_at),
        }

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import distinct, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.food_reviews import FoodMergeAudit
from app.models.foods import FoodAlias, FoodItem
from app.models.integrations import LabelPhoto
from app.models.recipes import RecipeFamily, RecipeIngredient, RecipeVersion
from app.models.telegram import TelegramRecipeSession, TelegramRecipeSessionState
from app.services.food_resolver import normalize_food_name

TERMINAL_TELEGRAM_STATES = {
    TelegramRecipeSessionState.CONFIRMED,
    TelegramRecipeSessionState.CANCELLED,
    TelegramRecipeSessionState.ERROR,
    TelegramRecipeSessionState.SUPERSEDED,
    TelegramRecipeSessionState.EXPIRED,
}


@dataclass(frozen=True)
class FoodUsage:
    ingredient_rows: int = 0
    recipe_versions: int = 0
    recipe_families: int = 0
    label_photos: int = 0
    active_telegram_sessions: int = 0

    @property
    def total_references(self) -> int:
        return self.ingredient_rows + self.label_photos + self.active_telegram_sessions

    def payload(self) -> dict[str, int]:
        return asdict(self)


def _replace_food_id(value, source_ids: set[str], target_id: str):
    if isinstance(value, str):
        return target_id if value in source_ids else value
    if isinstance(value, list):
        return [_replace_food_id(item, source_ids, target_id) for item in value]
    if isinstance(value, dict):
        return {
            key: _replace_food_id(item, source_ids, target_id) for key, item in value.items()
        }
    return value


def _referenced_food_ids(value) -> set[str]:
    if isinstance(value, str):
        try:
            return {str(uuid.UUID(value))}
        except ValueError:
            return set()
    if isinstance(value, list):
        return set().union(*(_referenced_food_ids(item) for item in value), set())
    if isinstance(value, dict):
        return set().union(*(_referenced_food_ids(item) for item in value.values()), set())
    return set()


class FoodIntegrityService:
    async def usage(self, session: AsyncSession, food_id: uuid.UUID) -> FoodUsage:
        return (await self.usage_map(session, [food_id]))[food_id]

    async def usage_map(
        self, session: AsyncSession, food_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, FoodUsage]:
        unique_ids = list(dict.fromkeys(food_ids))
        if not unique_ids:
            return {}

        async def grouped(query) -> dict[uuid.UUID, int]:
            return {food_id: count for food_id, count in (await session.execute(query)).all()}

        ingredient_rows = await grouped(
            select(RecipeIngredient.food_item_id, func.count(RecipeIngredient.id))
            .where(RecipeIngredient.food_item_id.in_(unique_ids))
            .group_by(RecipeIngredient.food_item_id)
        )
        recipe_versions = await grouped(
            select(
                RecipeIngredient.food_item_id,
                func.count(distinct(RecipeIngredient.recipe_version_id)),
            )
            .where(RecipeIngredient.food_item_id.in_(unique_ids))
            .group_by(RecipeIngredient.food_item_id)
        )
        recipe_families = await grouped(
            select(
                RecipeIngredient.food_item_id,
                func.count(distinct(RecipeVersion.recipe_family_id)),
            )
            .join(RecipeVersion, RecipeIngredient.recipe_version_id == RecipeVersion.id)
            .where(RecipeIngredient.food_item_id.in_(unique_ids))
            .group_by(RecipeIngredient.food_item_id)
        )
        label_photos = await grouped(
            select(LabelPhoto.linked_food_item_id, func.count(LabelPhoto.id))
            .where(LabelPhoto.linked_food_item_id.in_(unique_ids))
            .group_by(LabelPhoto.linked_food_item_id)
        )
        sessions = (
            await session.execute(
                select(TelegramRecipeSession).where(
                    TelegramRecipeSession.state.not_in(TERMINAL_TELEGRAM_STATES)
                )
            )
        ).scalars().all()
        active_counts = {food_id: 0 for food_id in unique_ids}
        id_lookup = {str(food_id): food_id for food_id in unique_ids}
        for recipe_session in sessions:
            referenced = _referenced_food_ids(recipe_session.resolved_food_item_ids)
            referenced.update(_referenced_food_ids(recipe_session.pending_data))
            for text_id in referenced & id_lookup.keys():
                active_counts[id_lookup[text_id]] += 1
        return {
            food_id: FoodUsage(
                ingredient_rows=ingredient_rows.get(food_id, 0),
                recipe_versions=recipe_versions.get(food_id, 0),
                recipe_families=recipe_families.get(food_id, 0),
                label_photos=label_photos.get(food_id, 0),
                active_telegram_sessions=active_counts[food_id],
            )
            for food_id in unique_ids
        }

    async def recipe_links(self, session: AsyncSession, food_id: uuid.UUID):
        return (
            await session.execute(
                select(RecipeVersion, RecipeFamily)
                .join(RecipeIngredient, RecipeIngredient.recipe_version_id == RecipeVersion.id)
                .join(RecipeFamily, RecipeFamily.id == RecipeVersion.recipe_family_id)
                .where(RecipeIngredient.food_item_id == food_id)
                .distinct()
                .order_by(RecipeFamily.title, RecipeVersion.version_number)
            )
        ).all()

    async def archive(
        self, session: AsyncSession, food_id: uuid.UUID, *, actor_id: uuid.UUID
    ) -> FoodItem:
        food = await self._food_for_update(session, food_id)
        if await self._is_revision_chain_member(session, food):
            raise ValueError("Food revision chain members cannot be archived")
        food.is_archived = True
        food.archived_at = datetime.now(UTC)
        food.archived_by = actor_id
        await session.flush()
        return food

    async def restore(self, session: AsyncSession, food_id: uuid.UUID) -> FoodItem:
        food = await self._food_for_update(session, food_id)
        if food.superseded_by_food_item_id is not None:
            raise ValueError("A superseded food cannot be restored")
        food.is_archived = False
        food.archived_at = None
        food.archived_by = None
        await session.flush()
        return food

    async def delete_unused(self, session: AsyncSession, food_id: uuid.UUID) -> None:
        food = await self._food_for_update(session, food_id)
        if await self._is_revision_chain_member(session, food):
            raise ValueError("Food revision chain members cannot be permanently deleted")
        if not food.is_archived:
            raise ValueError("Archive this food before permanently deleting it")
        usage = await self.usage(session, food_id)
        if usage.total_references:
            raise ValueError("Food is still referenced and cannot be permanently deleted")
        await session.delete(food)
        await session.flush()

    async def merge(
        self,
        session: AsyncSession,
        *,
        source_ids: list[uuid.UUID],
        target_id: uuid.UUID,
        actor_id: uuid.UUID,
        review_proposal_id: uuid.UUID | None = None,
    ) -> FoodItem:
        unique_sources = list(dict.fromkeys(source_ids))
        if not unique_sources or target_id in unique_sources:
            raise ValueError("Choose at least one different source food")
        foods = (
            await session.execute(
                select(FoodItem)
                .where(FoodItem.id.in_([target_id, *unique_sources]))
                .options(selectinload(FoodItem.aliases))
                .with_for_update()
            )
        ).scalars().all()
        by_id = {food.id: food for food in foods}
        target = by_id.get(target_id)
        sources = [by_id.get(source_id) for source_id in unique_sources]
        if target is None or any(source is None for source in sources):
            raise LookupError("A merge food was not found")
        if target.is_archived:
            raise ValueError("The surviving food must be active")
        for source in sources:
            if await self._is_revision_chain_member(session, source):
                raise ValueError("Food revision chain members cannot be merged")

        source_id_set = set(unique_sources)
        await session.execute(
            update(RecipeIngredient)
            .where(RecipeIngredient.food_item_id.in_(source_id_set))
            .values(food_item_id=target_id)
        )
        await session.execute(
            update(LabelPhoto)
            .where(LabelPhoto.linked_food_item_id.in_(source_id_set))
            .values(linked_food_item_id=target_id)
        )
        active_sessions = await self._active_sessions_referencing(
            session, {str(source_id) for source_id in source_id_set}
        )
        target_text = str(target_id)
        source_text = {str(source_id) for source_id in source_id_set}
        for recipe_session in active_sessions:
            recipe_session.resolved_food_item_ids = _replace_food_id(
                recipe_session.resolved_food_item_ids, source_text, target_text
            )
            recipe_session.pending_data = _replace_food_id(
                recipe_session.pending_data, source_text, target_text
            )

        target_aliases = {
            alias.normalized_alias: alias for alias in target.aliases
        }
        for source in sources:
            snapshot = self._snapshot(source)
            alias_values = [
                (source.canonical_name, source.language, False, False),
                *[
                    (
                        alias.alias,
                        alias.language,
                        alias.is_default,
                        alias.is_ambiguous,
                    )
                    for alias in source.aliases
                ],
            ]
            for text, language, is_default, is_ambiguous in alias_values:
                normalized = normalize_food_name(text)
                if not normalized or normalized == normalize_food_name(target.canonical_name):
                    continue
                existing = target_aliases.get(normalized)
                if existing is None:
                    existing = FoodAlias(
                        alias=text.strip(),
                        normalized_alias=normalized,
                        language=language,
                        is_default=False,
                        is_ambiguous=is_ambiguous,
                    )
                    target.aliases.append(existing)
                    target_aliases[normalized] = existing
                else:
                    existing.is_ambiguous = existing.is_ambiguous or is_ambiguous
                if is_default:
                    await self._make_default(session, existing)
            session.add(
                FoodMergeAudit(
                    source_food_id=source.id,
                    target_food_id=target.id,
                    source_snapshot=snapshot,
                    performed_by=actor_id,
                    review_proposal_id=review_proposal_id,
                )
            )
            await session.delete(source)
        await session.flush()
        return target

    async def add_alias(
        self,
        session: AsyncSession,
        *,
        food_id: uuid.UUID,
        alias_text: str,
        language: str | None,
        is_default: bool,
        is_ambiguous: bool,
    ) -> FoodAlias:
        normalized = normalize_food_name(alias_text)
        if not normalized:
            raise ValueError("Synonym cannot be empty")
        existing = (
            await session.execute(
                select(FoodAlias).where(
                    FoodAlias.food_item_id == food_id,
                    FoodAlias.normalized_alias == normalized,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise ValueError("This food already has that synonym")
        alias = FoodAlias(
            food_item_id=food_id,
            alias=alias_text.strip(),
            normalized_alias=normalized,
            language=language.strip() if language else None,
            is_default=False,
            is_ambiguous=is_ambiguous,
        )
        session.add(alias)
        await session.flush()
        if is_default:
            await self._make_default(session, alias)
        return alias

    async def update_alias(
        self,
        session: AsyncSession,
        alias_id: uuid.UUID,
        *,
        alias_text: str,
        language: str | None,
        is_default: bool,
        is_ambiguous: bool,
    ) -> FoodAlias:
        alias = await session.get(FoodAlias, alias_id)
        if alias is None:
            raise LookupError("Synonym was not found")
        alias.alias = alias_text.strip()
        alias.normalized_alias = normalize_food_name(alias_text)
        alias.language = language.strip() if language else None
        alias.is_ambiguous = is_ambiguous
        if is_default:
            await self._make_default(session, alias)
        else:
            alias.is_default = False
        await session.flush()
        return alias

    async def _make_default(self, session: AsyncSession, alias: FoodAlias) -> None:
        await session.execute(
            update(FoodAlias)
            .where(
                FoodAlias.normalized_alias == alias.normalized_alias,
                FoodAlias.id != alias.id,
            )
            .values(is_default=False)
        )
        alias.is_default = True
        await session.flush()

    async def _active_sessions_referencing(
        self, session: AsyncSession, food_ids: set[str]
    ) -> list[TelegramRecipeSession]:
        sessions = (
            await session.execute(
                select(TelegramRecipeSession).where(
                    TelegramRecipeSession.state.not_in(TERMINAL_TELEGRAM_STATES)
                )
            )
        ).scalars().all()
        return [
            recipe_session
            for recipe_session in sessions
            if food_ids
            & (
                _referenced_food_ids(recipe_session.resolved_food_item_ids)
                | _referenced_food_ids(recipe_session.pending_data)
            )
        ]

    async def _food_for_update(self, session: AsyncSession, food_id: uuid.UUID) -> FoodItem:
        food = (
            await session.execute(
                select(FoodItem)
                .where(FoodItem.id == food_id)
                .options(selectinload(FoodItem.aliases))
                .with_for_update()
            )
        ).scalar_one_or_none()
        if food is None:
            raise LookupError("Food was not found")
        return food

    async def _is_revision_chain_member(
        self, session: AsyncSession, food: FoodItem
    ) -> bool:
        if food.superseded_by_food_item_id is not None:
            return True
        predecessor_id = await session.scalar(
            select(FoodItem.id)
            .where(FoodItem.superseded_by_food_item_id == food.id)
            .limit(1)
        )
        return predecessor_id is not None

    @staticmethod
    def _snapshot(food: FoodItem) -> dict:
        def decimal(value: Decimal | None):
            return str(value) if value is not None else None

        return {
            "id": str(food.id),
            "canonical_name": food.canonical_name,
            "language": food.language,
            "category": food.category,
            "emoji": food.emoji,
            "state": food.state.value,
            "source": food.source.value,
            "source_reference": food.source_reference,
            "nutrition": {
                "kcal_per_100g": decimal(food.kcal_per_100g),
                "protein_per_100g": decimal(food.protein_per_100g),
                "fat_per_100g": decimal(food.fat_per_100g),
                "carbs_per_100g": decimal(food.carbs_per_100g),
                "fiber_per_100g": decimal(food.fiber_per_100g),
            },
            "aliases": [
                {
                    "alias": alias.alias,
                    "normalized_alias": alias.normalized_alias,
                    "language": alias.language,
                    "is_default": alias.is_default,
                    "is_ambiguous": alias.is_ambiguous,
                }
                for alias in food.aliases
            ],
        }

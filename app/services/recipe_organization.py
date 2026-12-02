from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.recipes import (
    RECIPE_PLANNING_LABEL_OPTIONS,
    RecipeFamily,
    RecipeFamilyPlanningLabel,
    RecipeTag,
    recipe_family_tags,
)

MAX_RECIPE_TAGS = 8
MAX_RECIPE_TAG_LENGTH = 32
_TAG_SEPARATOR = re.compile(r"[,\r\n]+")


@dataclass(frozen=True)
class RecipeOrganization:
    tags: tuple[str, ...]
    planning_labels: tuple[str, ...]


def split_tag_input(value: str | None) -> list[str]:
    if not value:
        return []
    return [part for part in _TAG_SEPARATOR.split(value) if part.strip()]


def normalize_recipe_tags(values: Iterable[str]) -> list[tuple[str, str]]:
    normalized: dict[str, str] = {}
    for value in values:
        display_name = " ".join(value.split())
        if not display_name:
            continue
        if len(display_name) > MAX_RECIPE_TAG_LENGTH:
            raise ValueError(f"Tags must be {MAX_RECIPE_TAG_LENGTH} characters or fewer.")
        if any(unicodedata.category(character).startswith("C") for character in display_name):
            raise ValueError("Tags cannot contain control characters.")
        normalized_name = display_name.casefold()
        normalized.setdefault(normalized_name, display_name)
    if len(normalized) > MAX_RECIPE_TAGS:
        raise ValueError(f"Use no more than {MAX_RECIPE_TAGS} tags.")
    return sorted(normalized.items())


def normalize_planning_labels(values: Iterable[str]) -> list[str]:
    selected = {value.strip() for value in values if value.strip()}
    invalid = selected.difference(RECIPE_PLANNING_LABEL_OPTIONS)
    if invalid:
        raise ValueError("Choose valid meal-planning labels.")
    return [label for label in RECIPE_PLANNING_LABEL_OPTIONS if label in selected]


class RecipeOrganizationService:
    async def replace(
        self,
        session: AsyncSession,
        family: RecipeFamily,
        *,
        tags: Iterable[str],
        planning_labels: Iterable[str],
        touch_family: bool = True,
    ) -> RecipeOrganization:
        normalized_tags = normalize_recipe_tags(tags)
        normalized_labels = normalize_planning_labels(planning_labels)
        normalized_names = [normalized_name for normalized_name, _name in normalized_tags]
        existing_tags = (
            (
                await session.execute(
                    select(RecipeTag).where(RecipeTag.normalized_name.in_(normalized_names))
                )
            )
            .scalars()
            .all()
            if normalized_names
            else []
        )
        tags_by_name = {tag.normalized_name: tag for tag in existing_tags}
        for normalized_name, display_name in normalized_tags:
            if normalized_name not in tags_by_name:
                tag = RecipeTag(name=display_name, normalized_name=normalized_name)
                session.add(tag)
                tags_by_name[normalized_name] = tag
        if tags_by_name:
            await session.flush()

        await session.execute(
            delete(recipe_family_tags).where(
                recipe_family_tags.c.recipe_family_id == family.id
            )
        )
        await session.execute(
            delete(RecipeFamilyPlanningLabel).where(
                RecipeFamilyPlanningLabel.recipe_family_id == family.id
            )
        )
        if normalized_names:
            await session.execute(
                insert(recipe_family_tags),
                [
                    {
                        "recipe_family_id": family.id,
                        "recipe_tag_id": tags_by_name[normalized_name].id,
                    }
                    for normalized_name in normalized_names
                ],
            )
        session.add_all(
            [
                RecipeFamilyPlanningLabel(recipe_family_id=family.id, label=label)
                for label in normalized_labels
            ]
        )
        if touch_family:
            family.updated_at = datetime.now(UTC)
        await session.flush()
        session.expire(family, ["tags", "planning_labels"])
        return RecipeOrganization(
            tags=tuple(tags_by_name[name].name for name in normalized_names),
            planning_labels=tuple(normalized_labels),
        )


async def load_recipe_organization(
    session: AsyncSession, family_id: uuid.UUID
) -> RecipeOrganization:
    tags = (
        (
            await session.execute(
                select(RecipeTag.name)
                .join(recipe_family_tags)
                .where(recipe_family_tags.c.recipe_family_id == family_id)
                .order_by(RecipeTag.normalized_name)
            )
        )
        .scalars()
        .all()
    )
    selected_labels = set(
        (
            await session.execute(
                select(RecipeFamilyPlanningLabel.label).where(
                    RecipeFamilyPlanningLabel.recipe_family_id == family_id
                )
            )
        )
        .scalars()
        .all()
    )
    return RecipeOrganization(
        tags=tuple(tags),
        planning_labels=tuple(
            label for label in RECIPE_PLANNING_LABEL_OPTIONS if label in selected_labels
        ),
    )

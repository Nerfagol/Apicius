from __future__ import annotations

import argparse
import asyncio
import json
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db import AsyncSessionFactory
from app.models.foods import (
    DEFAULT_FOOD_CATEGORY,
    DEFAULT_FOOD_EMOJI,
    FoodAlias,
    FoodItem,
    FoodSource,
    FoodState,
)
from app.models.integrations import AppSetting

SEED_BOOTSTRAP_KEY = "starter_catalogue_initialized"
SEED_ADVISORY_LOCK = 335201581

SEED_FILES = [
    Path(__file__).with_name("foods_meat.json"),
    Path(__file__).with_name("foods_vegetables.json"),
    Path(__file__).with_name("foods_common.json"),
]


def _decimal(value) -> Decimal:
    return Decimal(str(value))


async def load_seed_file(session: AsyncSession, path: Path) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    loaded = 0
    for item in data:
        result = await session.execute(
            select(FoodItem)
            .where(FoodItem.canonical_name == item["canonical_name"])
            .order_by(
                (FoodItem.source == FoodSource.SEED).desc(),
                FoodItem.created_at.asc(),
                FoodItem.id.asc(),
            )
            .limit(1)
            .options(selectinload(FoodItem.aliases))
        )
        food = result.scalar_one_or_none()
        if food is not None and food.source != FoodSource.SEED:
            continue
        if food is None:
            food = FoodItem(
                canonical_name=item["canonical_name"],
                source=FoodSource.SEED,
                state=FoodState(item["state"]),
                category=item.get("category", DEFAULT_FOOD_CATEGORY),
                emoji=item.get("emoji", DEFAULT_FOOD_EMOJI),
                kcal_per_100g=_decimal(item["kcal_per_100g"]),
                protein_per_100g=_decimal(item["protein_per_100g"]),
                fat_per_100g=_decimal(item["fat_per_100g"]),
                carbs_per_100g=_decimal(item["carbs_per_100g"]),
                fiber_per_100g=_decimal(item.get("fiber_per_100g", 0)),
                source_reference=item.get("source_reference"),
                confidence=_decimal(item.get("confidence", "0.900")),
                is_ambiguous=item.get("is_ambiguous", False),
            )
            food.aliases = []
            session.add(food)
            await session.flush()
            loaded += 1
            existing_aliases: set[str] = set()
        else:
            food.state = FoodState(item["state"])
            food.category = item.get("category", DEFAULT_FOOD_CATEGORY)
            food.emoji = item.get("emoji", DEFAULT_FOOD_EMOJI)
            food.kcal_per_100g = _decimal(item["kcal_per_100g"])
            food.protein_per_100g = _decimal(item["protein_per_100g"])
            food.fat_per_100g = _decimal(item["fat_per_100g"])
            food.carbs_per_100g = _decimal(item["carbs_per_100g"])
            food.fiber_per_100g = _decimal(item.get("fiber_per_100g", 0))
            food.source_reference = item.get("source_reference")
            food.confidence = _decimal(item.get("confidence", "0.900"))
            food.is_ambiguous = item.get("is_ambiguous", False)
            existing_aliases = {alias.alias.casefold() for alias in food.aliases}

        for alias in item.get("aliases", []):
            if alias["alias"].casefold() in existing_aliases:
                continue
            food.aliases.append(
                FoodAlias(
                    alias=alias["alias"],
                    language=alias.get("language"),
                    is_default=alias.get("is_default", False),
                )
            )
    await session.flush()
    return loaded


async def load_all_seeds(*, bootstrap: bool = False) -> int:
    async with AsyncSessionFactory() as session:
        if session.get_bind().dialect.name == "postgresql":
            await session.execute(
                text("select pg_advisory_xact_lock(:key)"), {"key": SEED_ADVISORY_LOCK}
            )
        if bootstrap:
            if await session.get(AppSetting, SEED_BOOTSTRAP_KEY) is not None:
                return 0
            session.add(AppSetting(key=SEED_BOOTSTRAP_KEY, value={"initialized": True}))
            if await session.scalar(select(select(FoodItem.id).exists())):
                await session.commit()
                return 0

        count = 0
        for path in SEED_FILES:
            count += await load_seed_file(session, path)
        await session.commit()
        return count


def main() -> None:
    parser = argparse.ArgumentParser(description="Load starter food catalogue records")
    parser.add_argument(
        "--bootstrap",
        action="store_true",
        help="Load only for a fresh catalogue and record the one-time initialization",
    )
    count = asyncio.run(load_all_seeds(bootstrap=parser.parse_args().bootstrap))
    print(f"Loaded {count} new seed food items.")


if __name__ == "__main__":
    main()

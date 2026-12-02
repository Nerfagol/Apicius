import json
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models.foods import FoodItem, FoodSource, FoodState
from app.seeds.load import SEED_FILES, load_seed_file
from app.services.food_resolver import FoodCandidate, FoodResolutionStatus, FoodResolver

REQUIRED_SEED_KEYS = {
    "canonical_name",
    "state",
    "category",
    "emoji",
    "kcal_per_100g",
    "protein_per_100g",
    "fat_per_100g",
    "carbs_per_100g",
    "confidence",
}


def _seed_items() -> list[dict]:
    items: list[dict] = []
    for path in SEED_FILES:
        items.extend(json.loads(Path(path).read_text(encoding="utf-8")))
    return items


def test_seed_catalog_has_required_metadata_and_no_duplicate_names() -> None:
    items = _seed_items()
    names = [item["canonical_name"] for item in items]

    assert len(names) == len(set(names))
    assert len(items) >= 80
    for item in items:
        assert item.keys() >= REQUIRED_SEED_KEYS
        assert item["category"].strip()
        assert item["emoji"].strip()
        assert Decimal(str(item["confidence"])) < Decimal("1.0")
        for nutrient in (
            "kcal_per_100g",
            "protein_per_100g",
            "fat_per_100g",
            "carbs_per_100g",
        ):
            assert Decimal(str(item[nutrient])) >= 0


def test_seed_catalog_covers_expected_categories_and_common_foods() -> None:
    items = _seed_items()
    by_name = {item["canonical_name"]: item for item in items}
    categories = {item["category"] for item in items}

    assert {
        "Meat & Poultry",
        "Fish & Seafood",
        "Vegetables",
        "Fruit",
        "Grains & Starches",
        "Dairy & Eggs",
        "Fats & Oils",
        "Nuts & Seeds",
        "Snacks & Sweets",
        "Prepared Simple Foods",
        "Seasonings & Condiments",
    } <= categories
    assert by_name["chicken breast raw skinless"]["emoji"] == "🥩"
    assert by_name["prawns raw"]["category"] == "Fish & Seafood"
    assert by_name["apple raw"]["category"] == "Fruit"
    assert by_name["crisps potato salted"]["category"] == "Snacks & Sweets"


def test_seed_catalog_does_not_restore_explicitly_ignored_egg_alias() -> None:
    by_name = {item["canonical_name"]: item for item in _seed_items()}
    aliases = {
        alias["alias"]
        for alias in by_name["egg raw"].get("aliases", [])
    }

    assert "яйцо" not in aliases
    assert "яйцо сырое" in aliases


@pytest.mark.asyncio
async def test_seed_loader_updates_category_emoji_source_reference_and_aliases(
    async_session, tmp_path
) -> None:
    existing = FoodItem(
        canonical_name="seed update target",
        state=FoodState.RAW,
        kcal_per_100g=Decimal("1"),
        protein_per_100g=Decimal("1"),
        fat_per_100g=Decimal("1"),
        carbs_per_100g=Decimal("1"),
        source=FoodSource.SEED,
        confidence=Decimal("0.900"),
        category="Old",
        emoji="❓",
    )
    async_session.add(existing)
    await async_session.flush()
    path = tmp_path / "foods.json"
    path.write_text(
        json.dumps(
            [
                {
                    "canonical_name": "seed update target",
                    "state": "raw",
                    "category": "Vegetables",
                    "emoji": "🥦",
                    "kcal_per_100g": 25,
                    "protein_per_100g": 2,
                    "fat_per_100g": 0.3,
                    "carbs_per_100g": 5,
                    "fiber_per_100g": 2,
                    "source_reference": "seed:test",
                    "confidence": 0.88,
                    "aliases": [{"alias": "тестовый продукт", "language": "ru"}],
                }
            ]
        ),
        encoding="utf-8",
    )

    loaded = await load_seed_file(async_session, path)
    await async_session.flush()
    updated = (
        await async_session.execute(
            select(FoodItem)
            .where(FoodItem.canonical_name == "seed update target")
            .options(selectinload(FoodItem.aliases))
        )
    ).scalar_one()

    assert loaded == 0
    assert updated.category == "Vegetables"
    assert updated.emoji == "🥦"
    assert updated.source_reference == "seed:test"
    assert updated.kcal_per_100g == Decimal("25")
    assert [alias.alias for alias in updated.aliases] == ["тестовый продукт"]


@pytest.mark.asyncio
async def test_seed_loader_creates_new_food_with_aliases(async_session, tmp_path) -> None:
    path = tmp_path / "foods.json"
    path.write_text(
        json.dumps(
            [
                {
                    "canonical_name": "new seed alias target",
                    "state": "raw",
                    "category": "Fruit",
                    "emoji": "🍎",
                    "kcal_per_100g": 52,
                    "protein_per_100g": 0.3,
                    "fat_per_100g": 0.2,
                    "carbs_per_100g": 14,
                    "fiber_per_100g": 2.4,
                    "confidence": 0.88,
                    "aliases": [{"alias": "новый продукт", "language": "ru"}],
                }
            ]
        ),
        encoding="utf-8",
    )

    loaded = await load_seed_file(async_session, path)
    created = (
        await async_session.execute(
            select(FoodItem)
            .where(FoodItem.canonical_name == "new seed alias target")
            .options(selectinload(FoodItem.aliases))
        )
    ).scalar_one()

    assert loaded == 1
    assert created.category == "Fruit"
    assert created.emoji == "🍎"
    assert [alias.alias for alias in created.aliases] == ["новый продукт"]


def test_seed_catalog_common_aliases_can_resolve_expected_foods() -> None:
    candidates = [
        FoodCandidate(
            food_item_id=item["canonical_name"],
            canonical_name=item["canonical_name"],
            aliases=[alias["alias"] for alias in item.get("aliases", [])],
        )
        for item in _seed_items()
    ]
    resolver = FoodResolver(candidates)

    assert resolver.resolve("куриная грудка").food_item_id == "chicken breast raw skinless"
    assert resolver.resolve("говяжий фарш нежирный").food_item_id == "lean beef mince raw"
    assert resolver.resolve("яблоко").food_item_id == "apple raw"
    assert resolver.resolve("креветки").food_item_id == "prawns raw"
    assert resolver.resolve("unknown food").status == FoodResolutionStatus.UNRESOLVED

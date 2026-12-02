import json
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.foods import FoodItem, FoodSource, FoodState
from app.seeds import load as seed_loader
from app.seeds.load import SEED_FILES, load_seed_file


def _food(name: str, *, source: FoodSource, kcal: str) -> FoodItem:
    return FoodItem(
        canonical_name=name,
        state=FoodState.RAW,
        kcal_per_100g=Decimal(kcal),
        protein_per_100g=Decimal("1"),
        fat_per_100g=Decimal("1"),
        carbs_per_100g=Decimal("1"),
        fiber_per_100g=Decimal("0"),
        source=source,
        confidence=Decimal("0.900"),
    )


@pytest.mark.asyncio
async def test_seed_loader_prefers_seed_record_when_canonical_names_are_duplicated(
    async_session, tmp_path
) -> None:
    manual = _food("duplicate food", source=FoodSource.MANUAL, kcal="999")
    seeded = _food("duplicate food", source=FoodSource.SEED, kcal="10")
    async_session.add_all([manual, seeded])
    await async_session.flush()
    seed_path = tmp_path / "foods.json"
    seed_path.write_text(
        json.dumps(
            [
                {
                    "canonical_name": "duplicate food",
                    "state": "raw",
                    "kcal_per_100g": 42,
                    "protein_per_100g": 2,
                    "fat_per_100g": 3,
                    "carbs_per_100g": 4,
                    "fiber_per_100g": 5,
                    "aliases": [],
                }
            ]
        ),
        encoding="utf-8",
    )

    loaded = await load_seed_file(async_session, seed_path)

    assert loaded == 0
    assert seeded.kcal_per_100g == Decimal("42")
    assert manual.kcal_per_100g == Decimal("999")


@pytest.mark.asyncio
async def test_seed_loader_preserves_manual_food_without_a_seed_twin(async_session) -> None:
    manual = _food("apple raw", source=FoodSource.MANUAL, kcal="80")
    async_session.add(manual)
    await async_session.flush()

    await load_seed_file(async_session, SEED_FILES[-1])

    assert manual.kcal_per_100g == Decimal("80")


@pytest.mark.asyncio
async def test_catalogue_bootstrap_runs_once_and_preserves_edits(
    async_session,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        seed_loader,
        "AsyncSessionFactory",
        async_sessionmaker(
            async_session.bind,
            expire_on_commit=False,
        ),
    )
    assert await seed_loader.load_all_seeds(bootstrap=True) > 0

    apple = await async_session.scalar(
        select(FoodItem).where(FoodItem.canonical_name == "apple raw")
    )
    apple.kcal_per_100g = Decimal("72")
    await async_session.commit()
    assert await seed_loader.load_all_seeds(bootstrap=True) == 0
    await async_session.refresh(apple)

    assert apple.kcal_per_100g == Decimal("72")


@pytest.mark.asyncio
async def test_catalogue_bootstrap_leaves_restored_preexisting_foods_alone(
    async_session,
    monkeypatch,
) -> None:
    manual = _food("apple raw", source=FoodSource.MANUAL, kcal="80")
    async_session.add(manual)
    await async_session.commit()
    monkeypatch.setattr(
        seed_loader,
        "AsyncSessionFactory",
        async_sessionmaker(
            async_session.bind,
            expire_on_commit=False,
        ),
    )

    assert await seed_loader.load_all_seeds(bootstrap=True) == 0
    assert await async_session.scalar(select(func.count()).select_from(FoodItem)) == 1
    await async_session.refresh(manual)

    assert manual.kcal_per_100g == Decimal("80")

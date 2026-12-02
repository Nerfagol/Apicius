from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db import Base
from app.models.foods import FoodItem, FoodSource, FoodState


@pytest.fixture
async def async_session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def seed_food_item(async_session: AsyncSession):
    async def _seed(
        name: str,
        *,
        kcal: float,
        protein: float,
        fat: float,
        carbs: float,
        fiber: float | None = 0,
    ) -> FoodItem:
        item = FoodItem(
            canonical_name=name,
            state=FoodState.RAW,
            kcal_per_100g=Decimal(str(kcal)),
            protein_per_100g=Decimal(str(protein)),
            fat_per_100g=Decimal(str(fat)),
            carbs_per_100g=Decimal(str(carbs)),
            fiber_per_100g=Decimal(str(fiber)) if fiber is not None else None,
            source=FoodSource.SEED,
            confidence=Decimal("0.900"),
        )
        async_session.add(item)
        await async_session.flush()
        return item

    return _seed

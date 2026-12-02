from __future__ import annotations

import asyncio
import os
import re
import sys
import uuid
from contextlib import suppress
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from app.db import Base
from app.models import FoodItem, RecipeFamily, RecipeVersion
from app.models.foods import FoodSource, FoodState
from app.services.recipe_service import RecipeIngredientInput, RecipeService

TEST_DATABASE_URL_ENV = "KBJU_TEST_POSTGRES_URL"
_raw_test_database_url = os.environ.get(TEST_DATABASE_URL_ENV)
pytestmark = pytest.mark.skipif(
    not _raw_test_database_url,
    reason=f"Set {TEST_DATABASE_URL_ENV} to an isolated PostgreSQL test database",
)

if _raw_test_database_url:
    try:
        _test_database_url = make_url(_raw_test_database_url)
    except ArgumentError as exc:
        raise pytest.UsageError(f"{TEST_DATABASE_URL_ENV} is not a valid SQLAlchemy URL") from exc

    if _test_database_url.get_backend_name() != "postgresql":
        raise pytest.UsageError(f"{TEST_DATABASE_URL_ENV} must use PostgreSQL")

    _database_name = (_test_database_url.database or "").casefold()
    if not re.search(r"(?:^|[-_])test(?:$|[-_])", _database_name):
        raise pytest.UsageError(
            f"{TEST_DATABASE_URL_ENV} database name must contain a distinct 'test' segment"
        )
    if any(token in _database_name for token in ("staging", "production", "prod")):
        raise pytest.UsageError(f"{TEST_DATABASE_URL_ENV} must not target staging or production")

    if _test_database_url.drivername == "postgresql":
        _test_database_url = _test_database_url.set(drivername="postgresql+psycopg")
    elif _test_database_url.drivername != "postgresql+psycopg":
        raise pytest.UsageError(
            f"{TEST_DATABASE_URL_ENV} must use the postgresql+psycopg async-capable driver"
        )
else:
    _test_database_url = None


@pytest.fixture(scope="session", autouse=True)
def event_loop_policy():
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.get_event_loop_policy()


class PostgreSQLRecipeHarness:
    def __init__(self, session_factory: async_sessionmaker) -> None:
        self.session_factory = session_factory


@pytest.fixture
async def postgresql_recipe_harness():
    schema_name = f"kbju_recipe_test_{uuid.uuid4().hex[:20]}"
    administration_engine = create_async_engine(_test_database_url, poolclass=NullPool)
    schema_created = False
    test_engine = None

    try:
        async with administration_engine.begin() as connection:
            await connection.execute(CreateSchema(schema_name))
        schema_created = True

        test_engine = create_async_engine(
            _test_database_url,
            poolclass=NullPool,
            connect_args={"options": f"-csearch_path={schema_name}"},
        )
        async with test_engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        yield PostgreSQLRecipeHarness(
            async_sessionmaker(test_engine, expire_on_commit=False)
        )
    finally:
        if test_engine is not None:
            await test_engine.dispose()
        if schema_created:
            async with administration_engine.begin() as connection:
                await connection.execute(DropSchema(schema_name, cascade=True))
        await administration_engine.dispose()


async def _seed_confirmed_version(
    harness: PostgreSQLRecipeHarness,
) -> tuple[uuid.UUID, uuid.UUID, RecipeIngredientInput]:
    async with harness.session_factory() as session:
        food = FoodItem(
            canonical_name="PostgreSQL locking test food",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("1.000"),
        )
        session.add(food)
        await session.flush()
        ingredient = RecipeIngredientInput(
            food_item_id=food.id,
            raw_text="locking test food",
            mass_g=Decimal("500"),
        )
        version = await RecipeService().create_family_with_draft_version(
            session,
            title="PostgreSQL locking recipe",
            final_weight_g=Decimal("500"),
            ingredients=[ingredient],
        )
        await RecipeService().confirm_version(session, version.id)
        await session.commit()
        return version.recipe_family_id, version.id, ingredient


async def _wait_until_backend_is_lock_blocked(
    harness: PostgreSQLRecipeHarness,
    backend_pid: int,
    *,
    timeout_seconds: float = 5,
) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    while loop.time() < deadline:
        async with harness.session_factory() as observer:
            wait_event_type = (
                await observer.execute(
                    text(
                        "select wait_event_type from pg_catalog.pg_stat_activity "
                        "where pid = :backend_pid"
                    ),
                    {"backend_pid": backend_pid},
                )
            ).scalar_one_or_none()
        if wait_event_type == "Lock":
            return
        await asyncio.sleep(0.02)
    raise AssertionError("The second PostgreSQL session never entered a row-lock wait")


@pytest.mark.asyncio
async def test_concurrent_new_versions_wait_on_family_lock_and_allocate_contiguously(
    postgresql_recipe_harness: PostgreSQLRecipeHarness,
) -> None:
    harness = postgresql_recipe_harness
    family_id, source_version_id, ingredient = await _seed_confirmed_version(harness)
    service = RecipeService()
    second_backend_pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def allocate_in_second_session() -> tuple[uuid.UUID, int]:
        async with harness.session_factory() as session:
            backend_pid = (await session.execute(text("select pg_backend_pid()"))).scalar_one()
            second_backend_pid.set_result(backend_pid)
            version = await service.save_as_new_version(
                session,
                source_version_id,
                final_weight_g=Decimal("480"),
                cooking_instructions="Second concurrent writer",
                ingredients=[ingredient],
            )
            await session.commit()
            return version.id, version.version_number

    second_task = None
    first_version_id = None
    try:
        async with harness.session_factory() as first_session:
            await first_session.execute(
                select(RecipeFamily)
                .where(RecipeFamily.id == family_id)
                .with_for_update()
            )
            second_task = asyncio.create_task(allocate_in_second_session())
            backend_pid = await asyncio.wait_for(second_backend_pid, timeout=2)
            await _wait_until_backend_is_lock_blocked(harness, backend_pid)
            assert not second_task.done()

            first_version = await service.save_as_new_version(
                first_session,
                source_version_id,
                final_weight_g=Decimal("490"),
                cooking_instructions="First concurrent writer",
                ingredients=[ingredient],
            )
            first_version_id = first_version.id
            assert first_version.version_number == 2
            await first_session.commit()

        second_version_id, second_version_number = await asyncio.wait_for(second_task, timeout=5)
        assert second_version_number == 3
    finally:
        if second_task is not None:
            if not second_task.done():
                second_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await second_task

    async with harness.session_factory() as verification_session:
        versions = (
            (
                await verification_session.execute(
                    select(RecipeVersion)
                    .where(RecipeVersion.recipe_family_id == family_id)
                    .order_by(RecipeVersion.version_number)
                )
            )
            .scalars()
            .all()
        )

    assert [version.version_number for version in versions] == [1, 2, 3]
    assert [version.id for version in versions[1:]] == [first_version_id, second_version_id]
    assert [version.parent_version_id for version in versions[1:]] == [
        source_version_id,
        source_version_id,
    ]


@pytest.mark.asyncio
async def test_delete_versions_reparents_renumbers_and_removes_final_family_on_postgresql(
    postgresql_recipe_harness: PostgreSQLRecipeHarness,
) -> None:
    harness = postgresql_recipe_harness
    family_id, first_version_id, ingredient = await _seed_confirmed_version(harness)
    service = RecipeService()

    async with harness.session_factory() as session:
        second_version = await service.save_as_new_version(
            session,
            first_version_id,
            final_weight_g=Decimal("490"),
            cooking_instructions="Second version",
            ingredients=[ingredient],
        )
        third_version = await service.save_as_new_version(
            session,
            second_version.id,
            final_weight_g=Decimal("480"),
            cooking_instructions="Third version",
            ingredients=[ingredient],
        )
        second_version_id = second_version.id
        third_version_id = third_version.id
        await session.commit()

    async with harness.session_factory() as session:
        family_deleted = await service.delete_version(
            session,
            second_version_id,
            recipe_family_id=family_id,
        )
        await session.commit()
    assert family_deleted is False

    async with harness.session_factory() as session:
        versions = (
            (
                await session.execute(
                    select(RecipeVersion)
                    .where(RecipeVersion.recipe_family_id == family_id)
                    .order_by(RecipeVersion.version_number)
                )
            )
            .scalars()
            .all()
        )
    assert [version.id for version in versions] == [first_version_id, third_version_id]
    assert [version.version_number for version in versions] == [1, 2]
    assert versions[1].parent_version_id == first_version_id

    async with harness.session_factory() as session:
        family_deleted = await service.delete_version(
            session,
            first_version_id,
            recipe_family_id=family_id,
        )
        await session.commit()
    assert family_deleted is False

    async with harness.session_factory() as session:
        remaining_version = await session.get(RecipeVersion, third_version_id)
        assert remaining_version is not None
        assert remaining_version.version_number == 1
        assert remaining_version.parent_version_id is None

        family_deleted = await service.delete_version(
            session,
            third_version_id,
            recipe_family_id=family_id,
        )
        await session.commit()
    assert family_deleted is True

    async with harness.session_factory() as session:
        assert await session.get(RecipeFamily, family_id) is None
        assert await session.get(RecipeVersion, third_version_id) is None

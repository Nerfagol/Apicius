from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.recipes import RecipeVersion
from app.models.telegram import TelegramRecipeSession, TelegramRecipeSessionState
from app.services.telegram_jobs import TelegramJobWorker
from app.services.telegram_recipe_workflow import TelegramRecipeWorkflow


@pytest.mark.asyncio
async def test_expired_version_editor_deletes_its_unconfirmed_draft() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        allowed_telegram_user_ids_raw="100",
        admin_telegram_user_ids_raw="100",
        telegram_session_ttl_hours=1,
        gemini_api_key=None,
        enable_fatsecret_autocomplete=False,
        enable_open_food_facts_search=False,
        enable_usda_search=False,
    )

    async with session_factory() as session:
        session.add(
            FoodItem(
                canonical_name="chicken breast",
                state=FoodState.RAW,
                kcal_per_100g=Decimal("100"),
                protein_per_100g=Decimal("20"),
                fat_per_100g=Decimal("2"),
                carbs_per_100g=Decimal("0"),
                fiber_per_100g=Decimal("0"),
                source=FoodSource.SEED,
                confidence=Decimal("0.9"),
            )
        )
        await session.flush()
        workflow = TelegramRecipeWorkflow(settings)
        original = await workflow.handle_recipe_text(
            session,
            telegram_user_id=100,
            chat_id=500,
            username="member",
            display_name="Member",
            text="title: Chicken\nchicken breast 500 g\nfinal 430 g",
        )
        confirmed = await workflow.confirm_session(
            session, original.session.id, telegram_user_id=100
        )
        assert confirmed.version is not None
        editor = await workflow.start_version_edit(
            session,
            confirmed.version.id,
            telegram_user_id=100,
            chat_id=500,
            username="member",
            display_name="Member",
        )
        editor.session.updated_at = datetime.now(UTC) - timedelta(hours=2)
        editor_session_id = editor.session.id
        await session.commit()

    worker = TelegramJobWorker(
        settings=settings,
        bot=AsyncMock(),
        dispatcher=AsyncMock(),
        session_factory=session_factory,
    )
    await worker.expire_sessions()

    async with session_factory() as session:
        stored = await session.get(TelegramRecipeSession, editor_session_id)
        assert stored is not None
        assert stored.state == TelegramRecipeSessionState.EXPIRED
        assert stored.draft_recipe_version_id is None
        version_count = (
            await session.execute(select(func.count()).select_from(RecipeVersion))
        ).scalar_one()
        assert version_count == 1

    await engine.dispose()

from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.integrations import TelegramChannelPost
from app.models.recipes import RecipeFamily
from app.models.telegram import TelegramOutbox
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings
from app.services.recipe_service import RecipeIngredientInput, RecipeService


async def _web_session(session_factory, user_id) -> str:
    async with session_factory() as session:
        token = await AuthService(
            AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100, 200})
        ).create_web_session(session, user_id=user_id)
        await session.commit()
        return token


@pytest.mark.asyncio
async def test_web_recipe_organization_updates_filters_and_respects_readonly_role():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=100,
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=200,
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        food = FoodItem(
            canonical_name="carrot",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("41"),
            protein_per_100g=Decimal("0.9"),
            fat_per_100g=Decimal("0.2"),
            carbs_per_100g=Decimal("10"),
            fiber_per_100g=Decimal("2.8"),
            source=FoodSource.MANUAL,
            confidence=Decimal("1"),
        )
        session.add_all([member, readonly, food])
        await session.flush()
        version = await RecipeService().create_family_with_draft_version(
            session,
            title="Carrot soup",
            final_weight_g=Decimal("500"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=food.id,
                    raw_text="carrot",
                    mass_g=Decimal("500"),
                )
            ],
        )
        session.add(
            TelegramChannelPost(
                recipe_version_id=version.id,
                channel_id="@family",
                message_id="123",
                synced_content_revision=0,
                payload={"text": "old"},
            )
        )
        await session.commit()
        member_id = member.id
        readonly_id = readonly.id
        family_id = version.recipe_family_id

    app = create_app(
        settings=Settings(
            secret_key="test-secret",
            database_url="sqlite+aiosqlite:///:memory:",
        ),
        session_factory=session_factory,
    )
    member_token = await _web_session(session_factory, member_id)
    readonly_token = await _web_session(session_factory, readonly_id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        updated = await client.post(
            f"/recipes/{family_id}/organization",
            data={
                "tags": " Weeknight, family favourite, WEEKnight ",
                "planning_labels": ["Dinner", "Quick"],
            },
            headers={"X-Requested-With": "recipe-organization"},
            cookies={"kbju_session": member_token},
        )
        assert updated.status_code == 200
        assert updated.json() == {
            "tags": ["family favourite", "Weeknight"],
            "planning_labels": ["Dinner", "Quick"],
        }

        catalogue = await client.get("/recipes", cookies={"kbju_session": member_token})
        assert catalogue.status_code == 200
        assert 'data-tags="family favourite|||weeknight"' in catalogue.text
        assert 'data-planning-labels="dinner|||quick"' in catalogue.text
        assert 'data-tag-filter-value="weeknight"' in catalogue.text
        assert 'data-planning-filter-value="dinner"' in catalogue.text
        assert "family favourite" in catalogue.text

        readonly_page = await client.get(
            f"/recipes/{family_id}", cookies={"kbju_session": readonly_token}
        )
        assert "Weeknight" in readonly_page.text
        assert "Dinner" in readonly_page.text
        assert "data-recipe-organization-trigger" not in readonly_page.text
        denied = await client.post(
            f"/recipes/{family_id}/organization",
            data={"tags": "private"},
            headers={"X-Requested-With": "recipe-organization"},
            cookies={"kbju_session": readonly_token},
        )
        assert denied.status_code == 403

        invalid = await client.post(
            f"/recipes/{family_id}/organization",
            data={"tags": ",".join(f"tag {index}" for index in range(9))},
            headers={"X-Requested-With": "recipe-organization"},
            cookies={"kbju_session": member_token},
        )
        assert invalid.status_code == 400
        assert "no more than 8" in invalid.json()["detail"]

    async with session_factory() as session:
        family = (
            await session.execute(
                select(RecipeFamily)
                .where(RecipeFamily.id == family_id)
                .options(
                    selectinload(RecipeFamily.tags),
                    selectinload(RecipeFamily.planning_labels),
                )
            )
        ).scalar_one()
        assert family.tag_names == ["family favourite", "Weeknight"]
        assert family.planning_label_names == ["Dinner", "Quick"]
        outbox = (await session.execute(select(TelegramOutbox))).scalar_one()
        assert f"channel:{version.id}:organization:" in outbox.dedupe_key
        assert outbox.payload["version_id"] == str(version.id)

    await engine.dispose()

from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.foods import FoodItem
from app.models.recipes import RecipeFamily, RecipeVersion
from app.models.users import User, UserRole
from app.schemas.llm import FoodClassificationResult
from app.services.auth_service import AuthService, AuthSettings
from app.services.fatsecret_food_import import FatSecretFoodImportService


async def _create_web_session(session_factory, auth: AuthService, user_id) -> str:
    async with session_factory() as session:
        token = await auth.create_web_session(session, user_id=user_id)
        await session.commit()
        return token


class FakeFatSecretLookupClient:
    async def autocomplete_foods(self, expression, **kwargs):
        assert expression == "porr"
        assert kwargs["region"] == "US"
        return ["porridge oats"]

    async def search_foods(self, expression, **kwargs):
        assert expression == "porridge oats"
        return [
            {
                "food_id": "789",
                "food_name": "Porridge Oats",
                "brand_name": "Acme",
                "food_type": "Brand",
                "food_sub_categories": {"food_sub_category": "Breakfast Cereals"},
                "servings": {
                    "serving": {
                        "serving_id": "serving-40",
                        "serving_description": "40 g serving",
                        "metric_serving_amount": "40",
                        "metric_serving_unit": "g",
                        "is_default": "1",
                        "calories": "152",
                        "protein": "5.2",
                        "fat": "2.8",
                        "carbohydrate": "27.2",
                    }
                },
            }
        ]


class FakeGemini:
    async def classify_food(self, **kwargs):
        return FoodClassificationResult(category="Grains & Starches", emoji="🌾")


@pytest.mark.asyncio
async def test_lookup_permissions_and_create_edit_import_transaction():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        member = User(
            telegram_user_id=101,
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=102,
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        session.add_all([member, readonly])
        await session.commit()
        await session.refresh(member)
        await session.refresh(readonly)

    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        fatsecret_consumer_key="key",
        fatsecret_consumer_secret="secret",
    )
    app = create_app(settings=settings, session_factory=session_factory)
    app.state.fatsecret_client = FakeFatSecretLookupClient()
    app.state.fatsecret_food_import_service = FatSecretFoodImportService(
        settings, gemini=FakeGemini()
    )
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={101, 102})
    )
    member_token = await _create_web_session(session_factory, auth, member.id)
    readonly_token = await _create_web_session(session_factory, auth, readonly.id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        anonymous = await client.get("/api/foods/fatsecret/autocomplete?query=porr")
        denied = await client.get(
            "/api/foods/fatsecret/autocomplete?query=porr",
            cookies={"kbju_session": readonly_token},
        )
        autocomplete = await client.get(
            "/api/foods/fatsecret/autocomplete?query=porr",
            cookies={"kbju_session": member_token},
        )
        search = await client.get(
            "/api/foods/fatsecret/search?expression=porridge%20oats",
            cookies={"kbju_session": member_token},
        )
        candidate = search.json()["candidates"][0]
        created = await client.post(
            "/recipes",
            data={
                "title": "Breakfast",
                "final_weight_g": "100",
                "food_item_ids": [""],
                "raw_texts": [candidate["name"]],
                "masses_g": ["100"],
                "ingredient_sources": ["fatsecret"],
                "fatsecret_candidate_tokens": [candidate["candidate_token"]],
                "category": "Other",
            },
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )

    assert anonymous.status_code == 303
    assert denied.status_code == 403
    assert autocomplete.json() == {"suggestions": ["porridge oats"], "region": "US"}
    assert search.status_code == 200
    assert candidate["name"] == "Acme — Porridge Oats"
    assert candidate["kcal_per_100g"] == 380.0
    assert created.status_code == 303

    async with session_factory() as session:
        food = (await session.execute(select(FoodItem))).scalar_one()
        family = (await session.execute(select(RecipeFamily))).scalar_one()
        version = (await session.execute(select(RecipeVersion))).scalar_one()
        assert food.kcal_per_100g == Decimal("380.0000")
        assert food.category == "Grains & Starches"
        assert family.title == "Breakfast"
        version_id = version.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        updated = await client.post(
            f"/versions/{version_id}/save",
            data={
                "final_weight_g": "120",
                "cooking_instructions": "Cook gently",
                "food_item_ids": [""],
                "raw_texts": [candidate["name"]],
                "masses_g": ["120"],
                "ingredient_sources": ["fatsecret"],
                "fatsecret_candidate_tokens": [candidate["candidate_token"]],
                "save_action": "save_new",
            },
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )

    assert updated.status_code == 303
    async with session_factory() as session:
        assert len((await session.execute(select(FoodItem))).scalars().all()) == 1
        versions = (await session.execute(select(RecipeVersion))).scalars().all()
        assert len(versions) == 2

    await engine.dispose()

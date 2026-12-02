import json
import re
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.foods import FoodAlias, FoodItem, FoodSource, FoodState
from app.models.recipes import (
    RecipeFamily,
    RecipeFamilyPlanningLabel,
    RecipeIngredient,
    RecipeTag,
    RecipeVersion,
    RecipeVersionStatus,
)
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings
from app.services.household_export import HouseholdExportService, household_export_filename


async def _create_web_session(session_factory, user_id) -> str:
    async with session_factory() as session:
        token = await AuthService(
            AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids=set())
        ).create_web_session(session, user_id=user_id)
        await session.commit()
        return token


@pytest.mark.asyncio
async def test_household_export_is_deterministic_and_excludes_identity_data():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        admin = User(
            telegram_user_id=123456,
            username="private-admin-name",
            display_name="Private Admin",
            role=UserRole.ADMIN,
            is_active=True,
        )
        food = FoodItem(
            canonical_name="Гречка",
            language="ru",
            category="Grains & Starches",
            emoji="🍚",
            state=FoodState.COOKED,
            kcal_per_100g=Decimal("110.5000"),
            protein_per_100g=Decimal("4.2000"),
            fat_per_100g=Decimal("1.1000"),
            carbs_per_100g=Decimal("21.3000"),
            fiber_per_100g=Decimal("2.7000"),
            source=FoodSource.MANUAL,
            confidence=Decimal("1.000"),
        )
        food.aliases.append(
            FoodAlias(alias="buckwheat", language="en", is_default=True)
        )
        family = RecipeFamily(title="Каша", category="Pasta & grains")
        family.tags.extend(
            [
                RecipeTag(name="Family favourite", normalized_name="family favourite"),
                RecipeTag(name="Weeknight", normalized_name="weeknight"),
            ]
        )
        family.planning_labels.extend(
            [
                RecipeFamilyPlanningLabel(label="Dinner"),
                RecipeFamilyPlanningLabel(label="Quick"),
            ]
        )
        version = RecipeVersion(
            family=family,
            version_number=1,
            title="Каша",
            final_weight_g=Decimal("250"),
            comment="Serve warm.",
            total_kcal=Decimal("276.25"),
            total_protein_g=Decimal("10.5"),
            total_fat_g=Decimal("2.75"),
            total_carbs_g=Decimal("53.25"),
            total_fiber_g=Decimal("6.75"),
            kcal_per_100g=Decimal("110.5"),
            protein_per_100g=Decimal("4.2"),
            fat_per_100g=Decimal("1.1"),
            carbs_per_100g=Decimal("21.3"),
            fiber_per_100g=Decimal("2.7"),
            status=RecipeVersionStatus.CONFIRMED,
        )
        version.ingredients.append(
            RecipeIngredient(
                food_item=food,
                raw_text="гречка",
                resolved_name="Гречка",
                mass_g=Decimal("250"),
                kcal_contribution=Decimal("276.25"),
                protein_contribution_g=Decimal("10.5"),
                fat_contribution_g=Decimal("2.75"),
                carbs_contribution_g=Decimal("53.25"),
                fiber_contribution_g=Decimal("6.75"),
                sort_order=0,
            )
        )
        session.add_all([admin, family])
        await session.commit()
        await session.refresh(admin)
        admin_id = admin.id

    generated_at = datetime(2026, 7, 20, 12, 34, 56, tzinfo=UTC)
    async with session_factory() as session:
        payload = await HouseholdExportService().build(session, generated_at=generated_at)

    encoded = json.dumps(payload, ensure_ascii=False)
    assert payload["schema_version"] == 1
    assert payload["generated_at"] == "2026-07-20T12:34:56Z"
    assert payload["counts"] == {
        "foods": 1,
        "recipe_families": 1,
        "recipe_versions": 1,
    }
    assert payload["foods"][0]["canonical_name"] == "Гречка"
    assert payload["foods"][0]["superseded_by_food_item_id"] is None
    assert payload["foods"][0]["nutrition_per_100g"]["kcal"] == "110.5000"
    assert payload["foods"][0]["aliases"][0]["alias"] == "buckwheat"
    assert payload["recipe_families"][0]["tags"] == ["Family favourite", "Weeknight"]
    assert payload["recipe_families"][0]["planning_labels"] == ["Dinner", "Quick"]
    assert payload["recipe_families"][0]["versions"][0]["ingredients"][0][
        "food_item_id"
    ] == str(payload["foods"][0]["id"])
    assert household_export_filename(generated_at) == "family-kbju-household-20260720-123456.json"
    assert "Private Admin" not in encoded
    assert "private-admin-name" not in encoded
    assert "123456" not in encoded

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    admin_token = await _create_web_session(session_factory, admin_id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        page = await client.get(
            "/admin/integrations", cookies={"kbju_session": admin_token}
        )
        downloaded = await client.get(
            "/admin/export/household.json", cookies={"kbju_session": admin_token}
        )

    assert page.status_code == 200
    assert 'href="/admin/export/household.json"' in page.text
    assert downloaded.status_code == 200
    assert downloaded.headers["content-type"] == "application/json"
    assert downloaded.headers["cache-control"] == "no-store"
    assert re.fullmatch(
        r'attachment; filename="family-kbju-household-\d{8}-\d{6}\.json"',
        downloaded.headers["content-disposition"],
    )
    assert downloaded.json()["foods"][0]["canonical_name"] == "Гречка"
    await engine.dispose()


@pytest.mark.asyncio
async def test_household_export_requires_admin_role():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=42,
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        session.add(member)
        await session.commit()
        await session.refresh(member)
        member_id = member.id

    app = create_app(
        settings=Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:"),
        session_factory=session_factory,
    )
    member_token = await _create_web_session(session_factory, member_id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        anonymous = await client.get("/admin/export/household.json", follow_redirects=False)
        denied = await client.get(
            "/admin/export/household.json",
            cookies={"kbju_session": member_token},
        )

    assert anonymous.status_code == 303
    assert anonymous.headers["location"] == (
        "/login?next=%2Fadmin%2Fexport%2Fhousehold.json"
    )
    assert denied.status_code == 403
    await engine.dispose()

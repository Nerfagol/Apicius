import uuid
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.recipes import RecipeFamily, RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings
from app.services.recipe_comparison import RecipeComparisonService
from app.services.recipe_service import RecipeIngredientInput, RecipeService


def _version(
    family_id: uuid.UUID,
    number: int,
    *,
    final_weight: str,
    kcal: str,
    ingredients: list[RecipeIngredient],
) -> RecipeVersion:
    return RecipeVersion(
        id=uuid.uuid4(),
        recipe_family_id=family_id,
        version_number=number,
        title="Soup",
        final_weight_g=Decimal(final_weight),
        total_kcal=Decimal("400"),
        total_protein_g=Decimal("20"),
        total_fat_g=Decimal("10"),
        total_carbs_g=Decimal("50"),
        total_fiber_g=Decimal("8"),
        kcal_per_100g=Decimal(kcal),
        protein_per_100g=Decimal("4"),
        fat_per_100g=Decimal("2"),
        carbs_per_100g=Decimal("10"),
        fiber_per_100g=Decimal("1.6"),
        status=RecipeVersionStatus.CONFIRMED,
        ingredients=ingredients,
    )


def test_recipe_comparison_calculates_metric_and_ingredient_deltas():
    family_id = uuid.uuid4()
    carrot_id = uuid.uuid4()
    left = _version(
        family_id,
        1,
        final_weight="500",
        kcal="80",
        ingredients=[
            RecipeIngredient(
                food_item_id=carrot_id,
                raw_text="carrot",
                resolved_name="Carrot",
                mass_g=Decimal("100"),
                sort_order=0,
            ),
            RecipeIngredient(raw_text="Water", mass_g=Decimal("300"), sort_order=1),
        ],
    )
    right = _version(
        family_id,
        2,
        final_weight="450",
        kcal="90",
        ingredients=[
            RecipeIngredient(
                food_item_id=carrot_id,
                raw_text="carrot",
                resolved_name="Carrot",
                mass_g=Decimal("150"),
                sort_order=0,
            ),
            RecipeIngredient(raw_text="Salt", mass_g=Decimal("5"), sort_order=1),
        ],
    )

    comparison = RecipeComparisonService().compare(left, right)

    assert comparison.metrics[0].delta == Decimal("-50")
    assert comparison.metrics[1].delta == Decimal("10")
    by_name = {row.name: row for row in comparison.ingredients}
    assert by_name["Carrot"].change == "increased"
    assert by_name["Carrot"].delta_g == Decimal("50")
    assert by_name["Salt"].change == "added"
    assert by_name["Water"].change == "removed"


async def _web_session(session_factory, auth: AuthService, user_id: uuid.UUID) -> str:
    async with session_factory() as session:
        token = await auth.create_web_session(session, user_id=user_id)
        await session.commit()
        return token


@pytest.mark.asyncio
async def test_recipe_archive_filters_permissions_and_version_comparison():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=501,
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=502,
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        carrot = FoodItem(
            canonical_name="Carrot",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("40"),
            protein_per_100g=Decimal("1"),
            fat_per_100g=Decimal("0.2"),
            carbs_per_100g=Decimal("9"),
            fiber_per_100g=Decimal("3"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        session.add_all([member, readonly, carrot])
        await session.flush()
        service = RecipeService()
        first = await service.create_family_with_draft_version(
            session,
            title="Carrot soup",
            final_weight_g=Decimal("500"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=carrot.id,
                    raw_text="carrot",
                    mass_g=Decimal("100"),
                )
            ],
            comment="Blend",
            created_by=member.id,
        )
        await service.confirm_version(session, first.id)
        second = await service.save_as_new_version(
            session,
            first.id,
            final_weight_g=Decimal("450"),
            cooking_instructions="Roast, then blend",
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=carrot.id,
                    raw_text="carrot",
                    mass_g=Decimal("150"),
                )
            ],
        )
        await session.commit()
        family_id = first.recipe_family_id
        first_id = first.id
        second_id = second.id
        member_id = member.id
        readonly_id = readonly.id

    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={501, 502})
    )
    member_token = await _web_session(session_factory, auth, member_id)
    readonly_token = await _web_session(session_factory, auth, readonly_id)
    app = create_app(
        settings=Settings(
            secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:"
        ),
        session_factory=session_factory,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        history = await client.get(
            f"/recipes/{family_id}", cookies={"kbju_session": readonly_token}
        )
        assert history.status_code == 200
        assert 'data-version-comparison' not in history.text
        assert "Compare versions" in history.text
        assert f"from_version={first_id}" in history.text
        assert f"to_version={second_id}" in history.text

        comparison = await client.get(
            f"/recipes/{family_id}?from_version={first_id}&to_version={second_id}",
            cookies={"kbju_session": readonly_token},
        )
        assert comparison.status_code == 200
        assert 'data-version-comparison' in comparison.text
        assert comparison.text.index("Version history") < comparison.text.index(
            'data-version-comparison'
        )
        assert 'name="from_version"' in comparison.text
        assert "Ingredient changes" in comparison.text
        assert "increased · +50.0 g" in comparison.text
        assert 'data-recipe-archive-trigger' not in comparison.text

        denied = await client.post(
            f"/recipes/{family_id}/archive",
            cookies={"kbju_session": readonly_token},
            follow_redirects=False,
        )
        assert denied.status_code == 403

        archived = await client.post(
            f"/recipes/{family_id}/archive",
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        assert archived.status_code == 303
        assert archived.headers["location"] == "/recipes?view=archived"

        active_catalog = await client.get(
            "/recipes", cookies={"kbju_session": member_token}
        )
        archived_catalog = await client.get(
            "/recipes?view=archived", cookies={"kbju_session": member_token}
        )
        assert "Carrot soup" not in active_catalog.text
        assert "Carrot soup" in archived_catalog.text
        assert f'action="/recipes/{family_id}/restore"' in archived_catalog.text

        restored = await client.post(
            f"/recipes/{family_id}/restore",
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        assert restored.status_code == 303
        assert restored.headers["location"] == "/recipes"

    async with session_factory() as session:
        family = await session.scalar(select(RecipeFamily).where(RecipeFamily.id == family_id))
        assert family is not None
        assert family.is_archived is False

    await engine.dispose()

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.config import Settings
from app.integrations.fatsecret.client import (
    FatSecretClientError,
    FatSecretDiaryEntryDetails,
    FatSecretFoodDetails,
    FatSecretProfileAuth,
)
from app.models.integrations import (
    FatSecretDiaryEntry,
    FatSecretDiaryEntryStatus,
    FatSecretExport,
    FatSecretExportStatus,
    FatSecretUserFoodExport,
)
from app.services.fatsecret_diary import FatSecretDiaryService, fatsecret_date_int
from app.services.recipe_service import RecipeIngredientInput, RecipeService


class FakeFatSecretDiaryClient:
    def __init__(
        self,
        *,
        food_id: str = "user-food-id",
        serving_id: str = "100",
        diary_errors: list[Exception] | None = None,
    ) -> None:
        self.food_id = food_id
        self.serving_id = serving_id
        self.diary_errors = diary_errors or []
        self.create_food_calls = []
        self.get_food_details_calls = []
        self.create_diary_entry_calls = []

    async def create_food(self, payload, *, profile_auth):
        self.create_food_calls.append({"payload": payload, "profile_auth": profile_auth})
        return self.food_id

    async def get_food_details(self, food_id, *, profile_auth):
        self.get_food_details_calls.append({"food_id": food_id, "profile_auth": profile_auth})
        return FatSecretFoodDetails(
            food_id=food_id,
            food_name="Chicken v1",
            serving_id=self.serving_id,
            serving_url="https://foods.fatsecret.com/food/chicken?portionid=100",
        )

    async def create_diary_entry(self, **kwargs):
        self.create_diary_entry_calls.append(kwargs)
        if self.diary_errors:
            raise self.diary_errors.pop(0)
        return FatSecretDiaryEntryDetails(
            food_entry_id="entry-1",
            food_id=kwargs["food_id"],
            serving_id=kwargs["serving_id"],
            food_entry_name=kwargs["food_entry_name"],
            meal=kwargs["meal"],
            date_int=fatsecret_date_int(kwargs["entry_date"]),
        )


def _settings(**overrides) -> Settings:
    values = {
        "secret_key": "test-secret",
        "database_url": "sqlite+aiosqlite:///:memory:",
        "app_timezone": "Europe/London",
        "fatsecret_consumer_key": "consumer-key",
        "fatsecret_consumer_secret": "consumer-secret",
        "fatsecret_brand_name": "Family Kitchen",
        "fatsecret_brand_type": "manufacturer",
        "fatsecret_region": "GB",
        "fatsecret_language": "en",
        "fatsecret_user_auths_json": (
            '{"111":{"auth_token":"user-token","auth_secret":"user-secret"}}'
        ),
    }
    values.update(overrides)
    return Settings(**values)


async def _confirmed_version(async_session, seed_food_item):
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0, fiber=0
    )
    version = await RecipeService().create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id,
                raw_text="chicken breast",
                mass_g=Decimal("500"),
            )
        ],
    )
    await RecipeService().confirm_version(async_session, version.id)
    return version


def test_fatsecret_date_int_uses_local_date():
    assert fatsecret_date_int(date(2026, 5, 1)) == 20574


@pytest.mark.asyncio
async def test_fatsecret_diary_requires_user_mapping(async_session, seed_food_item):
    version = await _confirmed_version(async_session, seed_food_item)
    service = FatSecretDiaryService(
        settings=_settings(fatsecret_user_auths_json=None),
        client=FakeFatSecretDiaryClient(),
        today_provider=lambda zone: date(2026, 5, 1),
    )

    with pytest.raises(
        FatSecretClientError,
        match="FatSecret is not configured for your Telegram account",
    ):
        await service.add_version_to_diary(
            async_session,
            version.id,
            telegram_user_id=111,
            meal="lunch",
        )


@pytest.mark.asyncio
async def test_fatsecret_diary_creates_user_food_and_audit_entry(
    async_session, seed_food_item
):
    version = await _confirmed_version(async_session, seed_food_item)
    client = FakeFatSecretDiaryClient(food_id="user-food-id", serving_id="100")
    service = FatSecretDiaryService(
        settings=_settings(),
        client=client,
        today_provider=lambda zone: date(2026, 5, 1),
    )

    result = await service.add_version_to_diary(
        async_session,
        version.id,
        telegram_user_id=111,
        meal="lunch",
    )

    assert result.food_entry_id == "entry-1"
    assert result.meal == "lunch"
    assert result.date_int == 20574
    assert client.create_food_calls[0]["profile_auth"] == FatSecretProfileAuth(
        token="user-token", secret="user-secret"
    )
    assert client.create_diary_entry_calls[0]["food_id"] == "user-food-id"
    assert client.create_diary_entry_calls[0]["serving_id"] == "100"
    assert client.create_diary_entry_calls[0]["meal"] == "lunch"
    assert client.create_diary_entry_calls[0]["entry_date"] == date(2026, 5, 1)

    user_export = (await async_session.execute(select(FatSecretUserFoodExport))).scalar_one()
    assert user_export.recipe_version_id == version.id
    assert user_export.telegram_user_id == 111
    assert user_export.fatsecret_food_id == "user-food-id"
    assert user_export.serving_id == "100"
    assert user_export.status == FatSecretExportStatus.SUCCESS

    diary_entry = (await async_session.execute(select(FatSecretDiaryEntry))).scalar_one()
    assert diary_entry.telegram_user_id == 111
    assert diary_entry.recipe_version_id == version.id
    assert diary_entry.fatsecret_food_id == "user-food-id"
    assert diary_entry.serving_id == "100"
    assert diary_entry.fatsecret_food_entry_id == "entry-1"
    assert diary_entry.meal == "lunch"
    assert diary_entry.date_int == 20574
    assert diary_entry.amount_g == Decimal("100.00")
    assert diary_entry.status == FatSecretDiaryEntryStatus.SUCCESS


@pytest.mark.asyncio
async def test_fatsecret_diary_creates_a_user_food_for_the_current_revision(
    async_session, seed_food_item
):
    version = await _confirmed_version(async_session, seed_food_item)
    client = FakeFatSecretDiaryClient(food_id="user-food-id", serving_id="100")
    diary = FatSecretDiaryService(
        settings=_settings(),
        client=client,
        today_provider=lambda zone: date(2026, 5, 1),
    )
    await diary.add_version_to_diary(
        async_session, version.id, telegram_user_id=111, meal="lunch"
    )
    await RecipeService().update_current_version(
        async_session,
        version.id,
        final_weight_g=Decimal("450"),
        cooking_instructions=None,
        ingredients=[
            RecipeIngredientInput(
                food_item_id=version.ingredients[0].food_item_id,
                raw_text="chicken breast",
                mass_g=Decimal("500"),
            )
        ],
    )

    await diary.add_version_to_diary(
        async_session, version.id, telegram_user_id=111, meal="dinner"
    )

    exports = (
        (
            await async_session.execute(
                select(FatSecretUserFoodExport).order_by(
                    FatSecretUserFoodExport.content_revision
                )
            )
        )
        .scalars()
        .all()
    )
    assert [export.content_revision for export in exports] == [0, 1]
    assert [call["payload"]["food_name"] for call in client.create_food_calls] == [
        "Chicken v1",
        "Chicken v1.1",
    ]


@pytest.mark.asyncio
async def test_fatsecret_diary_retries_global_export_with_user_owned_food(
    async_session, seed_food_item
):
    version = await _confirmed_version(async_session, seed_food_item)
    async_session.add(
        FatSecretExport(
            recipe_version_id=version.id,
            status=FatSecretExportStatus.SUCCESS,
            fatsecret_food_id="global-food-id",
            request_payload={"food_name": "Chicken v1"},
            response_payload={
                "food_id": "global-food-id",
                "food_name": "Chicken v1",
                "serving_id": "200",
            },
        )
    )
    await async_session.flush()
    client = FakeFatSecretDiaryClient(
        food_id="user-food-id",
        serving_id="100",
        diary_errors=[FatSecretClientError("FatSecret error 106: Invalid ID")],
    )
    service = FatSecretDiaryService(
        settings=_settings(),
        client=client,
        today_provider=lambda zone: date(2026, 5, 1),
    )

    result = await service.add_version_to_diary(
        async_session,
        version.id,
        telegram_user_id=111,
        meal="dinner",
    )

    assert result.food_entry_id == "entry-1"
    assert [call["food_id"] for call in client.create_diary_entry_calls] == [
        "global-food-id",
        "user-food-id",
    ]
    assert len(client.create_food_calls) == 1
    user_export = (await async_session.execute(select(FatSecretUserFoodExport))).scalar_one()
    assert user_export.fatsecret_food_id == "user-food-id"

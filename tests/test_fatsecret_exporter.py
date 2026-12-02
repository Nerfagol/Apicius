from decimal import Decimal

import pytest
from sqlalchemy import select

from app.config import Settings
from app.integrations.fatsecret.client import (
    FatSecretClientError,
    FatSecretFoodDetails,
    FatSecretProfileAuth,
)
from app.models.integrations import AppSetting, FatSecretExport, FatSecretExportStatus
from app.models.recipes import RecipeVersionStatus
from app.services.fatsecret_exporter import FatSecretExporter
from app.services.recipe_service import RecipeIngredientInput, RecipeService


class FakeFatSecretClient:
    def __init__(
        self,
        *,
        food_id="fatsecret-food-id",
        details: FatSecretFoodDetails | None = None,
        fail=False,
        detail_fail=False,
        profile_auth_fail=False,
        create_food_errors: list[Exception] | None = None,
    ):
        self.food_id = food_id
        self.details = details or FatSecretFoodDetails(
            food_id=food_id,
            food_name="Chicken v1",
            food_url="https://foods.fatsecret.com/food/chicken",
            serving_id="serving-100g",
            serving_url="https://foods.fatsecret.com/food/chicken?portionid=100",
        )
        self.fail = fail
        self.detail_fail = detail_fail
        self.profile_auth_fail = profile_auth_fail
        self.create_food_errors = create_food_errors or []
        self.profile_auth_calls = 0
        self.get_or_create_profile_auth_calls = 0
        self.create_food_calls = []
        self.get_food_details_calls = []

    async def get_profile_auth(self):
        self.profile_auth_calls += 1
        return FatSecretProfileAuth(token="profile-token", secret="profile-secret")

    async def get_or_create_profile_auth(self):
        self.get_or_create_profile_auth_calls += 1
        if self.profile_auth_fail:
            raise FatSecretClientError("FatSecret profile auth failed")
        return FatSecretProfileAuth(token="created-token", secret="created-secret")

    async def create_food(self, payload, *, profile_auth):
        self.create_food_calls.append({"payload": payload, "profile_auth": profile_auth})
        if self.create_food_errors:
            raise self.create_food_errors.pop(0)
        if self.fail:
            raise FatSecretClientError("FatSecret rejected export")
        return self.food_id

    async def get_food_details(self, food_id, *, profile_auth):
        self.get_food_details_calls.append({"food_id": food_id, "profile_auth": profile_auth})
        if self.detail_fail:
            raise FatSecretClientError("FatSecret detail lookup failed")
        return self.details


def _settings(**overrides) -> Settings:
    values = {
        "secret_key": "test-secret",
        "database_url": "sqlite+aiosqlite:///:memory:",
        "fatsecret_consumer_key": "consumer-key",
        "fatsecret_consumer_secret": "consumer-secret",
        "fatsecret_profile_auth_token": None,
        "fatsecret_profile_auth_secret": None,
        "fatsecret_brand_name": "Family Kitchen",
        "fatsecret_brand_type": "manufacturer",
        "fatsecret_region": "GB",
        "fatsecret_language": "en",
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


@pytest.mark.asyncio
async def test_fatsecret_exporter_exports_confirmed_recipe_and_is_idempotent(
    async_session, seed_food_item
):
    version = await _confirmed_version(async_session, seed_food_item)
    client = FakeFatSecretClient(food_id="123456")
    exporter = FatSecretExporter(settings=_settings(), client=client)

    first = await exporter.export_version(async_session, version.id)
    second = await exporter.export_version(async_session, version.id)

    assert first.fatsecret_food_id == "123456"
    assert first.already_exported is False
    assert second.fatsecret_food_id == "123456"
    assert second.already_exported is True
    assert first.food_url == "https://foods.fatsecret.com/food/chicken"
    assert first.serving_url == "https://foods.fatsecret.com/food/chicken?portionid=100"
    assert first.diary_url == "https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=123456"
    assert first.region == "GB"
    assert client.get_or_create_profile_auth_calls == 1
    assert len(client.create_food_calls) == 1
    assert len(client.get_food_details_calls) == 1
    payload = client.create_food_calls[0]["payload"]
    assert payload["food_name"] == "Chicken v1"
    assert payload["brand_name"] == "Family Kitchen"
    assert payload["brand_type"] == "manufacturer"
    assert payload["serving_size"] == "100 g"
    assert payload["serving_amount"] == "100"
    assert payload["serving_amount_unit"] == "g"
    assert payload["calories"] == "120"
    assert payload["fat"] == "2.6"
    assert payload["carbohydrate"] == "0"
    assert payload["protein"] == "23"
    assert payload["fiber"] == "0"

    exports = (await async_session.execute(select(FatSecretExport))).scalars().all()
    assert len(exports) == 1
    assert exports[0].status == FatSecretExportStatus.SUCCESS
    assert exports[0].fatsecret_food_id == "123456"
    assert exports[0].response_payload == {
        "food_id": "123456",
        "food_name": "Chicken v1",
        "food_url": "https://foods.fatsecret.com/food/chicken",
        "diary_url": "https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=123456",
        "serving_id": "serving-100g",
        "serving_url": "https://foods.fatsecret.com/food/chicken?portionid=100",
        "region": "GB",
        "language": "en",
    }


@pytest.mark.asyncio
async def test_fatsecret_exporter_refreshes_missing_url_metadata_without_duplicate_export(
    async_session, seed_food_item
):
    version = await _confirmed_version(async_session, seed_food_item)
    async_session.add(
        FatSecretExport(
            recipe_version_id=version.id,
            status=FatSecretExportStatus.SUCCESS,
            fatsecret_food_id="123456",
            request_payload={"food_name": "Chicken v1"},
            response_payload={"food_id": "123456"},
        )
    )
    await async_session.flush()
    client = FakeFatSecretClient(food_id="999999")
    exporter = FatSecretExporter(settings=_settings(), client=client)

    result = await exporter.export_version(async_session, version.id)

    assert result.fatsecret_food_id == "123456"
    assert result.already_exported is True
    assert result.serving_url == "https://foods.fatsecret.com/food/chicken?portionid=100"
    assert client.create_food_calls == []
    assert len(client.get_food_details_calls) == 1
    export = (await async_session.execute(select(FatSecretExport))).scalar_one()
    assert export.response_payload["serving_url"] == (
        "https://foods.fatsecret.com/food/chicken?portionid=100"
    )


@pytest.mark.asyncio
async def test_fatsecret_exporter_returns_existing_export_when_detail_refresh_fails(
    async_session, seed_food_item
):
    version = await _confirmed_version(async_session, seed_food_item)
    async_session.add(
        FatSecretExport(
            recipe_version_id=version.id,
            status=FatSecretExportStatus.SUCCESS,
            fatsecret_food_id="123456",
            request_payload={"food_name": "Chicken v1"},
            response_payload={"food_id": "123456"},
        )
    )
    await async_session.flush()
    client = FakeFatSecretClient(profile_auth_fail=True)
    exporter = FatSecretExporter(settings=_settings(), client=client)

    result = await exporter.export_version(async_session, version.id)

    assert result.fatsecret_food_id == "123456"
    assert result.already_exported is True
    assert result.food_name == "Chicken v1"
    assert result.food_url is None
    assert result.diary_url == "https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=123456"
    assert client.create_food_calls == []


@pytest.mark.asyncio
async def test_fatsecret_exporter_prefers_cached_profile_auth_over_env(
    async_session, seed_food_item
):
    version = await _confirmed_version(async_session, seed_food_item)
    async_session.add(
        AppSetting(
            key="fatsecret_profile_auth",
            value={
                "auth_token": "cached-token",
                "auth_secret": "cached-secret",
                "profile_user_id": "family_kbju",
            },
        )
    )
    await async_session.flush()
    client = FakeFatSecretClient(food_id="123456")
    exporter = FatSecretExporter(
        settings=_settings(
            fatsecret_profile_auth_token="bad-env-token",
            fatsecret_profile_auth_secret="bad-env-secret",
        ),
        client=client,
    )

    await exporter.export_version(async_session, version.id)

    assert client.get_or_create_profile_auth_calls == 0
    assert client.create_food_calls[0]["profile_auth"] == FatSecretProfileAuth(
        token="cached-token", secret="cached-secret"
    )


@pytest.mark.asyncio
async def test_fatsecret_exporter_refreshes_profile_auth_and_retries_invalid_token(
    async_session, seed_food_item
):
    version = await _confirmed_version(async_session, seed_food_item)
    client = FakeFatSecretClient(
        food_id="123456",
        create_food_errors=[
            FatSecretClientError(
                "FatSecret error 9: Invalid access token: please check your oauth_token"
            )
        ],
    )
    exporter = FatSecretExporter(
        settings=_settings(
            fatsecret_profile_auth_token="bad-env-token",
            fatsecret_profile_auth_secret="bad-env-secret",
        ),
        client=client,
    )

    result = await exporter.export_version(async_session, version.id)

    assert result.fatsecret_food_id == "123456"
    assert len(client.create_food_calls) == 2
    assert client.create_food_calls[0]["profile_auth"] == FatSecretProfileAuth(
        token="bad-env-token", secret="bad-env-secret"
    )
    assert client.create_food_calls[1]["profile_auth"] == FatSecretProfileAuth(
        token="created-token", secret="created-secret"
    )
    setting = await async_session.get(AppSetting, "fatsecret_profile_auth")
    assert setting is not None
    assert setting.value["auth_token"] == "created-token"


@pytest.mark.asyncio
async def test_fatsecret_exporter_records_failure_and_retries(async_session, seed_food_item):
    version = await _confirmed_version(async_session, seed_food_item)
    failing_client = FakeFatSecretClient(fail=True)
    exporter = FatSecretExporter(settings=_settings(), client=failing_client)

    with pytest.raises(FatSecretClientError, match="FatSecret rejected export"):
        await exporter.export_version(async_session, version.id)

    export = (await async_session.execute(select(FatSecretExport))).scalar_one()
    assert export.status == FatSecretExportStatus.FAILED
    assert export.error_message == "FatSecret rejected export"

    successful_client = FakeFatSecretClient(food_id="retry-food-id")
    retry_exporter = FatSecretExporter(settings=_settings(), client=successful_client)
    result = await retry_exporter.export_version(async_session, version.id)

    assert result.fatsecret_food_id == "retry-food-id"
    assert result.already_exported is False
    exports = (await async_session.execute(select(FatSecretExport))).scalars().all()
    assert len(exports) == 1
    assert exports[0].status == FatSecretExportStatus.SUCCESS
    assert exports[0].fatsecret_food_id == "retry-food-id"


@pytest.mark.asyncio
async def test_fatsecret_exporter_rejects_draft_versions(async_session, seed_food_item):
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0
    )
    version = await RecipeService().create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
            )
        ],
    )

    assert version.status == RecipeVersionStatus.DRAFT
    with pytest.raises(ValueError, match="confirmed"):
        await FatSecretExporter(settings=_settings(), client=FakeFatSecretClient()).export_version(
            async_session, version.id
        )


@pytest.mark.asyncio
async def test_fatsecret_exporter_keeps_exports_for_each_content_revision(
    async_session, seed_food_item
):
    version = await _confirmed_version(async_session, seed_food_item)
    service = RecipeService()
    ingredient = RecipeIngredientInput(
        food_item_id=version.ingredients[0].food_item_id,
        raw_text="chicken breast",
        mass_g=Decimal("500"),
    )
    client = FakeFatSecretClient(food_id="123456")
    exporter = FatSecretExporter(settings=_settings(), client=client)
    await exporter.export_version(async_session, version.id)
    await service.update_current_version(
        async_session,
        version.id,
        final_weight_g=Decimal("450"),
        cooking_instructions=None,
        ingredients=[ingredient],
    )

    revised = await exporter.export_version(async_session, version.id)

    exports = (
        (
            await async_session.execute(
                select(FatSecretExport).order_by(FatSecretExport.content_revision)
            )
        )
        .scalars()
        .all()
    )
    assert revised.already_exported is False
    assert [export.content_revision for export in exports] == [0, 1]
    assert [call["payload"]["food_name"] for call in client.create_food_calls] == [
        "Chicken v1",
        "Chicken v1.1",
    ]

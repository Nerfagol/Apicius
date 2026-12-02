import pytest
from requests import Request

from app.config import Settings
from app.integrations.fatsecret.client import (
    FatSecretClient,
    FatSecretClientError,
    FatSecretDiaryEntryDetails,
    FatSecretFoodDetails,
    FatSecretProfileAuth,
)


class FakeSdkError(Exception):
    def __init__(self, code, message):
        super().__init__(f"FatSecret error {code}: {message}")
        self.code = code
        self.message = message


class FakeProfileResource:
    def __init__(self, sdk):
        self.sdk = sdk

    def get_auth_v1(self, user_id=None):
        self.sdk.calls.append(("profile_get_auth", user_id))
        if self.sdk.get_auth_error is not None:
            raise self.sdk.get_auth_error
        return self.sdk.profile_response

    def create_v1(self, user_id):
        self.sdk.calls.append(("profile_create", user_id))
        if self.sdk.create_error is not None:
            raise self.sdk.create_error
        return self.sdk.created_profile


class FakeProfileFoodsResource:
    def __init__(self, sdk):
        self.sdk = sdk

    def create_v2(self, **kwargs):
        self.sdk.calls.append(("food_create", kwargs))
        if self.sdk.food_create_error is not None:
            raise self.sdk.food_create_error
        return self.sdk.food_create_response


class FakeFoodsResource:
    def __init__(self, sdk):
        self.sdk = sdk

    def get_v1(self, food_id, **kwargs):
        self.sdk.calls.append(("food_get", food_id, kwargs))
        if self.sdk.food_get_error is not None:
            raise self.sdk.food_get_error
        return self.sdk.food_get_response

    def autocomplete_v2(self, expression, **kwargs):
        self.sdk.calls.append(("food_autocomplete", expression, kwargs))
        return self.sdk.autocomplete_response

    def search_v5(self, **kwargs):
        self.sdk.calls.append(("food_search", kwargs))
        return self.sdk.search_response


class FakeDiaryResource:
    def __init__(self, sdk):
        self.sdk = sdk

    def entry_create_v1(self, **kwargs):
        self.sdk.calls.append(("diary_entry_create", kwargs))
        if self.sdk.diary_entry_error is not None:
            raise self.sdk.diary_entry_error
        return self.sdk.diary_entry_response


class FakeSdk:
    def __init__(
        self,
        *,
        profile=None,
        created_profile=None,
        get_auth_error=None,
        create_error=None,
        food_create_response=None,
        food_create_error=None,
        food_get_response=None,
        food_get_error=None,
        autocomplete_response=None,
        search_response=None,
        raw_food_response=None,
        diary_entry_response=None,
        diary_entry_error=None,
    ):
        self.profile_response = profile
        self.created_profile = created_profile
        self.get_auth_error = get_auth_error
        self.create_error = create_error
        self.food_create_response = food_create_response or {"value": "123456"}
        self.food_create_error = food_create_error
        self.food_get_response = food_get_response
        self.food_get_error = food_get_error
        self.autocomplete_response = autocomplete_response or []
        self.search_response = search_response or []
        self.raw_food_response = raw_food_response
        self.diary_entry_response = diary_entry_response or [
            {
                "food_entry_id": "entry-1",
                "food_id": "123456",
                "serving_id": "100",
                "food_entry_name": "Chicken v1",
                "date_int": "20574",
                "meal": "lunch",
            }
        ]
        self.diary_entry_error = diary_entry_error
        self.calls = []
        self.profile = FakeProfileResource(self)
        self.profile_foods = FakeProfileFoodsResource(self)
        self.foods = FakeFoodsResource(self)
        self.diary = FakeDiaryResource(self)

    def _call(self, params, **kwargs):
        self.calls.append(("raw_call", params, kwargs))
        return self.raw_food_response

    def _unwrap(self, payload, *path, list_key=None):
        self.calls.append(("raw_unwrap", path, list_key))
        current = payload
        for key in path:
            current = current[key]
        if list_key is not None:
            current = current[list_key]
            if not isinstance(current, list):
                return [current]
        return current


class FakeProfile:
    def __init__(self, auth_token="profile-token", auth_secret="profile-secret"):
        self.auth_token = auth_token
        self.auth_secret = auth_secret


def _settings(**overrides) -> Settings:
    values = {
        "secret_key": "test-secret",
        "database_url": "sqlite+aiosqlite:///:memory:",
        "fatsecret_consumer_key": "consumer-key",
        "fatsecret_consumer_secret": "consumer-secret",
        "fatsecret_profile_user_id": "family_kbju",
    }
    values.update(overrides)
    return Settings(**values)


def test_settings_parses_per_telegram_user_fatsecret_auths():
    settings = _settings(
        fatsecret_user_auths_json=(
            '{"123456789":{"auth_token":"husband-token","auth_secret":"husband-secret"},'
            '"987654321":{"auth_token":"wife-token","auth_secret":"wife-secret"}}'
        )
    )

    auths = settings.fatsecret_user_auths

    assert auths[123456789].auth_token == "husband-token"
    assert auths[123456789].auth_secret == "husband-secret"
    assert auths[987654321].auth_token == "wife-token"
    assert auths[987654321].auth_secret == "wife-secret"


@pytest.mark.asyncio
async def test_food_lookup_uses_autocomplete_v2_and_search_v5():
    sdk = FakeSdk(
        autocomplete_response=[{"suggestion": "chicken breast"}, "chicken thigh"],
        search_response=[{"food_id": "1641"}],
    )
    client = FatSecretClient(settings=_settings(), sdk_factory=lambda **kwargs: sdk)

    suggestions = await client.autocomplete_foods("chic", region="US")
    foods = await client.search_foods("chicken breast", region="US", language="en")

    assert suggestions == ["chicken breast", "chicken thigh"]
    assert foods == [{"food_id": "1641"}]
    assert sdk.calls[0] == (
        "food_autocomplete",
        "chic",
        {"max_results": 5, "region": "US"},
    )
    assert sdk.calls[1][0] == "food_search"
    assert sdk.calls[1][1]["flag_default_serving"] is True


def test_lookup_oauth1_session_does_not_sign_with_authorization_callback():
    client = FatSecretClient(settings=_settings())

    sdk = client._lookup_sdk()
    prepared = sdk.session.prepare_request(
        Request(
            "GET",
            sdk.api_url,
            params={
                "method": "foods.autocomplete.v2",
                "expression": "chic",
                "format": "json",
            },
        )
    )

    assert "oauth_callback" not in prepared.url
    assert "oauth_signature=" in prepared.url


@pytest.mark.asyncio
async def test_lookup_prefers_oauth2_premier_credentials():
    captured = []
    sdk = FakeSdk(autocomplete_response=["chicken"])

    def factory(**kwargs):
        captured.append(kwargs)
        return sdk

    client = FatSecretClient(
        settings=_settings(
            fatsecret_client_id="oauth2-client",
            fatsecret_client_secret="oauth2-secret",
        ),
        sdk_factory=factory,
    )

    assert await client.autocomplete_foods("chic") == ["chicken"]
    assert captured[0]["auth"] == "oauth2"
    assert captured[0]["scopes"] == ["premier"]
    assert captured[0]["consumer_key"] == "oauth2-client"


@pytest.mark.asyncio
async def test_fatsecret_client_get_profile_auth_uses_sdk_profile_get_auth():
    sdk = FakeSdk(profile=FakeProfile())
    client = FatSecretClient(settings=_settings(), sdk_factory=lambda **kwargs: sdk)

    auth = await client.get_profile_auth()

    assert auth == FatSecretProfileAuth(token="profile-token", secret="profile-secret")
    assert sdk.calls == [("profile_get_auth", "family_kbju")]


@pytest.mark.asyncio
async def test_fatsecret_client_creates_profile_when_get_auth_user_id_is_invalid():
    sdk = FakeSdk(
        created_profile=FakeProfile("created-token", "created-secret"),
        get_auth_error=FakeSdkError(106, "Invalid ID"),
    )
    client = FatSecretClient(settings=_settings(), sdk_factory=lambda **kwargs: sdk)

    auth = await client.get_or_create_profile_auth()

    assert auth == FatSecretProfileAuth(token="created-token", secret="created-secret")
    assert sdk.calls == [
        ("profile_get_auth", "family_kbju"),
        ("profile_create", "family_kbju"),
    ]


@pytest.mark.asyncio
async def test_fatsecret_client_create_food_parses_food_id():
    created_sdks = []

    def sdk_factory(**kwargs):
        sdk = FakeSdk(food_create_response={"value": "123456"})
        created_sdks.append((kwargs, sdk))
        return sdk

    client = FatSecretClient(settings=_settings(), sdk_factory=sdk_factory)

    food_id = await client.create_food(
        {
            "food_name": "Chicken v1",
            "brand_name": "Family Kitchen",
            "brand_type": "manufacturer",
            "serving_size": "100 g",
            "serving_amount": "100",
            "serving_amount_unit": "g",
            "calories": "120",
            "fat": "2.6",
            "carbohydrate": "0",
            "protein": "23",
            "format": "json",
        },
        profile_auth=FatSecretProfileAuth(token="profile-token", secret="profile-secret"),
    )

    assert food_id == "123456"
    sdk_kwargs, sdk = created_sdks[0]
    assert sdk_kwargs["session_token"] == ("profile-token", "profile-secret")
    assert sdk.calls[0][0] == "food_create"
    assert sdk.calls[0][1]["food_name"] == "Chicken v1"
    assert sdk.calls[0][1]["calories"] == 120.0


@pytest.mark.asyncio
async def test_fatsecret_client_get_food_details_prefers_100g_serving():
    created_sdks = []

    def sdk_factory(**kwargs):
        sdk = FakeSdk(
            food_get_response={
                "food_id": "123456",
                "food_name": "Chicken v1",
                "food_url": "https://foods.fatsecret.com/food/chicken",
                "servings": {
                    "serving": [
                        {
                            "serving_id": "serving-default",
                            "serving_url": "https://foods.fatsecret.com/food/chicken?portionid=1",
                            "serving_description": "1 serving",
                            "is_default": "1",
                        },
                        {
                            "serving_id": "serving-100g",
                            "serving_url": "https://foods.fatsecret.com/food/chicken?portionid=100",
                            "serving_description": "100 g",
                            "metric_serving_amount": "100.000",
                            "metric_serving_unit": "g",
                        },
                    ]
                },
            }
        )
        created_sdks.append((kwargs, sdk))
        return sdk

    client = FatSecretClient(
        settings=_settings(fatsecret_region="GB", fatsecret_language="en"),
        sdk_factory=sdk_factory,
    )

    details = await client.get_food_details(
        "123456",
        profile_auth=FatSecretProfileAuth(token="profile-token", secret="profile-secret"),
    )

    assert details == FatSecretFoodDetails(
        food_id="123456",
        food_name="Chicken v1",
        food_url="https://foods.fatsecret.com/food/chicken",
        serving_id="serving-100g",
        serving_url="https://foods.fatsecret.com/food/chicken?portionid=100",
    )
    sdk_kwargs, sdk = created_sdks[0]
    assert sdk_kwargs["session_token"] == ("profile-token", "profile-secret")
    assert sdk.calls == [
        ("food_get", "123456", {"region": "GB", "language": "en"}),
    ]


@pytest.mark.asyncio
async def test_fatsecret_client_get_food_details_falls_back_to_default_serving():
    sdk = FakeSdk(
        food_get_response={
            "food_id": "123456",
            "food_url": "https://foods.fatsecret.com/food/chicken",
            "servings": {
                "serving": [
                    {
                        "serving_id": "serving-default",
                        "serving_url": "https://foods.fatsecret.com/food/chicken?portionid=1",
                        "serving_description": "1 serving",
                        "is_default": "1",
                    },
                ]
            },
        }
    )
    client = FatSecretClient(settings=_settings(), sdk_factory=lambda **kwargs: sdk)

    details = await client.get_food_details(
        "123456",
        profile_auth=FatSecretProfileAuth(token="profile-token", secret="profile-secret"),
    )

    assert details.serving_id == "serving-default"
    assert details.serving_url == "https://foods.fatsecret.com/food/chicken?portionid=1"


@pytest.mark.asyncio
async def test_fatsecret_client_get_food_details_uses_raw_fallback_for_single_serving():
    sdk = FakeSdk(
        food_get_error=ValueError("servings.serving Input should be a valid list"),
        raw_food_response={
            "food": {
                "food_id": "123456",
                "food_name": "Chicken v1",
                "food_url": "https://foods.fatsecret.com/food/chicken",
                "servings": {
                    "serving": {
                        "serving_id": "serving-100g",
                        "serving_url": "https://foods.fatsecret.com/food/chicken?portionid=100",
                        "serving_description": "100 g",
                    }
                },
            }
        },
    )
    client = FatSecretClient(
        settings=_settings(fatsecret_region="GB", fatsecret_language="en"),
        sdk_factory=lambda **kwargs: sdk,
    )

    details = await client.get_food_details(
        "123456",
        profile_auth=FatSecretProfileAuth(token="profile-token", secret="profile-secret"),
    )

    assert details.food_url == "https://foods.fatsecret.com/food/chicken"
    assert details.serving_url == "https://foods.fatsecret.com/food/chicken?portionid=100"
    assert (
        "raw_call",
        {"method": "food.get", "food_id": "123456", "region": "GB", "language": "en"},
        {},
    ) in sdk.calls


def test_fatsecret_client_rejects_missing_consumer_credentials():
    client = FatSecretClient(
        settings=_settings(fatsecret_consumer_key=None, fatsecret_consumer_secret=None),
        sdk_factory=lambda **kwargs: FakeSdk(),
    )

    with pytest.raises(
        FatSecretClientError, match="FatSecret OAuth1 credentials are not configured"
    ):
        client.require_credentials()


@pytest.mark.asyncio
async def test_fatsecret_client_create_diary_entry_uses_100g_payload():
    from datetime import date

    created_sdks = []

    def sdk_factory(**kwargs):
        sdk = FakeSdk(
            raw_food_response={
                "food_entries": {
                    "food_entry": [
                        {
                            "food_entry_id": "entry-1",
                            "food_id": "123456",
                            "serving_id": "100",
                            "food_entry_name": "Chicken v1",
                            "date_int": "20574",
                            "meal": "lunch",
                        }
                    ]
                }
            }
        )
        created_sdks.append((kwargs, sdk))
        return sdk

    client = FatSecretClient(settings=_settings(), sdk_factory=sdk_factory)

    entry = await client.create_diary_entry(
        food_id="123456",
        serving_id="100",
        food_entry_name="Chicken v1",
        meal="lunch",
        entry_date=date(2026, 5, 1),
        profile_auth=FatSecretProfileAuth(token="user-token", secret="user-secret"),
    )

    assert entry == FatSecretDiaryEntryDetails(
        food_entry_id="entry-1",
        food_id="123456",
        serving_id="100",
        food_entry_name="Chicken v1",
        meal="lunch",
        date_int=20574,
    )
    sdk_kwargs, sdk = created_sdks[0]
    assert sdk_kwargs["session_token"] == ("user-token", "user-secret")
    assert sdk.calls == [
        (
            "raw_call",
            {
                "method": "food_entry.create",
                "food_id": 123456,
                "food_entry_name": "Chicken v1",
                "serving_id": 100,
                "number_of_units": 1.0,
                "meal": "lunch",
                "date": 20574,
            },
            {"method": "POST"},
        )
    ]


@pytest.mark.asyncio
async def test_fatsecret_client_create_diary_entry_accepts_compact_create_response():
    from datetime import date

    sdk = FakeSdk(raw_food_response={"food_entry_id": {"value": "entry-1"}})
    client = FatSecretClient(settings=_settings(), sdk_factory=lambda **kwargs: sdk)

    entry = await client.create_diary_entry(
        food_id="123456",
        serving_id="100",
        food_entry_name="Chicken v1",
        meal="dinner",
        entry_date=date(2026, 5, 1),
        profile_auth=FatSecretProfileAuth(token="user-token", secret="user-secret"),
    )

    assert entry == FatSecretDiaryEntryDetails(
        food_entry_id="entry-1",
        food_id="123456",
        serving_id="100",
        food_entry_name="Chicken v1",
        meal="dinner",
        date_int=20574,
    )

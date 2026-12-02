from decimal import Decimal

import pytest

from app.config import Settings
from app.integrations.fatsecret.client import FatSecretClientError
from app.models.foods import FoodSource, FoodState
from app.services.external_foods import (
    ExternalFoodCandidate,
    ExternalFoodSearch,
    FatSecretFoodProvider,
    OpenFoodFactsProvider,
    UsdaFoodDataProvider,
)


def test_open_food_facts_mapper_accepts_complete_per_100g_product():
    product = {
        "code": "5901135000000",
        "product_name": "Golden Crispy Chicken Seasoning",
        "brands": "Prymat",
        "categories": "Seasonings",
        "nutriments": {
            "energy-kcal_100g": 174,
            "proteins_100g": 6.3,
            "fat_100g": 5.2,
            "carbohydrates_100g": 19,
            "fiber_100g": 0,
            "sugars_100g": 6.4,
            "saturated-fat_100g": 0.7,
            "salt_100g": 51.1,
            "sodium_100g": 20.1,
        },
    }

    candidate = OpenFoodFactsProvider.map_product(product)

    assert candidate == ExternalFoodCandidate(
        source=FoodSource.OPEN_FOOD_FACTS,
        source_reference="openfoodfacts:5901135000000",
        canonical_name="Prymat Golden Crispy Chicken Seasoning",
        brand_or_category="Prymat / Seasonings",
        state=FoodState.PACKAGED,
        kcal_per_100g=Decimal("174"),
        protein_per_100g=Decimal("6.3"),
        fat_per_100g=Decimal("5.2"),
        carbs_per_100g=Decimal("19"),
        fiber_per_100g=Decimal("0"),
        sugar_per_100g=Decimal("6.4"),
        saturated_fat_per_100g=Decimal("0.7"),
        salt_per_100g=Decimal("51.1"),
        sodium_mg_per_100g=Decimal("20100.0"),
        confidence=Decimal("0.850"),
    )


def test_open_food_facts_mapper_accepts_tesco_lean_diced_beef_values():
    product = {
        "code": "5059512736056",
        "product_name": "BRITISH LEAN DICED BEEF",
        "brands": "Tesco",
        "categories": "Beef",
        "nutriments": {
            "energy-kcal_100g": 126,
            "proteins_100g": 20.7,
            "fat_100g": 4.8,
            "carbohydrates_100g": 0,
        },
    }

    candidate = OpenFoodFactsProvider.map_product(product)

    assert candidate is not None
    assert candidate.source_reference == "openfoodfacts:5059512736056"
    assert candidate.canonical_name == "Tesco BRITISH LEAN DICED BEEF"
    assert candidate.kcal_per_100g == Decimal("126")
    assert candidate.protein_per_100g == Decimal("20.7")
    assert candidate.fat_per_100g == Decimal("4.8")
    assert candidate.carbs_per_100g == Decimal("0")


def test_open_food_facts_mapper_rejects_missing_core_nutrients():
    product = {
        "code": "123",
        "product_name": "Incomplete Food",
        "nutriments": {
            "energy-kcal_100g": 100,
            "proteins_100g": 5,
            "fat_100g": 2,
        },
    }

    assert OpenFoodFactsProvider.map_product(product) is None


def test_usda_mapper_accepts_complete_per_100g_food():
    food = {
        "fdcId": 171077,
        "description": "Chicken breast, raw",
        "dataType": "Foundation",
        "foodCategory": "Poultry Products",
        "foodNutrients": [
            {"nutrientId": 1008, "nutrientName": "Energy", "unitName": "KCAL", "value": 120},
            {"nutrientId": 1003, "nutrientName": "Protein", "unitName": "G", "value": 22.5},
            {
                "nutrientId": 1004,
                "nutrientName": "Total lipid (fat)",
                "unitName": "G",
                "value": 2.6,
            },
            {
                "nutrientId": 1005,
                "nutrientName": "Carbohydrate, by difference",
                "unitName": "G",
                "value": 0,
            },
            {"nutrientId": 1093, "nutrientName": "Sodium, Na", "unitName": "MG", "value": 45},
        ],
    }

    candidate = UsdaFoodDataProvider.map_food(food)

    assert candidate == ExternalFoodCandidate(
        source=FoodSource.USDA,
        source_reference="usda:171077",
        canonical_name="Chicken breast, raw",
        brand_or_category="Foundation / Poultry Products",
        state=FoodState.GENERIC,
        kcal_per_100g=Decimal("120"),
        protein_per_100g=Decimal("22.5"),
        fat_per_100g=Decimal("2.6"),
        carbs_per_100g=Decimal("0"),
        fiber_per_100g=None,
        sugar_per_100g=None,
        saturated_fat_per_100g=None,
        salt_per_100g=None,
        sodium_mg_per_100g=Decimal("45"),
        confidence=Decimal("0.800"),
    )


def test_usda_mapper_rejects_missing_core_nutrients():
    food = {
        "fdcId": 1,
        "description": "Incomplete",
        "foodNutrients": [
            {"nutrientId": 1008, "unitName": "KCAL", "value": 100},
            {"nutrientId": 1003, "unitName": "G", "value": 5},
        ],
    }

    assert UsdaFoodDataProvider.map_food(food) is None


@pytest.mark.asyncio
async def test_external_food_search_skips_usda_when_key_is_missing():
    class FakeProvider:
        async def search(self, query: str):
            return [
                ExternalFoodCandidate(
                    source=FoodSource.OPEN_FOOD_FACTS,
                    source_reference=f"openfoodfacts:{query}",
                    canonical_name="External Food",
                    brand_or_category=None,
                    state=FoodState.PACKAGED,
                    kcal_per_100g=Decimal("100"),
                    protein_per_100g=Decimal("5"),
                    fat_per_100g=Decimal("2"),
                    carbs_per_100g=Decimal("15"),
                    fiber_per_100g=None,
                    sugar_per_100g=None,
                    saturated_fat_per_100g=None,
                    salt_per_100g=None,
                    sodium_mg_per_100g=None,
                    confidence=Decimal("0.850"),
                )
            ]

    search = ExternalFoodSearch(providers=[FakeProvider()], limit=5)

    assert [candidate.canonical_name for candidate in await search.search("bar")] == [
        "External Food"
    ]


def _fatsecret_food(*, unit: str = "g") -> dict:
    return {
        "food_id": "fs-123",
        "food_name": "Protein oats",
        "brand_name": "Acme",
        "food_type": "Brand",
        "food_sub_categories": {"food_sub_category": ["Breakfast", "Grains"]},
        "servings": {
            "serving": [
                {
                    "serving_id": "serving-40",
                    "metric_serving_amount": "40",
                    "metric_serving_unit": unit,
                    "serving_description": "1 bowl (40 g)",
                    "calories": "152",
                    "protein": "5.2",
                    "fat": "2.8",
                    "carbohydrate": "27.2",
                    "fiber": "4",
                    "sugar": "1",
                    "saturated_fat": "0.4",
                    "sodium": "2",
                }
            ]
        },
    }


@pytest.mark.asyncio
async def test_fatsecret_provider_maps_review_data_and_skips_unusable_servings():
    class FakeClient:
        def __init__(self, foods):
            self.foods = foods
            self.calls = []

        async def search_foods(self, expression, **kwargs):
            self.calls.append((expression, kwargs))
            return self.foods

    settings = Settings(
        secret_key="test-secret",
        enable_fatsecret_autocomplete=True,
        fatsecret_access_mode="premier_free_us",
        fatsecret_region="GB",
        fatsecret_language="en",
    )
    client = FakeClient([_fatsecret_food(), _fatsecret_food(unit="ml")])
    provider = FatSecretFoodProvider(settings=settings, limit=5, client=client)

    candidates = await provider.search("oats")

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.source == FoodSource.FATSECRET
    assert candidate.source_reference == "fatsecret:fs-123:serving-40"
    assert candidate.canonical_name == "Acme — Protein oats"
    assert candidate.brand_or_category == "Acme / Breakfast, Grains"
    assert candidate.serving_description == "1 bowl (40 g)"
    assert candidate.kcal_per_100g == Decimal("380.0000")
    assert candidate.protein_per_100g == Decimal("13.0000")
    assert candidate.provider_data and candidate.provider_data["candidate_token"]
    assert client.calls[0][1]["region"] == "US"


@pytest.mark.asyncio
async def test_fatsecret_provider_skips_disabled_and_unconfigured_search():
    class FailingClient:
        def __init__(self) -> None:
            self.calls = 0

        async def search_foods(self, expression, **kwargs):
            self.calls += 1
            raise FatSecretClientError("credentials missing")

    client = FailingClient()
    disabled = FatSecretFoodProvider(
        settings=Settings(enable_fatsecret_autocomplete=False),
        limit=5,
        client=client,
    )
    enabled = FatSecretFoodProvider(
        settings=Settings(enable_fatsecret_autocomplete=True),
        limit=5,
        client=client,
    )

    assert await disabled.search("oats") == []
    assert client.calls == 0
    assert await enabled.search("oats") == []
    assert client.calls == 1


@pytest.mark.asyncio
async def test_external_search_advances_providers_sequentially_after_exhaustion_or_failure():
    calls: list[str] = []

    class Provider:
        def __init__(self, name: str, candidates=None, error: Exception | None = None):
            self.name = name
            self.candidates = candidates or []
            self.error = error

        async def search(self, query: str):
            calls.append(self.name)
            if self.error:
                raise self.error
            return self.candidates

    fatsecret = _candidate(FoodSource.FATSECRET, "fatsecret:1:1", "FatSecret food")
    off = _candidate(FoodSource.OPEN_FOOD_FACTS, "openfoodfacts:2", "OFF food")
    search = ExternalFoodSearch(
        providers=[
            Provider("fatsecret", [fatsecret]),
            Provider("off", [off]),
            Provider("usda"),
        ],
        limit=5,
    )

    first = await search.search_next("food")
    assert [candidate.source for candidate in first.candidates] == [FoodSource.FATSECRET]
    assert first.next_provider_index == 1
    assert calls == ["fatsecret"]

    second = await search.search_next("food", start_provider_index=first.next_provider_index)
    assert [candidate.source for candidate in second.candidates] == [
        FoodSource.OPEN_FOOD_FACTS
    ]
    assert calls == ["fatsecret", "off"]

    calls.clear()
    failed = ExternalFoodSearch(
        providers=[Provider("fatsecret", error=RuntimeError("offline")), Provider("off", [off])],
        limit=5,
    )
    recovered = await failed.search_next("food")
    assert recovered.candidates == [off]
    assert calls == ["fatsecret", "off"]


def _candidate(source: FoodSource, reference: str, name: str) -> ExternalFoodCandidate:
    return ExternalFoodCandidate(
        source=source,
        source_reference=reference,
        canonical_name=name,
        brand_or_category=None,
        state=FoodState.PACKAGED,
        kcal_per_100g=Decimal("100"),
        protein_per_100g=Decimal("5"),
        fat_per_100g=Decimal("2"),
        carbs_per_100g=Decimal("15"),
        fiber_per_100g=None,
        sugar_per_100g=None,
        saturated_fat_per_100g=None,
        salt_per_100g=None,
        sodium_mg_per_100g=None,
        confidence=Decimal("0.8"),
    )

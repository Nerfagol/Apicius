from decimal import Decimal

import pytest
from itsdangerous import URLSafeSerializer
from sqlalchemy import select

from app.config import Settings
from app.models.foods import DEFAULT_FOOD_CATEGORY, FoodItem, FoodSource, FoodState
from app.schemas.llm import FoodClassificationResult
from app.services.fatsecret_food_import import (
    CANDIDATE_SALT,
    FatSecretCandidateError,
    FatSecretFoodImportService,
)


def _settings(**overrides) -> Settings:
    values = {
        "secret_key": "test-secret",
        "database_url": "sqlite+aiosqlite:///:memory:",
        "fatsecret_access_mode": "premier_free_us",
        "fatsecret_region": "GB",
    }
    values.update(overrides)
    return Settings(**values)


def _food(*, servings=None, brand="Acme") -> dict:
    return {
        "food_id": "123",
        "food_name": "Oats",
        "brand_name": brand,
        "food_type": "Brand" if brand else "Generic",
        "food_sub_categories": {"food_sub_category": ["Breakfast", "Grains"]},
        "servings": {
            "serving": servings
            or [
                {
                    "serving_id": "cup",
                    "metric_serving_amount": "40",
                    "metric_serving_unit": "g",
                    "is_default": "1",
                    "serving_description": "1 cup",
                    "calories": "152",
                    "protein": "5.2",
                    "fat": "2.8",
                    "carbohydrate": "27.2",
                    "fiber": "4",
                    "sodium": "2",
                }
            ]
        },
    }


def test_candidate_normalizes_default_gram_serving_and_forces_us_region():
    service = FatSecretFoodImportService(_settings())

    candidate = service.map_food(_food())

    assert candidate.canonical_name == "Acme — Oats"
    assert candidate.region == "US"
    assert candidate.serving_id == "cup"
    assert candidate.kcal_per_100g == Decimal("380.0000")
    assert candidate.protein_per_100g == Decimal("13.0000")
    assert candidate.fiber_per_100g == Decimal("10.0000")
    assert candidate.sodium_mg_per_100g == Decimal("5.0000")


def test_candidate_prefers_exact_100g_and_rejects_non_gram_foods():
    servings = [
        {
            "serving_id": "default",
            "metric_serving_amount": "30",
            "metric_serving_unit": "g",
            "is_default": "1",
            "calories": "100",
            "protein": "3",
            "fat": "2",
            "carbohydrate": "20",
        },
        {
            "serving_id": "100g",
            "metric_serving_amount": "100",
            "metric_serving_unit": "g",
            "calories": "390",
            "protein": "12",
            "fat": "7",
            "carbohydrate": "69",
        },
    ]
    service = FatSecretFoodImportService(_settings())

    assert service.map_food(_food(servings=servings)).serving_id == "100g"

    ml_serving = dict(servings[0], metric_serving_unit="ml")
    with pytest.raises(FatSecretCandidateError, match="no gram-based serving"):
        service.map_food(_food(servings=[ml_serving]))


def test_candidate_token_round_trip_rejects_tampering_and_unknown_version():
    service = FatSecretFoodImportService(_settings())
    candidate = service.map_food(_food())
    token = service.sign(candidate)

    assert service.unsign(token) == candidate
    with pytest.raises(FatSecretCandidateError, match="invalid or was changed"):
        service.unsign(f"{token}changed")

    serializer = URLSafeSerializer("test-secret", salt=CANDIDATE_SALT)
    payload = candidate.token_payload()
    payload["version"] = 99
    with pytest.raises(FatSecretCandidateError, match="unsupported format"):
        service.unsign(serializer.dumps(payload))


class FakeGemini:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = []

    async def classify_food(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("offline")
        return FoodClassificationResult(category="Grains & Starches", emoji="🌾")


@pytest.mark.asyncio
async def test_resolve_creates_classified_food_and_reuses_local_edits(async_session):
    gemini = FakeGemini()
    service = FatSecretFoodImportService(_settings(), gemini=gemini)
    candidate = service.map_food(_food())

    created = await service.resolve_food(async_session, candidate, created_by=None)
    created.category = "Snacks & Sweets"
    created.kcal_per_100g = Decimal("999")
    reused = await service.resolve_food(async_session, candidate, created_by=None)

    assert reused.id == created.id
    assert reused.category == "Snacks & Sweets"
    assert reused.kcal_per_100g == Decimal("999")
    assert created.source == FoodSource.FATSECRET
    assert created.state == FoodState.PACKAGED
    assert created.fatsecret_food_id == "123"
    assert created.emoji == "🌾"
    assert len(gemini.calls) == 1
    assert len((await async_session.execute(select(FoodItem))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_resolve_uses_deterministic_defaults_when_gemini_fails(async_session):
    service = FatSecretFoodImportService(_settings(), gemini=FakeGemini(fail=True))

    created = await service.resolve_food(async_session, service.map_food(_food()), created_by=None)

    assert created.category == DEFAULT_FOOD_CATEGORY

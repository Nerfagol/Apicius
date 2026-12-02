from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx

from app.config import Settings
from app.integrations.fatsecret.client import FatSecretClient, FatSecretClientError
from app.models.foods import FoodSource, FoodState
from app.observability import timed, timed_stage
from app.services.fatsecret_food_import import (
    FatSecretCandidateError,
    FatSecretFoodImportService,
)


@dataclass(frozen=True)
class ExternalFoodCandidate:
    source: FoodSource
    source_reference: str
    canonical_name: str
    brand_or_category: str | None
    state: FoodState
    kcal_per_100g: Decimal
    protein_per_100g: Decimal
    fat_per_100g: Decimal
    carbs_per_100g: Decimal
    fiber_per_100g: Decimal | None
    sugar_per_100g: Decimal | None
    saturated_fat_per_100g: Decimal | None
    salt_per_100g: Decimal | None
    sodium_mg_per_100g: Decimal | None
    confidence: Decimal
    serving_description: str | None = None
    provider_data: dict[str, Any] | None = None

    def model_dump(self) -> dict[str, Any]:
        data = asdict(self)
        data["source"] = self.source.value
        data["state"] = self.state.value
        for key, value in list(data.items()):
            if isinstance(value, Decimal):
                data[key] = str(value)
        return data

    @classmethod
    def model_validate(cls, data: dict[str, Any]) -> ExternalFoodCandidate:
        return cls(
            source=FoodSource(data["source"]),
            source_reference=data["source_reference"],
            canonical_name=data["canonical_name"],
            brand_or_category=data.get("brand_or_category"),
            state=FoodState(data["state"]),
            kcal_per_100g=_decimal(data["kcal_per_100g"]) or Decimal("0"),
            protein_per_100g=_decimal(data["protein_per_100g"]) or Decimal("0"),
            fat_per_100g=_decimal(data["fat_per_100g"]) or Decimal("0"),
            carbs_per_100g=_decimal(data["carbs_per_100g"]) or Decimal("0"),
            fiber_per_100g=_decimal(data.get("fiber_per_100g")),
            sugar_per_100g=_decimal(data.get("sugar_per_100g")),
            saturated_fat_per_100g=_decimal(data.get("saturated_fat_per_100g")),
            salt_per_100g=_decimal(data.get("salt_per_100g")),
            sodium_mg_per_100g=_decimal(data.get("sodium_mg_per_100g")),
            confidence=_decimal(data["confidence"]) or Decimal("0"),
            serving_description=data.get("serving_description"),
            provider_data=data.get("provider_data"),
        )


class ExternalFoodProvider(Protocol):
    async def search(self, query: str) -> list[ExternalFoodCandidate]:
        pass


class FatSecretFoodProvider:
    def __init__(
        self,
        *,
        settings: Settings,
        limit: int,
        client: FatSecretClient | None = None,
        import_service: FatSecretFoodImportService | None = None,
    ) -> None:
        self.settings = settings
        self.limit = limit
        self.client = client or FatSecretClient(settings=settings)
        self.import_service = import_service or FatSecretFoodImportService(settings)

    async def search(self, query: str) -> list[ExternalFoodCandidate]:
        if not self.settings.enable_fatsecret_autocomplete:
            return []
        try:
            foods = await self.client.search_foods(
                query,
                max_results=self.limit,
                region=self.import_service.lookup_region,
                language=self.settings.fatsecret_language,
            )
        except FatSecretClientError:
            return []

        candidates: list[ExternalFoodCandidate] = []
        for food in foods:
            try:
                mapped = self.import_service.map_food(food)
            except FatSecretCandidateError:
                continue
            candidates.append(
                ExternalFoodCandidate(
                    source=FoodSource.FATSECRET,
                    source_reference=f"fatsecret:{mapped.food_id}:{mapped.serving_id}",
                    canonical_name=mapped.canonical_name,
                    brand_or_category=_join_optional(
                        mapped.brand_name or mapped.food_type,
                        ", ".join(mapped.subcategories) or None,
                    ),
                    state=(
                        FoodState.PACKAGED
                        if mapped.food_type.casefold() == "brand"
                        else FoodState.GENERIC
                    ),
                    kcal_per_100g=mapped.kcal_per_100g,
                    protein_per_100g=mapped.protein_per_100g,
                    fat_per_100g=mapped.fat_per_100g,
                    carbs_per_100g=mapped.carbs_per_100g,
                    fiber_per_100g=mapped.fiber_per_100g,
                    sugar_per_100g=mapped.sugar_per_100g,
                    saturated_fat_per_100g=mapped.saturated_fat_per_100g,
                    salt_per_100g=None,
                    sodium_mg_per_100g=mapped.sodium_mg_per_100g,
                    confidence=Decimal("0.800"),
                    serving_description=mapped.serving_description,
                    provider_data={"candidate_token": self.import_service.sign(mapped)},
                )
            )
        return candidates[: self.limit]


@dataclass(frozen=True)
class ExternalFoodSearchBatch:
    candidates: list[ExternalFoodCandidate]
    next_provider_index: int


class OpenFoodFactsProvider:
    SEARCH_URL = "https://world.openfoodfacts.org/cgi/search.pl"

    def __init__(
        self,
        *,
        user_agent: str,
        limit: int,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.limit = limit
        self.client = client

    async def search(self, query: str) -> list[ExternalFoodCandidate]:
        async with self._client() as client:
            response = await client.get(
                self.SEARCH_URL,
                params={
                    "search_terms": query,
                    "search_simple": 1,
                    "action": "process",
                    "json": 1,
                    "page_size": self.limit,
                    "fields": ",".join(
                        [
                            "code",
                            "product_name",
                            "brands",
                            "categories",
                            "nutriments",
                        ]
                    ),
                },
                headers={"User-Agent": self.user_agent},
            )
            response.raise_for_status()
            products = response.json().get("products") or []
            return [
                candidate
                for product in products
                if (candidate := self.map_product(product)) is not None
            ][: self.limit]

    def _client(self):
        if self.client is not None:
            return _BorrowedAsyncClient(self.client)
        return httpx.AsyncClient(timeout=10)

    @staticmethod
    def map_product(product: dict[str, Any]) -> ExternalFoodCandidate | None:
        nutriments = product.get("nutriments") or {}
        product_name = _clean_text(product.get("product_name"))
        code = _clean_text(product.get("code"))
        if not product_name or not code:
            return None
        brands = _clean_text(product.get("brands"))
        categories = _clean_text(product.get("categories"))
        canonical_name = f"{brands} {product_name}" if brands else product_name
        kcal = _decimal(nutriments.get("energy-kcal_100g"))
        protein = _decimal(nutriments.get("proteins_100g"))
        fat = _decimal(nutriments.get("fat_100g"))
        carbs = _decimal(nutriments.get("carbohydrates_100g"))
        if None in (kcal, protein, fat, carbs):
            return None
        candidate = ExternalFoodCandidate(
            source=FoodSource.OPEN_FOOD_FACTS,
            source_reference=f"openfoodfacts:{code}",
            canonical_name=canonical_name.strip(),
            brand_or_category=_join_optional(brands, categories),
            state=FoodState.PACKAGED,
            kcal_per_100g=kcal or Decimal("0"),
            protein_per_100g=protein or Decimal("0"),
            fat_per_100g=fat or Decimal("0"),
            carbs_per_100g=carbs or Decimal("0"),
            fiber_per_100g=_decimal(nutriments.get("fiber_100g")),
            sugar_per_100g=_decimal(nutriments.get("sugars_100g")),
            saturated_fat_per_100g=_decimal(nutriments.get("saturated-fat_100g")),
            salt_per_100g=_decimal(nutriments.get("salt_100g")),
            sodium_mg_per_100g=_multiply(_decimal(nutriments.get("sodium_100g")), "1000"),
            confidence=Decimal("0.850"),
        )
        return candidate


class UsdaFoodDataProvider:
    SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"

    def __init__(
        self,
        *,
        api_key: str,
        limit: int,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = api_key
        self.limit = limit
        self.client = client

    async def search(self, query: str) -> list[ExternalFoodCandidate]:
        async with self._client() as client:
            response = await client.get(
                self.SEARCH_URL,
                params={
                    "api_key": self.api_key,
                    "query": query,
                    "pageSize": self.limit,
                    "pageNumber": 1,
                },
            )
            response.raise_for_status()
            foods = response.json().get("foods") or []
            return [
                candidate for food in foods if (candidate := self.map_food(food)) is not None
            ][: self.limit]

    def _client(self):
        if self.client is not None:
            return _BorrowedAsyncClient(self.client)
        return httpx.AsyncClient(timeout=10)

    @staticmethod
    def map_food(food: dict[str, Any]) -> ExternalFoodCandidate | None:
        fdc_id = food.get("fdcId")
        description = _clean_text(food.get("description"))
        if fdc_id is None or not description:
            return None
        nutrients = _usda_nutrient_map(food.get("foodNutrients") or [])
        data_type = _clean_text(food.get("dataType"))
        category = _clean_text(food.get("foodCategory") or food.get("foodCategoryDescription"))
        brand = _clean_text(food.get("brandOwner") or food.get("brandName"))
        state = FoodState.PACKAGED if data_type == "Branded" or brand else FoodState.GENERIC
        kcal = nutrients.get("kcal_per_100g")
        protein = nutrients.get("protein_per_100g")
        fat = nutrients.get("fat_per_100g")
        carbs = nutrients.get("carbs_per_100g")
        if None in (kcal, protein, fat, carbs):
            return None
        candidate = ExternalFoodCandidate(
            source=FoodSource.USDA,
            source_reference=f"usda:{fdc_id}",
            canonical_name=f"{brand} {description}".strip() if brand else description,
            brand_or_category=_join_optional(brand or data_type, category),
            state=state,
            kcal_per_100g=kcal or Decimal("0"),
            protein_per_100g=protein or Decimal("0"),
            fat_per_100g=fat or Decimal("0"),
            carbs_per_100g=carbs or Decimal("0"),
            fiber_per_100g=nutrients.get("fiber_per_100g"),
            sugar_per_100g=nutrients.get("sugar_per_100g"),
            saturated_fat_per_100g=nutrients.get("saturated_fat_per_100g"),
            salt_per_100g=None,
            sodium_mg_per_100g=nutrients.get("sodium_mg_per_100g"),
            confidence=Decimal("0.800"),
        )
        return candidate


class ExternalFoodSearch:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        providers: list[ExternalFoodProvider] | None = None,
        limit: int | None = None,
    ) -> None:
        self.limit = limit or (settings.external_food_search_limit if settings else 5)
        if providers is not None:
            self.providers = providers
        elif settings is None:
            self.providers = []
        else:
            self.providers = self._providers_from_settings(settings)

    def _providers_from_settings(self, settings: Settings) -> list[ExternalFoodProvider]:
        providers: list[ExternalFoodProvider] = []
        if settings.enable_fatsecret_autocomplete:
            providers.append(FatSecretFoodProvider(settings=settings, limit=self.limit))
        if settings.enable_open_food_facts_search:
            providers.append(
                OpenFoodFactsProvider(
                    user_agent=settings.open_food_facts_user_agent,
                    limit=self.limit,
                )
            )
        if settings.enable_usda_search and settings.usda_api_key:
            providers.append(UsdaFoodDataProvider(api_key=settings.usda_api_key, limit=self.limit))
        return providers

    @timed("food.external_search")
    async def search_next(
        self, query: str, *, start_provider_index: int = 0
    ) -> ExternalFoodSearchBatch:
        for provider_index in range(start_provider_index, len(self.providers)):
            provider = self.providers[provider_index]
            try:
                with timed_stage("food.external_provider", count=provider_index):
                    candidates = await provider.search(query)
            except Exception:
                continue
            deduplicated: list[ExternalFoodCandidate] = []
            seen: set[tuple[FoodSource, str]] = set()
            for candidate in candidates:
                key = (candidate.source, candidate.source_reference)
                if key in seen:
                    continue
                seen.add(key)
                deduplicated.append(candidate)
                if len(deduplicated) >= self.limit:
                    break
            if deduplicated:
                return ExternalFoodSearchBatch(
                    candidates=deduplicated,
                    next_provider_index=provider_index + 1,
                )
        return ExternalFoodSearchBatch(
            candidates=[], next_provider_index=len(self.providers)
        )

    async def search(self, query: str) -> list[ExternalFoodCandidate]:
        candidates: list[ExternalFoodCandidate] = []
        seen: set[tuple[FoodSource, str]] = set()
        for provider in self.providers:
            try:
                provider_candidates = await provider.search(query)
            except httpx.HTTPError:
                continue
            for candidate in provider_candidates:
                key = (candidate.source, candidate.source_reference)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(candidate)
                if len(candidates) >= self.limit:
                    return candidates
        return candidates


def _usda_nutrient_map(nutrients: list[dict[str, Any]]) -> dict[str, Decimal]:
    by_field: dict[str, Decimal] = {}
    nutrient_ids = {
        1008: "kcal_per_100g",
        1003: "protein_per_100g",
        1004: "fat_per_100g",
        1005: "carbs_per_100g",
        1079: "fiber_per_100g",
        2000: "sugar_per_100g",
        1258: "saturated_fat_per_100g",
        1093: "sodium_mg_per_100g",
    }
    nutrient_numbers = {
        "208": "kcal_per_100g",
        "203": "protein_per_100g",
        "204": "fat_per_100g",
        "205": "carbs_per_100g",
        "291": "fiber_per_100g",
        "269": "sugar_per_100g",
        "606": "saturated_fat_per_100g",
        "307": "sodium_mg_per_100g",
    }
    for nutrient in nutrients:
        nutrient_id = nutrient.get("nutrientId")
        field = nutrient_ids.get(nutrient_id)
        if field is None:
            field = nutrient_numbers.get(str(nutrient.get("nutrientNumber") or ""))
        if field is None:
            continue
        value = _decimal(nutrient.get("value"))
        if value is not None:
            by_field[field] = value
    return by_field


class _BorrowedAsyncClient:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def __aenter__(self) -> httpx.AsyncClient:
        return self.client

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        return None


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _multiply(value: Decimal | None, multiplier: str) -> Decimal | None:
    if value is None:
        return None
    return value * Decimal(multiplier)


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _join_optional(left: str | None, right: str | None) -> str | None:
    if left and right:
        return f"{left} / {right}"
    return left or right

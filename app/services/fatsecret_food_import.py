from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.integrations.gemini.client import GeminiRecipeParser
from app.models.foods import (
    DEFAULT_FOOD_CATEGORY,
    DEFAULT_FOOD_EMOJI,
    FOOD_CATEGORY_OPTIONS,
    FoodItem,
    FoodSource,
    FoodState,
)

CANDIDATE_SCHEMA_VERSION = 1
CANDIDATE_SALT = "fatsecret-food-candidate-v1"


class FatSecretCandidateError(ValueError):
    pass


@dataclass(frozen=True)
class FatSecretFoodCandidate:
    food_id: str
    serving_id: str
    canonical_name: str
    food_name: str
    brand_name: str | None
    food_type: str
    subcategories: list[str]
    serving_description: str
    serving_amount_g: Decimal
    region: str
    kcal_per_100g: Decimal
    protein_per_100g: Decimal
    fat_per_100g: Decimal
    carbs_per_100g: Decimal
    fiber_per_100g: Decimal | None = None
    sugar_per_100g: Decimal | None = None
    saturated_fat_per_100g: Decimal | None = None
    sodium_mg_per_100g: Decimal | None = None

    def token_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["version"] = CANDIDATE_SCHEMA_VERSION
        for key, value in list(payload.items()):
            if isinstance(value, Decimal):
                payload[key] = str(value)
        return payload

    def public_payload(self, token: str) -> dict[str, Any]:
        return {
            "name": self.canonical_name,
            "food_name": self.food_name,
            "brand_name": self.brand_name,
            "food_type": self.food_type,
            "subcategories": self.subcategories,
            "serving_description": self.serving_description,
            "serving_amount_g": _number(self.serving_amount_g),
            "region": self.region,
            "kcal_per_100g": _number(self.kcal_per_100g),
            "protein_per_100g": _number(self.protein_per_100g),
            "fat_per_100g": _number(self.fat_per_100g),
            "carbs_per_100g": _number(self.carbs_per_100g),
            "fiber_per_100g": _optional_number(self.fiber_per_100g),
            "sugar_per_100g": _optional_number(self.sugar_per_100g),
            "saturated_fat_per_100g": _optional_number(self.saturated_fat_per_100g),
            "sodium_mg_per_100g": _optional_number(self.sodium_mg_per_100g),
            "candidate_token": token,
        }


class FatSecretFoodImportService:
    def __init__(
        self,
        settings: Settings,
        *,
        gemini: GeminiRecipeParser | None = None,
    ) -> None:
        self.settings = settings
        self.serializer = URLSafeSerializer(settings.secret_key, salt=CANDIDATE_SALT)
        self.gemini = gemini or GeminiRecipeParser(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model_text,
            vision_model=settings.gemini_model_vision,
            recipe_timeout_seconds=settings.gemini_recipe_timeout_seconds,
            ranking_timeout_seconds=settings.gemini_ranking_timeout_seconds,
            translation_timeout_seconds=settings.gemini_translation_timeout_seconds,
            classification_timeout_seconds=settings.gemini_classification_timeout_seconds,
            label_timeout_seconds=settings.gemini_label_timeout_seconds,
        )

    @property
    def lookup_region(self) -> str:
        if self.settings.fatsecret_access_mode == "premier_free_us":
            return "US"
        return self.settings.fatsecret_region or "US"

    def map_food(self, food: Any) -> FatSecretFoodCandidate:
        food_id = _text(_get(food, "food_id"))
        food_name = _text(_get(food, "food_name"))
        if not food_id or not food_name:
            raise FatSecretCandidateError("FatSecret result is missing its food identity")
        brand_name = _text(_get(food, "brand_name"))
        food_type = _text(_get(food, "food_type")) or "Generic"
        serving = _select_gram_serving(_servings(food))
        if serving is None:
            raise FatSecretCandidateError("FatSecret food has no gram-based serving")
        serving_id = _text(_get(serving, "serving_id"))
        amount_g = _decimal(_get(serving, "metric_serving_amount"))
        if not serving_id or amount_g is None or amount_g <= 0:
            raise FatSecretCandidateError("FatSecret serving is missing gram details")
        required = {
            "kcal_per_100g": _decimal(_get(serving, "calories")),
            "protein_per_100g": _decimal(_get(serving, "protein")),
            "fat_per_100g": _decimal(_get(serving, "fat")),
            "carbs_per_100g": _decimal(_get(serving, "carbohydrate")),
        }
        if any(value is None for value in required.values()):
            raise FatSecretCandidateError("FatSecret serving has incomplete core nutrition")
        factor = Decimal("100") / amount_g
        canonical_name = f"{brand_name} — {food_name}" if brand_name else food_name
        return FatSecretFoodCandidate(
            food_id=food_id,
            serving_id=serving_id,
            canonical_name=canonical_name,
            food_name=food_name,
            brand_name=brand_name,
            food_type=food_type,
            subcategories=_subcategories(food),
            serving_description=_text(_get(serving, "serving_description")) or f"{amount_g} g",
            serving_amount_g=amount_g,
            region=self.lookup_region,
            kcal_per_100g=_scaled(required["kcal_per_100g"], factor),
            protein_per_100g=_scaled(required["protein_per_100g"], factor),
            fat_per_100g=_scaled(required["fat_per_100g"], factor),
            carbs_per_100g=_scaled(required["carbs_per_100g"], factor),
            fiber_per_100g=_scaled_optional(_decimal(_get(serving, "fiber")), factor),
            sugar_per_100g=_scaled_optional(_decimal(_get(serving, "sugar")), factor),
            saturated_fat_per_100g=_scaled_optional(
                _decimal(_get(serving, "saturated_fat")), factor
            ),
            sodium_mg_per_100g=_scaled_optional(_decimal(_get(serving, "sodium")), factor),
        )

    def sign(self, candidate: FatSecretFoodCandidate) -> str:
        return self.serializer.dumps(candidate.token_payload())

    def unsign(self, token: str) -> FatSecretFoodCandidate:
        try:
            payload = self.serializer.loads(token)
        except BadSignature as exc:
            raise FatSecretCandidateError("FatSecret selection is invalid or was changed") from exc
        if not isinstance(payload, dict) or payload.get("version") != CANDIDATE_SCHEMA_VERSION:
            raise FatSecretCandidateError("FatSecret selection uses an unsupported format")
        try:
            return FatSecretFoodCandidate(
                food_id=str(payload["food_id"]),
                serving_id=str(payload["serving_id"]),
                canonical_name=str(payload["canonical_name"]),
                food_name=str(payload["food_name"]),
                brand_name=str(payload["brand_name"]) if payload.get("brand_name") else None,
                food_type=str(payload["food_type"]),
                subcategories=[str(value) for value in payload.get("subcategories", [])],
                serving_description=str(payload["serving_description"]),
                serving_amount_g=Decimal(str(payload["serving_amount_g"])),
                region=str(payload["region"]),
                kcal_per_100g=Decimal(str(payload["kcal_per_100g"])),
                protein_per_100g=Decimal(str(payload["protein_per_100g"])),
                fat_per_100g=Decimal(str(payload["fat_per_100g"])),
                carbs_per_100g=Decimal(str(payload["carbs_per_100g"])),
                fiber_per_100g=_decimal(payload.get("fiber_per_100g")),
                sugar_per_100g=_decimal(payload.get("sugar_per_100g")),
                saturated_fat_per_100g=_decimal(payload.get("saturated_fat_per_100g")),
                sodium_mg_per_100g=_decimal(payload.get("sodium_mg_per_100g")),
            )
        except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
            raise FatSecretCandidateError("FatSecret selection data is incomplete") from exc

    async def resolve_food(
        self,
        session: AsyncSession,
        candidate: FatSecretFoodCandidate,
        *,
        created_by,
    ) -> FoodItem:
        existing = (
            await session.execute(
                select(FoodItem)
                .where(
                    FoodItem.fatsecret_food_id == candidate.food_id,
                    FoodItem.is_archived.is_(False),
                )
                .order_by(FoodItem.created_at, FoodItem.id)
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing
        category, emoji = await self._classify(candidate)
        food = FoodItem(
            canonical_name=candidate.canonical_name,
            language=self.settings.fatsecret_language,
            category=category,
            emoji=emoji,
            state=(
                FoodState.PACKAGED
                if candidate.food_type.casefold() == "brand"
                else FoodState.GENERIC
            ),
            kcal_per_100g=candidate.kcal_per_100g,
            protein_per_100g=candidate.protein_per_100g,
            fat_per_100g=candidate.fat_per_100g,
            carbs_per_100g=candidate.carbs_per_100g,
            fiber_per_100g=candidate.fiber_per_100g,
            sugar_per_100g=candidate.sugar_per_100g,
            saturated_fat_per_100g=candidate.saturated_fat_per_100g,
            sodium_mg_per_100g=candidate.sodium_mg_per_100g,
            source=FoodSource.FATSECRET,
            source_reference=f"fatsecret:{candidate.food_id}:{candidate.serving_id}",
            fatsecret_food_id=candidate.food_id,
            fatsecret_serving_id=candidate.serving_id,
            confidence=Decimal("0.800"),
            notes=(
                f"Imported after web review from FatSecret {candidate.region}; "
                f"normalized from {candidate.serving_description}."
            ),
            created_by=created_by,
        )
        session.add(food)
        await session.flush()
        return food

    async def _classify(self, candidate: FatSecretFoodCandidate) -> tuple[str, str]:
        try:
            result = await self.gemini.classify_food(
                canonical_name=candidate.canonical_name,
                food_type=candidate.food_type,
                subcategories=candidate.subcategories,
            )
        except Exception:
            return DEFAULT_FOOD_CATEGORY, DEFAULT_FOOD_EMOJI
        category = (
            result.category
            if result.category in FOOD_CATEGORY_OPTIONS
            else DEFAULT_FOOD_CATEGORY
        )
        emoji = result.emoji.strip() if _looks_like_emoji(result.emoji) else DEFAULT_FOOD_EMOJI
        return category, emoji


def _get(value: Any, key: str) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


def _text(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("value")
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, dict):
        value = value.get("value")
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _servings(food: Any) -> list[Any]:
    servings = _get(food, "servings")
    serving = _get(servings, "serving") if servings is not None else None
    values = serving if serving is not None else servings
    if values is None:
        return []
    return list(values) if isinstance(values, list | tuple) else [values]


def _select_gram_serving(servings: list[Any]) -> Any | None:
    gram_servings = [
        serving
        for serving in servings
        if (_text(_get(serving, "metric_serving_unit")) or "").casefold() == "g"
        and (_decimal(_get(serving, "metric_serving_amount")) or Decimal("0")) > 0
    ]
    for serving in gram_servings:
        amount = _decimal(_get(serving, "metric_serving_amount"))
        if amount is not None and abs(amount - Decimal("100")) <= Decimal("0.001"):
            return serving
    for serving in gram_servings:
        if (_text(_get(serving, "is_default")) or "") == "1":
            return serving
    return gram_servings[0] if gram_servings else None


def _subcategories(food: Any) -> list[str]:
    container = _get(food, "food_sub_categories")
    raw = _get(container, "food_sub_category") if container is not None else None
    if raw is None:
        return []
    values = raw if isinstance(raw, list | tuple) else [raw]
    return [text for value in values if (text := _text(value))]


def _scaled(value: Decimal | None, factor: Decimal) -> Decimal:
    if value is None:
        raise FatSecretCandidateError("FatSecret serving has incomplete core nutrition")
    return (value * factor).quantize(Decimal("0.0001"))


def _scaled_optional(value: Decimal | None, factor: Decimal) -> Decimal | None:
    return _scaled(value, factor) if value is not None else None


def _number(value: Decimal) -> float:
    return float(value)


def _optional_number(value: Decimal | None) -> float | None:
    return _number(value) if value is not None else None


def _looks_like_emoji(value: str) -> bool:
    text = value.strip()
    return bool(text) and len(text) <= 16 and any(ord(character) > 127 for character in text)

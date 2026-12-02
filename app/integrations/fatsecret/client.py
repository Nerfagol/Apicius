from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.config import Settings
from app.observability import timed


class FatSecretClientError(RuntimeError):
    pass


@dataclass(frozen=True)
class FatSecretProfileAuth:
    token: str
    secret: str


@dataclass(frozen=True)
class FatSecretFoodDetails:
    food_id: str
    food_name: str | None = None
    food_url: str | None = None
    serving_id: str | None = None
    serving_url: str | None = None


@dataclass(frozen=True)
class FatSecretDiaryEntryDetails:
    food_entry_id: str
    food_id: str
    serving_id: str
    food_entry_name: str | None
    meal: str
    date_int: int


class FatSecretClient:
    def __init__(self, *, settings: Settings, sdk_factory: Any | None = None) -> None:
        self.settings = settings
        self.sdk_factory = sdk_factory

    def require_credentials(self) -> tuple[str, str]:
        if not self.settings.fatsecret_consumer_key or not self.settings.fatsecret_consumer_secret:
            raise FatSecretClientError("FatSecret OAuth1 credentials are not configured")
        return self.settings.fatsecret_consumer_key, self.settings.fatsecret_consumer_secret

    async def get_profile_auth(self) -> FatSecretProfileAuth:
        sdk = self._sdk()
        try:
            profile = await _to_thread(
                sdk.profile.get_auth_v1,
                self.settings.fatsecret_profile_user_id,
            )
        except Exception as exc:
            raise _normalize_sdk_error(exc) from exc
        return _profile_auth_from_response(profile)

    async def create_profile_auth(self) -> FatSecretProfileAuth:
        sdk = self._sdk()
        try:
            profile = await _to_thread(
                sdk.profile.create_v1,
                self.settings.fatsecret_profile_user_id,
            )
        except Exception as exc:
            raise _normalize_sdk_error(exc) from exc
        return _profile_auth_from_response(profile)

    async def get_or_create_profile_auth(self) -> FatSecretProfileAuth:
        try:
            return await self.get_profile_auth()
        except FatSecretClientError as exc:
            if not is_invalid_profile_error(exc):
                raise
        return await self.create_profile_auth()

    @timed("fatsecret.autocomplete")
    async def autocomplete_foods(
        self, expression: str, *, max_results: int = 5, region: str = "US"
    ) -> list[str]:
        sdk = self._lookup_sdk()
        try:
            payload = await _to_thread(
                sdk.foods.autocomplete_v2,
                expression,
                max_results=max_results,
                region=region,
            )
        except Exception as exc:
            raise _normalize_sdk_error(exc) from exc
        values = payload if isinstance(payload, list | tuple) else [payload]
        suggestions: list[str] = []
        for value in values:
            suggestion = _value_string(_get_value(value, "suggestion")) or _value_string(value)
            if suggestion and suggestion not in suggestions:
                suggestions.append(suggestion)
        return suggestions[:max_results]

    @timed("fatsecret.search")
    async def search_foods(
        self, expression: str, *, max_results: int = 5, region: str = "US", language: str = "en"
    ) -> list[Any]:
        sdk = self._lookup_sdk()
        try:
            payload = await _to_thread(
                sdk.foods.search_v5,
                search_expression=expression,
                page_number=0,
                max_results=max_results,
                include_sub_categories=True,
                flag_default_serving=True,
                region=region,
                language=language,
            )
        except Exception as exc:
            raise _normalize_sdk_error(exc) from exc
        if payload is None:
            return []
        return list(payload) if isinstance(payload, list | tuple) else [payload]

    async def create_food(
        self, payload: dict[str, str], *, profile_auth: FatSecretProfileAuth
    ) -> str:
        sdk = self._sdk(profile_auth=profile_auth)
        kwargs = {
            "brand_name": payload["brand_name"],
            "food_name": payload["food_name"],
            "serving_size": payload["serving_size"],
            "calories": _to_float(payload["calories"]),
            "fat": _to_float(payload["fat"]),
            "carbohydrate": _to_float(payload["carbohydrate"]),
            "protein": _to_float(payload["protein"]),
            "brand_type": payload.get("brand_type"),
            "serving_amount": payload.get("serving_amount"),
            "serving_amount_unit": payload.get("serving_amount_unit"),
            "fiber": _optional_float(payload.get("fiber")),
            "region": payload.get("region"),
            "language": payload.get("language"),
        }
        try:
            response_payload = await _to_thread(sdk.profile_foods.create_v2, **kwargs)
        except Exception as exc:
            raise _normalize_sdk_error(exc) from exc
        food_id = _extract_food_id(response_payload)
        if not food_id:
            raise FatSecretClientError("FatSecret food.create response is missing food_id")
        return food_id

    async def get_food_details(
        self, food_id: str, *, profile_auth: FatSecretProfileAuth
    ) -> FatSecretFoodDetails:
        sdk = self._sdk(profile_auth=profile_auth)
        try:
            response_payload = await _to_thread(
                sdk.foods.get_v1,
                food_id,
                region=self.settings.fatsecret_region,
                language=self.settings.fatsecret_language,
            )
        except Exception:
            try:
                response_payload = await _to_thread(
                    _raw_food_get,
                    sdk,
                    food_id,
                    region=self.settings.fatsecret_region,
                    language=self.settings.fatsecret_language,
                )
            except Exception as raw_exc:
                raise _normalize_sdk_error(raw_exc) from raw_exc
        return _food_details_from_response(response_payload, requested_food_id=food_id)

    async def create_diary_entry(
        self,
        *,
        food_id: str,
        serving_id: str,
        food_entry_name: str,
        meal: str,
        entry_date: date,
        profile_auth: FatSecretProfileAuth,
    ) -> FatSecretDiaryEntryDetails:
        sdk = self._sdk(profile_auth=profile_auth)
        date_int = _date_int(entry_date)
        params = {
            "method": "food_entry.create",
            "food_id": _numeric_id(food_id, "food_id"),
            "food_entry_name": food_entry_name,
            "serving_id": _numeric_id(serving_id, "serving_id"),
            "number_of_units": 1.0,
            "meal": meal,
            "date": date_int,
        }
        try:
            response_payload = await _to_thread(
                sdk._call,
                params,
                method="POST",
            )
        except Exception as exc:
            raise _normalize_sdk_error(exc) from exc
        return _diary_entry_from_response(
            response_payload,
            fallback_food_id=food_id,
            fallback_serving_id=serving_id,
            fallback_food_entry_name=food_entry_name,
            fallback_meal=meal,
            fallback_date_int=date_int,
        )

    def _sdk(self, profile_auth: FatSecretProfileAuth | None = None):
        consumer_key, consumer_secret = self.require_credentials()
        kwargs: dict[str, Any] = {
            "consumer_key": consumer_key,
            "consumer_secret": consumer_secret,
            "auth": "oauth1",
            "retries": False,
        }
        if profile_auth is not None:
            kwargs["session_token"] = (profile_auth.token, profile_auth.secret)
        if self.sdk_factory is not None:
            return self.sdk_factory(**kwargs)
        from fatsecret import Fatsecret

        return Fatsecret(**kwargs)

    def _lookup_sdk(self):
        if self.settings.fatsecret_client_id and self.settings.fatsecret_client_secret:
            kwargs: dict[str, Any] = {
                "consumer_key": self.settings.fatsecret_client_id,
                "consumer_secret": self.settings.fatsecret_client_secret,
                "auth": "oauth2",
                "scopes": ["premier"],
                "retries": False,
            }
            if self.sdk_factory is not None:
                return self.sdk_factory(**kwargs)
            from fatsecret import Fatsecret

            return Fatsecret(**kwargs)

        sdk = self._sdk()
        if self.sdk_factory is not None:
            return sdk

        # fatsecret 4.x initializes tokenless OAuth1 sessions with callback_uri="oob".
        # That parameter is appropriate during authorization, but it must not be included
        # in the signature for ordinary two-legged food lookup requests.
        from oauthlib.oauth1 import SIGNATURE_TYPE_QUERY
        from requests_oauthlib import OAuth1Session

        consumer_key, consumer_secret = self.require_credentials()
        headers = dict(sdk.session.headers)
        sdk.session = OAuth1Session(
            consumer_key,
            client_secret=consumer_secret,
            signature_type=SIGNATURE_TYPE_QUERY,
        )
        sdk.session.headers.update(headers)
        return sdk


def _extract_food_id(payload: dict[str, Any]) -> str | None:
    if isinstance(payload, str | int):
        return str(payload)
    food_id = payload.get("food_id")
    if isinstance(food_id, dict):
        value = food_id.get("value")
        return str(value) if value else None
    if food_id:
        return str(food_id)
    value = payload.get("value")
    if value:
        return str(value)
    return None


def _raw_food_get(sdk: Any, food_id: str, *, region: str | None, language: str | None) -> Any:
    params: dict[str, Any] = {"method": "food.get", "food_id": food_id}
    if region:
        params["region"] = region
    if language:
        params["language"] = language
    payload = sdk._call(params)
    return sdk._unwrap(payload, "food")


def _food_details_from_response(payload: Any, *, requested_food_id: str) -> FatSecretFoodDetails:
    if payload is None:
        return FatSecretFoodDetails(food_id=str(requested_food_id))
    food = _get_value(payload, "food") or payload
    serving = _select_serving(_servings_from_food(food))
    return FatSecretFoodDetails(
        food_id=str(_get_value(food, "food_id") or requested_food_id),
        food_name=_optional_string(_get_value(food, "food_name")),
        food_url=_optional_string(_get_value(food, "food_url")),
        serving_id=_optional_string(_get_value(serving, "serving_id")) if serving else None,
        serving_url=_optional_string(_get_value(serving, "serving_url")) if serving else None,
    )


def _diary_entry_from_response(
    payload: Any,
    *,
    fallback_food_id: str,
    fallback_serving_id: str,
    fallback_food_entry_name: str,
    fallback_meal: str,
    fallback_date_int: int,
) -> FatSecretDiaryEntryDetails:
    entry = _first_entry(payload)
    food_entry_id = _value_string(_get_value(entry, "food_entry_id"))
    food_id = _value_string(_get_value(entry, "food_id")) or fallback_food_id
    serving_id = _value_string(_get_value(entry, "serving_id")) or fallback_serving_id
    meal = _value_string(_get_value(entry, "meal")) or fallback_meal
    date_int = _get_value(entry, "date_int") or fallback_date_int
    food_entry_name = _value_string(_get_value(entry, "food_entry_name"))
    if not food_entry_id or not food_id or not serving_id or not meal or date_int is None:
        raise FatSecretClientError("FatSecret food_entry.create response is missing entry data")
    return FatSecretDiaryEntryDetails(
        food_entry_id=food_entry_id,
        food_id=food_id,
        serving_id=serving_id,
        food_entry_name=food_entry_name or fallback_food_entry_name,
        meal=str(meal).casefold(),
        date_int=int(date_int),
    )


def _first_entry(payload: Any) -> Any:
    entries = _get_value(payload, "food_entries")
    entry = _get_value(entries, "food_entry") if entries is not None else payload
    if isinstance(entry, list):
        if not entry:
            raise FatSecretClientError("FatSecret food_entry.create response is empty")
        return entry[0]
    if isinstance(entry, tuple):
        if not entry:
            raise FatSecretClientError("FatSecret food_entry.create response is empty")
        return entry[0]
    return entry


def _servings_from_food(food: Any) -> list[Any]:
    servings = _get_value(food, "servings")
    if servings is None:
        return []
    serving = _get_value(servings, "serving")
    if serving is None:
        serving = servings
    if isinstance(serving, list):
        return serving
    if isinstance(serving, tuple):
        return list(serving)
    return [serving]


def _select_serving(servings: list[Any]) -> Any | None:
    if not servings:
        return None
    for serving in servings:
        if _is_100g_serving(serving):
            return serving
    for serving in servings:
        if str(_get_value(serving, "is_default") or "").strip() == "1":
            return serving
    return servings[0]


def _is_100g_serving(serving: Any) -> bool:
    amount = str(_get_value(serving, "metric_serving_amount") or "").strip()
    unit = str(_get_value(serving, "metric_serving_unit") or "").strip().casefold()
    if unit == "g":
        try:
            if abs(float(amount) - 100.0) < 0.001:
                return True
        except ValueError:
            pass
    description = str(_get_value(serving, "serving_description") or "").strip().casefold()
    normalized_description = " ".join(description.replace(",", " ").split())
    return normalized_description in {"100 g", "100g"}


def _get_value(payload: Any, key: str) -> Any:
    if payload is None:
        return None
    if isinstance(payload, dict):
        return payload.get(key)
    return getattr(payload, key, None)


def _optional_string(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


def _value_string(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("value")
    return _optional_string(value)


def _profile_auth_from_response(profile: Any) -> FatSecretProfileAuth:
    if profile is None:
        raise FatSecretClientError("FatSecret profile auth response is empty")
    token = getattr(profile, "auth_token", None)
    secret = getattr(profile, "auth_secret", None)
    if isinstance(profile, dict):
        token = token or profile.get("auth_token")
        secret = secret or profile.get("auth_secret")
    if not token or not secret:
        raise FatSecretClientError("FatSecret profile auth response is missing token data")
    return FatSecretProfileAuth(token=str(token), secret=str(secret))


def _normalize_sdk_error(exc: Exception) -> FatSecretClientError:
    if isinstance(exc, FatSecretClientError):
        return exc
    code = getattr(exc, "code", None)
    message = getattr(exc, "message", None) or str(exc) or exc.__class__.__name__
    if code is not None:
        return FatSecretClientError(f"FatSecret error {code}: {message}")
    return FatSecretClientError(f"FatSecret request failed: {message}")


def is_invalid_profile_error(exc: Exception) -> bool:
    message = str(exc).casefold()
    return "error 106" in message or "invalid id" in message


def is_invalid_token_error(exc: Exception) -> bool:
    message = str(exc).casefold()
    return "error 9" in message or "invalid access token" in message or "oauth_token" in message


def _to_float(value: str) -> float:
    return float(value)


def _optional_float(value: str | None) -> float | None:
    return float(value) if value is not None else None


def _numeric_id(value: str, field_name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise FatSecretClientError(
            f"FatSecret diary entry requires numeric {field_name}: {value}"
        ) from exc


def _date_int(entry_date: date) -> int:
    return (entry_date - date(1970, 1, 1)).days


async def _to_thread(func, /, *args, **kwargs):
    return await asyncio.to_thread(func, *args, **kwargs)

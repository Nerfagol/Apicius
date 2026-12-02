from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.integrations.fatsecret.client import (
    FatSecretClient,
    FatSecretClientError,
    FatSecretFoodDetails,
    FatSecretProfileAuth,
    is_invalid_token_error,
)
from app.models.integrations import AppSetting, FatSecretExport, FatSecretExportStatus
from app.models.recipes import RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.services.telegram_messages import external_version_label

PROFILE_AUTH_SETTING_KEY = "fatsecret_profile_auth"


@dataclass(frozen=True)
class FatSecretExportResult:
    fatsecret_food_id: str
    already_exported: bool
    food_name: str | None = None
    food_url: str | None = None
    diary_url: str | None = None
    serving_id: str | None = None
    serving_url: str | None = None
    region: str | None = None
    language: str | None = None


class FatSecretExporter:
    def __init__(self, *, settings: Settings, client: FatSecretClient | None = None) -> None:
        self.settings = settings
        self.client = client or FatSecretClient(settings=settings)

    async def export_version(
        self,
        session: AsyncSession,
        version_id: uuid.UUID,
        *,
        requested_by: uuid.UUID | None = None,
    ) -> FatSecretExportResult:
        version = await self._get_version(session, version_id)
        if version.status != RecipeVersionStatus.CONFIRMED:
            raise ValueError("Only confirmed recipe versions can be exported to FatSecret")

        existing = await self._get_existing_export(
            session, version.id, version.content_revision
        )
        if (
            existing is not None
            and existing.status == FatSecretExportStatus.SUCCESS
            and existing.fatsecret_food_id
        ):
            if not _response_has_fatsecret_url(existing.response_payload):
                await self._refresh_existing_export_details(session, existing)
            return FatSecretExportResult(
                fatsecret_food_id=existing.fatsecret_food_id,
                already_exported=True,
                **_result_metadata(existing, settings=self.settings),
            )

        payload = build_food_create_payload(version, settings=self.settings)
        export = existing or FatSecretExport(
            recipe_version_id=version.id,
            content_revision=version.content_revision,
            requested_by=requested_by,
            status=FatSecretExportStatus.PENDING,
            request_payload=payload,
        )
        export.requested_by = requested_by
        export.status = FatSecretExportStatus.PENDING
        export.request_payload = payload
        export.response_payload = None
        export.error_message = None
        if existing is None:
            session.add(export)
        await session.flush()

        try:
            profile_auth = await self._get_profile_auth(session)
            try:
                food_id = await self.client.create_food(payload, profile_auth=profile_auth)
            except FatSecretClientError as exc:
                if not is_invalid_token_error(exc):
                    raise
                profile_auth = await self._refresh_profile_auth(session)
                food_id = await self.client.create_food(payload, profile_auth=profile_auth)
            details = await self._get_food_details_or_none(food_id, profile_auth=profile_auth)
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            export.status = FatSecretExportStatus.FAILED
            export.error_message = message
            export.response_payload = {"error": message}
            await session.flush()
            if isinstance(exc, FatSecretClientError):
                raise
            raise FatSecretClientError(message) from exc

        export.status = FatSecretExportStatus.SUCCESS
        export.fatsecret_food_id = food_id
        export.response_payload = _response_payload(
            food_id,
            details,
            request_payload=payload,
            settings=self.settings,
        )
        export.error_message = None
        await session.flush()
        return FatSecretExportResult(
            fatsecret_food_id=food_id,
            already_exported=False,
            **_result_metadata(export, settings=self.settings),
        )

    async def _get_profile_auth(self, session: AsyncSession) -> FatSecretProfileAuth:
        setting_auth = await self._get_cached_profile_auth(session)
        if setting_auth is not None:
            return setting_auth

        if (
            self.settings.fatsecret_profile_auth_token
            and self.settings.fatsecret_profile_auth_secret
        ):
            return FatSecretProfileAuth(
                token=self.settings.fatsecret_profile_auth_token,
                secret=self.settings.fatsecret_profile_auth_secret,
            )

        return await self._refresh_profile_auth(session)

    async def _refresh_profile_auth(self, session: AsyncSession) -> FatSecretProfileAuth:
        profile_auth = await self.client.get_or_create_profile_auth()
        await self._cache_profile_auth(session, profile_auth)
        return profile_auth

    async def _get_cached_profile_auth(
        self, session: AsyncSession
    ) -> FatSecretProfileAuth | None:
        setting = await session.get(AppSetting, PROFILE_AUTH_SETTING_KEY)
        if setting is not None:
            token = setting.value.get("auth_token")
            secret = setting.value.get("auth_secret")
            if token and secret:
                return FatSecretProfileAuth(token=str(token), secret=str(secret))
        return None

    async def _cache_profile_auth(
        self, session: AsyncSession, profile_auth: FatSecretProfileAuth
    ) -> None:
        setting = await session.get(AppSetting, PROFILE_AUTH_SETTING_KEY)
        if setting is None:
            setting = AppSetting(key=PROFILE_AUTH_SETTING_KEY, value={})
            session.add(setting)
        setting.value = {
            "auth_token": profile_auth.token,
            "auth_secret": profile_auth.secret,
            "profile_user_id": self.settings.fatsecret_profile_user_id,
        }
        await session.flush()

    async def _get_version(self, session: AsyncSession, version_id: uuid.UUID) -> RecipeVersion:
        version = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.id == version_id)
                .options(
                    selectinload(RecipeVersion.ingredients).selectinload(
                        RecipeIngredient.food_item
                    )
                )
            )
        ).scalar_one()
        return version

    async def _get_existing_export(
        self, session: AsyncSession, version_id: uuid.UUID, content_revision: int
    ) -> FatSecretExport | None:
        return (
            await session.execute(
                select(FatSecretExport).where(
                    FatSecretExport.recipe_version_id == version_id,
                    FatSecretExport.content_revision == content_revision,
                )
            )
        ).scalar_one_or_none()

    async def _refresh_existing_export_details(
        self, session: AsyncSession, export: FatSecretExport
    ) -> None:
        if not export.fatsecret_food_id:
            return
        try:
            profile_auth = await self._get_profile_auth(session)
        except FatSecretClientError:
            return
        details = await self._get_food_details_or_none(
            export.fatsecret_food_id, profile_auth=profile_auth
        )
        export.response_payload = _response_payload(
            export.fatsecret_food_id,
            details,
            request_payload=export.request_payload,
            settings=self.settings,
        )
        await session.flush()

    async def _get_food_details_or_none(
        self, food_id: str, *, profile_auth: FatSecretProfileAuth
    ) -> FatSecretFoodDetails | None:
        try:
            return await self.client.get_food_details(food_id, profile_auth=profile_auth)
        except FatSecretClientError:
            return None


def build_food_create_payload(version: RecipeVersion, *, settings: Settings) -> dict[str, str]:
    payload = {
        "food_name": f"{version.title} {external_version_label(version)}",
        "brand_name": settings.fatsecret_brand_name,
        "brand_type": settings.fatsecret_brand_type,
        "serving_size": "100 g",
        "serving_amount": "100",
        "serving_amount_unit": "g",
        "calories": _decimal_string(version.kcal_per_100g),
        "fat": _decimal_string(version.fat_per_100g),
        "carbohydrate": _decimal_string(version.carbs_per_100g),
        "protein": _decimal_string(version.protein_per_100g),
        "region": settings.fatsecret_region,
        "language": settings.fatsecret_language,
        "format": "json",
    }
    if version.fiber_per_100g is not None:
        payload["fiber"] = _decimal_string(version.fiber_per_100g)
    return payload


def _response_has_fatsecret_url(payload: dict | None) -> bool:
    if not payload:
        return False
    return bool(payload.get("diary_url") or payload.get("serving_url") or payload.get("food_url"))


def fatsecret_diary_url(food_id: str | None) -> str | None:
    if not food_id:
        return None
    return f"https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid={food_id}"


def _response_payload(
    food_id: str,
    details: FatSecretFoodDetails | None,
    *,
    request_payload: dict,
    settings: Settings,
) -> dict[str, str | None]:
    food_name = details.food_name if details and details.food_name else request_payload["food_name"]
    return {
        "food_id": food_id,
        "food_name": food_name,
        "food_url": details.food_url if details else None,
        "diary_url": fatsecret_diary_url(food_id),
        "serving_id": details.serving_id if details else None,
        "serving_url": details.serving_url if details else None,
        "region": settings.fatsecret_region,
        "language": settings.fatsecret_language,
    }


def _result_metadata(export: FatSecretExport, *, settings: Settings) -> dict[str, str | None]:
    payload = export.response_payload or {}
    return {
        "food_name": payload.get("food_name") or export.request_payload.get("food_name"),
        "food_url": payload.get("food_url"),
        "diary_url": payload.get("diary_url") or fatsecret_diary_url(export.fatsecret_food_id),
        "serving_id": payload.get("serving_id"),
        "serving_url": payload.get("serving_url"),
        "region": payload.get("region") or settings.fatsecret_region,
        "language": payload.get("language") or settings.fatsecret_language,
    }


def _decimal_string(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return str(normalized.quantize(Decimal("1")))
    return format(normalized, "f")

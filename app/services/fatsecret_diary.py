from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.integrations.fatsecret.client import (
    FatSecretClient,
    FatSecretClientError,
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
from app.models.recipes import RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.services.fatsecret_exporter import build_food_create_payload
from app.services.telegram_messages import external_version_label

FATSECRET_DIARY_MEALS = {"breakfast", "lunch", "dinner"}


@dataclass(frozen=True)
class FatSecretDiaryAddResult:
    food_entry_id: str
    fatsecret_food_id: str
    serving_id: str
    meal: str
    date_int: int
    amount_g: Decimal = Decimal("100.00")


class FatSecretDiaryService:
    def __init__(
        self,
        *,
        settings: Settings,
        client: FatSecretClient | None = None,
        today_provider: Callable[[ZoneInfo], date] | None = None,
    ) -> None:
        self.settings = settings
        self.client = client or FatSecretClient(settings=settings)
        self.today_provider = today_provider or _today_in_zone

    async def add_version_to_diary(
        self,
        session: AsyncSession,
        version_id: uuid.UUID,
        *,
        telegram_user_id: int,
        meal: str,
    ) -> FatSecretDiaryAddResult:
        normalized_meal = meal.casefold()
        if normalized_meal not in FATSECRET_DIARY_MEALS:
            raise ValueError("Meal must be breakfast, lunch, or dinner")

        profile_auth = self._profile_auth_for_telegram_user(telegram_user_id)
        entry_date = self.today_provider(_zone_info(self.settings.app_timezone))
        version = await self._get_version(session, version_id)
        if version.status != RecipeVersionStatus.CONFIRMED:
            raise ValueError("Only confirmed recipe versions can be added to FatSecret diary")

        user_export = await self._get_user_export(
            session, version.id, telegram_user_id, version.content_revision
        )
        if _usable_user_export(user_export):
            return await self._create_diary_entry(
                session,
                version=version,
                telegram_user_id=telegram_user_id,
                profile_auth=profile_auth,
                food_id=user_export.fatsecret_food_id,
                serving_id=user_export.serving_id,
                food_name=user_export.food_name or _version_food_name(version),
                meal=normalized_meal,
                entry_date=entry_date,
            )

        global_export = await self._get_global_export(
            session, version.id, version.content_revision
        )
        if _usable_global_export(global_export):
            try:
                result = await self._create_diary_entry(
                    session,
                    version=version,
                    telegram_user_id=telegram_user_id,
                    profile_auth=profile_auth,
                    food_id=global_export.fatsecret_food_id,
                    serving_id=global_export.response_payload["serving_id"],
                    food_name=_global_export_food_name(global_export, version),
                    meal=normalized_meal,
                    entry_date=entry_date,
                )
            except FatSecretClientError:
                result = None
            if result is not None:
                await self._save_user_export_from_existing(
                    session, version, telegram_user_id, global_export
                )
                return result

        user_export = await self._create_or_refresh_user_food_export(
            session, version, telegram_user_id, profile_auth, user_export
        )
        return await self._create_diary_entry(
            session,
            version=version,
            telegram_user_id=telegram_user_id,
            profile_auth=profile_auth,
            food_id=user_export.fatsecret_food_id,
            serving_id=user_export.serving_id,
            food_name=user_export.food_name or _version_food_name(version),
            meal=normalized_meal,
            entry_date=entry_date,
        )

    def _profile_auth_for_telegram_user(self, telegram_user_id: int) -> FatSecretProfileAuth:
        user_auth = self.settings.fatsecret_user_auths.get(telegram_user_id)
        if user_auth is None:
            raise FatSecretClientError(
                "FatSecret is not configured for your Telegram account"
            )
        return FatSecretProfileAuth(token=user_auth.auth_token, secret=user_auth.auth_secret)

    async def _get_version(self, session: AsyncSession, version_id: uuid.UUID) -> RecipeVersion:
        return (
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

    async def _get_user_export(
        self,
        session: AsyncSession,
        version_id: uuid.UUID,
        telegram_user_id: int,
        content_revision: int,
    ) -> FatSecretUserFoodExport | None:
        return (
            await session.execute(
                select(FatSecretUserFoodExport).where(
                    FatSecretUserFoodExport.recipe_version_id == version_id,
                    FatSecretUserFoodExport.telegram_user_id == telegram_user_id,
                    FatSecretUserFoodExport.content_revision == content_revision,
                )
            )
        ).scalar_one_or_none()

    async def _get_global_export(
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

    async def _save_user_export_from_existing(
        self,
        session: AsyncSession,
        version: RecipeVersion,
        telegram_user_id: int,
        global_export: FatSecretExport,
    ) -> None:
        existing = await self._get_user_export(
            session, version.id, telegram_user_id, version.content_revision
        )
        if existing is None:
            existing = FatSecretUserFoodExport(
                recipe_version_id=version.id,
                telegram_user_id=telegram_user_id,
                content_revision=version.content_revision,
                status=FatSecretExportStatus.SUCCESS,
                request_payload=global_export.request_payload or {},
            )
            session.add(existing)
        existing.status = FatSecretExportStatus.SUCCESS
        existing.fatsecret_food_id = global_export.fatsecret_food_id
        existing.serving_id = global_export.response_payload["serving_id"]
        existing.food_name = _global_export_food_name(global_export, version)
        existing.request_payload = global_export.request_payload or {}
        existing.response_payload = global_export.response_payload
        existing.error_message = None
        await session.flush()

    async def _create_or_refresh_user_food_export(
        self,
        session: AsyncSession,
        version: RecipeVersion,
        telegram_user_id: int,
        profile_auth: FatSecretProfileAuth,
        existing: FatSecretUserFoodExport | None,
    ) -> FatSecretUserFoodExport:
        payload = build_food_create_payload(version, settings=self.settings)
        export = existing or FatSecretUserFoodExport(
            recipe_version_id=version.id,
            telegram_user_id=telegram_user_id,
            content_revision=version.content_revision,
            status=FatSecretExportStatus.PENDING,
            request_payload=payload,
        )
        if existing is None:
            session.add(export)
        export.status = FatSecretExportStatus.PENDING
        export.request_payload = payload
        export.response_payload = None
        export.error_message = None
        await session.flush()

        try:
            food_id = await self.client.create_food(payload, profile_auth=profile_auth)
            details = await self.client.get_food_details(food_id, profile_auth=profile_auth)
            if not details.serving_id:
                raise FatSecretClientError(
                    "FatSecret did not return a 100 g serving for the exported food"
                )
        except FatSecretClientError as exc:
            export.status = FatSecretExportStatus.FAILED
            export.error_message = str(exc)
            export.response_payload = {"error": str(exc)}
            await session.flush()
            raise

        export.status = FatSecretExportStatus.SUCCESS
        export.fatsecret_food_id = food_id
        export.serving_id = details.serving_id
        export.food_name = details.food_name or payload["food_name"]
        export.response_payload = _user_export_payload(
            food_id=food_id, details=details, request_payload=payload, settings=self.settings
        )
        export.error_message = None
        await session.flush()
        return export

    async def _create_diary_entry(
        self,
        session: AsyncSession,
        *,
        version: RecipeVersion,
        telegram_user_id: int,
        profile_auth: FatSecretProfileAuth,
        food_id: str,
        serving_id: str,
        food_name: str,
        meal: str,
        entry_date: date,
    ) -> FatSecretDiaryAddResult:
        diary_entry = FatSecretDiaryEntry(
            recipe_version_id=version.id,
            telegram_user_id=telegram_user_id,
            fatsecret_food_id=food_id,
            serving_id=serving_id,
            meal=meal,
            date_int=fatsecret_date_int(entry_date),
            amount_g=Decimal("100.00"),
            status=FatSecretDiaryEntryStatus.PENDING,
        )
        session.add(diary_entry)
        await session.flush()

        try:
            created = await self.client.create_diary_entry(
                food_id=food_id,
                serving_id=serving_id,
                food_entry_name=food_name,
                meal=meal,
                entry_date=entry_date,
                profile_auth=profile_auth,
            )
        except FatSecretClientError as exc:
            diary_entry.status = FatSecretDiaryEntryStatus.FAILED
            diary_entry.error_message = str(exc)
            await session.flush()
            raise

        diary_entry.status = FatSecretDiaryEntryStatus.SUCCESS
        diary_entry.fatsecret_food_entry_id = created.food_entry_id
        diary_entry.fatsecret_food_id = created.food_id
        diary_entry.serving_id = created.serving_id
        diary_entry.meal = created.meal
        diary_entry.date_int = created.date_int
        diary_entry.error_message = None
        await session.flush()
        return FatSecretDiaryAddResult(
            food_entry_id=created.food_entry_id,
            fatsecret_food_id=created.food_id,
            serving_id=created.serving_id,
            meal=created.meal,
            date_int=created.date_int,
        )


def fatsecret_date_int(entry_date: date) -> int:
    return (entry_date - date(1970, 1, 1)).days


def _today_in_zone(zone: ZoneInfo) -> date:
    return datetime.now(zone).date()


def _zone_info(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown APP_TIMEZONE: {timezone_name}") from exc


def _usable_user_export(export: FatSecretUserFoodExport | None) -> bool:
    return bool(
        export
        and export.status == FatSecretExportStatus.SUCCESS
        and export.fatsecret_food_id
        and export.serving_id
    )


def _usable_global_export(export: FatSecretExport | None) -> bool:
    return bool(
        export
        and export.status == FatSecretExportStatus.SUCCESS
        and export.fatsecret_food_id
        and export.response_payload
        and export.response_payload.get("serving_id")
    )


def _version_food_name(version: RecipeVersion) -> str:
    return f"{version.title} {external_version_label(version)}"


def _global_export_food_name(export: FatSecretExport, version: RecipeVersion) -> str:
    payload = export.response_payload or {}
    return (
        payload.get("food_name")
        or export.request_payload.get("food_name")
        or _version_food_name(version)
    )


def _user_export_payload(
    *,
    food_id: str,
    details: FatSecretFoodDetails,
    request_payload: dict,
    settings: Settings,
) -> dict[str, str | None]:
    return {
        "food_id": food_id,
        "food_name": details.food_name or request_payload["food_name"],
        "food_url": details.food_url,
        "serving_id": details.serving_id,
        "serving_url": details.serving_url,
        "region": settings.fatsecret_region,
        "language": settings.fatsecret_language,
    }

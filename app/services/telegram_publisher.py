from __future__ import annotations

import uuid
from dataclasses import dataclass
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.models.integrations import TelegramChannelPost
from app.models.recipes import RecipeFamily, RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.services.telegram_messages import format_recipe_channel_message
from app.services.telegram_outbox import TelegramChannelNotConfigured
from app.services.telegram_recipe_photos import (
    TelegramRecipePhotoService,
    attach_channel_photo,
)
from app.services.telegram_ui import EMOJI_WEB, build_fatsecret_meal_rows, button_label


@dataclass(frozen=True)
class TelegramPostResult:
    channel_id: str
    message_id: str
    already_posted: bool
    updated_existing: bool = False


class AiogramTelegramSender:
    def __init__(self, bot_token: str) -> None:
        self.bot_token = bot_token

    async def send_message(self, *, chat_id, rich_message, reply_markup=None, photo=None):
        from aiogram import Bot

        bot = Bot(self.bot_token)
        try:
            return await bot.send_rich_message(
                chat_id=chat_id, rich_message=attach_channel_photo(rich_message, photo),
                reply_markup=reply_markup,
            )
        finally:
            await bot.session.close()

    async def edit_message(
        self, *, chat_id, message_id, rich_message, reply_markup=None, photo=None
    ):
        from aiogram import Bot

        bot = Bot(self.bot_token)
        try:
            return await bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                rich_message=attach_channel_photo(rich_message, photo),
                reply_markup=reply_markup,
            )
        finally:
            await bot.session.close()


class TelegramPublisher:
    def __init__(self, *, settings: Settings, sender=None) -> None:
        self.settings = settings
        if sender is not None:
            self.sender = sender
        elif settings.telegram_bot_token:
            self.sender = AiogramTelegramSender(settings.telegram_bot_token)
        else:
            self.sender = None

    async def post_version(
        self,
        session: AsyncSession,
        version_id: uuid.UUID,
        *,
        requested_by: uuid.UUID | None = None,
    ) -> TelegramPostResult:
        channel_id = self.settings.telegram_private_channel_id
        if not channel_id:
            raise TelegramChannelNotConfigured("Channel is not configured")
        if self.sender is None:
            raise TelegramChannelNotConfigured("Telegram bot token is not configured")

        version = await self._get_version(session, version_id)
        if version.status != RecipeVersionStatus.CONFIRMED:
            raise ValueError("Only confirmed recipe versions can be posted to Telegram")

        existing = (
            await session.execute(
                select(TelegramChannelPost).where(
                    TelegramChannelPost.recipe_version_id == version.id,
                    TelegramChannelPost.channel_id == channel_id,
                )
            )
        ).scalar_one_or_none()
        photo = await TelegramRecipePhotoService(self.settings).photo_for_version(version)
        photo_sha256 = photo.sha256 if photo else None
        photo_kwargs = {"photo": photo} if photo is not None else {}
        rich_message = format_recipe_channel_message(
            version,
            tags=version.family.tag_names,
            planning_labels=version.family.planning_label_names,
            has_photo=photo is not None,
        )
        if (
            existing is not None
            and existing.synced_content_revision == version.content_revision
            and (existing.payload or {}).get("rich_message") == rich_message
            and (existing.payload or {}).get("photo_sha256") == photo_sha256
            and (existing.payload or {}).get("buttons") == self._button_payload(version)
        ):
            return TelegramPostResult(
                channel_id=existing.channel_id,
                message_id=existing.message_id,
                already_posted=True,
            )

        reply_markup = self._build_reply_markup(version)
        if existing is not None:
            await self.sender.edit_message(
                chat_id=existing.channel_id,
                message_id=existing.message_id,
                rich_message=rich_message,
                reply_markup=reply_markup,
                **photo_kwargs,
            )
            existing.synced_content_revision = version.content_revision
            existing.payload = {
                "rich_message": rich_message,
                "photo_sha256": photo_sha256,
                "requested_by": str(requested_by) if requested_by else None,
                "buttons": self._button_payload(version),
            }
            await session.flush()
            return TelegramPostResult(
                channel_id=existing.channel_id,
                message_id=existing.message_id,
                already_posted=False,
                updated_existing=True,
            )

        sent = await self.sender.send_message(
            chat_id=channel_id, rich_message=rich_message, reply_markup=reply_markup,
            **photo_kwargs,
        )
        post = TelegramChannelPost(
            recipe_version_id=version.id,
            channel_id=channel_id,
            message_id=str(sent.message_id),
            synced_content_revision=version.content_revision,
            payload={
                "rich_message": rich_message,
                "photo_sha256": photo_sha256,
                "requested_by": str(requested_by) if requested_by else None,
                "buttons": self._button_payload(version),
            },
        )
        session.add(post)
        await session.flush()
        return TelegramPostResult(
            channel_id=channel_id, message_id=post.message_id, already_posted=False
        )

    async def _get_version(self, session: AsyncSession, version_id: uuid.UUID) -> RecipeVersion:
        version = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.id == version_id)
                .options(
                    selectinload(RecipeVersion.ingredients).selectinload(
                        RecipeIngredient.food_item
                    ),
                    selectinload(RecipeVersion.family).selectinload(RecipeFamily.tags),
                    selectinload(RecipeVersion.family).selectinload(
                        RecipeFamily.planning_labels
                    ),
                )
            )
        ).scalar_one()
        return version

    def _version_url(self, version: RecipeVersion) -> str:
        return (
            f"{self.settings.app_base_url.rstrip('/')}/login?"
            f"{urlencode({'next': f'/versions/{version.id}'})}"
        )

    def _button_payload(self, version: RecipeVersion) -> list[list[dict[str, str]]]:
        url = self._version_url(version)
        rows = [
            [
                {
                    "text": button.text,
                    "callback_data": button.callback_data,
                }
                for button in row
            ]
            for row in build_fatsecret_meal_rows(version.id)
        ]
        rows.append([{"text": button_label("Open in Web", EMOJI_WEB), "url": url}])
        return rows

    def _build_reply_markup(self, version: RecipeVersion):
        try:
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
        except ImportError:
            return None
        return InlineKeyboardMarkup(
            inline_keyboard=[
                *build_fatsecret_meal_rows(version.id),
                [
                    InlineKeyboardButton(
                        text=button_label("Open in Web", EMOJI_WEB),
                        url=self._version_url(version),
                    )
                ],
            ]
        )

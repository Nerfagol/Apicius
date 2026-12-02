from __future__ import annotations

import asyncio
import hashlib
import io
import logging
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from aiogram.types import BufferedInputFile, InputMediaPhoto, InputRichMessageMedia
from PIL import Image, ImageFilter, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.models.recipes import RecipeFamily, RecipeVersion, RecipeVersionStatus
from app.services.recipe_cover_images import (
    MAX_RECIPE_COVER_BYTES,
    RecipeCoverImageError,
    RecipeCoverImageService,
    _normalize_cover,
)

logger = logging.getLogger(__name__)
COVER_GENERATION_TIMEOUT = 90
CHANNEL_PREVIEW_SIZE = (1200, 338)


@dataclass(frozen=True)
class ChannelRecipePhoto:
    content: bytes
    sha256: str


def attach_channel_photo(rich_message: dict, photo: ChannelRecipePhoto | None) -> dict:
    if photo is None:
        return rich_message
    return {
        **rich_message,
        "media": [
            InputRichMessageMedia(
                id="recipe_cover",
                media=InputMediaPhoto(
                    media=BufferedInputFile(photo.content, filename="recipe-cover.jpg")
                ),
            )
        ],
    }


def _read_jpeg(path: Path) -> ChannelRecipePhoto:
    if path.stat().st_size > MAX_RECIPE_COVER_BYTES:
        raise RecipeCoverImageError("Recipe image is too large")
    content = path.read_bytes()
    if len(content) > MAX_RECIPE_COVER_BYTES:
        raise RecipeCoverImageError("Recipe image is too large")
    # Reuse existing format/dimension validation and bounded cover normalization.
    normalized = _normalize_cover(content)
    with Image.open(io.BytesIO(normalized)) as image:
        image = image.convert("RGB")
        # A wider aspect ratio reduces Telegram's displayed height. Keep the whole
        # cover in the center rather than cropping off the dish or distorting it.
        backdrop = ImageOps.fit(image, CHANNEL_PREVIEW_SIZE).filter(ImageFilter.GaussianBlur(24))
        preview = ImageOps.contain(image, CHANNEL_PREVIEW_SIZE, Image.Resampling.LANCZOS)
        backdrop.paste(preview, ((backdrop.width - preview.width) // 2, 0))
        output = io.BytesIO()
        backdrop.save(output, format="JPEG", quality=88)
    jpeg = output.getvalue()
    return ChannelRecipePhoto(content=jpeg, sha256=hashlib.sha256(jpeg).hexdigest())


class TelegramRecipePhotoService:
    def __init__(self, settings: Settings, *, cover_service=None) -> None:
        self.settings = settings
        self.covers = cover_service or RecipeCoverImageService(settings)

    async def _read(self, relative_path: str | None) -> ChannelRecipePhoto | None:
        if not relative_path:
            return None
        try:
            path = self.covers.resolve_path(relative_path)
            return await asyncio.to_thread(_read_jpeg, path)
        except (RecipeCoverImageError, OSError):
            logger.warning("Channel recipe cover is unavailable; continuing without it")
            return None

    async def photo_for_version(self, version: RecipeVersion) -> ChannelRecipePhoto | None:
        return await self._read(version.family.cover_image_path)

    async def ensure_cover(self, session_factory, version_id: UUID) -> None:
        """Persist a missing cover before delivery so outbox retries reuse it."""
        if not self.settings.gemini_api_key or not self.settings.telegram_private_channel_id:
            return
        async with session_factory() as session:
            version = (
                await session.execute(
                    select(RecipeVersion)
                    .where(RecipeVersion.id == version_id)
                    .options(selectinload(RecipeVersion.ingredients))
                )
            ).scalar_one_or_none()
            if version is None or version.status != RecipeVersionStatus.CONFIRMED:
                return
            # Multiple versions/publications share one family cover. Serialize creation
            # across workers and web uploads without changing an existing valid cover.
            family = (
                await session.execute(
                    select(RecipeFamily)
                    .where(RecipeFamily.id == version.recipe_family_id)
                    .with_for_update()
                )
            ).scalar_one()
            if await self._read(family.cover_image_path) is not None:
                return
            try:
                replacement = await asyncio.wait_for(
                    self.covers.replace_with_generated(family, version),
                    timeout=COVER_GENERATION_TIMEOUT,
                )
            except (RecipeCoverImageError, OSError, TimeoutError):
                logger.warning("Channel recipe cover generation unavailable; posting without photo")
                return
            try:
                await session.commit()
            except BaseException:
                await session.rollback()
                await self.covers.discard(replacement.current_path)
                raise
            # Superseded corrupt/missing files may be removed only after commit.
            try:
                await self.covers.discard(replacement.previous_path)
            except OSError:
                logger.warning("Superseded channel recipe cover cleanup failed")

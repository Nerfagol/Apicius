from __future__ import annotations

import asyncio
import io
import os
import threading
import time
import warnings
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings
from app.integrations.gemini.image_generator import (
    GeminiRecipeImageGenerator,
    GeminiRecipeImageGeneratorError,
    RecipeImageIngredient,
)
from app.models.recipes import RecipeCoverSource, RecipeFamily, RecipeVersion
from app.services.instructions_formatting import instruction_source_to_telegram_text

MAX_RECIPE_COVER_BYTES = 10 * 1024 * 1024
MAX_RECIPE_COVER_PIXELS = 40_000_000
RECIPE_COVER_SIZE = (1200, 675)
PENDING_COVER_MAX_AGE = 2 * 60 * 60
_PENDING_LOCK = threading.Lock()
ALLOWED_RECIPE_COVER_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}


class RecipeCoverImageError(ValueError):
    pass


@dataclass(frozen=True)
class RecipeCoverReplacement:
    previous_path: str | None
    current_path: str


class RecipeCoverImageService:
    def __init__(self, settings: Settings, *, generator=None) -> None:
        self.upload_root = Path(settings.upload_dir).resolve()
        self.pending_signer = URLSafeTimedSerializer(
            settings.secret_key, salt="recipe-cover-draft-v1"
        )
        self.generator = generator or GeminiRecipeImageGenerator(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model_image,
        )

    async def prepare_upload(
        self, user_id: UUID, *, image_bytes: bytes, declared_mime_type: str | None
    ) -> str:
        if declared_mime_type not in ALLOWED_RECIPE_COVER_MIME_TYPES:
            raise RecipeCoverImageError("Choose a JPEG, PNG, or WebP image")
        return await self._prepare(user_id, image_bytes, RecipeCoverSource.UPLOAD)

    async def prepare_generated(
        self,
        user_id: UUID,
        *,
        title: str,
        category: str,
        ingredients: list[RecipeImageIngredient],
        cooking_instructions: str | None,
    ) -> str:
        if not title.strip():
            raise RecipeCoverImageError("Enter a recipe name before generating an image")
        try:
            generated = await self.generator.generate(
                title=title.strip(),
                category=category,
                ingredients=ingredients,
                cooking_instructions=cooking_instructions,
            )
        except GeminiRecipeImageGeneratorError as exc:
            raise RecipeCoverImageError(
                "The image could not be generated. Please try again."
            ) from exc
        return await self._prepare(user_id, generated.image_bytes, RecipeCoverSource.GEMINI)

    async def _prepare(self, user_id: UUID, image_bytes: bytes, source: RecipeCoverSource) -> str:
        if not image_bytes or len(image_bytes) > MAX_RECIPE_COVER_BYTES:
            raise RecipeCoverImageError("Recipe images must be valid images, 10 MB or smaller")
        normalized = await asyncio.to_thread(_normalize_cover, image_bytes)
        draft_id = uuid4()
        path = self.resolve_path(f"recipe-cover-drafts/{user_id}/{draft_id}.webp")
        await asyncio.to_thread(_store_pending, path, normalized)
        return self.pending_signer.dumps(
            {"user": str(user_id), "draft": str(draft_id), "source": source.value}
        )

    def _pending_details(self, token: str, user_id: UUID) -> tuple[Path, RecipeCoverSource]:
        try:
            payload = self.pending_signer.loads(token, max_age=PENDING_COVER_MAX_AGE)
            if payload["user"] != str(user_id):
                raise ValueError("Wrong owner")
            draft_id = UUID(payload["draft"])
            source = RecipeCoverSource(payload["source"])
            return self.resolve_path(f"recipe-cover-drafts/{user_id}/{draft_id}.webp"), source
        except (BadSignature, SignatureExpired, ValueError, KeyError, TypeError) as exc:
            raise RecipeCoverImageError(
                "The selected image is invalid or expired. Choose an image again."
            ) from exc

    async def pending_image(self, token: str, user_id: UUID) -> tuple[bytes, RecipeCoverSource]:
        path, source = self._pending_details(token, user_id)
        try:
            content = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError as exc:
            raise RecipeCoverImageError(
                "The selected image expired. Choose an image again."
            ) from exc
        return content, source

    async def apply_pending(
        self, family: RecipeFamily, token: str, user_id: UUID
    ) -> RecipeCoverReplacement:
        content, source = await self.pending_image(token, user_id)
        return await self._replace(family, image_bytes=content, source=source)

    async def discard_pending(self, token: str, user_id: UUID) -> None:
        try:
            path, _source = self._pending_details(token, user_id)
        except RecipeCoverImageError:
            return
        await asyncio.to_thread(_discard_pending_file, path, self.upload_root)

    async def replace_with_upload(
        self,
        family: RecipeFamily,
        *,
        image_bytes: bytes,
        declared_mime_type: str | None,
    ) -> RecipeCoverReplacement:
        if declared_mime_type not in ALLOWED_RECIPE_COVER_MIME_TYPES:
            raise RecipeCoverImageError("Choose a JPEG, PNG, or WebP image")
        return await self._replace(
            family,
            image_bytes=image_bytes,
            source=RecipeCoverSource.UPLOAD,
        )

    async def replace_with_generated(
        self,
        family: RecipeFamily,
        latest: RecipeVersion,
    ) -> RecipeCoverReplacement:
        try:
            generated = await self.generator.generate(
                title=latest.title or family.title,
                category=family.category,
                ingredients=[
                    RecipeImageIngredient(
                        name=ingredient.resolved_name or ingredient.raw_text,
                        mass_g=ingredient.mass_g,
                    )
                    for ingredient in latest.ingredients
                ],
                cooking_instructions=instruction_source_to_telegram_text(latest.comment),
            )
        except GeminiRecipeImageGeneratorError as exc:
            raise RecipeCoverImageError(str(exc)) from exc
        return await self._replace(
            family,
            image_bytes=generated.image_bytes,
            source=RecipeCoverSource.GEMINI,
        )

    async def _replace(
        self,
        family: RecipeFamily,
        *,
        image_bytes: bytes,
        source: RecipeCoverSource,
    ) -> RecipeCoverReplacement:
        if len(image_bytes) > MAX_RECIPE_COVER_BYTES:
            raise RecipeCoverImageError("Recipe images must be 10 MB or smaller")
        if not image_bytes:
            raise RecipeCoverImageError("Choose a JPEG, PNG, or WebP image")
        normalized = await asyncio.to_thread(_normalize_cover, image_bytes)

        family_id = family.id
        if family_id is None:
            raise RecipeCoverImageError("Save the recipe family before adding an image")
        relative_path = (Path("recipe-covers") / str(family_id) / f"{uuid4().hex}.webp").as_posix()
        destination = self.resolve_path(relative_path)
        await asyncio.to_thread(_atomic_write, destination, normalized)

        previous_path = family.cover_image_path
        family.cover_image_path = relative_path
        family.cover_image_source = source.value
        family.cover_image_updated_at = datetime.now(UTC)
        return RecipeCoverReplacement(
            previous_path=previous_path,
            current_path=relative_path,
        )

    def resolve_path(self, relative_path: str) -> Path:
        requested = Path(relative_path)
        if requested.is_absolute():
            raise RecipeCoverImageError("Invalid recipe image path")
        resolved = (self.upload_root / requested).resolve()
        if resolved != self.upload_root and self.upload_root not in resolved.parents:
            raise RecipeCoverImageError("Invalid recipe image path")
        return resolved

    async def discard(self, relative_path: str | None) -> None:
        if not relative_path:
            return
        try:
            path = self.resolve_path(relative_path)
        except RecipeCoverImageError:
            return
        await asyncio.to_thread(_discard_file, path, self.upload_root)


def _normalize_cover(image_bytes: bytes) -> bytes:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(image_bytes), formats=("JPEG", "PNG", "WEBP")) as source:
                if source.format not in {"JPEG", "PNG", "WEBP"}:
                    raise RecipeCoverImageError("Choose a JPEG, PNG, or WebP image")
                if source.width * source.height > MAX_RECIPE_COVER_PIXELS:
                    raise RecipeCoverImageError("The recipe image dimensions are too large")
                source.load()
                image = ImageOps.exif_transpose(source).convert("RGBA")
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise RecipeCoverImageError("Choose a valid JPEG, PNG, or WebP image") from exc
    background = Image.new("RGBA", image.size, (248, 250, 252, 255))
    background.alpha_composite(image)
    fitted = ImageOps.fit(
        background.convert("RGB"),
        RECIPE_COVER_SIZE,
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    )
    output = io.BytesIO()
    fitted.save(output, format="WEBP", quality=84, method=6)
    return output.getvalue()


def _atomic_write(destination: Path, content: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".tmp")
    temporary.write_bytes(content)
    os.replace(temporary, destination)


def _discard_file(path: Path, upload_root: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return
    parent = path.parent
    while parent != upload_root and upload_root in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _store_pending(destination: Path, content: bytes) -> None:
    # One process serves the app; serialize cleanup/write across request threads.
    with _PENDING_LOCK:
        destination.parent.mkdir(parents=True, exist_ok=True)
        files = sorted(destination.parent.glob("*.webp"), key=lambda path: path.stat().st_mtime)
        now = time.time()
        for path in files:
            if now - path.stat().st_mtime > PENDING_COVER_MAX_AGE:
                path.unlink(missing_ok=True)
        remaining = [path for path in files if path.exists()]
        if len(remaining) >= 5:
            raise RecipeCoverImageError(
                "You have five pending images. Close unused previews or try again later."
            )
        _atomic_write(destination, content)


def _discard_pending_file(path: Path, upload_root: Path) -> None:
    with _PENDING_LOCK:
        _discard_file(path, upload_root)

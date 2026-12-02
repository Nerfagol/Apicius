from __future__ import annotations

import asyncio
import io
import os
import warnings
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from PIL import Image, UnidentifiedImageError

from app.config import Settings
from app.observability import timed

MAX_LABEL_PHOTO_BYTES = 10 * 1024 * 1024
MAX_LABEL_PHOTO_PIXELS = 40_000_000
ALLOWED_LABEL_PHOTO_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}


class LabelPhotoUploadError(ValueError):
    pass


@dataclass(frozen=True)
class ValidatedLabelPhoto:
    image_bytes: bytes
    mime_type: str
    extension: str


class LabelPhotoUploadService:
    def __init__(self, settings: Settings) -> None:
        self.upload_root = Path(settings.upload_dir).resolve()

    @timed("label.validate")
    async def validate(
        self, image_bytes: bytes, *, declared_mime_type: str | None
    ) -> ValidatedLabelPhoto:
        if declared_mime_type not in ALLOWED_LABEL_PHOTO_MIME_TYPES:
            raise LabelPhotoUploadError("Choose a JPEG, PNG, or WebP label photo")
        if not image_bytes:
            raise LabelPhotoUploadError("Choose a JPEG, PNG, or WebP label photo")
        if len(image_bytes) > MAX_LABEL_PHOTO_BYTES:
            raise LabelPhotoUploadError("Label photos must be 10 MB or smaller")
        return await asyncio.to_thread(
            _validate_image, image_bytes, declared_mime_type
        )

    @timed("label.store")
    async def store(self, photo_id: UUID, photo: ValidatedLabelPhoto) -> str:
        relative_path = (
            Path("label-photos") / str(photo_id) / f"original.{photo.extension}"
        ).as_posix()
        destination = self.resolve_path(relative_path)
        await asyncio.to_thread(_atomic_write, destination, photo.image_bytes)
        return relative_path

    def resolve_path(self, relative_path: str) -> Path:
        requested = Path(relative_path)
        if requested.is_absolute():
            raise LabelPhotoUploadError("Invalid label photo path")
        resolved = (self.upload_root / requested).resolve()
        if resolved != self.upload_root and self.upload_root not in resolved.parents:
            raise LabelPhotoUploadError("Invalid label photo path")
        return resolved


def _validate_image(
    image_bytes: bytes, declared_mime_type: str
) -> ValidatedLabelPhoto:
    expected_formats = {
        "image/jpeg": "JPEG",
        "image/png": "PNG",
        "image/webp": "WEBP",
    }
    extensions = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(
                io.BytesIO(image_bytes), formats=("JPEG", "PNG", "WEBP")
            ) as source:
                if source.format not in extensions:
                    raise LabelPhotoUploadError(
                        "Choose a JPEG, PNG, or WebP label photo"
                    )
                if source.format != expected_formats[declared_mime_type]:
                    raise LabelPhotoUploadError(
                        "The file type does not match the label photo"
                    )
                if source.width * source.height > MAX_LABEL_PHOTO_PIXELS:
                    raise LabelPhotoUploadError(
                        "The label photo dimensions exceed 40 megapixels"
                    )
                source.load()
                extension = extensions[source.format]
    except LabelPhotoUploadError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise LabelPhotoUploadError(
            "Choose a valid JPEG, PNG, or WebP label photo"
        ) from exc
    return ValidatedLabelPhoto(
        image_bytes=image_bytes,
        mime_type=declared_mime_type,
        extension=extension,
    )


def _atomic_write(destination: Path, content: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_bytes(content)
    os.replace(temporary, destination)

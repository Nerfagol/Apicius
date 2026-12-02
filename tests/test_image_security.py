from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image

from app.config import Settings
from app.models.recipes import RecipeFamily
from app.services.label_photo_uploads import LabelPhotoUploadError, LabelPhotoUploadService
from app.services.recipe_cover_images import RecipeCoverImageError, RecipeCoverImageService


@pytest.fixture
def unsupported_image_plugin_entries(monkeypatch):
    Image.init()
    monkeypatch.setattr(Image, "ID", list(Image.ID))
    monkeypatch.setattr(Image, "OPEN", dict(Image.OPEN))
    entries = []

    def open_unsupported(fp, filename):
        entries.append(True)
        raise SyntaxError("Synthetic unsupported image")

    Image.register_open(
        "AUDIT_UNSUPPORTED", open_unsupported,
        lambda prefix: prefix.startswith(b"AUDIT_"),
    )
    return entries


@pytest.mark.asyncio
async def test_label_validation_never_enters_an_unsupported_image_parser(
    tmp_path, unsupported_image_plugin_entries
):
    service = LabelPhotoUploadService(Settings(_env_file=None, upload_dir=str(tmp_path)))
    with pytest.raises(LabelPhotoUploadError):
        await service.validate(b"AUDIT_UNSUPPORTED", declared_mime_type="image/png")

    assert unsupported_image_plugin_entries == []


@pytest.mark.asyncio
async def test_cover_validation_never_enters_an_unsupported_image_parser(
    tmp_path, unsupported_image_plugin_entries
):
    service = RecipeCoverImageService(Settings(_env_file=None, upload_dir=str(tmp_path)))
    family = RecipeFamily(id=uuid4(), title="Synthetic audit recipe")
    with pytest.raises(RecipeCoverImageError):
        await service.replace_with_upload(
            family, image_bytes=b"AUDIT_UNSUPPORTED", declared_mime_type="image/png"
        )

    assert unsupported_image_plugin_entries == []
    assert not any(path.is_file() for path in tmp_path.rglob("*"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("format_name", "mime_type"),
    [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp")],
)
async def test_allowed_formats_still_validate_and_normalize(tmp_path, format_name, mime_type):
    output = BytesIO()
    Image.new("RGB", (48, 32), (100, 80, 60)).save(output, format=format_name)
    raw = output.getvalue()
    settings = Settings(_env_file=None, upload_dir=str(tmp_path))
    label = await LabelPhotoUploadService(settings).validate(raw, declared_mime_type=mime_type)
    assert label.mime_type == mime_type
    assert label.image_bytes == raw

    covers = RecipeCoverImageService(settings)
    family = RecipeFamily(id=uuid4(), title="Synthetic audit recipe")
    replacement = await covers.replace_with_upload(
        family, image_bytes=raw, declared_mime_type=mime_type
    )
    with Image.open(covers.resolve_path(replacement.current_path)) as cover:
        assert cover.format == "WEBP"
        assert cover.size == (1200, 675)

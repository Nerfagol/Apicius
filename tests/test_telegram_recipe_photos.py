from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import Settings
from app.integrations.gemini.image_generator import GeneratedRecipeImage
from app.models.recipes import RecipeCoverSource, RecipeFamily
from app.services.recipe_cover_images import RecipeCoverImageError, RecipeCoverImageService
from app.services.recipe_service import RecipeIngredientInput, RecipeService
from app.services.telegram_jobs import TelegramJobWorker, enqueue_channel_publish
from app.services.telegram_publisher import TelegramPublisher
from app.services.telegram_recipe_photos import TelegramRecipePhotoService


def png_bytes():
    stream = BytesIO()
    Image.new("RGB", (320, 180), (180, 100, 40)).save(stream, "PNG")
    return stream.getvalue()


def settings(tmp_path, *, configured=True):
    return Settings(
        _env_file=None,
        upload_dir=str(tmp_path),
        secret_key="synthetic",
        gemini_api_key="synthetic-key" if configured else None,
        telegram_private_channel_id="@synthetic",
        telegram_bot_token="123456:synthetic",
    )


async def recipe(session, seed, *, confirmed=True):
    food = await seed("chicken", kcal=120, protein=23, fat=2.6, carbs=0)
    version = await RecipeService().create_family_with_draft_version(
        session,
        title="Chicken",
        final_weight_g=Decimal("430"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=food.id,
                raw_text="chicken",
                mass_g=Decimal("500"),
            )
        ],
        comment="Cook until done.",
    )
    if confirmed:
        await RecipeService().confirm_version(session, version.id)
    await session.commit()
    await session.refresh(version, attribute_names=["family"])
    return version


def photo_service(tmp_path, *, configured=True):
    config = settings(tmp_path, configured=configured)
    generator = SimpleNamespace(
        generate=AsyncMock(
            return_value=GeneratedRecipeImage(
                image_bytes=png_bytes(),
                mime_type="image/png",
            )
        )
    )
    covers = RecipeCoverImageService(config, generator=generator)
    return TelegramRecipePhotoService(config, cover_service=covers), covers, generator, config


@pytest.mark.asyncio
async def test_existing_uploaded_site_cover_is_embedded_without_generation(
    tmp_path,
    async_session,
    seed_food_item,
):
    version = await recipe(async_session, seed_food_item)
    service, covers, generator, _config = photo_service(tmp_path)
    await covers.replace_with_upload(
        version.family,
        image_bytes=png_bytes(),
        declared_mime_type="image/png",
    )
    await async_session.commit()
    original_path = version.family.cover_image_path
    factory = async_sessionmaker(async_session.bind, expire_on_commit=False)
    await service.ensure_cover(factory, version.id)
    photo = await service.photo_for_version(version)
    assert photo is not None
    with Image.open(BytesIO(photo.content)) as image:
        assert image.format == "JPEG"
        assert image.size == (1200, 338)
    with Image.open(covers.resolve_path(original_path)) as original:
        assert original.size == (1200, 675)
    assert (await service.photo_for_version(version)).sha256 == photo.sha256
    assert version.family.cover_image_path == original_path
    generator.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_generated_missing_cover_is_saved_and_reused_after_delivery_failure(
    tmp_path,
    async_session,
    seed_food_item,
):
    version = await recipe(async_session, seed_food_item)
    service, covers, generator, config = photo_service(tmp_path)
    factory = async_sessionmaker(async_session.bind, expire_on_commit=False)
    await service.ensure_cover(factory, version.id)
    await async_session.refresh(version.family)
    saved_path = version.family.cover_image_path
    assert saved_path and covers.resolve_path(saved_path).is_file()
    assert version.family.cover_image_source == RecipeCoverSource.GEMINI.value
    assert generator.generate.call_args.kwargs["title"] == "Chicken"
    sender = SimpleNamespace(send_message=AsyncMock(side_effect=ValueError("delivery failed")))
    with pytest.raises(ValueError, match="delivery failed"):
        await TelegramPublisher(settings=config, sender=sender).post_version(
            async_session, version.id
        )
    version_id, family_id = version.id, version.recipe_family_id
    await async_session.rollback()
    await service.ensure_cover(factory, version_id)
    generator.generate.assert_awaited_once()
    async with factory() as session:
        family = await session.get(RecipeFamily, family_id)
        assert family.cover_image_path == saved_path


@pytest.mark.asyncio
@pytest.mark.parametrize("configured,confirmed", [(False, True), (True, False)])
async def test_generation_requires_configuration_and_confirmed_recipe(
    tmp_path,
    async_session,
    seed_food_item,
    configured,
    confirmed,
):
    version = await recipe(async_session, seed_food_item, confirmed=confirmed)
    service, _covers, generator, _config = photo_service(tmp_path, configured=configured)
    await service.ensure_cover(
        async_sessionmaker(async_session.bind, expire_on_commit=False),
        version.id,
    )
    generator.generate.assert_not_awaited()
    assert await service.photo_for_version(version) is None


@pytest.mark.asyncio
async def test_failed_generation_allows_post_without_photo(tmp_path, async_session, seed_food_item):
    version = await recipe(async_session, seed_food_item)
    service, covers, generator, config = photo_service(tmp_path)
    covers.replace_with_generated = AsyncMock(side_effect=RecipeCoverImageError("unavailable"))
    await service.ensure_cover(async_sessionmaker(async_session.bind), version.id)
    assert await service.photo_for_version(version) is None
    sender = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=123)))
    await TelegramPublisher(settings=config, sender=sender).post_version(async_session, version.id)
    assert "<img" not in sender.send_message.call_args.kwargs["rich_message"]["html"]
    assert not sender.send_message.call_args.kwargs.get("photo")


@pytest.mark.asyncio
async def test_photo_reader_rejects_outside_paths_and_corrupt_images(
    tmp_path,
    async_session,
    seed_food_item,
):
    version = await recipe(async_session, seed_food_item)
    service, _covers, _generator, _config = photo_service(tmp_path)
    version.family.cover_image_path = "../outside.jpg"
    assert await service.photo_for_version(version) is None
    (tmp_path / "broken.webp").write_bytes(b"not an image")
    version.family.cover_image_path = "broken.webp"
    assert await service.photo_for_version(version) is None


@pytest.mark.asyncio
async def test_queued_post_generates_then_attaches_photo_once(
    monkeypatch,
    tmp_path,
    async_session,
    seed_food_item,
):
    version = await recipe(async_session, seed_food_item)
    service, _covers, generator, config = photo_service(tmp_path)
    monkeypatch.setattr(
        "app.services.telegram_jobs.TelegramRecipePhotoService", lambda settings: service
    )
    bot = SimpleNamespace(
        send_rich_message=AsyncMock(return_value=SimpleNamespace(message_id=123)),
        edit_message_text=AsyncMock(),
    )
    worker = TelegramJobWorker(
        settings=config,
        bot=bot,
        dispatcher=None,
        session_factory=async_sessionmaker(async_session.bind, expire_on_commit=False),
    )
    await enqueue_channel_publish(async_session, version.id)
    await async_session.commit()
    assert await worker.process_outbox_once()
    bot.send_rich_message.assert_awaited_once()
    rich = bot.send_rich_message.call_args.kwargs["rich_message"]
    assert '<img src="tg://photo?id=recipe_cover"/>' in rich["html"]
    assert rich["media"][0].id == "recipe_cover"
    assert rich["media"][0].media.media.filename.endswith(".jpg")
    await enqueue_channel_publish(async_session, version.id)
    await async_session.commit()
    assert await worker.process_outbox_once()
    generator.generate.assert_awaited_once()
    bot.send_rich_message.assert_awaited_once()
    bot.edit_message_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_cover_generation_timeout_and_unconfigured_channel_are_nonblocking(
    monkeypatch,
    tmp_path,
    async_session,
    seed_food_item,
):
    import asyncio

    version = await recipe(async_session, seed_food_item)
    service, covers, generator, config = photo_service(tmp_path)
    factory = async_sessionmaker(async_session.bind, expire_on_commit=False)
    service.settings = config.model_copy(update={"telegram_private_channel_id": None})
    await service.ensure_cover(factory, version.id)
    generator.generate.assert_not_awaited()
    service.settings = config

    async def slow_generation(*args):
        await asyncio.sleep(1)

    covers.replace_with_generated = AsyncMock(side_effect=slow_generation)
    monkeypatch.setattr("app.services.telegram_recipe_photos.COVER_GENERATION_TIMEOUT", 0.01)
    await service.ensure_cover(factory, version.id)
    assert await service.photo_for_version(version) is None
    covers.replace_with_generated.assert_awaited_once()


@pytest.mark.asyncio
async def test_automatic_metadata_sync_does_not_generate_cover(
    monkeypatch,
    tmp_path,
    async_session,
    seed_food_item,
):
    from app.services.telegram_jobs import enqueue_channel_organization_sync

    version = await recipe(async_session, seed_food_item)
    service, _covers, generator, config = photo_service(tmp_path)
    monkeypatch.setattr(
        "app.services.telegram_jobs.TelegramRecipePhotoService", lambda settings: service
    )
    bot = SimpleNamespace(
        send_rich_message=AsyncMock(return_value=SimpleNamespace(message_id=123)),
        edit_message_text=AsyncMock(),
    )
    worker = TelegramJobWorker(
        settings=config,
        bot=bot,
        dispatcher=None,
        session_factory=async_sessionmaker(async_session.bind, expire_on_commit=False),
    )
    await enqueue_channel_organization_sync(
        async_session,
        version.id,
        organization_revision="synthetic",
    )
    await async_session.commit()
    assert await worker.process_outbox_once()
    generator.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_short_channel_preview_keeps_top_bottom_and_original_file(tmp_path):
    from hashlib import sha256
    from uuid import uuid4

    from app.models.recipes import RecipeVersion

    config = settings(tmp_path, configured=False)
    covers = RecipeCoverImageService(config)
    family = RecipeFamily(id=uuid4(), title="Preview")
    version = RecipeVersion(family=family)
    image = Image.new("RGB", (1200, 675), "green")
    image.paste((255, 0, 0), (0, 0, 1200, 100))
    image.paste((0, 0, 255), (0, 575, 1200, 675))
    source = BytesIO()
    image.save(source, "PNG")
    await covers.replace_with_upload(
        family,
        image_bytes=source.getvalue(),
        declared_mime_type="image/png",
    )
    path = covers.resolve_path(family.cover_image_path)
    original_hash = sha256(path.read_bytes()).hexdigest()
    photo = await TelegramRecipePhotoService(config, cover_service=covers).photo_for_version(
        version
    )
    with Image.open(BytesIO(photo.content)) as preview:
        assert preview.size == (1200, 338)
        red = preview.getpixel((600, 10))
        blue = preview.getpixel((600, 328))
        assert red[0] > 200 and red[2] < 50
        assert blue[2] > 200 and blue[0] < 50
    assert sha256(path.read_bytes()).hexdigest() == original_hash

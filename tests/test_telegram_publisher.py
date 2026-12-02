from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import Settings
from app.models.integrations import TelegramChannelPost
from app.models.recipes import RecipeFamily, RecipeVersionStatus
from app.models.telegram import TelegramJobStatus, TelegramOutbox
from app.services.recipe_organization import RecipeOrganizationService
from app.services.recipe_service import RecipeIngredientInput, RecipeService
from app.services.telegram_jobs import TelegramJobWorker, enqueue_channel_publish
from app.services.telegram_publisher import (
    TelegramChannelNotConfigured,
    TelegramPublisher,
)


class SentMessage:
    message_id = 123


class FakeSender:
    def __init__(self) -> None:
        self.messages = []
        self.edits = []

    async def send_message(self, *, chat_id, rich_message, reply_markup=None, photo=None):
        self.messages.append(
            {
                "chat_id": chat_id,
                "rich_message": rich_message,
                "reply_markup": reply_markup,
                "photo": photo,
            }
        )
        return SentMessage()

    async def edit_message(
        self, *, chat_id, message_id, rich_message, reply_markup=None, photo=None
    ):
        self.edits.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "rich_message": rich_message,
                "photo": photo,
                "reply_markup": reply_markup,
            }
        )
        return SentMessage()


def _settings(channel_id: str | None = "@private_channel") -> Settings:
    return Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        telegram_private_channel_id=channel_id,
        telegram_bot_token="token",
        app_base_url="http://testserver",
    )


@pytest.mark.asyncio
async def test_publisher_posts_confirmed_version_and_prevents_duplicates(
    async_session, seed_food_item
):
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0
    )
    version = await RecipeService().create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("430"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken breast", mass_g=Decimal("500")
            )
        ],
        comment="Cook in pan.",
        tags=["Family favourite", "Weeknight"],
        planning_labels=["Dinner", "Quick"],
    )
    await RecipeService().confirm_version(async_session, version.id)
    sender = FakeSender()
    publisher = TelegramPublisher(settings=_settings(), sender=sender)

    first = await publisher.post_version(async_session, version.id)
    second = await publisher.post_version(async_session, version.id)

    assert first.message_id == "123"
    assert first.already_posted is False
    assert second.message_id == "123"
    assert second.already_posted is True
    assert len(sender.messages) == 1
    assert "<h2>🍽️ Chicken</h2>" in sender.messages[0]["rich_message"]["html"]
    assert "<th>Per 100 g</th>" in sender.messages[0]["rich_message"]["html"]
    assert "Cook in pan." not in sender.messages[0]["rich_message"]["html"]
    assert "chicken breast" not in sender.messages[0]["rich_message"]["html"]
    assert "Planning: Dinner, Quick" in sender.messages[0]["rich_message"]["html"]
    assert "Tags: Family favourite, Weeknight" in sender.messages[0]["rich_message"]["html"]
    rows = sender.messages[0]["reply_markup"].inline_keyboard
    assert len(rows) == 2
    assert [button.callback_data for button in rows[0]] == [
        f"fs:a:{version.id}:b",
        f"fs:a:{version.id}:l",
        f"fs:a:{version.id}:d",
    ]
    assert len(rows[1]) == 1
    assert rows[1][0].url is not None
    buttons = [button for row in rows for button in row]
    callbacks = {button.callback_data for button in buttons if button.callback_data}
    assert callbacks == {
        f"fs:a:{version.id}:b",
        f"fs:a:{version.id}:l",
        f"fs:a:{version.id}:d",
    }
    web_button = next(button for button in buttons if button.url)
    assert web_button.text == "🌐 Open in Web"
    assert "/login?next=%2Fversions%2F" in web_button.url
    posts = (await async_session.execute(select(TelegramChannelPost))).scalars().all()
    assert len(posts) == 1

    post = posts[0]
    stored_button_rows = post.payload["buttons"]
    assert len(stored_button_rows) == 2
    assert [button["callback_data"] for button in stored_button_rows[0]] == [
        f"fs:a:{version.id}:b",
        f"fs:a:{version.id}:l",
        f"fs:a:{version.id}:d",
    ]
    assert stored_button_rows[1] == [{"text": "🌐 Open in Web", "url": web_button.url}]
    post.payload = {
        **post.payload,
        "buttons": [
            {
                "text": "Add to my FatSecret",
                "callback_data": f"recipe:fatsecret:{version.id}",
            }
        ],
    }
    keyboard_update = await publisher.post_version(async_session, version.id)
    assert keyboard_update.updated_existing is True
    assert len(sender.edits) == 1

    family = await async_session.get(RecipeFamily, version.recipe_family_id)
    await RecipeOrganizationService().replace(
        async_session,
        family,
        tags=["Family favourite", "Freezer"],
        planning_labels=["Dinner", "Batch cook"],
    )
    metadata_update = await publisher.post_version(async_session, version.id)
    assert metadata_update.updated_existing is True
    assert len(sender.messages) == 1
    assert len(sender.edits) == 2
    assert "Planning: Dinner, Batch cook" in sender.edits[-1]["rich_message"]["html"]
    assert "Tags: Family favourite, Freezer" in sender.edits[-1]["rich_message"]["html"]

    # Legacy ordinary text posts convert on explicit repost, even at the same revision.
    post.payload = {"text": "Old full recipe", "buttons": post.payload["buttons"]}
    converted = await publisher.post_version(async_session, version.id)
    assert converted.updated_existing is True
    assert len(sender.messages) == 1
    assert len(sender.edits) == 3
    assert post.payload["rich_message"] == sender.edits[-1]["rich_message"]
    assert (await publisher.post_version(async_session, version.id)).already_posted is True

    # A rejected update must leave the previous synchronization checkpoint untouched.
    post.payload = {"text": "Previous post", "buttons": post.payload["buttons"]}
    old_payload = post.payload.copy()

    async def rejected_edit(**kwargs):
        raise ValueError("Synthetic Telegram rejection")

    sender.edit_message = rejected_edit
    with pytest.raises(ValueError, match="Synthetic Telegram rejection"):
        await publisher.post_version(async_session, version.id)
    assert post.payload == old_payload


@pytest.mark.asyncio
async def test_publisher_updates_stale_post_with_external_revision_suffix(
    async_session, seed_food_item
):
    chicken = await seed_food_item("chicken", kcal=120, protein=23, fat=2.6, carbs=0)
    ingredient = RecipeIngredientInput(
        food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
    )
    service = RecipeService()
    version = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("500"),
        ingredients=[ingredient],
    )
    await service.confirm_version(async_session, version.id)
    sender = FakeSender()
    publisher = TelegramPublisher(settings=_settings(), sender=sender)
    await publisher.post_version(async_session, version.id)
    await service.update_current_version(
        async_session,
        version.id,
        final_weight_g=Decimal("450"),
        cooking_instructions=None,
        ingredients=[ingredient],
    )

    updated = await publisher.post_version(async_session, version.id)

    assert updated.updated_existing is True
    assert len(sender.messages) == 1
    assert len(sender.edits) == 1
    buttons = [button for row in sender.edits[0]["reply_markup"].inline_keyboard for button in row]
    callbacks = {button.callback_data for button in buttons if button.callback_data}
    assert callbacks == {
        f"fs:a:{version.id}:b",
        f"fs:a:{version.id}:l",
        f"fs:a:{version.id}:d",
    }
    assert any(button.text == "🌐 Open in Web" for button in buttons)
    assert "v1.1" in sender.edits[0]["rich_message"]["html"]
    post = (await async_session.execute(select(TelegramChannelPost))).scalar_one()
    assert post.synced_content_revision == 1


@pytest.mark.asyncio
async def test_publisher_requires_channel_configuration(async_session, seed_food_item):
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0
    )
    version = await RecipeService().create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("430"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken breast", mass_g=Decimal("500")
            )
        ],
    )
    await RecipeService().confirm_version(async_session, version.id)

    with pytest.raises(TelegramChannelNotConfigured, match="Channel is not configured"):
        await TelegramPublisher(
            settings=_settings(channel_id=None), sender=FakeSender()
        ).post_version(async_session, version.id)


@pytest.mark.asyncio
async def test_publisher_rejects_draft_versions(async_session, seed_food_item):
    chicken = await seed_food_item(
        "chicken breast raw skinless", kcal=120, protein=23, fat=2.6, carbs=0
    )
    version = await RecipeService().create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("430"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=chicken.id, raw_text="chicken breast", mass_g=Decimal("500")
            )
        ],
    )

    assert version.status == RecipeVersionStatus.DRAFT
    with pytest.raises(ValueError, match="confirmed"):
        await TelegramPublisher(settings=_settings(), sender=FakeSender()).post_version(
            async_session, version.id
        )


@pytest.mark.asyncio
async def test_channel_outbox_sends_edits_and_deduplicates_rich_posts(
    async_session,
    seed_food_item,
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    chicken = await seed_food_item("chicken", kcal=120, protein=23, fat=2.6, carbs=0)
    service = RecipeService()
    ingredient = RecipeIngredientInput(
        food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
    )
    version = await service.create_family_with_draft_version(
        async_session,
        title="Chicken",
        final_weight_g=Decimal("430"),
        ingredients=[ingredient],
        comment="Cook in pan.",
    )
    await service.confirm_version(async_session, version.id)
    bot = SimpleNamespace(
        send_rich_message=AsyncMock(return_value=SentMessage()),
        send_message=AsyncMock(side_effect=AssertionError("Channel must use rich messages")),
        edit_message_text=AsyncMock(return_value=SentMessage()),
    )
    worker = TelegramJobWorker(
        settings=_settings(),
        bot=bot,
        dispatcher=None,
        session_factory=async_sessionmaker(async_session.bind, expire_on_commit=False),
    )
    await enqueue_channel_publish(async_session, version.id)
    await async_session.commit()
    assert await worker.process_outbox_once()
    async with worker.session_factory() as session:
        job = (await session.execute(select(TelegramOutbox))).scalar_one()
        assert job.status == TelegramJobStatus.SUCCEEDED, job.last_error
    bot.send_rich_message.assert_awaited_once()
    html = bot.send_rich_message.call_args.kwargs["rich_message"]["html"]
    assert "<table bordered compact>" in html
    assert "Cook in pan." not in html

    await service.update_current_version(
        async_session,
        version.id,
        final_weight_g=Decimal("450"),
        cooking_instructions="Updated cooking instructions",
        ingredients=[ingredient],
    )
    await enqueue_channel_publish(async_session, version.id)
    await async_session.commit()
    assert await worker.process_outbox_once()
    bot.edit_message_text.assert_awaited_once()
    edit = bot.edit_message_text.call_args.kwargs
    assert edit["message_id"] == 123
    assert "v1.1" in edit["rich_message"]["html"]
    assert "Updated cooking instructions" not in edit["rich_message"]["html"]
    assert "text" not in edit

    await enqueue_channel_publish(async_session, version.id)
    await async_session.commit()
    assert await worker.process_outbox_once()
    bot.send_rich_message.assert_awaited_once()
    bot.edit_message_text.assert_awaited_once()
    async with worker.session_factory() as session:
        jobs = (await session.execute(select(TelegramOutbox))).scalars().all()
        assert all(job.status == TelegramJobStatus.SUCCEEDED for job in jobs)


@pytest.mark.asyncio
async def test_publisher_tracks_changed_photo_without_serializing_image_bytes(
    tmp_path,
    async_session,
    seed_food_item,
):
    import json
    from io import BytesIO

    from PIL import Image

    from app.services.recipe_cover_images import RecipeCoverImageService

    config = _settings().model_copy(update={"upload_dir": str(tmp_path)})
    food = await seed_food_item("rice", kcal=120, protein=3, fat=1, carbs=25)
    version = await RecipeService().create_family_with_draft_version(
        async_session,
        title="Rice",
        final_weight_g=Decimal("100"),
        ingredients=[
            RecipeIngredientInput(
                food_item_id=food.id,
                raw_text="rice",
                mass_g=Decimal("100"),
            )
        ],
    )
    await RecipeService().confirm_version(async_session, version.id)
    await async_session.refresh(version, attribute_names=["family"])
    covers = RecipeCoverImageService(config)
    sender = FakeSender()
    publisher = TelegramPublisher(settings=config, sender=sender)
    for color in ("red", "green"):
        image = BytesIO()
        Image.new("RGB", (32, 32), color).save(image, "PNG")
        await covers.replace_with_upload(
            version.family,
            image_bytes=image.getvalue(),
            declared_mime_type="image/png",
        )
        await publisher.post_version(async_session, version.id)
        assert (await publisher.post_version(async_session, version.id)).already_posted
    assert len(sender.messages) == 1
    assert len(sender.edits) == 1
    assert sender.messages[0]["photo"] is not None
    assert sender.edits[0]["photo"].sha256 != sender.messages[0]["photo"].sha256
    posts = (await async_session.execute(select(TelegramChannelPost))).scalars().all()
    assert posts[0].payload["photo_sha256"] == sender.edits[0]["photo"].sha256
    assert "media" not in posts[0].payload["rich_message"]
    json.dumps(posts[0].payload)  # Binary image/InputFile objects must stay out of JSON storage.

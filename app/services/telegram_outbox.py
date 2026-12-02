"""Persist Telegram events without importing the delivery worker runtime."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.recipes import RecipeVersion, RecipeVersionStatus
from app.models.telegram import (
    TelegramJobStatus,
    TelegramOutbox,
    TelegramOutboxEventType,
    TelegramRecipeSession,
    TelegramRecipeSessionState,
)


class TelegramChannelNotConfigured(ValueError):
    pass


async def enqueue_telegram_event(
    session: AsyncSession,
    *,
    event_type: TelegramOutboxEventType,
    dedupe_key: str,
    payload: dict,
) -> TelegramOutbox:
    existing = (
        await session.execute(select(TelegramOutbox).where(TelegramOutbox.dedupe_key == dedupe_key))
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    event = TelegramOutbox(
        event_type=event_type,
        dedupe_key=dedupe_key,
        payload=payload,
        status=TelegramJobStatus.PENDING,
    )
    try:
        async with session.begin_nested():
            session.add(event)
            await session.flush()
    except IntegrityError:
        existing = (
            await session.execute(
                select(TelegramOutbox).where(TelegramOutbox.dedupe_key == dedupe_key)
            )
        ).scalar_one_or_none()
        if existing is None:
            raise
        return existing
    return event


async def enqueue_channel_publish(
    session: AsyncSession, version_id: uuid.UUID, *, requested_by: uuid.UUID | None = None
) -> TelegramOutbox:
    version = await session.get(RecipeVersion, version_id)
    if version is None:
        raise LookupError("Recipe version was not found")
    payload = {
        "version_id": str(version.id),
        "requested_by": str(requested_by) if requested_by else None,
        "generate_cover": True,
    }
    event = await enqueue_telegram_event(
        session,
        event_type=TelegramOutboxEventType.CHANNEL_VERSION_PUBLISH,
        dedupe_key=f"channel:{version.id}:revision:{version.content_revision}",
        payload=payload,
    )
    event.payload = {**event.payload, "generate_cover": True}
    if event.status in {TelegramJobStatus.SUCCEEDED, TelegramJobStatus.FAILED}:
        event.payload = payload
        event.status = TelegramJobStatus.PENDING
        event.attempts = 0
        event.next_attempt_at = None
        event.locked_at = None
        event.last_error = None
        event.processed_at = None
    return event


async def enqueue_channel_organization_sync(
    session: AsyncSession,
    version_id: uuid.UUID,
    *,
    organization_revision: str,
    requested_by: uuid.UUID | None = None,
) -> TelegramOutbox:
    return await enqueue_telegram_event(
        session,
        event_type=TelegramOutboxEventType.CHANNEL_VERSION_PUBLISH,
        dedupe_key=f"channel:{version_id}:organization:{organization_revision}",
        payload={
            "version_id": str(version_id),
            "requested_by": str(requested_by) if requested_by else None,
        },
    )


async def queue_session_sync_for_version(
    session: AsyncSession, version_id: uuid.UUID
) -> list[TelegramOutbox]:
    version = await session.get(RecipeVersion, version_id)
    if version is None:
        return []
    recipe_sessions = (
        await session.execute(
            select(TelegramRecipeSession).where(
                TelegramRecipeSession.draft_recipe_version_id == version_id
            )
        )
    ).scalars()
    events: list[TelegramOutbox] = []
    for recipe_session in recipe_sessions:
        if version.status == RecipeVersionStatus.CONFIRMED:
            recipe_session.state = TelegramRecipeSessionState.CONFIRMED
        recipe_session.message_revision += 1
        events.append(
            await enqueue_telegram_event(
                session,
                event_type=TelegramOutboxEventType.SESSION_MESSAGE_SYNC,
                dedupe_key=(
                    f"session:{recipe_session.id}:message:{recipe_session.message_revision}"
                ),
                payload={"session_id": str(recipe_session.id)},
            )
        )
    return events


async def queue_session_sync(
    session: AsyncSession, recipe_session: TelegramRecipeSession
) -> TelegramOutbox:
    recipe_session.message_revision += 1
    return await enqueue_telegram_event(
        session,
        event_type=TelegramOutboxEventType.SESSION_MESSAGE_SYNC,
        dedupe_key=f"session:{recipe_session.id}:message:{recipe_session.message_revision}",
        payload={"session_id": str(recipe_session.id)},
    )

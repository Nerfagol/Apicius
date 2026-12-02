"""Lightweight, durable Telegram update persistence for webhooks and polling."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.telegram import TelegramJobStatus, TelegramUpdateInbox


async def enqueue_telegram_update(session_factory, payload: dict) -> None:
    update_id = int(payload["update_id"])
    async with session_factory() as session:
        existing = await session.scalar(
            select(TelegramUpdateInbox.id).where(TelegramUpdateInbox.update_id == update_id)
        )
        if existing is not None:
            return
        session.add(
            TelegramUpdateInbox(
                update_id=update_id,
                payload=payload,
                status=TelegramJobStatus.PENDING,
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            duplicate = await session.scalar(
                select(TelegramUpdateInbox.id).where(TelegramUpdateInbox.update_id == update_id)
            )
            if duplicate is None:
                raise

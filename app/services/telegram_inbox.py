"""Shared, deduplicated ingress for webhook delivery and polling recovery."""

from __future__ import annotations

import asyncio
import logging

from aiogram import BaseMiddleware

from app.services.telegram_ingress import enqueue_telegram_update

PERSIST_RETRY_SECONDS = 1
logger = logging.getLogger(__name__)


class TelegramInboxMiddleware(BaseMiddleware):
    def __init__(self, session_factory):
        self.session_factory = session_factory

    async def __call__(self, handler, event, data):
        if not data.get("durable_enqueue") or data.get("durable_worker"):
            return await handler(event, data)
        # Persist Telegram fields, not aiogram's unset outgoing-option defaults.
        payload = event.model_dump(
            mode="json", by_alias=True, exclude_none=True, exclude_unset=True
        )
        while True:
            try:
                await enqueue_telegram_update(self.session_factory, payload)
                return None
            except Exception as exc:
                # With handle_as_tasks=False, staying here prevents advancing the
                # polling offset until the current update is durably committed.
                logger.warning("Telegram inbox persistence retry (%s)", type(exc).__name__)
                await asyncio.sleep(PERSIST_RETRY_SECONDS)

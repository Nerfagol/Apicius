"""One-time recovery operation: stop the bot before running this inside its image."""
from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy import select

from app.models.telegram import TelegramJobStatus, TelegramUpdateInbox
from app.services.telegram_jobs import RETRY_DELAYS


async def hold_pending_updates(bot, session_factory) -> int:
    # Preserve Telegram's queue; acknowledge this single snapshot only after commit.
    await bot.delete_webhook(drop_pending_updates=False)
    updates = await bot.get_updates(limit=100, timeout=0)
    if not updates:
        return 0
    async with session_factory() as session:
        for update in updates:
            saved = await session.scalar(
                select(TelegramUpdateInbox).where(
                    TelegramUpdateInbox.update_id == update.update_id
                )
            )
            if saved is None:
                saved = TelegramUpdateInbox(
                    update_id=update.update_id,
                    payload=update.model_dump(mode="json", exclude_none=True),
                )
                session.add(saved)
            if saved.status != TelegramJobStatus.SUCCEEDED:
                saved.status = TelegramJobStatus.FAILED
                saved.attempts = max(saved.attempts or 0, len(RETRY_DELAYS))
                saved.next_attempt_at = None
                saved.locked_at = None
                saved.last_error = "Manual recovery hold: held by the operator"
        await session.commit()
    # The response can contain a new update; this call confirms only older IDs.
    # Do not advance a second time: normal polling must receive new messages.
    await bot.get_updates(offset=max(u.update_id for u in updates) + 1, limit=1, timeout=0)
    return len(updates)


async def main() -> None:
    from aiogram import Bot

    from app.config import get_settings
    from app.db import AsyncSessionFactory

    logging.disable(logging.CRITICAL)
    try:
        settings = get_settings()
        async with Bot(settings.telegram_bot_token) as bot:
            count = await hold_pending_updates(bot, AsyncSessionFactory)
        print(json.dumps({"offline_updates_preserved_for_review": count}))
    except Exception as exc:
        print(json.dumps({"ok": False, "error_type": type(exc).__name__}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    asyncio.run(main())

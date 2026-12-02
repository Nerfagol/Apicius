from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models.telegram import TelegramJobStatus, TelegramOutbox, TelegramUpdateInbox
from app.models.users import WebLoginCode, WebSession


async def cleanup_expired_operational_data(
    session: AsyncSession,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    current = now or datetime.now(UTC)
    auth_cutoff = current - timedelta(days=settings.auth_cleanup_retention_days)
    job_cutoff = current - timedelta(days=settings.telegram_job_retention_days)

    results = {
        "login_codes": (
            await session.execute(
                delete(WebLoginCode).where(
                    or_(
                        WebLoginCode.expires_at < auth_cutoff,
                        WebLoginCode.consumed_at < auth_cutoff,
                    )
                )
            )
        ).rowcount,
        "web_sessions": (
            await session.execute(
                delete(WebSession).where(
                    or_(
                        WebSession.expires_at < auth_cutoff,
                        WebSession.revoked_at < auth_cutoff,
                    )
                )
            )
        ).rowcount,
        "telegram_inbox": (
            await session.execute(
                delete(TelegramUpdateInbox).where(
                    TelegramUpdateInbox.status == TelegramJobStatus.SUCCEEDED,
                    TelegramUpdateInbox.processed_at < job_cutoff,
                )
            )
        ).rowcount,
        "telegram_outbox": (
            await session.execute(
                delete(TelegramOutbox).where(
                    TelegramOutbox.status == TelegramJobStatus.SUCCEEDED,
                    TelegramOutbox.processed_at < job_cutoff,
                )
            )
        ).rowcount,
    }
    await session.flush()
    return {key: int(value or 0) for key, value in results.items()}

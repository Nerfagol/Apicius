from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.config import get_settings
from app.db import AsyncSessionFactory
from app.models.integrations import AppSetting
from app.services.food_review import FoodReviewService
from app.services.maintenance_cleanup import cleanup_expired_operational_data

ADVISORY_LOCK_ID = 420_719_2026


async def run_food_review_if_due(*, now: datetime | None = None) -> bool:
    settings = get_settings()
    if not settings.food_review_enabled:
        return False
    local_now = now or datetime.now(ZoneInfo(settings.app_timezone))
    if local_now.tzinfo is None:
        local_now = local_now.replace(tzinfo=ZoneInfo(settings.app_timezone))
    local_now = local_now.astimezone(ZoneInfo(settings.app_timezone))
    scheduled = local_now.replace(
        day=settings.food_review_day,
        hour=settings.food_review_hour,
        minute=0,
        second=0,
        microsecond=0,
    )
    if local_now < scheduled:
        return False

    async with AsyncSessionFactory() as session:
        dialect = session.bind.dialect.name if session.bind is not None else ""
        locked = True
        if dialect == "postgresql":
            locked = bool(
                await session.scalar(
                    text("select pg_try_advisory_lock(:lock_id)"),
                    {"lock_id": ADVISORY_LOCK_ID},
                )
            )
        if not locked:
            return False
        try:
            period_key = local_now.strftime("%Y-%m")
            run = await FoodReviewService(settings).run_period(session, period_key)
            await session.commit()
            return run.period_key == period_key
        finally:
            if dialect == "postgresql":
                await session.execute(
                    text("select pg_advisory_unlock(:lock_id)"),
                    {"lock_id": ADVISORY_LOCK_ID},
                )
                await session.commit()


async def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    while True:
        try:
            await run_food_review_if_due()
            async with AsyncSessionFactory() as session:
                await cleanup_expired_operational_data(session, settings)
                heartbeat = await session.get(AppSetting, "maintenance_worker_heartbeat")
                value = {"at": datetime.now(UTC).isoformat()}
                if heartbeat is None:
                    session.add(AppSetting(key="maintenance_worker_heartbeat", value=value))
                else:
                    heartbeat.value = value
                await session.commit()
        except Exception:
            logging.exception("Monthly food review maintenance pass failed")
        await asyncio.sleep(max(settings.food_review_check_interval_seconds, 60))


if __name__ == "__main__":
    asyncio.run(main())

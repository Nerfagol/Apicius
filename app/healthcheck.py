from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.config import get_settings
from app.db import AsyncSessionFactory
from app.models.integrations import AppSetting


async def check(component: str) -> None:
    settings = get_settings()
    async with AsyncSessionFactory() as session:
        await session.execute(text("select 1"))
        if component == "telegram":
            key = "telegram_worker_heartbeat"
            max_age = timedelta(minutes=2)
        elif component == "maintenance":
            key = "maintenance_worker_heartbeat"
            max_age = timedelta(
                seconds=max(settings.food_review_check_interval_seconds, 60) + 120
            )
        else:
            raise ValueError("component must be 'telegram' or 'maintenance'")
        heartbeat = await session.get(AppSetting, key)
        raw_timestamp = (heartbeat.value if heartbeat else {}).get("at")
        if not raw_timestamp:
            raise RuntimeError(f"{component} heartbeat has not been recorded")
        recorded = datetime.fromisoformat(raw_timestamp)
        if recorded.tzinfo is None:
            recorded = recorded.replace(tzinfo=UTC)
        if datetime.now(UTC) - recorded.astimezone(UTC) > max_age:
            raise RuntimeError(f"{component} heartbeat is stale")


if __name__ == "__main__":
    asyncio.run(check(sys.argv[1] if len(sys.argv) > 1 else ""))

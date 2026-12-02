"""Bounded scheduling for the existing durable Telegram queues.

One process owns the scheduler. Jobs, private-message sync and expiry share
user lanes; the database continues to own delivery and crash recovery state.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select

from app.models.telegram import (
    TelegramJobStatus,
    TelegramOutbox,
    TelegramOutboxEventType,
    TelegramRecipeSession,
    TelegramUpdateInbox,
)

logger = logging.getLogger(__name__)
DRAIN_SECONDS = 60
CLAIM_PAGE_SIZE = 100


def update_lane(payload: dict) -> str:
    if not isinstance(payload, dict):
        return "unknown"
    for name in ("callback_query", "message", "edited_message", "channel_post"):
        event = payload.get(name)
        if not isinstance(event, dict):
            continue
        sender = event.get("from") or {}
        if isinstance(sender, dict) and isinstance(sender.get("id"), int):
            return f"user:{sender['id']}"
        message = event.get("message") or event
        if not isinstance(message, dict):
            continue
        chat = message.get("chat") or {}
        if isinstance(chat, dict) and isinstance(chat.get("id"), int):
            return f"chat:{chat['id']}"
    return "unknown"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class TelegramWorkerRuntime:
    def __init__(self, worker, *, lease=None):
        self.worker = worker
        self.lease = lease
        self.active_lanes: set[str] = set()
        self.jobs: dict[asyncio.Task, type] = {}
        self.claim_lock = asyncio.Lock()

    async def _lane(self, session, model, job) -> str:
        if model is TelegramUpdateInbox:
            return update_lane(job.payload)
        if job.event_type == TelegramOutboxEventType.SESSION_MESSAGE_SYNC:
            import uuid

            try:
                session_id = uuid.UUID(job.payload["session_id"])
            except (ValueError, TypeError, KeyError):
                return "unknown"
            user_id = await session.scalar(
                select(TelegramRecipeSession.telegram_user_id).where(
                    TelegramRecipeSession.id == session_id
                )
            )
            return f"user:{user_id}" if user_id is not None else "unknown"
        if job.event_type == TelegramOutboxEventType.FOOD_REVIEW_READY:
            user_id = job.payload.get("telegram_user_id")
            return f"user:{user_id}" if isinstance(user_id, int) else "unknown"
        # All channel operations retain their original single-file ordering.
        return "channel"

    async def _claim(self, model):
        from app.services.telegram_jobs import RETRY_DELAYS

        now = datetime.now(UTC)
        stale = now - timedelta(minutes=10)
        tie = model.update_id if model is TelegramUpdateInbox else model.id
        blocked = set(self.active_lanes)
        cursor = None
        async with self.claim_lock, self.worker.session_factory() as session:
            while True:
                query = (
                    select(model)
                    .where(
                        model.status != TelegramJobStatus.SUCCEEDED,
                        model.attempts < len(RETRY_DELAYS),
                    )
                    .order_by(model.created_at, tie)
                    .limit(CLAIM_PAGE_SIZE)
                )
                if cursor is not None:
                    # Compare stored timestamps, avoiding SQLite's fractional-second
                    # representation difference between server defaults and binds.
                    anchor = (
                        select(model.created_at)
                        .where(model.id == cursor[0])
                        .correlate(None)
                        .scalar_subquery()
                    )
                    query = query.where(
                        or_(
                            model.created_at > anchor,
                            and_(model.created_at == anchor, tie > cursor[1]),
                        )
                    )
                rows = (await session.scalars(query)).all()
                if not rows:
                    return None
                for job in rows:
                    lane = await self._lane(session, model, job)
                    if lane in blocked:
                        continue
                    # Even a delayed retry or live lease is the head of its user lane.
                    blocked.add(lane)
                    if job.next_attempt_at and _utc(job.next_attempt_at) > now:
                        continue
                    if job.status == TelegramJobStatus.PROCESSING and (
                        job.locked_at is None or _utc(job.locked_at) >= stale
                    ):
                        continue
                    claimed = await session.scalar(
                        select(model)
                        .where(
                            model.id == job.id,
                            model.status != TelegramJobStatus.SUCCEEDED,
                            model.attempts < len(RETRY_DELAYS),
                        )
                        .with_for_update(skip_locked=True)
                        .execution_options(populate_existing=True)
                    )
                    if claimed is None:
                        continue
                    claimed.status = TelegramJobStatus.PROCESSING
                    claimed.locked_at = now
                    await session.commit()
                    self.active_lanes.add(lane)
                    return claimed, lane
                last = rows[-1]
                cursor = (last.id, last.update_id if model is TelegramUpdateInbox else last.id)

    def _launch(self, model, job, lane):
        async def execute():
            try:
                if model is TelegramUpdateInbox:
                    await self.worker.process_inbox_job(job)
                else:
                    await self.worker.process_outbox_job(job)
            finally:
                self.active_lanes.discard(lane)

        task = asyncio.create_task(execute())
        self.jobs[task] = model

    def _reap(self):
        for task in list(self.jobs):
            if task.done():
                del self.jobs[task]
                if not task.cancelled() and task.exception() is not None:
                    # The durable processing claim remains recoverable after a DB failure.
                    logger.error(
                        "Telegram job failed to record its outcome (%s)",
                        type(task.exception()).__name__,
                    )

    async def run(self, *, process_inbox: bool, stop_event: asyncio.Event):
        fatal = False
        try:
            while not stop_event.is_set():
                self._reap()
                if self.lease is not None:
                    await self.lease.check()
                now = asyncio.get_running_loop().time()
                if now >= self.worker._next_heartbeat_at:
                    await self.worker.record_heartbeat()
                    self.worker._next_heartbeat_at = now + 30
                if now >= self.worker._next_expiry_scan_at:
                    async with self.claim_lock:
                        await self.worker.expire_sessions(
                            excluded_user_ids={
                                int(lane.removeprefix("user:"))
                                for lane in self.active_lanes
                                if lane.startswith("user:")
                            }
                        )
                    self.worker._next_expiry_scan_at = now + 300
                if process_inbox:
                    while (
                        not stop_event.is_set()
                        and sum(model is TelegramUpdateInbox for model in self.jobs.values())
                        < self.worker.settings.telegram_inbox_concurrency
                    ):
                        result = await self._claim(TelegramUpdateInbox)
                        if result is None:
                            break
                        self._launch(TelegramUpdateInbox, *result)
                if not stop_event.is_set() and TelegramOutbox not in self.jobs.values():
                    result = await self._claim(TelegramOutbox)
                    if result is not None:
                        self._launch(TelegramOutbox, *result)
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=0.1 if self.jobs else 1)
        except Exception:
            fatal = True
            raise
        finally:
            # Stop claiming first. A lost singleton lease cancels immediately.
            pending = set(self.jobs)
            try:
                deadline = asyncio.get_running_loop().time() + DRAIN_SECONDS
                # Include database probes in the drain budget, not just handler waits.
                with suppress(TimeoutError):
                    async with asyncio.timeout_at(deadline):
                        while pending and not fatal:
                            if self.lease is not None:
                                await self.lease.check()
                            _, pending = await asyncio.wait(pending, timeout=1)
            finally:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*self.jobs, return_exceptions=True)
                self._reap()

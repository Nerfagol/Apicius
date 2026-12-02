import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.models.integrations import AppSetting
from app.models.telegram import TelegramJobStatus, TelegramUpdateInbox
from app.services.telegram_jobs import TelegramJobWorker


@pytest.fixture
async def queue_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'queue.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


async def enqueue(factory, update_id, user_id, **values):
    async with factory() as session:
        session.add(
            TelegramUpdateInbox(
                update_id=update_id,
                payload={
                    "update_id": update_id,
                    "message": {
                        "message_id": update_id,
                        "date": 1,
                        "from": {"id": user_id, "is_bot": False, "first_name": "Test"},
                        "chat": {"id": user_id, "type": "private"},
                        "text": "test",
                    },
                },
                **values,
            )
        )
        await session.commit()


class GatedDispatcher:
    def __init__(self):
        self.started = []
        self.events = {}
        self.gates = {}
        self.active = 0
        self.max_active = 0

    def event(self, update_id):
        return self.events.setdefault(update_id, asyncio.Event())

    async def feed_update(self, bot, update, **kwargs):
        self.started.append(update.update_id)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.event(update.update_id).set()
        try:
            if gate := self.gates.get(update.update_id):
                await gate.wait()
        finally:
            self.active -= 1


def worker_for(factory, dispatcher, concurrency=4):
    worker = TelegramJobWorker(
        settings=Settings(_env_file=None, telegram_inbox_concurrency=concurrency),
        bot=SimpleNamespace(),
        dispatcher=dispatcher,
        session_factory=factory,
    )
    return worker


async def finish(task, stop, dispatcher):
    for gate in dispatcher.gates.values():
        gate.set()
    stop.set()
    try:
        await asyncio.wait_for(task, 3)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError, TypeError):
            await task


async def test_slow_user_does_not_block_other_user_and_same_user_keeps_order(queue_factory):
    for update_id, user in [(1, 10), (2, 10), (3, 20)]:
        await enqueue(queue_factory, update_id, user)
    dispatcher = GatedDispatcher()
    dispatcher.gates[1] = asyncio.Event()
    worker = worker_for(queue_factory, dispatcher)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(process_inbox=True, stop_event=stop))
    try:
        await asyncio.wait_for(dispatcher.event(3).wait(), 2)
        assert 1 in dispatcher.started and 2 not in dispatcher.started
        dispatcher.gates[1].set()
        await asyncio.wait_for(dispatcher.event(2).wait(), 2)
        assert dispatcher.started.index(1) < dispatcher.started.index(2)
    finally:
        await finish(task, stop, dispatcher)
    async with queue_factory() as session:
        jobs = (await session.scalars(select(TelegramUpdateInbox))).all()
        assert all(job.status == TelegramJobStatus.SUCCEEDED for job in jobs)


async def test_busy_user_backlog_does_not_fill_slots_or_hide_other_users(queue_factory):
    for update_id in range(1, 106):
        await enqueue(queue_factory, update_id, 10)
    await enqueue(queue_factory, 106, 20)
    dispatcher = GatedDispatcher()
    dispatcher.gates[1] = asyncio.Event()
    worker = worker_for(queue_factory, dispatcher, concurrency=2)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(process_inbox=True, stop_event=stop))
    try:
        await asyncio.wait_for(dispatcher.event(106).wait(), 2)
        assert dispatcher.started == [1, 106]
        assert dispatcher.max_active == 2
    finally:
        await finish(task, stop, dispatcher)


async def test_concurrency_limit_and_heartbeat_while_jobs_are_waiting(queue_factory):
    dispatcher = GatedDispatcher()
    for update_id in range(1, 5):
        await enqueue(queue_factory, update_id, update_id * 10)
        dispatcher.gates[update_id] = asyncio.Event()
    worker = worker_for(queue_factory, dispatcher, concurrency=2)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(process_inbox=True, stop_event=stop))
    try:
        await asyncio.wait_for(dispatcher.event(2).wait(), 2)
        assert dispatcher.max_active == 2
        assert 3 not in dispatcher.started
        async with queue_factory() as session:
            heartbeat = await session.get(AppSetting, "telegram_worker_heartbeat")
            assert heartbeat is not None
            first_heartbeat = heartbeat.value
        worker._next_heartbeat_at = 0
        async with asyncio.timeout(2):
            while True:
                async with queue_factory() as session:
                    heartbeat = await session.get(AppSetting, "telegram_worker_heartbeat")
                    if heartbeat.value != first_heartbeat:
                        break
                await asyncio.sleep(0.02)
        assert dispatcher.active == 2
        dispatcher.gates[1].set()
        await asyncio.wait_for(dispatcher.event(3).wait(), 2)
        assert dispatcher.max_active == 2
    finally:
        await finish(task, stop, dispatcher)


async def test_retry_backoff_preserves_user_order_without_blocking_other_users(queue_factory):
    await enqueue(
        queue_factory, 1, 10, attempts=1, next_attempt_at=datetime.now(UTC) + timedelta(minutes=1)
    )
    await enqueue(queue_factory, 2, 10)
    await enqueue(queue_factory, 3, 20)
    dispatcher = GatedDispatcher()
    worker = worker_for(queue_factory, dispatcher)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(process_inbox=True, stop_event=stop))
    try:
        await asyncio.wait_for(dispatcher.event(3).wait(), 2)
        assert dispatcher.started == [3]
    finally:
        await finish(task, stop, dispatcher)


async def test_expiry_excludes_user_with_active_request(queue_factory):
    await enqueue(queue_factory, 1, 10)
    dispatcher = GatedDispatcher()
    dispatcher.gates[1] = asyncio.Event()
    worker = worker_for(queue_factory, dispatcher)
    checked = asyncio.Event()

    async def expiry(*, excluded_user_ids=()):
        if dispatcher.started:
            assert 10 in excluded_user_ids
            checked.set()

    worker.expire_sessions = expiry
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(process_inbox=True, stop_event=stop))
    try:
        await asyncio.wait_for(dispatcher.event(1).wait(), 2)
        worker._next_expiry_scan_at = 0
        await asyncio.wait_for(checked.wait(), 2)
    finally:
        await finish(task, stop, dispatcher)


async def test_private_outbox_waits_for_its_user_but_not_unrelated_user(queue_factory):
    from app.models.telegram import TelegramOutbox, TelegramOutboxEventType

    await enqueue(queue_factory, 1, 10)
    dispatcher = GatedDispatcher()
    dispatcher.gates[1] = asyncio.Event()
    worker = worker_for(queue_factory, dispatcher)
    sent = []

    async def notification(run_id, user_id, telegram_user_id):
        sent.append(telegram_user_id)

    worker._send_food_review_ready = notification
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(process_inbox=True, stop_event=stop))
    try:
        await asyncio.wait_for(dispatcher.event(1).wait(), 2)
        async with queue_factory() as session:
            for user in (10, 20):
                session.add(
                    TelegramOutbox(
                        event_type=TelegramOutboxEventType.FOOD_REVIEW_READY,
                        dedupe_key=f"test-{user}",
                        payload={
                            "run_id": "00000000-0000-0000-0000-000000000001",
                            "user_id": "00000000-0000-0000-0000-000000000001",
                            "telegram_user_id": user,
                        },
                    )
                )
            await session.commit()
        async with asyncio.timeout(3):
            while not sent:
                await asyncio.sleep(0.02)
        assert sent == [20]
    finally:
        await finish(task, stop, dispatcher)


async def test_expired_claim_recovers_but_live_claim_preserves_user_order(queue_factory):
    await enqueue(
        queue_factory,
        1,
        10,
        status=TelegramJobStatus.PROCESSING,
        locked_at=datetime.now(UTC) - timedelta(minutes=11),
    )
    await enqueue(
        queue_factory, 2, 20, status=TelegramJobStatus.PROCESSING, locked_at=datetime.now(UTC)
    )
    await enqueue(queue_factory, 3, 20)
    dispatcher = GatedDispatcher()
    worker = worker_for(queue_factory, dispatcher)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(process_inbox=True, stop_event=stop))
    try:
        await asyncio.wait_for(dispatcher.event(1).wait(), 2)
        assert dispatcher.started == [1]
    finally:
        await finish(task, stop, dispatcher)


async def test_shutdown_cancels_after_drain_and_leaves_claim_recoverable(
    queue_factory,
    monkeypatch,
):
    from app.services import telegram_worker_runtime

    monkeypatch.setattr(telegram_worker_runtime, "DRAIN_SECONDS", 0.02)
    await enqueue(queue_factory, 1, 10)
    dispatcher = GatedDispatcher()
    dispatcher.gates[1] = asyncio.Event()
    worker = worker_for(queue_factory, dispatcher)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(process_inbox=True, stop_event=stop))
    try:
        await asyncio.wait_for(dispatcher.event(1).wait(), 2)
        stop.set()
        await asyncio.wait_for(task, 2)
        assert dispatcher.active == 0
        async with queue_factory() as session:
            job = await session.scalar(select(TelegramUpdateInbox))
            assert job.status == TelegramJobStatus.PROCESSING and job.locked_at is not None
            assert job.attempts == 0
    finally:
        await finish(task, stop, dispatcher)


async def test_lost_worker_lease_cancels_active_work_immediately(queue_factory):
    await enqueue(queue_factory, 1, 10)
    dispatcher = GatedDispatcher()
    dispatcher.gates[1] = asyncio.Event()
    worker = worker_for(queue_factory, dispatcher)

    async def check():
        if dispatcher.started:
            raise RuntimeError("Worker lease lost")

    task = asyncio.create_task(worker.run(process_inbox=True, lease=SimpleNamespace(check=check)))
    with pytest.raises(RuntimeError, match="lease lost"):
        await asyncio.wait_for(task, 2)
    assert dispatcher.active == 0


async def test_polling_ingestion_deduplicates_and_bypasses_handlers(queue_factory):
    from app.services.telegram_inbox import TelegramInboxMiddleware

    middleware = TelegramInboxMiddleware(queue_factory)
    update = SimpleNamespace(
        model_dump=lambda **kwargs: {
            "update_id": 11,
            "message": {"text": "synthetic"},
        }
    )
    handler = AsyncMock(return_value="handled")
    for _ in range(2):
        await middleware(handler, update, {"durable_enqueue": True})
    assert not handler.called
    async with queue_factory() as session:
        jobs = (await session.scalars(select(TelegramUpdateInbox))).all()
        assert len(jobs) == 1 and jobs[0].update_id == 11
    assert (
        await middleware(
            handler,
            update,
            {
                "durable_enqueue": True,
                "durable_worker": True,
            },
        )
        == "handled"
    )


@pytest.mark.parametrize("link_preview", [{}, {"is_disabled": True}])
async def test_polling_persists_real_recipe_callback_with_link_preview_defaults(
    queue_factory, link_preview
):
    from aiogram.types import Update

    from app.services.telegram_inbox import TelegramInboxMiddleware

    # Telegram returns link-preview metadata on the bot message attached to a callback.
    # Unset aiogram fields contain Default sentinels which must not enter JSON storage.
    update = Update.model_validate(
        {
            "update_id": 21,
            "callback_query": {
                "id": "synthetic-callback",
                "from": {"id": 10, "is_bot": False, "first_name": "Test"},
                "chat_instance": "synthetic-chat",
                "data": "recipe:recent:00000000-0000-0000-0000-000000000001",
                "message": {
                    "message_id": 5,
                    "date": 1,
                    "chat": {"id": 10, "type": "private"},
                    "text": "Recipe",
                    "link_preview_options": link_preview,
                },
            },
        }
    )
    await TelegramInboxMiddleware(queue_factory)(
        AsyncMock(), update, {"durable_enqueue": True}
    )
    async with queue_factory() as session:
        job = await session.scalar(select(TelegramUpdateInbox))
        restored = Update.model_validate(job.payload)
        assert restored.update_id == 21
        assert restored.callback_query.from_user.id == 10
        assert job.payload["callback_query"]["from"]["id"] == 10
        assert restored.callback_query.data == (
            "recipe:recent:00000000-0000-0000-0000-000000000001"
        )
        assert job.payload["callback_query"]["message"]["link_preview_options"] == link_preview
        assert job.status == TelegramJobStatus.PENDING


async def test_polling_failure_retries_before_acknowledging(queue_factory, monkeypatch):
    from app.services import telegram_inbox

    real_enqueue = telegram_inbox.enqueue_telegram_update
    attempted = asyncio.Event()
    retry_allowed = asyncio.Event()
    attempts = 0

    async def enqueue_with_failure(factory, payload):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            attempted.set()
            raise ConnectionError("synthetic failure")
        await retry_allowed.wait()
        await real_enqueue(factory, payload)

    monkeypatch.setattr(telegram_inbox, "enqueue_telegram_update", enqueue_with_failure)
    monkeypatch.setattr(telegram_inbox, "PERSIST_RETRY_SECONDS", 0.01)
    middleware = telegram_inbox.TelegramInboxMiddleware(queue_factory)
    update = SimpleNamespace(model_dump=lambda **kwargs: {"update_id": 12})
    task = asyncio.create_task(middleware(AsyncMock(), update, {"durable_enqueue": True}))
    try:
        await asyncio.wait_for(attempted.wait(), 1)
        assert not task.done()
        retry_allowed.set()
        await asyncio.wait_for(task, 2)
        async with queue_factory() as session:
            job = await session.scalar(select(TelegramUpdateInbox))
            assert job.update_id == 12
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"message": {"from": {"id": 10}, "chat": {"id": 100}}}, "user:10"),
        ({"callback_query": {"from": {"id": 10}, "message": {"chat": {"id": 200}}}}, "user:10"),
        ({"message": {"chat": {"id": 100}}}, "chat:100"),
        ({"callback_query": {"message": "malformed"}}, "unknown"),
        ({"message": {"from": []}}, "unknown"),
        ([], "unknown"),
    ],
)
def test_lane_identity_and_malformed_fallback(payload, expected):
    from app.services.telegram_worker_runtime import update_lane

    assert update_lane(payload) == expected


async def test_lost_lease_during_shutdown_cancels_drain(queue_factory):
    await enqueue(queue_factory, 1, 10)
    dispatcher = GatedDispatcher()
    dispatcher.gates[1] = asyncio.Event()
    worker = worker_for(queue_factory, dispatcher)
    stop = asyncio.Event()

    async def check():
        if stop.is_set():
            raise RuntimeError("Worker lease lost during drain")

    task = asyncio.create_task(
        worker.run(
            process_inbox=True,
            stop_event=stop,
            lease=SimpleNamespace(check=check),
        )
    )
    try:
        await asyncio.wait_for(dispatcher.event(1).wait(), 2)
        stop.set()
        with pytest.raises(RuntimeError, match="lease lost during drain"):
            await asyncio.wait_for(asyncio.shield(task), 2)
        assert dispatcher.active == 0
    finally:
        dispatcher.gates[1].set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_hanging_lease_check_cannot_extend_drain_budget(queue_factory, monkeypatch):
    from app.services import telegram_worker_runtime

    monkeypatch.setattr(telegram_worker_runtime, "DRAIN_SECONDS", 0.02)
    await enqueue(queue_factory, 1, 10)
    dispatcher = GatedDispatcher()
    dispatcher.gates[1] = asyncio.Event()
    worker = worker_for(queue_factory, dispatcher)
    stop = asyncio.Event()
    probe_started = asyncio.Event()
    probe_cancelled = asyncio.Event()

    async def check():
        if stop.is_set():
            probe_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                probe_cancelled.set()

    task = asyncio.create_task(
        worker.run(
            process_inbox=True,
            stop_event=stop,
            lease=SimpleNamespace(check=check),
        )
    )
    try:
        await asyncio.wait_for(dispatcher.event(1).wait(), 2)
        stop.set()
        await asyncio.wait_for(probe_started.wait(), 1)
        done, _ = await asyncio.wait({task}, timeout=0.2)
        assert task in done, "A lease probe outlived the drain deadline"
        assert probe_cancelled.is_set() and dispatcher.active == 0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_hanging_database_probe_fails_closed(monkeypatch):
    from app.services import telegram_worker_lease

    monkeypatch.setattr(telegram_worker_lease, "LEASE_CHECK_SECONDS", 0.02, raising=False)
    cancelled = asyncio.Event()

    async def stalled(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    connection = SimpleNamespace(
        closed=False,
        invalidated=False,
        scalar=stalled,
        commit=AsyncMock(),
    )
    lease = telegram_worker_lease.TelegramWorkerLease(connection, 1)
    task = asyncio.create_task(lease.check())
    try:
        done, _ = await asyncio.wait({task}, timeout=0.2)
        assert task in done, "Database lease verification must have a finite deadline"
        with pytest.raises(RuntimeError, match="lease check failed"):
            await task
        assert cancelled.is_set()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

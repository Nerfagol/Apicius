"""Opt-in PostgreSQL checks. Use only a disposable database named kbju_ai_test."""

import asyncio
import os

import pytest
import test_telegram_worker_concurrency as scenarios
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import Base
from app.models.telegram import TelegramUpdateInbox
from app.services.telegram_worker_lease import telegram_worker_lease
from app.services.telegram_worker_runtime import TelegramWorkerRuntime


@pytest.fixture
async def postgres_queue():
    url = os.environ.get("KBJU_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("KBJU_TEST_POSTGRES_URL must name an isolated test database")
    assert make_url(url).database == "kbju_ai_test", "Refusing to reset a non-test database"
    engine = create_async_engine(url)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
        await engine.dispose()


@pytest.mark.parametrize(
    "scenario",
    [
        scenarios.test_slow_user_does_not_block_other_user_and_same_user_keeps_order,
        scenarios.test_busy_user_backlog_does_not_fill_slots_or_hide_other_users,
        scenarios.test_concurrency_limit_and_heartbeat_while_jobs_are_waiting,
        scenarios.test_retry_backoff_preserves_user_order_without_blocking_other_users,
        scenarios.test_private_outbox_waits_for_its_user_but_not_unrelated_user,
        scenarios.test_expired_claim_recovers_but_live_claim_preserves_user_order,
        scenarios.test_polling_ingestion_deduplicates_and_bypasses_handlers,
    ],
)
async def test_queue_on_postgres(postgres_queue, scenario):
    await scenario(postgres_queue)


async def test_singleton_lease_rejects_second_owner_and_releases_on_exit(postgres_queue):
    async with telegram_worker_lease(postgres_queue) as owner:
        await owner.check()
        with pytest.raises(RuntimeError, match="Another Telegram worker"):
            async with telegram_worker_lease(postgres_queue):
                pytest.fail("Two workers acquired the same singleton lock")
        await owner.check()
    async with telegram_worker_lease(postgres_queue) as successor:
        await successor.check()


async def test_lost_postgres_connection_cancels_active_handler(postgres_queue):
    await scenarios.enqueue(postgres_queue, 1, 10)
    dispatcher = scenarios.GatedDispatcher()
    dispatcher.gates[1] = asyncio.Event()
    worker = scenarios.worker_for(postgres_queue, dispatcher)
    async with telegram_worker_lease(postgres_queue) as lease:
        task = asyncio.create_task(worker.run(process_inbox=True, lease=lease))
        try:
            await asyncio.wait_for(dispatcher.event(1).wait(), 2)
            async with postgres_queue() as session:
                await session.execute(
                    text("SELECT pg_terminate_backend(:pid)"), {"pid": lease.backend_pid}
                )
                await session.commit()
            with pytest.raises(RuntimeError, match="lease check failed"):
                await asyncio.wait_for(task, 3)
            assert dispatcher.active == 0
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_row_locked_lane_does_not_hide_other_user(postgres_queue):
    await scenarios.enqueue(postgres_queue, 1, 10)
    await scenarios.enqueue(postgres_queue, 2, 10)
    await scenarios.enqueue(postgres_queue, 3, 20)
    runtime = TelegramWorkerRuntime(
        scenarios.worker_for(
            postgres_queue,
            scenarios.GatedDispatcher(),
        )
    )
    async with postgres_queue() as session:
        await session.scalar(
            select(TelegramUpdateInbox)
            .where(
                TelegramUpdateInbox.update_id == 1,
            )
            .with_for_update()
        )
        job, lane = await asyncio.wait_for(runtime._claim(TelegramUpdateInbox), 2)
        assert job.update_id == 3 and lane == "user:20"
        await session.rollback()

"""A PostgreSQL session lock held for the entire Telegram worker lifetime."""

import asyncio
from contextlib import asynccontextmanager

from sqlalchemy import text

ADVISORY_LOCK_ID = 420_719_2027
LEASE_CHECK_SECONDS = 5


class TelegramWorkerLease:
    def __init__(self, connection, backend_pid):
        self.connection = connection
        self.backend_pid = backend_pid

    async def check(self):
        connection = self.connection
        if connection.closed or connection.invalidated:
            raise RuntimeError("Telegram worker lease connection was lost")
        try:
            async with asyncio.timeout(LEASE_CHECK_SECONDS):
                await self._verify_ownership()
        except Exception as exc:
            raise RuntimeError("Telegram worker lease check failed") from exc

    async def _verify_ownership(self):
        connection = self.connection
        owned = await connection.scalar(
            text("""
                SELECT pg_backend_pid() = :pid AND EXISTS (
                    SELECT 1 FROM pg_locks
                    WHERE locktype = 'advisory' AND pid = pg_backend_pid()
                      AND classid = :high AND objid = :low AND objsubid = 1 AND granted
                )
            """),
            {
                "pid": self.backend_pid,
                "high": ADVISORY_LOCK_ID >> 32,
                "low": ADVISORY_LOCK_ID & 0xFFFFFFFF,
            },
        )
        await connection.commit()
        if not owned:
            raise RuntimeError("Telegram worker lease was lost")


@asynccontextmanager
async def telegram_worker_lease(session_factory):
    engine = session_factory.kw["bind"]
    if engine.dialect.name != "postgresql":
        raise RuntimeError("Telegram worker requires PostgreSQL for its singleton lease")
    # Keep this connection checked out. Returning it to the pool could transfer the
    # session lock to an unrelated request and allow two schedulers to run.
    async with engine.connect() as connection:
        try:
            acquired = await connection.scalar(
                text("SELECT pg_try_advisory_lock(:lock_id)"), {"lock_id": ADVISORY_LOCK_ID}
            )
            if not acquired:
                raise RuntimeError("Another Telegram worker owns the lease")
            backend_pid = await connection.scalar(text("SELECT pg_backend_pid()"))
            await connection.commit()
            yield TelegramWorkerLease(connection, backend_pid)
        finally:
            # Closing the physical connection releases the session lock even when
            # shutdown follows an aborted transaction or a failed health check.
            await connection.invalidate()

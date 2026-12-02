from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings
from app.observability import timed


class Base(DeclarativeBase):
    pass


def make_engine(database_url: str | None = None):
    url = database_url or get_settings().database_url
    return create_async_engine(url, pool_pre_ping=True)


class TimedAsyncSession(AsyncSession):
    @timed("database.execute", require_trace=True)
    async def execute(self, *args, **kwargs):
        return await super().execute(*args, **kwargs)

    @timed("database.get", require_trace=True)
    async def get(self, *args, **kwargs):
        return await super().get(*args, **kwargs)

    @timed("database.flush", require_trace=True)
    async def flush(self, *args, **kwargs):
        return await super().flush(*args, **kwargs)

    @timed("database.commit", require_trace=True)
    async def commit(self):
        return await super().commit()


engine = make_engine()
AsyncSessionFactory = async_sessionmaker(engine, class_=TimedAsyncSession, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionFactory() as session:
        yield session

import asyncio
import json

import pytest
from aiogram import Bot
from aiogram.methods import SendMessage
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.main import create_app


def events(caplog):
    return [json.loads(record.message.removeprefix("Timing ")) for record in caplog.records
            if record.name == "app.timing" and record.message.startswith("Timing ")]


async def test_concurrent_traces_are_isolated_and_nested_stages_correlate(caplog):
    from app.observability import timed_stage

    ready = asyncio.Event()

    async def operation(name):
        with timed_stage(name, new_trace=True):
            ready.set()
            await asyncio.sleep(0)
            with timed_stage("child"):
                await asyncio.sleep(0)

    with caplog.at_level("INFO", logger="app.timing"):
        first = asyncio.create_task(operation("first"))
        await ready.wait()
        await asyncio.gather(first, operation("second"))
    records = events(caplog)
    parents = [e for e in records if e["stage"] in {"first", "second"}]
    assert len({e["trace_id"] for e in parents}) == 2
    for parent in parents:
        children = [e for e in records if e["stage"] == "child" and
                    e["trace_id"] == parent["trace_id"]]
        assert len(children) == 1
        assert children[0]["start_ms"] <= parent["elapsed_ms"]


async def test_timing_logs_errors_and_cancellation_without_exception_text(caplog):
    from app.observability import timed_stage

    with caplog.at_level("INFO", logger="app.timing"):
        with pytest.raises(ValueError), timed_stage("validation"):
            raise ValueError("private recipe and credential")
        with pytest.raises(asyncio.CancelledError), timed_stage("cancelled_call"):
            raise asyncio.CancelledError("private text")
    assert [e["outcome"] for e in events(caplog)] == ["error", "cancelled"]
    assert "private" not in caplog.text and "credential" not in caplog.text


async def test_telegram_network_delay_is_attributed_without_message_or_token(caplog):
    from app.observability import timed_stage
    from app.services.telegram_timing import TelegramRequestTimingMiddleware

    async def send(bot, method):
        await asyncio.sleep(0.025)
        return True

    bot = Bot("123456:test-token")
    try:
        with caplog.at_level("INFO", logger="app.timing"), timed_stage("telegram.inbox"):
            result = await TelegramRequestTimingMiddleware()(
                send, bot, SendMessage(chat_id=123, text="private recipe")
            )
        assert result is True
        record = next(e for e in events(caplog) if e["stage"] == "telegram.sendMessage")
        assert record["elapsed_ms"] >= 20
        assert "private recipe" not in caplog.text and "test-token" not in caplog.text
    finally:
        await bot.session.close()


async def test_database_commit_delay_has_its_own_stage(caplog, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db import TimedAsyncSession
    from app.observability import timed_stage

    original_commit = AsyncSession.commit

    async def delayed_commit(self):
        await asyncio.sleep(0.025)
        return await original_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", delayed_commit)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, class_=TimedAsyncSession)
    try:
        with caplog.at_level("INFO", logger="app.timing"), timed_stage("recipe.workflow"):
            async with factory() as session:
                await session.execute(text("select 1"))
                await session.commit()
        commit = next(e for e in events(caplog) if e["stage"] == "database.commit")
        assert commit["elapsed_ms"] >= 20
        assert "select 1" not in caplog.text
    finally:
        await engine.dispose()


async def test_web_trace_uses_route_template_and_never_logs_query(caplog):
    app = create_app(Settings(_env_file=None))

    @app.get("/probe/{item_id}")
    async def probe(item_id: str):
        return {"ok": True}

    with caplog.at_level("INFO", logger="app.timing"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/probe/private-id?token=private-token")
    assert response.status_code == 200
    record = next(e for e in events(caplog) if e["stage"] == "web.request")
    assert record["route"] == "/probe/{item_id}"
    assert record["status_code"] == 200
    assert "private" not in json.dumps(events(caplog))


async def test_http_success_is_distinct_from_invalid_ai_response_and_fallback(caplog):
    from types import SimpleNamespace

    from app.integrations.gemini.client import GeminiRecipeParser
    from app.services.recipe_text_parser import RecipeTextParser

    async def response(**kwargs):
        return SimpleNamespace(output_text=json.dumps({
            "ingredients": [{"raw_name": "private name", "mass_g": 100, "unit_detected": "g"}],
            "comment": {"private": "must never be logged"},
        }))

    async def close():
        pass

    client = SimpleNamespace(aio=SimpleNamespace(interactions=SimpleNamespace(create=response),
                                                aclose=close), close=lambda: None)
    provider = GeminiRecipeParser(api_key="private-key", model="test-model",
                                  client_factory=lambda _: client)
    parser = RecipeTextParser(Settings(_env_file=None, gemini_api_key="private-key"), provider)
    with caplog.at_level("INFO", logger="app.timing"):
        result = await parser.parse("rice 100\nfinal 100")
    assert result.ingredients[0].raw_name == "rice"
    records = events(caplog)
    assert len({e["trace_id"] for e in records}) == 1
    transports = [e for e in records if e["stage"] == "gemini.recipe_parse"]
    attempts = [e for e in records if e["stage"] == "recipe.attempt"]
    assert len(transports) == 2 and all(e["outcome"] == "success" for e in transports)
    assert [e["attempt"] for e in attempts] == [1, 2]
    assert all(e["outcome"] == "invalid" for e in attempts)
    assert all(e["validation_codes"] == ["comment.string_type"] for e in attempts)
    assert any(e["stage"] == "recipe.fallback" for e in records)
    assert "private" not in json.dumps(records)

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from google import genai

from app.integrations.gemini.client import GeminiRecipeParser, GeminiRecipeParserError


class GatedClient:
    def __init__(self, payload):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False
        self.closed = False
        self.async_closed = False
        self.payload = payload
        self.aio = SimpleNamespace(
            interactions=SimpleNamespace(create=self.create), aclose=self.aclose
        )
        self.interactions = SimpleNamespace(create=self.sync_create)

    def sync_create(self, **kwargs):
        raise AssertionError("A synchronous provider call would block other requests")

    async def create(self, **kwargs):
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return SimpleNamespace(output_text=json.dumps(self.payload))

    async def aclose(self):
        self.async_closed = True

    def close(self):
        self.closed = True


OPERATIONS = [
    (
        "parse_recipe_text",
        ["rice 100 g"],
        {},
        {
            "ingredients": [{"raw_name": "rice", "mass_g": 100, "unit_detected": "g"}],
            "recipe_category": "Other",
        },
    ),
    (
        "rank_food_matches",
        ["rice", [{"food_item_id": "rice-id"}]],
        {},
        {
            "suggestions": [{"food_item_id": "rice-id", "score": 0.9}],
        },
    ),
    ("translate_food_search_query", ["рис"], {}, {"search_query": "rice"}),
    (
        "classify_food",
        [],
        {"canonical_name": "Rice", "food_type": "Generic", "subcategories": []},
        {"category": "Other", "emoji": "🍚"},
    ),
    (
        "extract_nutrition_label",
        [b"synthetic image"],
        {"mime_type": "image/png"},
        {
            "food_name": "Rice",
            "basis": "per_100g",
            "kcal_per_100g": 350,
            "protein_per_100g": 7,
            "fat_per_100g": 1,
            "carbs_per_100g": 78,
            "confidence": 0.9,
            "needs_review": False,
            "warnings": [],
        },
    ),
]


@pytest.mark.parametrize("operation,args,kwargs,payload", OPERATIONS)
async def test_provider_wait_yields_and_closes_client(operation, args, kwargs, payload):
    client = GatedClient(payload)
    parser = GeminiRecipeParser(
        api_key="test-key", model="test-model", client_factory=lambda _: client
    )
    task = asyncio.create_task(getattr(parser, operation)(*args, **kwargs))
    try:
        await asyncio.wait_for(client.started.wait(), timeout=0.5)
        # This coroutine runs while the actual provider adapter is still waiting.
        await asyncio.sleep(0)
        assert not task.done()
        client.release.set()
        assert await task is not None
        assert client.async_closed and client.closed
    finally:
        client.release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_provider_deadline_cancels_request_and_closes_client():
    client = GatedClient({})
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="test-model",
        label_timeout_seconds=0.02,
        client_factory=lambda _: client,
    )
    with pytest.raises(GeminiRecipeParserError, match="timed out"):
        await asyncio.wait_for(
            parser.extract_nutrition_label(b"image", mime_type="image/png"), timeout=0.5
        )
    assert client.cancelled and client.async_closed and client.closed


async def test_caller_cancellation_is_not_converted_to_provider_failure():
    client = GatedClient({})
    parser = GeminiRecipeParser(
        api_key="test-key", model="test-model", client_factory=lambda _: client
    )
    task = asyncio.create_task(parser.translate_food_search_query("рис"))
    try:
        await asyncio.wait_for(client.started.wait(), timeout=0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert client.cancelled and client.async_closed and client.closed
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_real_sdk_async_transport_timeout_and_resource_cleanup():
    started = asyncio.Event()
    release = asyncio.Event()
    requests = []

    async def respond(request):
        requests.append(request)
        started.set()
        await release.wait()
        return httpx.Response(
            200,
            json={
                "id": "test",
                "status": "completed",
                "model": "test-model",
                "outputs": [{"type": "text", "text": '{"search_query":"rice"}'}],
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {"type": "text", "text": '{"search_query":"rice"}'},
                        ],
                    }
                ],
            },
        )

    client = genai.Client(
        api_key="test-key",
        http_options={
            "async_client_args": {"transport": httpx.MockTransport(respond)},
        },
    )
    http = client._api_client._async_httpx_client
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="test-model",
        client_factory=lambda _: client,
        translation_timeout_seconds=10,
    )
    task = asyncio.create_task(parser.translate_food_search_query("рис"))
    try:
        await asyncio.wait_for(started.wait(), 10)
        assert not task.done()
        release.set()
        assert await task == "rice"
        assert http.is_closed
        assert requests[0].extensions["timeout"]["read"] == 10
        serialized = json.loads(requests[0].content)
        assert serialized["response_format"]["mime_type"] == "application/json"
        schema = serialized["response_format"]["schema"]
        assert "search_query" in schema["required"]
        assert schema["properties"]["search_query"]["type"] == "string"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await http.aclose()


async def test_provider_failure_closes_client_and_logs_only_metadata(caplog):
    client = GatedClient({})

    async def fail(**kwargs):
        raise RuntimeError("private recipe text and provider credential")

    client.aio.interactions.create = fail
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="test-model",
        client_factory=lambda _: client,
    )
    with caplog.at_level("INFO"), pytest.raises(GeminiRecipeParserError) as error:
        await parser.translate_food_search_query("private ingredient")
    assert client.async_closed and client.closed
    assert "temporarily unavailable" in str(error.value)
    assert "private" not in caplog.text and "credential" not in caplog.text
    assert "outcome=error" in caplog.text and "search_translation" in caplog.text

from __future__ import annotations

import asyncio
import tempfile
import tracemalloc

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette import formparsers
from starlette.responses import PlainTextResponse

from app.config import Settings
from app.main import create_app
from app.web.request_limits import RequestBodyLimitMiddleware


@pytest.mark.asyncio
async def test_body_processing_capacity_is_reclaimed_and_leaves_gets_available():
    started = asyncio.Event()
    finish = asyncio.Event()

    async def downstream(scope, receive, send):
        if scope["path"] == "/first":
            assert (await receive())["body"] == b"first"
            started.set()
            await finish.wait()
        await PlainTextResponse("ok")(scope, receive, send)

    app = RequestBodyLimitMiddleware(downstream, max_concurrent_bodies=1)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = asyncio.create_task(client.post("/first", content=b"first"))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            busy = await client.post("/second", content=b"second")
            health = await client.get("/health")
        finally:
            finish.set()
            completed = await first
        recovered = await client.post("/second", content=b"second")

    assert busy.status_code == 503
    assert busy.headers["retry-after"] == "1"
    assert health.status_code == completed.status_code == recovered.status_code == 200


@pytest.mark.asyncio
async def test_body_read_deadline_releases_capacity_without_calling_downstream():
    seen = []

    async def downstream(scope, receive, send):
        seen.append(scope["path"])
        await PlainTextResponse("ok")(scope, receive, send)

    async def delayed_body():
        yield b"first"
        await asyncio.Event().wait()

    app = RequestBodyLimitMiddleware(
        downstream, max_concurrent_bodies=1, body_timeout_seconds=0.03
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await asyncio.wait_for(
            client.post("/slow", content=delayed_body()), timeout=2
        )
        recovered = await client.post("/normal", content=b"ordinary")

    assert response.status_code == 408
    assert recovered.status_code == 200
    assert seen == ["/normal"]


@pytest.mark.asyncio
async def test_tiny_body_fragments_have_bounded_buffer_memory():
    remaining = 128 * 1024
    delivered = bytearray()

    async def receive():
        nonlocal remaining
        remaining -= 1
        return {"type": "http.request", "body": b"x", "more_body": remaining > 0}

    async def downstream(scope, receive, send):
        while True:
            message = await receive()
            delivered.extend(message.get("body", b""))
            if not message.get("more_body", False):
                break

    async def send(message):
        pass

    tracemalloc.start()
    try:
        await RequestBodyLimitMiddleware(downstream)(
            {"type": "http", "headers": []}, receive, send
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert delivered == b"x" * (128 * 1024)
    assert peak < 2 * 1024 * 1024


@pytest.fixture
async def limited_app():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app = create_app(
        settings=Settings(_env_file=None), session_factory=sessions
    )
    yield app
    await engine.dispose()


@pytest.fixture
def multipart_bytes_written(monkeypatch):
    sizes = []

    class TrackedSpool(tempfile.SpooledTemporaryFile):
        def write(self, data):
            sizes.append(len(data))
            return super().write(data)

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", TrackedSpool)
    return sizes


@pytest.mark.asyncio
async def test_oversized_declared_upload_is_rejected_before_multipart_writes(
    limited_app, multipart_bytes_written
):
    async with AsyncClient(
        transport=ASGITransport(app=limited_app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/api/foods/label-photo/extract",
            files={"photo": ("label.png", b"small", "image/png")},
            headers={"Content-Length": str(12 * 1024 * 1024 + 1)},
        )

    assert response.status_code == 413
    assert sum(multipart_bytes_written) == 0
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asyncio
async def test_chunked_oversized_upload_is_rejected_before_multipart_writes(
    limited_app, multipart_bytes_written
):
    async def chunks():
        yield (
            b"--audit-boundary\r\n"
            b'Content-Disposition: form-data; name="photo"; filename="label.png"\r\n'
            b"Content-Type: image/png\r\n\r\n"
        )
        for _ in range(13):
            yield b"x" * (1024 * 1024)
        yield b"\r\n--audit-boundary--\r\n"

    async with AsyncClient(
        transport=ASGITransport(app=limited_app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/api/foods/label-photo/extract",
            content=chunks(),
            headers={"Content-Type": "multipart/form-data; boundary=audit-boundary"},
        )

    assert response.status_code == 413
    assert sum(multipart_bytes_written) == 0


@pytest.mark.asyncio
async def test_under_limit_upload_still_requires_authentication(limited_app):
    async with AsyncClient(
        transport=ASGITransport(app=limited_app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/api/foods/label-photo/extract",
            files={"photo": ("label.png", b"small", "image/png")},
        )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


@pytest.mark.asyncio
async def test_ten_megabyte_file_fits_the_request_allowance(limited_app):
    async with AsyncClient(
        transport=ASGITransport(app=limited_app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/api/foods/label-photo/extract",
            files={"photo": ("label.png", b"x" * (10 * 1024 * 1024), "image/png")},
        )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


@pytest.mark.asyncio
@pytest.mark.parametrize("length", ["-1", "invalid"])
async def test_invalid_content_length_is_rejected(limited_app, length):
    async with AsyncClient(
        transport=ASGITransport(app=limited_app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/api/foods/label-photo/extract",
            content=b"small",
            headers={"Content-Length": length},
        )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_small_streamed_form_and_health_still_work(limited_app):
    async def chunks():
        yield b"code="
        yield b"wrong"

    async with AsyncClient(
        transport=ASGITransport(app=limited_app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/login", content=chunks(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        health = await client.get("/health")

    assert response.status_code == 400
    assert health.status_code == 200

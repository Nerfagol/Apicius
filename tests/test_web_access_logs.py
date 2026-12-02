import json
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.main import create_app


def logged_app(path, **kwargs):
    return create_app(
        settings=Settings(
            _env_file=None, web_access_log_path=str(path),
            app_allowed_hosts_raw="testserver",
        ),
        **kwargs,
    )


def events(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


async def test_access_log_records_route_outcome_and_trusted_client_without_secrets(
    tmp_path, caplog
):
    path = tmp_path / "access.jsonl"
    app = logged_app(path)

    @app.post("/audit/{item_id}", status_code=403)
    async def denied(item_id: str):
        return {"detail": "denied"}

    transport = ASGITransport(app=app, client=("203.0.113.9", 1234))
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/audit/private-path-value?token=private-login-token",
            content="private-body-value",
            headers={
                "authorization": "Bearer private-header-value",
                "cookie": "session=private-cookie-value",
                "x-forwarded-for": "192.0.2.8",
                "x-request-id": "private-request-id",
            },
        )
    assert response.status_code == 403
    event, = events(path)
    assert event["client_ip"] == "203.0.113.9"
    assert event["method"] == "POST"
    assert event["route"] == "/audit/{item_id}"
    assert event["status_code"] == 403
    assert event["duration_ms"] >= 0
    assert event["timestamp"].endswith("+00:00")
    assert len(event["request_id"]) == 32
    assert "private-" not in path.read_text()
    assert "192.0.2.8" not in path.read_text()
    console = [record.getMessage() for record in caplog.records if record.name == "app.access"]
    console_event, = [json.loads(message) for message in console]
    assert console_event["client_ip"] == "203.0.113.9"
    assert console_event["route"] == "/audit/{item_id}"
    assert console_event["status_code"] == 403
    assert "private-" not in "".join(console)


@pytest.mark.parametrize("kind,status", [("host", 400), ("body", 413), ("unmatched", 404)])
async def test_access_log_includes_rejected_and_unmatched_requests(tmp_path, kind, status):
    path = tmp_path / "access.jsonl"
    app = logged_app(path)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        if kind == "host":
            response = await client.get("/login?token=private-token", headers={"host": "evil.test"})
        elif kind == "body":
            response = await client.post(
                "/login", content=b"x", headers={"content-length": str(12 * 1024 * 1024 + 1)}
            )
        else:
            response = await client.get("/private-probe?token=private-token")
    assert response.status_code == status
    event, = events(path)
    assert event["status_code"] == status
    assert event["route"] == "unmatched"
    assert "private-" not in path.read_text()


async def test_access_log_records_exceptions_without_exception_content(tmp_path):
    path = tmp_path / "access.jsonl"
    app = logged_app(path)

    @app.get("/audit-error")
    async def fail():
        raise RuntimeError("private-exception-value")

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver"
    ) as client:
        response = await client.get("/audit-error")
    assert response.status_code == 500
    event, = events(path)
    assert event["status_code"] == 500
    assert event["outcome"] == "error"
    assert "private-exception-value" not in path.read_text()


async def test_access_log_suppresses_only_successful_local_health_probes(tmp_path):
    path = tmp_path / "access.jsonl"

    @asynccontextmanager
    async def unavailable_database():
        raise RuntimeError("unavailable")
        yield

    app = logged_app(path, session_factory=unavailable_database)
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 1), raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.post("/health")).status_code == 405
        assert (await client.get("/ready")).status_code == 500
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("203.0.113.9", 1)), base_url="http://testserver"
    ) as client:
        assert (await client.get("/health")).status_code == 200
    assert [event["status_code"] for event in events(path)] == [405, 500, 200]


async def test_access_logs_rotate_and_survive_new_app_instance(tmp_path, monkeypatch):
    from app.web import access_logs

    monkeypatch.setattr(access_logs, "ACCESS_LOG_MAX_BYTES", 1024)
    path = tmp_path / "access.jsonl"
    for _ in range(2):
        app = logged_app(path)
        async with AsyncClient(
            transport=ASGITransport(app=app, client=("203.0.113.9", 1)),
            base_url="http://testserver",
        ) as client:
            for _ in range(24):
                assert (await client.get("/health")).status_code == 200
    files = list(tmp_path.glob("access.jsonl*"))
    assert len(files) == 5
    assert sum(p.stat().st_size for p in files) <= 5 * 1024
    retained = [event for p in files for event in events(p)]
    ids = [event["request_id"] for event in retained]
    assert len(set(ids)) == len(ids)
    before = path.read_text()
    app = logged_app(path)
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("203.0.113.9", 1)), base_url="http://testserver"
    ) as client:
        await client.get("/health")
    assert any(p.read_text().startswith(before) for p in files)


async def test_access_log_keeps_sent_status_when_stream_fails(tmp_path):
    from app.web.access_logs import WebsiteAccessMiddleware

    path = tmp_path / "access.jsonl"

    async def broken_stream(scope, receive, send):
        await send({"type": "http.response.start", "status": 201, "headers": []})
        raise RuntimeError("private-stream-error")

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        pass

    with pytest.raises(RuntimeError, match="private-stream-error"):
        await WebsiteAccessMiddleware(broken_stream, log_path=str(path))(
            {"type": "http", "method": "GET", "path": "/", "client": ("203.0.113.9", 1)},
            receive, send,
        )
    event, = events(path)
    assert event["status_code"] == 201
    assert event["outcome"] == "error"
    assert "private-stream-error" not in path.read_text()

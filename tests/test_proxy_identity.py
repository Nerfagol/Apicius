import pytest
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        ("198.51.100.10", "192.0.2.99", "198.51.100.10"),
        ("172.29.4.1", "192.0.2.99, 203.0.113.10", "203.0.113.10"),
    ],
)
async def test_explicit_proxy_peers_preserve_real_client(peer, forwarded, expected):
    clients = []

    async def downstream(scope, receive, send):
        clients.append(scope["client"][0])

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        pass

    await ProxyHeadersMiddleware(downstream, trusted_hosts="172.29.4.1")(
        {
            "type": "http", "client": (peer, 12345), "scheme": "http",
            "headers": [(b"x-forwarded-for", forwarded.encode())],
        }, receive, send,
    )
    assert clients == [expected]

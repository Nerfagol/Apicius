from __future__ import annotations

import asyncio

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_REQUEST_BODY_BYTES = 12 * 1024 * 1024
MAX_CONCURRENT_REQUEST_BODIES = 8
REQUEST_BODY_TIMEOUT_SECONDS = 120


class RequestBodyLimitMiddleware:
    """Bound the complete body before multipart parsers can spool uploaded files."""

    def __init__(
        self,
        app: ASGIApp,
        max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
        *,
        max_concurrent_bodies: int = MAX_CONCURRENT_REQUEST_BODIES,
        body_timeout_seconds: float = REQUEST_BODY_TIMEOUT_SECONDS,
    ) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.max_concurrent_bodies = max_concurrent_bodies
        self.body_timeout_seconds = body_timeout_seconds
        self.active_bodies = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        lengths = []
        for name, value in scope.get("headers", []):
            if name.lower() != b"content-length":
                continue
            try:
                if not value.isdigit():
                    raise ValueError
                lengths.append(int(value))
            except ValueError:
                await JSONResponse(
                    {"detail": "Invalid Content-Length"}, status_code=400
                )(scope, receive, send)
                return
        if len(set(lengths)) > 1:
            await JSONResponse(
                {"detail": "Conflicting Content-Length headers"}, status_code=400
            )(scope, receive, send)
            return
        if lengths and lengths[0] > self.max_body_bytes:
            await self._too_large()(scope, receive, send)
            return

        deadline = asyncio.get_running_loop().time() + self.body_timeout_seconds
        try:
            async with asyncio.timeout_at(deadline):
                first = await receive()
                while not first.get("body") and first.get("more_body", False):
                    first = await receive()
        except TimeoutError:
            await self._too_slow(scope, receive, send)
            return
        if first["type"] == "http.disconnect":
            return
        if not first.get("body") and not first.get("more_body", False):
            await self._forward(scope, receive, send, b"")
            return

        # Reserve a slot without queuing. Keep it through multipart parsing
        # and the endpoint so the buffered body stays inside the same budget.
        if self.active_bodies >= self.max_concurrent_bodies:
            await JSONResponse(
                {"detail": "Request body capacity is busy."},
                status_code=503,
                headers={"Retry-After": "1"},
            )(scope, receive, send)
            return
        self.active_bodies += 1
        try:
            try:
                async with asyncio.timeout_at(deadline):
                    body = await self._buffer_body(first, receive)
                del first
            except TimeoutError:
                await self._too_slow(scope, receive, send)
                return
            if isinstance(body, JSONResponse):
                await body(scope, receive, send)
            elif body is not None:
                await self._forward(scope, receive, send, body)
        finally:
            self.active_bodies -= 1

    async def _buffer_body(
        self, message: Message, receive: Receive
    ) -> bytes | JSONResponse | None:
        # Cap buffering before multipart parsing can open any temporary files.
        body = bytearray()
        while True:
            if message["type"] == "http.disconnect":
                return None
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.max_body_bytes:
                return self._too_large()
            body.extend(chunk)
            if not message.get("more_body", False):
                return bytes(body)
            message = await receive()

    async def _forward(
        self, scope: Scope, receive: Receive, send: Send, replay_body: bytes | None
    ) -> None:
        async def replay_receive() -> Message:
            nonlocal replay_body
            if replay_body is not None:
                message = {"type": "http.request", "body": replay_body, "more_body": False}
                replay_body = None
                return message
            return await receive()

        await self.app(scope, replay_receive, send)

    @staticmethod
    def _too_large() -> JSONResponse:
        return JSONResponse({"detail": "Request body is too large."}, status_code=413)

    @staticmethod
    async def _too_slow(scope: Scope, receive: Receive, send: Send) -> None:
        await JSONResponse(
            {"detail": "Request body read timed out."}, status_code=408
        )(scope, receive, send)

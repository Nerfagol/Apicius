"""Private HTTP records with route templates and allowlisted diagnostic paths."""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import UTC, datetime
from functools import lru_cache
from ipaddress import ip_address
from logging.handlers import RotatingFileHandler
from pathlib import Path

from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

ACCESS_LOG_MAX_BYTES = 10 * 1024 * 1024
ACCESS_LOG_BACKUP_COUNT = 4
logger = logging.getLogger("app.access")
logger.setLevel(logging.INFO)


# Only fixed diagnostic vocabulary may survive in an unknown path. Arbitrary
# segments (including short credentials, names and IDs) are never logged.
_DIAGNOSTIC_SEGMENTS = frozenset({
    "static", ".env", ".git", ".svn", ".well-known", "config", "config.json",
    "config.php", "wp-admin", "wp-login.php", "wp-content", "wp-includes",
    "xmlrpc.php", "wordpress", "phpmyadmin", "admin", "login", "api",
    "cgi-bin", "vendor", "phpunit", "eval-stdin.php", "actuator", "health",
    "server-status", "robots.txt", "sitemap.xml", "favicon.ico", "index.php",
    "index.html", "boaform", "manager", "html", "console", "debug", "v1",
})


def _diagnostic_path(path: str) -> str:
    # Bound work as well as output; do not decode arbitrary encodings into logs.
    parts = path[:2048].split("/")
    segments = parts[1:9]
    result = "/" + "/".join(
        part if part in _DIAGNOSTIC_SEGMENTS else "[redacted]"
        for part in segments if part
    )
    if len(parts) > 9 or len(path) > 2048:
        result += "/[truncated]"
    return result[:256]


@lru_cache(maxsize=8)
def _public_asset_paths(directories: tuple[str, ...]) -> frozenset[str]:
    # Server-owned file names, cached once per static mount, rather than an
    # attacker-controlled filename pattern. No uploads or arbitrary URL values.
    paths = set()
    for directory in directories:
        root = Path(directory)
        try:
            paths.update(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        except OSError:
            continue
    return frozenset(paths)


def _path_details(scope: Scope, path: str) -> dict[str, str]:
    endpoint = scope.get("endpoint")
    if isinstance(endpoint, StaticFiles) and scope.get("root_path") == "/static":
        relative = path.removeprefix("/static/")
        assets = _public_asset_paths(tuple(str(p) for p in endpoint.all_directories))
        safe = path if relative in assets and len(path) <= 256 else _diagnostic_path(path)
        return {"request_kind": "static", "route": "/static/{path}", "path": safe}
    route = getattr(scope.get("route"), "path", None)
    if route is not None:
        return {"request_kind": "route", "route": route}
    return {"request_kind": "unmatched", "route": "unmatched", "path": _diagnostic_path(path)}


class WebsiteAccessMiddleware:
    def __init__(self, app: ASGIApp, log_path: str | None = None):
        self.app = app
        self.file_handler = (
            RotatingFileHandler(
                log_path, maxBytes=ACCESS_LOG_MAX_BYTES,
                backupCount=ACCESS_LOG_BACKUP_COUNT, encoding="utf-8",
            )
            if log_path else None
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            try:
                return await self.app(scope, receive, send)
            finally:
                if scope["type"] == "lifespan" and self.file_handler:
                    self.file_handler.close()

        path = scope.get("path", "")
        started = time.monotonic()
        status = 500
        outcome = "completed"
        client = scope.get("client")
        try:
            address = ip_address(client[0]) if client else None
        except ValueError:
            address = None
        method = scope.get("method", "")
        method = method if re.fullmatch(r"[A-Z]{1,16}", method) else "OTHER"

        async def record_status(message: Message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, record_status)
        except BaseException:
            outcome = "error"
            raise
        finally:
            quiet_probe = (
                address is not None and address.is_loopback
                and method == "GET" and 200 <= status < 300
                and scope.get("path") in {"/health", "/ready"}
                and outcome == "completed"
            )
            if not quiet_probe:
                details = _path_details(scope, path)
                event = {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "event": "web.access",
                    "request_id": uuid.uuid4().hex,
                    "client_ip": str(address) if address else "unknown",
                    "method": method,
                    **details,
                    "status_code": status,
                    "duration_ms": round((time.monotonic() - started) * 1000, 2),
                    "outcome": outcome,
                }
                payload = json.dumps(event, separators=(",", ":"))
                logger.info(payload)
                if self.file_handler:
                    self.file_handler.handle(logging.LogRecord(
                        logger.name, logging.INFO, __file__, 0, payload, (), None,
                    ))

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import Settings, get_settings
from app.db import AsyncSessionFactory
from app.observability import configure_timing_logging, timed_stage
from app.services.login_rate_limiter import LoginRateLimiter
from app.web.access_logs import WebsiteAccessMiddleware
from app.web.frontend import PRIVATE_HEADERS, wants_page
from app.web.request_limits import RequestBodyLimitMiddleware
from app.web.routes import router as web_router


def create_app(settings: Settings | None = None, session_factory=None) -> FastAPI:
    app_settings = settings or get_settings()
    configure_timing_logging(app_settings.log_level)
    production = app_settings.app_env.strip().casefold() == "production"
    app = FastAPI(
        title="Family KBJU Recipe Manager",
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        openapi_url=None if production else "/openapi.json",
    )
    app.state.settings = app_settings
    app.state.session_factory = session_factory or AsyncSessionFactory
    app.state.login_rate_limiter = LoginRateLimiter(
        max_failures=app_settings.login_rate_limit_attempts,
        window_seconds=app_settings.login_rate_limit_window_seconds,
    )
    app.add_middleware(RequestBodyLimitMiddleware)

    @app.middleware("http")
    async def request_timing(request, call_next):
        if request.url.path in {"/health", "/ready"} or request.url.path.startswith("/static/"):
            return await call_next(request)
        with timed_stage("web.request", new_trace=True) as event:
            try:
                response = await call_next(request)
                event["status_code"] = response.status_code
                return response
            finally:
                route = request.scope.get("route")
                event["route"] = getattr(route, "path", "unmatched")

    if app_settings.app_allowed_hosts:
        app.add_middleware(
            TrustedHostMiddleware,
            allowed_hosts=app_settings.app_allowed_hosts,
        )

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        if wants_page(request):
            location = response.headers.get("location", "")
            if (
                response.status_code in {301, 302, 303, 307, 308}
                and location.startswith("/")
                and not location.startswith("//")
            ):
                expired = location.startswith("/login?next=")
                converted = JSONResponse(
                    {"detail": "Authentication required", "redirect": location}
                    if expired
                    else {"redirect": location},
                    status_code=401 if expired else 200,
                )
                for key, value in response.raw_headers:
                    if key.lower() not in {b"content-type", b"content-length", b"location"}:
                        converted.raw_headers.append((key, value))
                response = converted
            response.headers.update(PRIVATE_HEADERS)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'self'; form-action 'self'; object-src 'none'; "
            "frame-ancestors 'none'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; script-src-attr 'none'; "
            "connect-src 'self'"
        )
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        )
        if production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    app.mount("/static", StaticFiles(directory="app/web/static"), name="static")
    app.include_router(web_router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready() -> dict[str, str]:
        async with app.state.session_factory() as session:
            await session.execute(text("select 1"))
        return {"status": "ready"}

    # Last registered is outermost: include rejected hosts and oversized requests.
    app.add_middleware(WebsiteAccessMiddleware, log_path=app_settings.web_access_log_path)
    return app


app = create_app()

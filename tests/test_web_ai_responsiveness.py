import asyncio

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_gemini_responsiveness import OPERATIONS, GatedClient
from test_web_quick_food_editor import _png_bytes, _production_settings, _web_session

from app.db import Base
from app.integrations.gemini.client import GeminiRecipeParser
from app.main import create_app
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings


async def test_label_wait_keeps_health_and_authenticated_catalogue_responsive(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'web.db'}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            user = User(telegram_user_id=101, display_name="Test member", role=UserRole.MEMBER)
            session.add(user)
            await session.commit()
        settings = _production_settings(tmp_path)
        app = create_app(settings=settings, session_factory=factory)
        auth = AuthService(
            AuthSettings(
                secret_key=settings.secret_key,
                admin_ids=set(),
                allowed_ids={101},
            )
        )
        token, csrf = await _web_session(factory, auth, user.id)
        provider = GatedClient(OPERATIONS[-1][-1])
        app.state.label_photo_extractor = GeminiRecipeParser(
            api_key="test",
            model="test",
            client_factory=lambda _: provider,
        )
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://test.local",
            cookies={"kbju_session": token},
        ) as client:
            scan = asyncio.create_task(
                client.post(
                    "/api/foods/label-photo/extract",
                    files={"photo": ("label.png", _png_bytes(), "image/png")},
                    headers={"X-CSRF-Token": csrf},
                )
            )
            try:
                await asyncio.wait_for(provider.started.wait(), 2)
                async with asyncio.timeout(1):
                    health = await client.get("/health")
                    catalogue = await client.get("/foods")
                assert health.status_code == catalogue.status_code == 200
                assert not scan.done()
                provider.release.set()
                response = await asyncio.wait_for(scan, 2)
                assert response.status_code == 200
                assert "label_photo_id" in response.json()
            finally:
                provider.release.set()
                await asyncio.gather(scan, return_exceptions=True)
    finally:
        await engine.dispose()

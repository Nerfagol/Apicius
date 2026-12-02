from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from itsdangerous import URLSafeSerializer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.bot.main import recipe_session_id_from_callback
from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.telegram import (
    TelegramJobStatus,
    TelegramOutbox,
    TelegramRecipeSession,
    TelegramRecipeSessionState,
    TelegramUpdateInbox,
)
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings, LoginCodeExpired
from app.services.recipe_service import RecipeIngredientInput, RecipeService
from app.services.telegram_jobs import (
    TelegramJobWorker,
    enqueue_channel_publish,
    queue_session_sync_for_version,
)
from app.services.telegram_recipe_workflow import TelegramRecipeWorkflow


@pytest.mark.asyncio
async def test_magic_link_creates_persistent_session_and_preserves_destination(async_session):
    service = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={42})
    )
    grant = await service.create_login_grant(
        async_session,
        telegram_user_id=42,
        username="member",
        display_name="Member",
        return_path="/recipes?category=Soup",
    )
    user, return_path = await service.consume_magic_link(
        async_session, token=grant.link_token
    )
    with pytest.raises(LoginCodeExpired):
        await service.consume_login_code(async_session, code=grant.code)
    token = await service.create_web_session(
        async_session, user_id=user.id, user_agent="test browser"
    )
    await async_session.commit()

    loaded = await service.load_web_session(async_session, token)
    assert loaded is not None
    assert loaded[0].id == user.id
    assert return_path == "/recipes?category=Soup"

    await service.revoke_web_session(async_session, token)
    await async_session.commit()
    assert await service.load_web_session(async_session, token) is None


@pytest.mark.asyncio
async def test_pre_server_session_signed_cookie_is_not_accepted(async_session):
    user = User(display_name="Member", role=UserRole.MEMBER, is_active=True)
    async_session.add(user)
    await async_session.flush()
    legacy_token = URLSafeSerializer(
        "test-secret", salt="kbju-session"
    ).dumps({"user_id": str(user.id)})
    service = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids=set())
    )

    assert await service.load_web_session(async_session, legacy_token) is None


@pytest.mark.asyncio
async def test_web_session_has_fixed_90_day_expiry(async_session):
    now = datetime(2026, 7, 19, tzinfo=UTC)
    user = User(display_name="Member", role=UserRole.MEMBER, is_active=True)
    async_session.add(user)
    await async_session.flush()
    service = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids=set())
    )
    token = await service.create_web_session(async_session, user_id=user.id, now=now)
    assert await service.load_web_session(
        async_session, token, now=now + timedelta(days=89)
    )
    assert (
        await service.load_web_session(async_session, token, now=now + timedelta(days=90))
        is None
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("/versions/123?edit=1", "/versions/123?edit=1"),
        ("https://evil.example", "/"),
        ("//evil.example/path", "/"),
        ("/%2f%2fevil.example", "/"),
        ("/safe\\unsafe", "/"),
    ],
)
def test_return_path_validation(value, expected):
    assert AuthService.validate_return_path(value) == expected


def test_callback_session_id_parser_extracts_recipe_session_id():
    value = "7b898228-f9d8-4a67-8f7a-739d94739c90"
    callbacks = [
        f"recipe:pick:{value}:0:1",
        f"recipe:ve:nut:{value}:0",
        f"recipe:nut:manual:{value}",
        f"recipe:nut:label:{value}",
        f"recipe:nut:cancel:{value}",
    ]

    assert all(str(recipe_session_id_from_callback(item)) == value for item in callbacks)
    assert recipe_session_id_from_callback("fs:a:version-id") is None


@pytest.mark.asyncio
async def test_webhook_validates_secret_and_deduplicates_updates():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        telegram_update_mode="webhook",
        telegram_webhook_secret="webhook-secret",
    )
    app = create_app(settings=settings, session_factory=session_factory)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post("/telegram/webhook", json={"update_id": 10})
        assert denied.status_code == 403
        headers = {"X-Telegram-Bot-Api-Secret-Token": "webhook-secret"}
        first = await client.post("/telegram/webhook", headers=headers, json={"update_id": 10})
        second = await client.post("/telegram/webhook", headers=headers, json={"update_id": 10})
        assert first.status_code == second.status_code == 200
    async with session_factory() as session:
        assert await session.scalar(select(func.count(TelegramUpdateInbox.id))) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_webhook_returns_503_when_inbox_persistence_is_unavailable():
    class BrokenSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def execute(self, *_args, **_kwargs):
            raise RuntimeError("database unavailable")

    settings = Settings(
        telegram_update_mode="webhook",
        telegram_webhook_secret="webhook-secret",
    )
    app = create_app(settings=settings, session_factory=lambda: BrokenSession())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "webhook-secret"},
            json={"update_id": 11},
        )

    assert response.status_code == 503


@pytest.mark.asyncio
async def test_webhook_route_is_disabled_in_polling_mode():
    settings = Settings(telegram_update_mode="polling")
    app = create_app(settings=settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/telegram/webhook", json={"update_id": 12})

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_magic_login_route_sets_90_day_cookie_and_opens_destination():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        allowed_telegram_user_ids_raw="42",
        web_session_ttl_days=90,
    )
    async with session_factory() as session:
        grant = await AuthService(AuthSettings.from_settings(settings)).create_login_grant(
            session,
            telegram_user_id=42,
            username="member",
            display_name="Member",
            return_path="/recipes",
        )
        await session.commit()
    app = create_app(settings=settings, session_factory=session_factory)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/auth/telegram", params={"token": grant.link_token}, follow_redirects=False
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/recipes"
        assert "Max-Age=7776000" in response.headers["set-cookie"]
        recipes = await client.get("/recipes")
        assert recipes.status_code == 200
    await engine.dispose()


@pytest.mark.asyncio
async def test_channel_outbox_is_deduplicated(async_session):
    from app.models.recipes import RecipeFamily, RecipeVersion, RecipeVersionStatus

    family = RecipeFamily(title="Soup")
    version = RecipeVersion(
        family=family,
        version_number=1,
        title="Soup",
        final_weight_g=Decimal("100"),
        total_kcal=Decimal("10"),
        total_protein_g=Decimal("1"),
        total_fat_g=Decimal("1"),
        total_carbs_g=Decimal("1"),
        total_fiber_g=Decimal("0"),
        kcal_per_100g=Decimal("10"),
        protein_per_100g=Decimal("1"),
        fat_per_100g=Decimal("1"),
        carbs_per_100g=Decimal("1"),
        fiber_per_100g=Decimal("0"),
        status=RecipeVersionStatus.CONFIRMED,
    )
    async_session.add_all([family, version])
    await async_session.flush()
    first = await enqueue_channel_publish(async_session, version.id)
    second = await enqueue_channel_publish(async_session, version.id)
    assert first.id == second.id
    assert first.status == TelegramJobStatus.PENDING
    assert await async_session.scalar(select(func.count(TelegramOutbox.id))) == 1


@pytest.mark.asyncio
async def test_explicit_channel_resync_requeues_completed_same_revision(async_session):
    from app.models.recipes import RecipeFamily, RecipeVersion, RecipeVersionStatus

    family = RecipeFamily(title="Soup")
    version = RecipeVersion(
        family=family,
        version_number=1,
        title="Soup",
        final_weight_g=Decimal("100"),
        total_kcal=Decimal("10"),
        total_protein_g=Decimal("1"),
        total_fat_g=Decimal("1"),
        total_carbs_g=Decimal("1"),
        total_fiber_g=Decimal("0"),
        kcal_per_100g=Decimal("10"),
        protein_per_100g=Decimal("1"),
        fat_per_100g=Decimal("1"),
        carbs_per_100g=Decimal("1"),
        fiber_per_100g=Decimal("0"),
        status=RecipeVersionStatus.CONFIRMED,
    )
    async_session.add_all([family, version])
    await async_session.flush()
    first = await enqueue_channel_publish(async_session, version.id)
    first.status = TelegramJobStatus.SUCCEEDED
    first.attempts = 2
    first.processed_at = datetime.now(UTC)
    await async_session.flush()

    second = await enqueue_channel_publish(async_session, version.id)

    assert second.id == first.id
    assert second.status == TelegramJobStatus.PENDING
    assert second.attempts == 0
    assert second.processed_at is None
    assert await async_session.scalar(select(func.count(TelegramOutbox.id))) == 1


@pytest.mark.asyncio
async def test_web_resolver_uses_local_food_and_continues_telegram_recipe():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        allowed_telegram_user_ids_raw="42",
    )
    async with session_factory() as session:
        user = User(
            telegram_user_id=42,
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        food = FoodItem(
            canonical_name="chicken breast",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.MANUAL,
            confidence=Decimal("1"),
        )
        recipe_session = TelegramRecipeSession(
            telegram_user_id=42,
            chat_id=42,
            state=TelegramRecipeSessionState.UNRESOLVED,
            parsed_json={
                "type": "recipe_input_parse",
                "language": "en",
                "recipe_title": "Chicken",
                "ingredients": [
                    {
                        "raw_name": "chicken",
                        "mass_g": "100",
                        "unit_detected": "g",
                        "confidence": 1,
                    }
                ],
                "final_weight_g": "100",
                "comment": None,
                "warnings": [],
            },
            resolved_food_item_ids={},
            pending_data={
                "pending_ingredient_index": 0,
                "pending_raw_name": "chicken",
            },
        )
        session.add_all([user, food, recipe_session])
        await session.commit()
        token = await AuthService(
            AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={42})
        ).create_web_session(session, user_id=user.id)
        await session.commit()
        ids = (recipe_session.id, food.id)

    app = create_app(settings=settings, session_factory=session_factory)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            f"/telegram/sessions/{ids[0]}/ingredients/0/resolve",
            data={"choice": "local", "food_item_id": str(ids[1])},
            cookies={"kbju_session": token},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"].startswith("/versions/")
        stale = await client.post(
            f"/telegram/sessions/{ids[0]}/ingredients/0/resolve",
            data={"choice": "local", "food_item_id": str(ids[1])},
            cookies={"kbju_session": token},
            follow_redirects=False,
        )
        assert stale.status_code == 409
    async with session_factory() as session:
        stored = await session.get(TelegramRecipeSession, ids[0])
        assert stored.state == TelegramRecipeSessionState.DRAFT_READY
        assert stored.draft_recipe_version_id is not None
        assert await session.scalar(select(func.count(TelegramOutbox.id))) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_outbox_worker_edits_linked_private_recipe_message():
    from app.models.recipes import RecipeFamily, RecipeVersion, RecipeVersionStatus

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        family = RecipeFamily(title="Soup")
        version = RecipeVersion(
            family=family,
            version_number=1,
            title="Soup",
            final_weight_g=Decimal("100"),
            total_kcal=Decimal("10"),
            total_protein_g=Decimal("1"),
            total_fat_g=Decimal("1"),
            total_carbs_g=Decimal("1"),
            total_fiber_g=Decimal("0"),
            kcal_per_100g=Decimal("10"),
            protein_per_100g=Decimal("1"),
            fat_per_100g=Decimal("1"),
            carbs_per_100g=Decimal("1"),
            fiber_per_100g=Decimal("0"),
            status=RecipeVersionStatus.CONFIRMED,
        )
        session.add_all([family, version])
        await session.flush()
        recipe_session = TelegramRecipeSession(
            telegram_user_id=42,
            chat_id=42,
            state=TelegramRecipeSessionState.DRAFT_READY,
            draft_recipe_version_id=version.id,
            active_message_id=99,
        )
        session.add(recipe_session)
        await session.flush()
        await queue_session_sync_for_version(session, version.id)
        await session.commit()

    class FakeBot:
        def __init__(self):
            self.edits = []

        async def edit_message_text(self, **kwargs):
            self.edits.append(kwargs)

        async def send_message(self, **kwargs):
            raise AssertionError(f"Unexpected replacement message: {kwargs}")

    class FakeDispatcher:
        async def feed_update(self, bot, update):
            del bot, update

    bot = FakeBot()
    worker = TelegramJobWorker(
        settings=Settings(secret_key="test-secret"),
        bot=bot,
        dispatcher=FakeDispatcher(),
        session_factory=session_factory,
    )
    assert await worker.process_outbox_once()
    assert bot.edits[0]["chat_id"] == 42
    assert bot.edits[0]["message_id"] == 99
    async with session_factory() as session:
        event = (await session.execute(select(TelegramOutbox))).scalar_one()
        assert event.status == TelegramJobStatus.SUCCEEDED
    await engine.dispose()


@pytest.mark.asyncio
async def test_web_draft_sync_rebuilds_interactive_telegram_editor():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        secret_key="test-secret",
        allowed_telegram_user_ids_raw="42",
        admin_telegram_user_ids_raw="42",
        app_base_url="http://testserver",
        gemini_api_key=None,
        enable_fatsecret_autocomplete=False,
        enable_open_food_facts_search=False,
        enable_usda_search=False,
    )
    async with session_factory() as session:
        chicken = FoodItem(
            canonical_name="chicken breast",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        oil = FoodItem(
            canonical_name="olive oil",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("884"),
            protein_per_100g=Decimal("0"),
            fat_per_100g=Decimal("100"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        session.add_all([chicken, oil])
        await session.flush()
        workflow = TelegramRecipeWorkflow(settings)
        original = await workflow.handle_recipe_text(
            session,
            telegram_user_id=42,
            chat_id=42,
            username="member",
            display_name="Member",
            text="title: Chicken\nchicken breast 500 g\nfinal 430 g",
        )
        confirmed = await workflow.confirm_session(
            session, original.session.id, telegram_user_id=42
        )
        assert confirmed.version is not None
        editor = await workflow.start_version_edit(
            session,
            confirmed.version.id,
            telegram_user_id=42,
            chat_id=42,
            username="member",
            display_name="Member",
        )
        editor.session.active_message_id = 99
        assert editor.version is not None
        await RecipeService().update_draft_version(
            session,
            editor.version.id,
            final_weight_g=Decimal("450"),
            cooking_instructions="Updated in web",
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=chicken.id,
                    raw_text="chicken breast",
                    mass_g=Decimal("430"),
                ),
                RecipeIngredientInput(
                    food_item_id=oil.id,
                    raw_text="olive oil",
                    mass_g=Decimal("20"),
                ),
            ],
        )
        await queue_session_sync_for_version(session, editor.version.id)
        editor_session_id = editor.session.id
        await session.commit()

    class FakeBot:
        def __init__(self):
            self.edits = []

        async def edit_message_text(self, **kwargs):
            self.edits.append(kwargs)

        async def send_message(self, **kwargs):
            raise AssertionError(f"Unexpected replacement message: {kwargs}")

    class FakeDispatcher:
        async def feed_update(self, bot, update):
            del bot, update

    bot = FakeBot()
    worker = TelegramJobWorker(
        settings=settings,
        bot=bot,
        dispatcher=FakeDispatcher(),
        session_factory=session_factory,
    )
    assert await worker.process_outbox_once()

    edit = bot.edits[0]
    assert "Draft updated in the web app" in edit["text"]
    assert "Ingredients 1–2 of 2" in edit["text"]
    buttons = [
        button
        for row in edit["reply_markup"].inline_keyboard
        for button in row
    ]
    assert any(
        button.callback_data == f"recipe:ve:m:{editor_session_id}:1"
        for button in buttons
    )
    assert any(
        button.url
        and "/auth/telegram?" in button.url
        for button in buttons
    )

    async with session_factory() as session:
        stored = await session.get(TelegramRecipeSession, editor_session_id)
        assert stored is not None
        assert stored.state == TelegramRecipeSessionState.DRAFT_READY
        assert len(stored.parsed_json["ingredients"]) == 2
        assert stored.parsed_json["ingredients"][1]["raw_name"] == "olive oil"
        assert len(stored.resolved_food_item_ids) == 2
        assert stored.pending_data == {"editor_mode": "menu", "editor_page": 0}

    await engine.dispose()


@pytest.mark.asyncio
async def test_starting_new_recipe_supersedes_previous_active_session(async_session):
    food = FoodItem(
        canonical_name="chicken breast",
        state=FoodState.RAW,
        kcal_per_100g=Decimal("120"),
        protein_per_100g=Decimal("23"),
        fat_per_100g=Decimal("2.6"),
        carbs_per_100g=Decimal("0"),
        fiber_per_100g=Decimal("0"),
        source=FoodSource.MANUAL,
        confidence=Decimal("1"),
    )
    async_session.add(food)
    await async_session.flush()
    settings = Settings(
        allowed_telegram_user_ids_raw="42",
        gemini_api_key=None,
        enable_fatsecret_autocomplete=False,
        enable_open_food_facts_search=False,
        enable_usda_search=False,
    )
    workflow = TelegramRecipeWorkflow(settings)
    first = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=42,
        chat_id=42,
        username="member",
        display_name="Member",
        text="title: First\nchicken breast 100\nfinal 100",
    )
    second = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=42,
        chat_id=42,
        username="member",
        display_name="Member",
        text="title: Second\nchicken breast 100\nfinal 100",
    )
    await async_session.flush()
    await async_session.refresh(first.session)
    assert first.session.state == TelegramRecipeSessionState.SUPERSEDED
    assert second.session.state == TelegramRecipeSessionState.DRAFT_READY
    assert await workflow.active_session(async_session, telegram_user_id=42) == second.session

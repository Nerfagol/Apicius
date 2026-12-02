from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from uuid import UUID

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.integrations.gemini.image_generator import GeneratedRecipeImage
from app.main import create_app
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.recipes import RecipeFamily, RecipeVersion
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings
from app.services.recipe_cover_images import RecipeCoverImageService


def png():
    out = BytesIO()
    Image.new("RGB", (80, 60), "orange").save(out, "PNG")
    return out.getvalue()


@pytest_asyncio.fixture
async def image_site(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        _env_file=None,
        app_env="production",
        app_base_url="https://test.local",
        app_allowed_hosts_raw="test.local",
        secret_key="image-test-" + "x" * 48,
        database_url="postgresql+psycopg://kbju:image_test_password_long@postgres:5432/kbju",
        telegram_bot_token="123456:test-token",
        telegram_update_mode="webhook",
        telegram_webhook_url="https://test.local/telegram/webhook",
        telegram_webhook_secret="w" * 64,
        telegram_bot_username="image_test_bot",
        allowed_telegram_user_ids_raw="1,2,3",
        trust_proxy_headers=True,
        upload_dir=str(tmp_path),
    )
    auth = AuthService(AuthSettings.from_settings(settings))
    tokens = {}
    users = {}
    async with factory() as db:
        for index, role in enumerate((UserRole.MEMBER, UserRole.READONLY, UserRole.ADMIN), 1):
            user = User(telegram_user_id=index, display_name=role.value, role=role, is_active=True)
            db.add(user)
            await db.flush()
            users[role.value] = user.id
            tokens[role.value] = await auth.create_web_session(db, user_id=user.id)
        food = FoodItem(
            canonical_name="Oats",
            state=FoodState.RAW,
            source=FoodSource.MANUAL,
            kcal_per_100g=Decimal(100),
            protein_per_100g=Decimal(2),
            fat_per_100g=Decimal(1),
            carbs_per_100g=Decimal(20),
        )
        db.add(food)
        await db.commit()
        food_id = str(food.id)
    calls = []

    class Generator:
        async def generate(self, **kwargs):
            calls.append(kwargs)
            return GeneratedRecipeImage(image_bytes=png(), mime_type="image/png")

    service = RecipeCoverImageService(settings, generator=Generator())
    app = create_app(settings=settings, session_factory=factory)
    app.state.recipe_cover_image_service = service
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test.local"
    ) as client:
        yield SimpleNamespace(
            client=client,
            tokens=tokens,
            users=users,
            auth=auth,
            service=service,
            calls=calls,
            factory=factory,
            food_id=food_id,
        )
    await engine.dispose()


def access(site, role="member"):
    return {
        "cookies": {"kbju_session": site.tokens[role]},
        "headers": {"X-CSRF-Token": site.auth.csrf_token(site.tokens[role])},
    }


async def upload(site, role="member"):
    response = await site.client.post(
        "/api/recipes/cover/upload",
        files={"photo": ("food.png", png(), "image/png")},
        **access(site, role),
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_editor_image_api_role_csrf_owner_and_name_gate(image_site):
    site = image_site
    image = await upload(site)
    assert image["source"] == "upload"
    assert (await site.client.get(image["preview_url"], **access(site))).status_code == 200
    assert (await site.client.get(image["preview_url"], **access(site, "admin"))).status_code == 404
    forbidden = await site.client.post(
        "/api/recipes/cover/generate", json={"title": "Soup"}, **access(site, "readonly")
    )
    assert forbidden.status_code == 403
    missing_csrf = await site.client.post(
        "/api/recipes/cover/generate",
        json={"title": "Soup"},
        cookies={"kbju_session": site.tokens["member"]},
    )
    assert missing_csrf.status_code == 403
    blank = await site.client.post(
        "/api/recipes/cover/generate", json={"title": "   "}, **access(site)
    )
    assert blank.status_code == 422 and not site.calls
    generated = await site.client.post(
        "/api/recipes/cover/generate", json={"title": " Soup "}, **access(site)
    )
    assert generated.status_code == 200
    assert generated.json()["source"] == "gemini" and site.calls[-1]["title"] == "Soup"
    invalid = await site.client.post(
        "/api/recipes/cover/upload",
        files={"photo": ("x.svg", b"<svg/>", "image/svg+xml")},
        **access(site),
    )
    assert invalid.status_code == 400
    async with site.factory() as db:
        assert not (await db.execute(select(RecipeFamily))).scalars().all()


@pytest.mark.asyncio
async def test_editor_pending_cover_applied_on_save_and_retained_on_validation_error(image_site):
    site = image_site
    image = await upload(site)
    form = {
        "title": "Oat soup",
        "category": "Soups",
        "final_weight_g": "0",
        "food_item_ids": site.food_id,
        "raw_texts": "Oats",
        "masses_g": "100",
        "cover_token": image["token"],
    }
    invalid = await site.client.post("/recipes", data=form, **access(site))
    assert invalid.status_code == 400
    assert image["token"] in invalid.text
    form["final_weight_g"] = "200"
    created = await site.client.post("/recipes", data=form, **access(site))
    assert created.status_code == 303, created.text
    async with site.factory() as db:
        family = (await db.execute(select(RecipeFamily))).scalars().one()
        version = (await db.execute(select(RecipeVersion))).scalars().one()
        family_id, version_id = family.id, version.id
        old_path = family.cover_image_path
        assert old_path and family.cover_image_source == "upload"
    assert (await site.client.get(image["preview_url"], **access(site))).status_code == 404
    replacement = await upload(site)
    form.update(
        cover_token=replacement["token"], save_action="update_current", title="Renamed soup"
    )
    saved = await site.client.post(f"/versions/{version_id}/save", data=form, **access(site))
    assert saved.status_code == 303, saved.text
    async with site.factory() as db:
        family = await db.get(RecipeFamily, family_id)
        assert family.cover_image_path != old_path
    assert not site.service.resolve_path(old_path).exists()


@pytest.mark.asyncio
async def test_failed_save_discards_new_file_but_retains_previous_and_pending(
    image_site, monkeypatch
):
    from app.services.recipe_service import RecipeIngredientInput, RecipeService
    from app.web.routes import _commit_editor_recipe

    site = image_site
    async with site.factory() as db:
        version = await RecipeService().create_family_with_draft_version(
            db,
            title="Original",
            final_weight_g=Decimal(100),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=UUID(site.food_id), raw_text="Oats", mass_g=Decimal(100)
                )
            ],
        )
        family = await db.get(RecipeFamily, version.recipe_family_id)
        await site.service.replace_with_upload(
            family, image_bytes=png(), declared_mime_type="image/png"
        )
        await db.commit()
        version_id, family_id, original = version.id, family.id, family.cover_image_path
    pending = await upload(site)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(recipe_cover_image_service=site.service))
    )
    async with site.factory() as db:
        version = await db.get(RecipeVersion, version_id)

        async def failed_commit():
            raise RuntimeError("Synthetic commit failure")

        monkeypatch.setattr(db, "commit", failed_commit)
        with pytest.raises(RuntimeError, match="Synthetic"):
            await _commit_editor_recipe(
                request, db, SimpleNamespace(id=site.users["member"]), version, pending["token"]
            )
    async with site.factory() as db:
        family = await db.get(RecipeFamily, family_id)
        assert family.cover_image_path == original
    assert site.service.resolve_path(original).exists()
    assert len(list(site.service.resolve_path(original).parent.glob("*.webp"))) == 1
    assert (await site.client.get(pending["preview_url"], **access(site))).status_code == 200


@pytest.mark.asyncio
async def test_failed_generation_and_invalid_token_leave_saved_recipe_untouched(image_site):
    from app.integrations.gemini.image_generator import GeminiRecipeImageGeneratorError

    site = image_site

    class FailingGenerator:
        async def generate(self, **kwargs):
            raise GeminiRecipeImageGeneratorError("provider failure with private diagnostic")

    site.service.generator = FailingGenerator()
    failed = await site.client.post(
        "/api/recipes/cover/generate", json={"title": "Soup"}, **access(site)
    )
    assert failed.status_code == 503 and "private diagnostic" not in failed.text
    image = await upload(site)
    forbidden = await site.client.post(
        "/api/recipes/cover/upload",
        files={"photo": ("x.png", png(), "image/png")},
        **access(site, "readonly"),
    )
    assert forbidden.status_code == 403
    denied = await site.client.get(image["preview_url"], **access(site, "readonly"))
    assert denied.status_code == 403
    form = {
        "title": "Soup",
        "category": "Soups",
        "final_weight_g": "100",
        "food_item_ids": site.food_id,
        "raw_texts": "Oats",
        "masses_g": "100",
        "cover_token": image["token"] + "tampered",
    }
    bad = await site.client.post("/recipes", data=form, **access(site))
    assert bad.status_code == 400
    assert 'href="#recipe-editor-image-trigger"' in bad.text
    async with site.factory() as db:
        assert not (await db.execute(select(RecipeFamily))).scalars().all()


@pytest.mark.asyncio
async def test_generation_rejects_unbounded_decimal_scale_and_discard_is_owner_only(image_site):
    site = image_site
    for mass in ("1e-1000000000", "1e1000000000", "NaN", "Infinity"):
        response = await site.client.post(
            "/api/recipes/cover/generate",
            json={"title": "Soup", "ingredients": [{"name": "Oats", "mass_g": mass}]},
            **access(site),
        )
        assert response.status_code == 422
    assert not site.calls
    image = await upload(site)
    await site.client.post(
        "/api/recipes/cover/discard", json={"token": image["token"]}, **access(site, "admin")
    )
    assert (await site.client.get(image["preview_url"], **access(site))).status_code == 200
    discarded = await site.client.post(
        "/api/recipes/cover/discard", json={"token": image["token"]}, **access(site)
    )
    assert discarded.status_code == 204
    assert (await site.client.get(image["preview_url"], **access(site))).status_code == 404


@pytest.mark.asyncio
async def test_legacy_draft_save_remains_compatible_without_cover_token(image_site):
    from app.services.recipe_service import RecipeIngredientInput, RecipeService

    site = image_site
    async with site.factory() as db:
        version = await RecipeService().create_family_with_draft_version(
            db,
            title="Legacy draft",
            final_weight_g=Decimal(100),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=UUID(site.food_id), raw_text="Oats", mass_g=Decimal(100)
                )
            ],
        )
        await db.commit()
        version_id = version.id
    response = await site.client.post(
        f"/versions/{version_id}/draft",
        data={
            "final_weight_g": "120",
            "raw_texts": "Oats",
            "food_item_ids": site.food_id,
            "masses_g": "100",
        },
        **access(site),
    )
    assert response.status_code == 303, response.text[:300]

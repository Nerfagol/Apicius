import io
import struct
import zlib
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.integrations import LabelPhoto, LabelPhotoStatus
from app.models.recipes import RecipeFamily, RecipeVersion
from app.models.users import User, UserRole
from app.schemas.llm import NutritionLabelExtractResult
from app.services.auth_service import AuthService, AuthSettings
from app.services.recipe_service import RecipeIngredientInput, RecipeService


class FakeLabelExtractor:
    async def extract_nutrition_label(self, image_bytes: bytes, *, mime_type: str):
        assert image_bytes
        assert mime_type == "image/png"
        return NutritionLabelExtractResult(
            food_name="Protein yoghurt",
            kcal_per_100g=Decimal("73"),
            protein_per_100g=Decimal("10.2"),
            fat_per_100g=Decimal("0.4"),
            carbs_per_100g=Decimal("7.1"),
            fiber_per_100g=Decimal("0"),
            confidence=Decimal("0.82"),
            needs_review=True,
            warnings=["Confirm the carbohydrate value."],
        )


def _png_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (12, 8), "white").save(output, format="PNG")
    return output.getvalue()


def _oversized_png_header() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", 7000, 6000, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


async def _web_session(session_factory, auth: AuthService, user_id):
    async with session_factory() as session:
        token = await auth.create_web_session(session, user_id=user_id)
        await session.commit()
    return token, auth.csrf_token(token)


def _production_settings(upload_dir) -> Settings:
    return Settings(
        _env_file=None,
        app_env="production",
        app_base_url="https://test.local",
        app_allowed_hosts_raw="test.local",
        secret_key="quick-food-test-secret-" + "x" * 48,
        database_url=(
            "postgresql+psycopg://kbju:quick_food_test_password@postgres:5432/kbju"
        ),
        telegram_bot_token="123456:test-token",
        allowed_telegram_user_ids_raw="101,202",
        telegram_update_mode="webhook",
        telegram_webhook_url="https://test.local/telegram/webhook",
        telegram_webhook_secret="w" * 64,
        telegram_bot_username="quick_food_test_bot",
        trust_proxy_headers=True,
        upload_dir=str(upload_dir),
    )


@pytest.mark.asyncio
async def test_new_recipe_editor_is_full_page_and_member_only(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        member = User(
            telegram_user_id=101,
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=202,
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        session.add_all([member, readonly])
        await session.commit()
        await session.refresh(member)
        await session.refresh(readonly)

    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        upload_dir=str(tmp_path),
    )
    app = create_app(settings=settings, session_factory=session_factory)
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={101, 202})
    )
    member_token, _ = await _web_session(session_factory, auth, member.id)
    readonly_token, _ = await _web_session(session_factory, auth, readonly.id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test.local"
    ) as client:
        catalogue = await client.get("/recipes", cookies={"kbju_session": member_token})
        editor = await client.get("/recipes/new", cookies={"kbju_session": member_token})
        denied = await client.get("/recipes/new", cookies={"kbju_session": readonly_token})

    assert catalogue.status_code == 200
    assert 'href="/recipes/new"' in catalogue.text
    assert "create-recipe-dialog" not in catalogue.text
    assert editor.status_code == 200
    assert 'data-editor-mode="create"' in editor.text
    assert 'name="title"' in editor.text
    assert 'name="category"' in editor.text
    assert "Search FatSecret" in editor.text
    assert "Add New Product" in editor.text
    assert "Create and use" in editor.text
    assert denied.status_code == 403
    await engine.dispose()


@pytest.mark.asyncio
async def test_version_save_route_preserves_title_history_and_updates_family_metadata():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        member = User(
            telegram_user_id=101,
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        food = FoodItem(
            canonical_name="Chicken",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("1"),
        )
        session.add_all([member, food])
        await session.flush()
        original = await RecipeService().create_family_with_draft_version(
            session,
            title="Original chicken",
            category="Meat dishes",
            final_weight_g=Decimal("500"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=food.id,
                    raw_text="Chicken",
                    mass_g=Decimal("500"),
                )
            ],
            created_by=member.id,
        )
        await RecipeService().confirm_version(session, original.id)
        await session.commit()
        await session.refresh(member)
        await session.refresh(food)

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={101})
    )
    token, _ = await _web_session(session_factory, auth, member.id)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test.local"
    ) as client:
        branched = await client.post(
            f"/versions/{original.id}/save",
            data={
                "title": "Lemon chicken",
                "category": "Sides",
                "save_action": "save_new",
                "final_weight_g": "480",
                "cooking_instructions": "Add lemon.",
                "food_item_ids": [str(food.id)],
                "raw_texts": ["Chicken"],
                "masses_g": ["500"],
            },
            cookies={"kbju_session": token},
            follow_redirects=False,
        )

    assert branched.status_code == 303
    async with session_factory() as session:
        versions = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.recipe_family_id == original.recipe_family_id)
                .order_by(RecipeVersion.version_number)
            )
        ).scalars().all()
        family = await session.get(RecipeFamily, original.recipe_family_id)
    assert [version.title for version in versions] == [
        "Original chicken",
        "Lemon chicken",
    ]
    assert family.title == "Lemon chicken"
    assert family.category == "Sides"
    await engine.dispose()


@pytest.mark.asyncio
async def test_manual_quick_create_requires_member_and_csrf(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        member = User(
            telegram_user_id=101,
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=202,
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        session.add_all([member, readonly])
        await session.commit()
        await session.refresh(member)
        await session.refresh(readonly)

    settings = _production_settings(tmp_path)
    app = create_app(settings=settings, session_factory=session_factory)
    auth = AuthService(
        AuthSettings(secret_key=settings.secret_key, admin_ids=set(), allowed_ids={101, 202})
    )
    member_token, member_csrf = await _web_session(session_factory, auth, member.id)
    readonly_token, readonly_csrf = await _web_session(session_factory, auth, readonly.id)
    payload = {
        "mode": "manual",
        "name": "Cottage cheese pot",
        "kcal_per_100g": "98",
        "protein_per_100g": "12",
        "fat_per_100g": "4",
        "carbs_per_100g": "3.2",
        "fiber_per_100g": "",
    }

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test.local"
    ) as client:
        missing_csrf = await client.post(
            "/api/foods/quick-create",
            json=payload,
            cookies={"kbju_session": member_token},
        )
        denied = await client.post(
            "/api/foods/quick-create",
            json=payload,
            headers={"X-CSRF-Token": readonly_csrf},
            cookies={"kbju_session": readonly_token},
        )
        created = await client.post(
            "/api/foods/quick-create",
            json=payload,
            headers={"X-CSRF-Token": member_csrf},
            cookies={"kbju_session": member_token},
        )

    assert missing_csrf.status_code == 403
    assert denied.status_code == 403
    assert created.status_code == 201
    async with session_factory() as session:
        food = (await session.execute(select(FoodItem))).scalar_one()
    assert food.canonical_name == "Cottage cheese pot"
    assert food.source == FoodSource.MANUAL
    assert food.state == FoodState.CUSTOM
    assert food.created_by == member.id
    assert food.fiber_per_100g is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_scanned_food_creation_reviews_owner_status_and_image_limits(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        owner = User(
            telegram_user_id=101,
            display_name="Owner",
            role=UserRole.MEMBER,
            is_active=True,
        )
        other = User(
            telegram_user_id=202,
            display_name="Other member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        session.add_all([owner, other])
        await session.commit()
        await session.refresh(owner)
        await session.refresh(other)

    settings = _production_settings(tmp_path)
    app = create_app(settings=settings, session_factory=session_factory)
    app.state.label_photo_extractor = FakeLabelExtractor()
    auth = AuthService(
        AuthSettings(secret_key=settings.secret_key, admin_ids=set(), allowed_ids={101, 202})
    )
    owner_token, owner_csrf = await _web_session(session_factory, auth, owner.id)
    other_token, other_csrf = await _web_session(session_factory, auth, other.id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test.local"
    ) as client:
        invalid_type = await client.post(
            "/api/foods/label-photo/extract",
            files={"photo": ("label.gif", b"GIF89a", "image/gif")},
            headers={"X-CSRF-Token": owner_csrf},
            cookies={"kbju_session": owner_token},
        )
        too_many_bytes = await client.post(
            "/api/foods/label-photo/extract",
            files={"photo": ("huge.png", b"0" * (10 * 1024 * 1024 + 1), "image/png")},
            headers={"X-CSRF-Token": owner_csrf},
            cookies={"kbju_session": owner_token},
        )
        too_large = await client.post(
            "/api/foods/label-photo/extract",
            files={"photo": ("large.png", _oversized_png_header(), "image/png")},
            headers={"X-CSRF-Token": owner_csrf},
            cookies={"kbju_session": owner_token},
        )
        extracted = await client.post(
            "/api/foods/label-photo/extract",
            files={"photo": ("label.png", _png_bytes(), "image/png")},
            headers={"X-CSRF-Token": owner_csrf},
            cookies={"kbju_session": owner_token},
        )
        extracted_payload = extracted.json()
        photo_id = extracted_payload["label_photo_id"]
        wrong_owner = await client.post(
            f"/api/foods/label-photo/{photo_id}/reject",
            headers={"X-CSRF-Token": other_csrf},
            cookies={"kbju_session": other_token},
        )
        created = await client.post(
            "/api/foods/quick-create",
            json={
                "mode": "scan",
                "label_photo_id": photo_id,
                "name": "Reviewed protein yoghurt",
                "kcal_per_100g": "74",
                "protein_per_100g": "10.2",
                "fat_per_100g": "0.4",
                "carbs_per_100g": "7.1",
                "fiber_per_100g": "0",
            },
            headers={"X-CSRF-Token": owner_csrf},
            cookies={"kbju_session": owner_token},
        )
        repeated = await client.post(
            "/api/foods/quick-create",
            json={
                "mode": "scan",
                "label_photo_id": photo_id,
                "name": "Duplicate",
                "kcal_per_100g": "74",
                "protein_per_100g": "10.2",
                "fat_per_100g": "0.4",
                "carbs_per_100g": "7.1",
            },
            headers={"X-CSRF-Token": owner_csrf},
            cookies={"kbju_session": owner_token},
        )
        second_extract = await client.post(
            "/api/foods/label-photo/extract",
            files={"photo": ("second-label.png", _png_bytes(), "image/png")},
            headers={"X-CSRF-Token": owner_csrf},
            cookies={"kbju_session": owner_token},
        )
        rejected = await client.post(
            f"/api/foods/label-photo/{second_extract.json()['label_photo_id']}/reject",
            headers={"X-CSRF-Token": owner_csrf},
            cookies={"kbju_session": owner_token},
        )

    assert invalid_type.status_code == 400
    assert too_many_bytes.status_code == 400
    assert "10 MB" in too_many_bytes.json()["detail"]
    assert too_large.status_code == 400
    assert "40 megapixels" in too_large.json()["detail"]
    assert extracted.status_code == 200
    assert extracted_payload["needs_review"] is True
    assert extracted_payload["warnings"] == ["Confirm the carbohydrate value."]
    assert wrong_owner.status_code == 404
    assert created.status_code == 201
    assert repeated.status_code == 409
    assert rejected.status_code == 200
    assert rejected.json() == {"status": "rejected"}
    async with session_factory() as session:
        labels = (
            await session.execute(select(LabelPhoto).order_by(LabelPhoto.created_at))
        ).scalars().all()
        food = (await session.execute(select(FoodItem))).scalar_one()
    label = next(item for item in labels if item.linked_food_item_id == food.id)
    rejected_label = next(item for item in labels if item.status == LabelPhotoStatus.REJECTED)
    assert label.uploaded_by == owner.id
    assert label.status == LabelPhotoStatus.ACCEPTED
    assert label.linked_food_item_id == food.id
    assert label.local_path
    assert (tmp_path / label.local_path).is_file()
    assert food.source == FoodSource.LABEL_PHOTO
    assert food.state == FoodState.PACKAGED
    assert food.canonical_name == "Reviewed protein yoghurt"
    assert rejected_label.linked_food_item_id is None
    await engine.dispose()

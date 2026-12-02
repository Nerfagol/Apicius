import re
import uuid
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.foods import FoodAlias, FoodItem, FoodSource, FoodState
from app.models.integrations import FatSecretExport, FatSecretExportStatus
from app.models.recipes import RecipeFamily, RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.models.telegram import (
    TelegramOutbox,
    TelegramRecipeSession,
    TelegramRecipeSessionState,
)
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings
from app.services.recipe_service import RecipeIngredientInput, RecipeService
from app.services.telegram_messages import format_recipe_version_message


def _ingredient_row_count(html: str) -> int:
    return len(re.findall(r"\bdata-ingredient-row(?:[\s=>])", html))


async def _create_web_session(session_factory, auth: AuthService, user_id) -> str:
    async with session_factory() as session:
        token = await auth.create_web_session(session, user_id=user_id)
        await session.commit()
        return token


@pytest.mark.asyncio
async def test_food_routes_require_login_and_member_role():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        user = User(
            telegram_user_id=42,
            username="reader",
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    token = await _create_web_session(
        session_factory,
        AuthService(AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={42})),
        user.id,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        anonymous = await client.get("/foods", follow_redirects=False)
        assert anonymous.status_code == 303
        assert anonymous.headers["location"] == "/login?next=%2Ffoods"

        viewed = await client.get("/foods", cookies={"kbju_session": token})
        assert viewed.status_code == 200

        denied = await client.post(
            "/foods",
            data={
                "canonical_name": "test food",
                "state": "raw",
                "kcal_per_100g": "1",
                "protein_per_100g": "1",
                "fat_per_100g": "1",
                "carbs_per_100g": "1",
                "source": "manual",
            },
            cookies={"kbju_session": token},
        )
        assert denied.status_code == 403

    await engine.dispose()


@pytest.mark.asyncio
async def test_food_create_edit_and_list_use_category_and_emoji():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=100,
            username="member",
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        session.add(member)
        await session.commit()
        await session.refresh(member)

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    token = await _create_web_session(
        session_factory,
        AuthService(AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100})),
        member.id,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        created = await client.post(
            "/foods",
            data={
                "canonical_name": "test apple",
                "state": "raw",
                "category": "Fruit",
                "emoji": "🍎",
                "kcal_per_100g": "52",
                "protein_per_100g": "0.3",
                "fat_per_100g": "0.2",
                "carbs_per_100g": "14",
                "source": "manual",
            },
            cookies={"kbju_session": token},
            follow_redirects=False,
        )

    assert created.status_code == 303
    async with session_factory() as session:
        food = (await session.execute(select(FoodItem))).scalar_one()
        assert food.category == "Fruit"
        assert food.emoji == "🍎"
        food_id = food.id
        session.add(
            FoodAlias(
                food_item_id=food.id,
                alias="apple test",
                language="en",
            )
        )
        recipe = await RecipeService().create_family_with_draft_version(
            session,
            title="Historical apple",
            final_weight_g=Decimal("100"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=food.id,
                    raw_text="test apple",
                    mass_g=Decimal("100"),
                )
            ],
            created_by=member.id,
        )
        await RecipeService().confirm_version(session, recipe.id)
        historical_version_id = recipe.id
        await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        detail = await client.get(f"/foods/{food_id}", cookies={"kbju_session": token})
        updated = await client.post(
            f"/foods/{food_id}",
            data={
                "canonical_name": "test apple edited",
                "state": "raw",
                "category": "Snacks & Sweets",
                "emoji": "🍫",
                "kcal_per_100g": "60",
                "protein_per_100g": "0.3",
                "fat_per_100g": "0.2",
                "carbs_per_100g": "15",
            },
            cookies={"kbju_session": token},
            follow_redirects=False,
        )
        listed = await client.get("/foods", cookies={"kbju_session": token})

    assert detail.status_code == 200
    assert 'name="category"' in detail.text
    assert 'name="emoji"' in detail.text
    assert updated.status_code == 303
    successor_id = uuid.UUID(updated.headers["location"].rsplit("/", 1)[1])
    assert successor_id != food_id
    assert 'class="page-header' in listed.text
    assert "data-table-card" in listed.text
    assert "food-card" in listed.text or "catalog-table" in listed.text
    assert "Snacks &amp; Sweets" in listed.text
    assert "🍫" in listed.text

    async with session_factory() as session:
        predecessor = await session.get(FoodItem, food_id)
        successor = await session.get(FoodItem, successor_id)
        await session.refresh(predecessor, attribute_names=["aliases"])
        await session.refresh(successor, attribute_names=["aliases"])
        historical = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.id == historical_version_id)
                .options(selectinload(RecipeVersion.ingredients))
            )
        ).scalar_one()
        assert predecessor.kcal_per_100g == Decimal("52")
        assert predecessor.carbs_per_100g == Decimal("14")
        assert predecessor.is_archived is True
        assert predecessor.superseded_by_food_item_id == successor.id
        assert predecessor.aliases == []
        assert [alias.alias for alias in successor.aliases] == ["apple test"]
        assert successor.kcal_per_100g == Decimal("60")
        assert historical.ingredients[0].food_item_id == predecessor.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        metadata_only = await client.post(
            f"/foods/{successor_id}",
            data={
                "canonical_name": "test apple metadata edit",
                "state": "raw",
                "category": "Snacks & Sweets",
                "emoji": "🍏",
                "kcal_per_100g": "60",
                "protein_per_100g": "0.3",
                "fat_per_100g": "0.2",
                "carbs_per_100g": "15",
            },
            cookies={"kbju_session": token},
            follow_redirects=False,
        )
        via_old_url = await client.post(
            f"/foods/{food_id}",
            data={
                "canonical_name": "test apple latest",
                "state": "raw",
                "category": "Snacks & Sweets",
                "emoji": "🍏",
                "kcal_per_100g": "70",
                "protein_per_100g": "0.4",
                "fat_per_100g": "0.2",
                "carbs_per_100g": "17",
            },
            cookies={"kbju_session": token},
            follow_redirects=False,
        )

    assert metadata_only.headers["location"] == f"/foods/{successor_id}"
    latest_id = uuid.UUID(via_old_url.headers["location"].rsplit("/", 1)[1])
    async with session_factory() as session:
        foods = (await session.execute(select(FoodItem))).scalars().all()
        middle = await session.get(FoodItem, successor_id)
        latest = await session.get(FoodItem, latest_id)
        historical = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.id == historical_version_id)
                .options(selectinload(RecipeVersion.ingredients))
            )
        ).scalar_one()
        assert len(foods) == 3
        assert middle.canonical_name == "test apple metadata edit"
        assert middle.superseded_by_food_item_id == latest.id
        assert latest.kcal_per_100g == Decimal("70")
        assert historical.ingredients[0].food_item_id == food_id

    await engine.dispose()


@pytest.mark.asyncio
async def test_recipe_create_page_uses_full_page_dynamic_ingredient_editor():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=100,
            username="member",
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        chicken = FoodItem(
            canonical_name="chicken breast raw skinless",
            state=FoodState.RAW,
            category="Meat & Poultry",
            emoji="🥩",
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        chicken.aliases.append(FoodAlias(alias="pollo", language="es", is_default=False))
        session.add_all([member, chicken])
        await session.commit()
        await session.refresh(member)

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    token = await _create_web_session(
        session_factory,
        AuthService(AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100})),
        member.id,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        catalogue = await client.get("/recipes", cookies={"kbju_session": token})
        page = await client.get("/recipes/new", cookies={"kbju_session": token})

    assert page.status_code == 200
    assert 'href="/recipes/new"' in catalogue.text
    assert "create-recipe-dialog" not in catalogue.text
    assert 'data-editor-mode="create"' in page.text
    assert 'class="recipe-editor-section recipe-details-section"' in page.text
    assert "data-ingredient-editor" in page.text
    assert "data-add-ingredient" in page.text
    assert "data-row-status" in page.text
    assert 'data-food-picker' in page.text
    assert 'data-food-search' in page.text
    assert 'role="combobox"' in page.text
    assert 'role="listbox"' in page.text
    assert 'data-food-aliases="[&#34;pollo&#34;]"' in page.text
    assert 'type="search"' in page.text
    assert 'name="food_item_ids"' in page.text
    assert 'type="hidden" name="raw_texts"' in page.text
    assert 'name="masses_g"' in page.text
    assert 'name="tags"' not in page.text
    assert 'name="planning_labels"' in page.text
    assert "Freezer-friendly" in page.text
    assert "data-ingredient-row-index" in page.text
    assert "Add ingredient" in page.text
    assert "<th>Raw text</th>" not in page.text
    assert 'placeholder="Raw text"' not in page.text
    assert _ingredient_row_count(page.text) == 0
    assert '<optgroup label="Meat &amp; Poultry">' in page.text
    assert ">🥩 chicken breast raw skinless</option>" in page.text
    assert 'data-kcal-per-100g="120.0"' in page.text
    assert 'data-protein-per-100g="23.0"' in page.text
    assert 'data-carbs-per-100g="0.0"' in page.text
    assert 'data-fat-per-100g="2.6"' in page.text

    await engine.dispose()


@pytest.mark.asyncio
async def test_create_recipe_ignores_blank_dynamic_rows_and_requires_one_ingredient():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=100,
            username="member",
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        chicken = FoodItem(
            canonical_name="chicken breast raw skinless",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        session.add_all([member, chicken])
        await session.commit()
        await session.refresh(member)
        await session.refresh(chicken)

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    token = await _create_web_session(
        session_factory,
        AuthService(AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100})),
        member.id,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        created = await client.post(
            "/recipes",
            data={
                "title": "Chicken",
                "final_weight_g": "500",
                "comment": "Cook gently.",
                "category": "Meat dishes",
                "tags": "family favourite, Weeknight",
                "planning_labels": ["Dinner", "Quick"],
                "food_item_ids": [str(chicken.id), ""],
                "raw_texts": ["chicken", ""],
                "masses_g": ["500", ""],
            },
            cookies={"kbju_session": token},
            follow_redirects=False,
        )
        rejected = await client.post(
            "/recipes",
            data={
                "title": "Empty",
                "final_weight_g": "500",
                "comment": "",
                "tags": "one,two,three,four,five,six,seven,eight,nine",
                "planning_labels": ["Dinner"],
                "food_item_ids": [""],
                "raw_texts": [""],
                "masses_g": [""],
            },
            cookies={"kbju_session": token},
            follow_redirects=False,
        )

    assert created.status_code == 303
    async with session_factory() as session:
        ingredients = (await session.execute(select(RecipeIngredient))).scalars().all()
        family = (
            await session.execute(
                select(RecipeFamily).options(
                    selectinload(RecipeFamily.tags),
                    selectinload(RecipeFamily.planning_labels),
                )
            )
        ).scalar_one()
        created_version = (await session.execute(select(RecipeVersion))).scalar_one()
    assert len(ingredients) == 1
    assert ingredients[0].raw_text == "chicken"
    assert family.category == "Meat dishes"
    assert family.tag_names == ["family favourite", "Weeknight"]
    assert family.planning_label_names == ["Dinner", "Quick"]
    assert created_version.version_number == 1
    assert created_version.status == RecipeVersionStatus.CONFIRMED
    assert created.headers["location"] == f"/versions/{created_version.id}?recipe_saved=created"
    assert rejected.status_code == 400
    assert "At least one ingredient is required" in rejected.text
    assert 'data-editor-mode="create"' in rejected.text
    assert "create-recipe-dialog" not in rejected.text
    assert 'value="Empty"' in rejected.text
    assert 'value="500"' in rejected.text
    assert 'name="tags"' not in rejected.text
    assert 'href="#recipe-tags-input"' not in rejected.text
    assert 'value="Dinner" checked' in rejected.text
    assert "Use no more than 8 tags" in rejected.text
    assert 'role="alert"' in rejected.text

    await engine.dispose()


@pytest.mark.asyncio
async def test_version_page_edits_drafts_and_locks_confirmed_versions():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=100,
            username="member",
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=200,
            username="reader",
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        chicken = FoodItem(
            canonical_name="chicken breast raw skinless",
            state=FoodState.RAW,
            kcal_per_100g=120,
            protein_per_100g=23,
            fat_per_100g=2.6,
            carbs_per_100g=0,
            fiber_per_100g=0,
            source=FoodSource.SEED,
            confidence=0.9,
        )
        oil = FoodItem(
            canonical_name="olive oil",
            state=FoodState.GENERIC,
            kcal_per_100g=884,
            protein_per_100g=0,
            fat_per_100g=100,
            carbs_per_100g=0,
            fiber_per_100g=0,
            source=FoodSource.SEED,
            confidence=0.9,
        )
        chicken.aliases.append(FoodAlias(alias="pollo", language="es", is_default=False))
        session.add_all([member, readonly, chicken, oil])
        await session.flush()

        service = RecipeService()
        confirmed = await service.create_family_with_draft_version(
            session,
            title="Chicken",
            final_weight_g=Decimal("500"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
                )
            ],
            comment="Original instructions",
            created_by=member.id,
        )
        await service.confirm_version(session, confirmed.id)
        draft = await service.duplicate_as_draft(session, confirmed.id)
        editor_session = TelegramRecipeSession(
            telegram_user_id=100,
            chat_id=100,
            state=TelegramRecipeSessionState.DRAFT_READY,
            draft_recipe_version_id=draft.id,
            parsed_json={
                "type": "recipe_input_parse",
                "language": "unknown",
                "ingredients": [],
                "warnings": ["telegram_version_editor"],
            },
            pending_data={"editor_mode": "menu", "editor_page": 0},
        )
        session.add(editor_session)
        await session.flush()
        editor_session_id = editor_session.id
        await session.commit()
        await session.refresh(member)
        await session.refresh(readonly)

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100, 200})
    )
    member_token = await _create_web_session(session_factory, auth, member.id)
    readonly_token = await _create_web_session(session_factory, auth, readonly.id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        draft_page = await client.get(
            f"/versions/{draft.id}", cookies={"kbju_session": member_token}
        )
        assert draft_page.status_code == 200
        assert 'action="/versions/' in draft_page.text
        assert f'/versions/{draft.id}/save' in draft_page.text
        assert "Cooking instructions" in draft_page.text
        assert "Last saved" in draft_page.text
        assert "data-ingredient-editor" in draft_page.text
        assert "data-add-ingredient" in draft_page.text
        assert "data-row-status" in draft_page.text
        assert "data-food-search" in draft_page.text
        assert 'data-food-aliases="[&#34;pollo&#34;]"' in draft_page.text
        assert 'type="hidden" name="raw_texts"' in draft_page.text
        assert "<th>Raw text</th>" not in draft_page.text
        assert _ingredient_row_count(draft_page.text) == 1
        assert 'data-kcal-per-100g="120.0"' in draft_page.text
        assert 'data-fiber-per-100g="0.0"' in draft_page.text
        assert 'name="save_action" value="save_draft"' in draft_page.text
        assert "Save draft" in draft_page.text
        assert "Save as new" not in draft_page.text

        confirmed_page = await client.get(
            f"/versions/{confirmed.id}", cookies={"kbju_session": member_token}
        )
        assert confirmed_page.status_code == 200
        assert f'href="/versions/{confirmed.id}?edit=1"' in confirmed_page.text
        assert "Cooking instructions" in confirmed_page.text
        assert "data-ingredient-editor" not in confirmed_page.text
        assert "data-portion-calculator" not in confirmed_page.text
        assert "data-recipe-totals-dialog" in confirmed_page.text
        assert "Post into Домашнее КБЖУ" in confirmed_page.text

        confirmed_draft_save = await client.post(
            f"/versions/{confirmed.id}/save",
            data={
                "save_action": "save_draft",
                "final_weight_g": "500",
                "cooking_instructions": "Not allowed",
                "food_item_ids": [str(chicken.id)],
                "raw_texts": ["chicken breast"],
                "masses_g": ["500"],
            },
            cookies={"kbju_session": member_token},
        )
        assert confirmed_draft_save.status_code == 409
        assert "Only draft versions can be edited" in confirmed_draft_save.text

        draft_current_update = await client.post(
            f"/versions/{draft.id}/save",
            data={
                "save_action": "update_current",
                "final_weight_g": "500",
                "cooking_instructions": "Not allowed",
                "food_item_ids": [str(chicken.id)],
                "raw_texts": ["chicken breast"],
                "masses_g": ["500"],
            },
            cookies={"kbju_session": member_token},
        )
        assert draft_current_update.status_code == 400
        assert "Only confirmed recipe versions can be updated" in (
            draft_current_update.text
        )

        denied = await client.post(
            f"/versions/{draft.id}/save",
            data={
                "save_action": "save_draft",
                "final_weight_g": "450",
                "cooking_instructions": "Updated instructions",
                "food_item_ids": [str(chicken.id), str(oil.id)],
                "raw_texts": ["chicken breast", "olive oil"],
                "masses_g": ["450", "20"],
            },
            cookies={"kbju_session": readonly_token},
        )
        assert denied.status_code == 403

        invalid = await client.post(
            f"/versions/{draft.id}/save",
            data={
                "save_action": "save_draft",
                "final_weight_g": "0",
                "cooking_instructions": "Keep this text",
                "food_item_ids": [str(chicken.id)],
                "raw_texts": ["chicken breast"],
                "masses_g": [""],
            },
            cookies={"kbju_session": member_token},
        )
        assert invalid.status_code == 400
        assert "Check the highlighted fields" in invalid.text
        assert "Enter a final cooked weight greater than 0 g." in invalid.text
        assert "Enter grams greater than 0 for ingredient 1." in invalid.text
        assert 'value="Keep this text"' not in invalid.text
        assert "Keep this text" in invalid.text
        assert 'value="0"' in invalid.text

        rich_instructions = "## Prep\n**Mix** _gently_\n- Salt"
        saved = await client.post(
            f"/versions/{draft.id}/save",
            data={
                "save_action": "save_draft",
                "final_weight_g": "450",
                "cooking_instructions": rich_instructions,
                "food_item_ids": [str(chicken.id), str(oil.id), ""],
                "raw_texts": ["chicken breast", "olive oil", ""],
                "masses_g": ["450", "20", ""],
            },
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        assert saved.status_code == 303
        assert (
            saved.headers["location"]
            == f"/versions/{draft.id}?recipe_saved=draft_updated"
        )

        updated_page = await client.get(
            saved.headers["location"], cookies={"kbju_session": member_token}
        )
        assert "Prep" in updated_page.text
        assert "data-ingredient-editor" in updated_page.text
        assert "Draft saved. The Telegram editor will update automatically." in (
            updated_page.text
        )

        edit_page = await client.get(
            f"/versions/{confirmed.id}?edit=1", cookies={"kbju_session": member_token}
        )
        assert '/static/vendor/tabler/1.4.0/tabler.min.css' in edit_page.text
        assert '/static/vendor/tabler/1.4.0/tabler.min.js' in edit_page.text
        assert '/static/app.css' not in edit_page.text
        assert edit_page.text.count("data-food-selector-offcanvas") == 1
        assert edit_page.text.count("data-change-food") >= 2
        assert edit_page.text.count("data-remove-ingredient") >= 2
        assert "data-duplicate-ingredient" not in edit_page.text
        assert 'class="list-group-item recipe-ingredient-row"' in edit_page.text
        assert 'class="input-group input-group-flat"' in edit_page.text
        assert 'name="save_action" value="save_new"' in edit_page.text
        assert 'name="save_action" value="update_current"' in edit_page.text
        assert "Create New Version" in edit_page.text
        assert "Update Recipe" in edit_page.text

        new_save = await client.post(
            f"/versions/{confirmed.id}/save",
            data={
                "save_action": "save_new",
                "final_weight_g": "440",
                "cooking_instructions": "A changed batch",
                "food_item_ids": [str(chicken.id)],
                "raw_texts": ["chicken breast"],
                "masses_g": ["440"],
            },
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        assert new_save.status_code == 303
        assert new_save.headers["location"].endswith("?recipe_saved=new_version")

    async with session_factory() as session:
        saved_version = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.id == draft.id)
                .options(
                    selectinload(RecipeVersion.ingredients).selectinload(
                        RecipeIngredient.food_item
                    )
                )
            )
        ).scalar_one()
        family_versions = (
            (
                await session.execute(
                    select(RecipeVersion)
                    .where(RecipeVersion.recipe_family_id == saved_version.recipe_family_id)
                    .order_by(RecipeVersion.version_number)
                )
            )
            .scalars()
            .all()
        )
        draft_sync = (
            await session.execute(
                select(TelegramOutbox).where(
                    TelegramOutbox.payload["session_id"].as_string()
                    == str(editor_session_id)
                )
            )
        ).scalars().all()

    assert saved_version.comment == rich_instructions
    telegram_message = format_recipe_version_message(saved_version)
    assert "Prep" in telegram_message
    assert "Mix gently" in telegram_message
    assert "\u2022 Salt" in telegram_message
    assert "**Mix**" not in telegram_message

    async with session_factory() as session:
        confirmed_draft = (
            await session.execute(
                select(RecipeVersion)
                .where(RecipeVersion.id == draft.id)
                .options(selectinload(RecipeVersion.ingredients))
            )
        ).scalar_one()

    assert confirmed_draft.status == RecipeVersionStatus.DRAFT
    assert confirmed_draft.comment == rich_instructions
    assert confirmed_draft.final_weight_g == Decimal("450")
    assert len(confirmed_draft.ingredients) == 2
    assert confirmed_draft.content_revision == 0
    assert [version.version_number for version in family_versions] == [1, 2, 3]
    assert family_versions[-1].parent_version_id == confirmed.id
    assert family_versions[-1].status == RecipeVersionStatus.CONFIRMED
    assert len(draft_sync) == 1

    await engine.dispose()


@pytest.mark.asyncio
async def test_family_detail_last_saved_and_version_navigation():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=100,
            username="member",
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=200,
            username="reader",
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        chicken = FoodItem(
            canonical_name="chicken breast raw skinless",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        session.add_all([member, readonly, chicken])
        await session.flush()

        service = RecipeService()
        v1 = await service.create_family_with_draft_version(
            session,
            title="Chicken",
            final_weight_g=Decimal("500"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
                )
            ],
            comment="Original instructions",
            created_by=member.id,
        )
        await service.confirm_version(session, v1.id)
        v2 = await service.duplicate_as_draft(session, v1.id)
        await service.confirm_version(session, v2.id)
        await session.commit()
        await session.refresh(member)
        await session.refresh(readonly)
        await session.refresh(v1)
        await session.refresh(v2)
        family_id = v1.recipe_family_id

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100, 200})
    )
    member_token = await _create_web_session(session_factory, auth, member.id)
    readonly_token = await _create_web_session(session_factory, auth, readonly.id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        family_page = await client.get(
            f"/recipes/{family_id}", cookies={"kbju_session": member_token}
        )
        assert family_page.status_code == 200
        assert 'data-sort-default="version"' in family_page.text
        assert "data-catalog-sort-select" in family_page.text
        assert 'data-recipe-history' in family_page.text
        assert family_page.text.count("data-recipe-version-item") == 2
        assert "version-mobile-summary" not in family_page.text
        assert 'href="/recipes"' in family_page.text
        assert 'data-version-delete-trigger' in family_page.text
        assert f'action="/recipes/{family_id}/delete"' not in family_page.text
        assert "Delete recipe" not in family_page.text
        assert family_page.text.count("data-version-last-saved") == 2

        readonly_family_page = await client.get(
            f"/recipes/{family_id}", cookies={"kbju_session": readonly_token}
        )
        assert 'data-version-delete-trigger' not in readonly_family_page.text

        first_version_page = await client.get(
            f"/versions/{v1.id}", cookies={"kbju_session": member_token}
        )
        assert first_version_page.status_code == 200
        assert f'href="/recipes/{family_id}"' in first_version_page.text
        assert "Back to other versions" in first_version_page.text
        assert "Go to v" not in first_version_page.text
        assert f'href="/versions/{v2.id}"' not in first_version_page.text
        assert f'href="/versions/{v1.id}?edit=1"' in first_version_page.text
        assert "Edit this version" in first_version_page.text
        assert "New Version" not in first_version_page.text

        second_version_page = await client.get(
            f"/versions/{v2.id}", cookies={"kbju_session": member_token}
        )
        assert second_version_page.status_code == 200
        assert f'href="/versions/{v1.id}"' not in second_version_page.text
        assert "Go to v" not in second_version_page.text

        readonly_page = await client.get(
            f"/versions/{v1.id}", cookies={"kbju_session": readonly_token}
        )
        assert readonly_page.status_code == 200
        assert "Edit this version" not in readonly_page.text

        readonly_delete = await client.post(
            f"/recipes/{family_id}/versions/{v1.id}/delete",
            cookies={"kbju_session": readonly_token},
            follow_redirects=False,
        )
        deleted = await client.post(
            f"/recipes/{family_id}/versions/{v1.id}/delete",
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        assert readonly_delete.status_code == 403
        assert deleted.status_code == 303
        assert deleted.headers["location"] == f"/recipes/{family_id}"

    async with session_factory() as session:
        remaining = (
            (
                await session.execute(
                    select(RecipeVersion)
                    .where(RecipeVersion.recipe_family_id == family_id)
                    .order_by(RecipeVersion.version_number)
                )
            )
            .scalars()
            .all()
        )
        assert [version.id for version in remaining] == [v2.id]
        assert remaining[0].version_number == 1
        assert remaining[0].parent_version_id is None

    await engine.dispose()


@pytest.mark.asyncio
async def test_member_can_delete_recipe_family_with_confirmation_and_readonly_cannot():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=100,
            username="member",
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=200,
            username="reader",
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        chicken = FoodItem(
            canonical_name="chicken breast raw skinless",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        session.add_all([member, readonly, chicken])
        await session.flush()
        version = await RecipeService().create_family_with_draft_version(
            session,
            title="Delete me",
            final_weight_g=Decimal("500"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
                )
            ],
            created_by=member.id,
        )
        await session.commit()
        await session.refresh(member)
        await session.refresh(readonly)
        family_id = version.recipe_family_id

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100, 200})
    )
    member_token = await _create_web_session(session_factory, auth, member.id)
    readonly_token = await _create_web_session(session_factory, auth, readonly.id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        member_page = await client.get(
            f"/recipes/{family_id}", cookies={"kbju_session": member_token}
        )
        readonly_page = await client.get(
            f"/recipes/{family_id}", cookies={"kbju_session": readonly_token}
        )
        member_catalog = await client.get("/recipes", cookies={"kbju_session": member_token})
        readonly_catalog = await client.get("/recipes", cookies={"kbju_session": readonly_token})
        readonly_category = await client.post(
            f"/recipes/{family_id}/category",
            data={"category": "Soups"},
            cookies={"kbju_session": readonly_token},
            follow_redirects=False,
        )
        invalid_category = await client.post(
            f"/recipes/{family_id}/category",
            data={"category": "Made up"},
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        async_category = await client.post(
            f"/recipes/{family_id}/category",
            data={"category": "Soups"},
            headers={"X-Requested-With": "recipe-category-picker"},
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        updated_category = await client.post(
            f"/recipes/{family_id}/category",
            data={"category": "Soups"},
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        updated_catalog = await client.get("/recipes", cookies={"kbju_session": member_token})
        readonly_delete = await client.post(
            f"/recipes/{family_id}/delete",
            cookies={"kbju_session": readonly_token},
            follow_redirects=False,
        )
        deleted = await client.post(
            f"/recipes/{family_id}/delete",
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )

    assert member_page.status_code == 200
    assert f'action="/recipes/{family_id}/delete"' not in member_page.text
    assert "Delete recipe" not in member_page.text
    assert readonly_page.status_code == 200
    assert f'action="/recipes/{family_id}/delete"' not in readonly_page.text
    assert f'data-category-action="/recipes/{family_id}/category"' in member_catalog.text
    assert "data-recipe-category-dialog" in member_catalog.text
    assert f'data-delete-action="/recipes/{family_id}/delete"' in member_catalog.text
    assert "data-recipe-delete-dialog" in member_catalog.text
    assert f'data-category-action="/recipes/{family_id}/category"' not in readonly_catalog.text
    assert "data-recipe-category-dialog" not in readonly_catalog.text
    assert f'data-delete-action="/recipes/{family_id}/delete"' not in readonly_catalog.text
    assert "data-recipe-delete-dialog" not in readonly_catalog.text
    assert readonly_category.status_code == 403
    assert invalid_category.status_code == 400
    assert async_category.status_code == 204
    assert async_category.content == b""
    assert updated_category.status_code == 303
    assert 'data-category="Soups"' in updated_catalog.text
    assert readonly_delete.status_code == 403
    assert deleted.status_code == 303
    assert deleted.headers["location"] == "/recipes"

    async with session_factory() as session:
        assert (await session.execute(select(RecipeFamily))).scalars().all() == []
        assert (await session.execute(select(RecipeVersion))).scalars().all() == []
        assert (await session.execute(select(RecipeIngredient))).scalars().all() == []

    await engine.dispose()


@pytest.mark.asyncio
async def test_post_to_telegram_web_route_requires_member_and_confirmed_version():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=100,
            username="member",
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=200,
            username="reader",
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        chicken = FoodItem(
            canonical_name="chicken breast raw skinless",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        session.add_all([member, readonly, chicken])
        await session.flush()
        version = await RecipeService().create_family_with_draft_version(
            session,
            title="Chicken",
            final_weight_g=Decimal("500"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
                )
            ],
            created_by=member.id,
        )
        await RecipeService().confirm_version(session, version.id)
        await session.commit()
        await session.refresh(member)
        await session.refresh(readonly)
        await session.refresh(version)

    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        telegram_private_channel_id="@channel",
    )
    app = create_app(settings=settings, session_factory=session_factory)
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100, 200})
    )
    member_token = await _create_web_session(session_factory, auth, member.id)
    readonly_token = await _create_web_session(session_factory, auth, readonly.id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        page = await client.get(f"/versions/{version.id}", cookies={"kbju_session": member_token})
        assert page.status_code == 200
        assert "Post into Домашнее КБЖУ" in page.text

        denied = await client.post(
            f"/versions/{version.id}/post-to-telegram",
            cookies={"kbju_session": readonly_token},
        )
        assert denied.status_code == 403

        posted = await client.post(
            f"/versions/{version.id}/post-to-telegram",
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        assert posted.status_code == 303
        assert posted.headers["location"] == f"/versions/{version.id}?telegram_sync=queued"

    async with session_factory() as session:
        events = (await session.execute(select(TelegramOutbox))).scalars().all()
    assert len(events) == 1

    await engine.dispose()


@pytest.mark.asyncio
async def test_export_fatsecret_web_route_requires_member_and_confirmed_version():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=100,
            username="member",
            display_name="Member",
            role=UserRole.MEMBER,
            is_active=True,
        )
        readonly = User(
            telegram_user_id=200,
            username="reader",
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        chicken = FoodItem(
            canonical_name="chicken breast raw skinless",
            state=FoodState.RAW,
            kcal_per_100g=Decimal("120"),
            protein_per_100g=Decimal("23"),
            fat_per_100g=Decimal("2.6"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        session.add_all([member, readonly, chicken])
        await session.flush()
        version = await RecipeService().create_family_with_draft_version(
            session,
            title="Chicken",
            final_weight_g=Decimal("500"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=chicken.id, raw_text="chicken", mass_g=Decimal("500")
                )
            ],
            created_by=member.id,
        )
        await RecipeService().confirm_version(session, version.id)
        await session.commit()
        await session.refresh(member)
        await session.refresh(readonly)
        await session.refresh(version)

    class FakeExporter:
        async def export_version(self, session, version_id, **kwargs):
            session.add(
                FatSecretExport(
                    recipe_version_id=version_id,
                    requested_by=kwargs.get("requested_by"),
                    status=FatSecretExportStatus.SUCCESS,
                    fatsecret_food_id="123456",
                    request_payload={"food_name": "Chicken v1"},
                    response_payload={
                        "food_id": "123456",
                        "diary_url": "https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=123456",
                        "serving_url": "https://foods.fatsecret.com/food/chicken?portionid=100",
                    },
                )
            )
            await session.flush()

    settings = Settings(secret_key="test-secret", database_url="sqlite+aiosqlite:///:memory:")
    app = create_app(settings=settings, session_factory=session_factory)
    app.state.fatsecret_exporter = FakeExporter()
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100, 200})
    )
    member_token = await _create_web_session(session_factory, auth, member.id)
    readonly_token = await _create_web_session(session_factory, auth, readonly.id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        page = await client.get(f"/versions/{version.id}", cookies={"kbju_session": member_token})
        assert page.status_code == 200
        assert "Create new food in FatSecret" in page.text

        denied = await client.post(
            f"/versions/{version.id}/export-fatsecret",
            cookies={"kbju_session": readonly_token},
        )
        assert denied.status_code == 403

        exported = await client.post(
            f"/versions/{version.id}/export-fatsecret",
            cookies={"kbju_session": member_token},
            follow_redirects=False,
        )
        assert exported.status_code == 303
        assert exported.headers["location"] == f"/versions/{version.id}?fatsecret_sync=exported"
        exported_page = await client.get(
            f"/versions/{version.id}", cookies={"kbju_session": member_token}
        )
        assert "Created in FatSecret" in exported_page.text
        assert "Food ID: 123456" in exported_page.text
        assert "Open in FatSecret" not in exported_page.text
        assert "https://foods.fatsecret.com" not in exported_page.text

    async with session_factory() as session:
        exports = (await session.execute(select(FatSecretExport))).scalars().all()
    assert len(exports) == 1
    assert exports[0].fatsecret_food_id == "123456"

    await engine.dispose()

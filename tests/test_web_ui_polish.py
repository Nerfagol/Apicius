from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.db import Base
from app.integrations.fatsecret.client import FatSecretClientError
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.integrations import FatSecretExport, FatSecretExportStatus
from app.models.recipes import RecipeFamily, RecipeIngredient, RecipeVersion
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings
from app.services.fatsecret_diary import FatSecretDiaryAddResult
from app.services.recipe_service import RecipeIngredientInput, RecipeService
from app.services.telegram_messages import format_recipe_version_message


def test_user_facing_food_management_copy_uses_synonym_terminology():
    templates = Path("app/web/templates")
    foods_page = (templates / "foods.html").read_text(encoding="utf-8")
    food_detail = (templates / "food_detail.html").read_text(encoding="utf-8")
    integrations = (templates / "admin_integrations.html").read_text(encoding="utf-8")

    assert "Foods and synonyms" in foods_page
    assert "<h2>Synonyms</h2>" in food_detail
    assert "Save synonym" in food_detail
    assert "Add synonym" in food_detail
    assert "foods, synonyms, recipe families" in integrations


async def _create_web_session(session_factory, auth: AuthService, user_id) -> str:
    async with session_factory() as session:
        token = await auth.create_web_session(session, user_id=user_id)
        await session.commit()
        return token


async def _app_with_confirmed_recipe(*, member_telegram_id: int | None = 100):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        member = User(
            telegram_user_id=member_telegram_id,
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
        oil = FoodItem(
            canonical_name="olive oil",
            state=FoodState.GENERIC,
            category="Fats & Oils",
            emoji="🫒",
            kcal_per_100g=Decimal("884"),
            protein_per_100g=Decimal("0"),
            fat_per_100g=Decimal("100"),
            carbs_per_100g=Decimal("0"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.9"),
        )
        session.add_all([member, readonly, chicken, oil])
        await session.flush()

        version = await RecipeService().create_family_with_draft_version(
            session,
            title="Chicken",
            final_weight_g=Decimal("430"),
            ingredients=[
                RecipeIngredientInput(
                    food_item_id=chicken.id,
                    raw_text="chicken",
                    mass_g=Decimal("500"),
                ),
                RecipeIngredientInput(
                    food_item_id=oil.id,
                    raw_text="olive oil",
                    mass_g=Decimal("20"),
                ),
            ],
            comment=(
                "Season.\nBake until done.\n"
                "\u041f\u0440\u0438\u044f\u0442\u043d\u043e\u0433\u043e "
                "\u0430\u043f\u043f\u0435\u0442\u0438\u0442\u0430 \U0001f372"
            ),
            created_by=member.id,
        )
        await RecipeService().confirm_version(session, version.id)
        version.created_at = datetime(2026, 7, 8, 13, 5, 30, tzinfo=UTC)
        version.updated_at = datetime(2026, 7, 8, 13, 9, 45, tzinfo=UTC)
        await session.commit()
        await session.refresh(member)
        await session.refresh(readonly)
        await session.refresh(version)
        await session.refresh(chicken)
        await session.refresh(oil)

    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        app_timezone="Europe/London",
    )
    app = create_app_for_test(settings=settings, session_factory=session_factory)
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={100, 200})
    )
    return {
        "engine": engine,
        "session_factory": session_factory,
        "app": app,
        "member": member,
        "readonly": readonly,
        "member_token": await _create_web_session(session_factory, auth, member.id),
        "readonly_token": await _create_web_session(session_factory, auth, readonly.id),
        "version": version,
        "chicken": chicken,
        "oil": oil,
    }


def create_app_for_test(*, settings: Settings, session_factory):
    from app.main import create_app

    return create_app(settings=settings, session_factory=session_factory)


def test_css_uses_approved_recipe_dashboard_design_tokens() -> None:
    css = Path("app/web/static/app.css").read_text(encoding="utf-8").lower()
    editor_css = Path("app/web/static/recipe_editor_tabler.css").read_text(
        encoding="utf-8"
    ).lower()
    read_css = Path("app/web/static/recipe_version_read_tabler.css").read_text(
        encoding="utf-8"
    ).lower()

    assert "--color-primary: #257a3e" in css
    assert "--color-accent: #f4c84a" in css
    assert "--color-text: #1c2920" in css
    assert "--color-surface: #ffffff" in css
    assert "--content-width: 1120px" in css
    assert "--sidebar-width: 240px" in css
    assert "--touch-target: 44px" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert ".rich-instructions {" in css
    assert ".rich-instructions-composer {" in css
    assert ".rich-instructions-composer:focus-within" in css
    assert ".rich-instructions-toolbar {" in css
    assert ".rich-toolbar-group {" in css
    assert ".rich-toolbar-button[aria-pressed=\"true\"]" in css
    assert ".rich-instructions-editor {" in css
    assert ".rich-instructions-source.is-enhanced" in css
    assert ".emoji-picker {" in css
    assert ".emoji-picker.is-open" in css
    assert ".emoji-picker[hidden]" in css
    assert ".emoji-picker-grid" in css
    assert ".emoji-picker" in css and "opacity var(--transition-fast)" in css
    assert ".emoji-picker" in css and "transform var(--transition-fast)" in css
    assert ".emoji-picker-option:active" in css
    assert ".food-suggestions {" not in css
    assert ".selected-food {" not in css
    assert ".food-selector-drawer" in editor_css
    assert ".quick-food-dialog" in editor_css
    assert ".recipe-ingredient-delete" in editor_css
    assert "data-rich-toolbar-more-menu" not in editor_css
    assert "safe-area-inset-bottom" in css
    assert "transition-duration: 1ms" in css
    assert "min-height: 112px" in css
    for retired_selector in (
        ".draft-action-bar",
        ".metrics.metrics-count-5",
        ".rich-instructions-readonly",
        ".share-service + .share-service",
        ".version-page",
    ):
        assert retired_selector not in css
    assert ".recipe-editor .recipe-editor-actionbar" in editor_css
    assert ".recipe-editor .recipe-editor-nutrition-preview" in editor_css
    assert ".recipe-editor .confirmation-summary" in editor_css
    assert ".recipe-editor .recipe-editor-context-trigger[aria-expanded=\"true\"]" in editor_css
    assert ".recipe-editor .rich-instructions-composer:focus-within" in editor_css
    assert "min-height: 11rem" in editor_css
    assert "min-height: 13rem" in editor_css
    assert ".rich-instructions-readonly" in read_css
    assert ".version-read-service + .version-read-service" in read_css
    assert ".recipe-nutrition-grid .macro-bar-fill" in read_css
    assert "@media (min-width: 1200px)" in read_css
    assert "is-floating" not in css
    assert "is-docked" not in css
    assert "terracotta" not in css
    assert "googleapis" not in css


def test_javascript_initializes_rich_instruction_editor() -> None:
    js = Path("app/web/static/app.js").read_text(encoding="utf-8")
    rich_editor_start = js.index("function setupRichInstructionsEditor(root)")
    rich_editor_end = js.index("\nfunction setupTableFilter", rich_editor_start)
    rich_editor_js = js[rich_editor_start:rich_editor_end]

    assert "class FoodCatalogue" in js
    assert "class RowAdapter" in js
    assert "class FoodSelectorController" in js
    assert "data-food-search" in js
    assert "data-raw-text-input" in js
    assert "class QuickFoodController" in js
    assert "/api/foods/quick-create" in js
    assert "/api/foods/label-photo/extract" in js
    assert "function setupRichInstructionsEditor(root)" in js
    assert "data-rich-instructions-source" in js
    assert "data-rich-instructions-composer" in js
    assert "data-rich-instructions-editor" in js
    assert "data-rich-instructions-toolbar" in js
    assert "data-rich-instructions-status" in js
    assert "updateEditorEmptyState" in js
    assert "data-editor-save-status" in js
    assert '"Not saved yet"' in js
    assert '"No unsaved changes"' in js
    assert "data-emoji-picker" in js
    assert "data-emoji-picker-trigger" in js
    assert "data-insert-emoji" in js
    assert "data-rich-toolbar-more-trigger" not in js
    assert "data-rich-toolbar-more-menu" not in js
    assert "function openEmojiPicker()" in js
    assert "function closeEmojiPicker(" in js
    assert "function openMoreMenu(" not in js
    assert "function closeMoreMenu(" not in js
    assert "emojiPicker.classList.add(\"is-open\")" in js
    assert "emojiPicker.classList.remove(\"is-open\")" in js
    assert "emojiCloseTimer" in js
    assert 'emojiTrigger.focus({ preventScroll: true })' in js
    assert "focusEditor();" in js
    assert "Escape" in js
    assert "positionToolbar" not in js
    assert "keepEditorClearOfDock" in rich_editor_js
    assert "editorBounds.bottom - dockBounds.top" in rich_editor_js
    assert 'matchMedia("(max-width: 700px)")' not in js
    assert "is-floating" not in js
    assert "is-docked" not in js
    assert 'document.querySelectorAll("[data-rich-instructions]")' in js
    assert 'document.querySelectorAll("[data-ui-dialog]")' in js
    assert "function setupUiDialog(dialog)" in js
    assert "function setupVisualViewport()" in js
    assert "setupInstructionsToolbar" not in js


def test_navigation_logout_controls_use_accessible_icons() -> None:
    shell = Path("app/web/templates/base_tabler.html").read_text(encoding="utf-8")
    navigation = Path(
        "app/web/templates/components/recipes/_navigation_tabler.html"
    ).read_text(encoding="utf-8")

    assert '{% extends "base_tabler.html" %}' in Path(
        "app/web/templates/base.html"
    ).read_text(encoding="utf-8")
    assert 'action="/logout"' in navigation
    assert 'class="btn btn-outline-secondary w-100 recipe-shell-logout"' in navigation
    account_label = (
        'aria-label="Account for {{ current_user.display_name }}, '
        '{{ current_user.role.value }}"'
    )
    assert account_label in navigation
    assert "recipe_navigation" in shell


def test_food_detail_groups_usage_references_in_one_summary() -> None:
    template = Path("app/web/templates/food_detail.html").read_text(encoding="utf-8")
    css = Path("app/web/static/app.css").read_text(encoding="utf-8")

    assert 'class="panel food-usage-summary"' in template
    assert 'class="food-usage-list"' in template
    assert 'class="metric-grid compact-metric-grid"' not in template
    assert 'class="food-profile-form"' in template
    assert 'class="nutrition-field-grid food-detail-nutrition-grid"' in template
    assert 'class="form-actions form-sticky-action"' in template
    assert "Superseded by" in template
    assert "Previous revision" in template
    for field_name in (
        "canonical_name",
        "kcal_per_100g",
        "protein_per_100g",
        "fat_per_100g",
        "carbs_per_100g",
        "fiber_per_100g",
    ):
        assert f'name="{field_name}"' in template
    assert ".product-ui .food-usage-list" in css
    assert ".product-ui .food-detail-nutrition-grid" in css


def test_food_catalogue_uses_a_disclosed_filter_drawer() -> None:
    template = Path("app/web/templates/foods.html").read_text(encoding="utf-8")
    js = Path("app/web/static/app.js").read_text(encoding="utf-8")

    assert "data-catalog-filter-toggle" in template
    assert "data-catalog-filter-panel" in template
    assert "data-catalog-filter-clear" in template
    assert 'id="foods-filter-drawer"' in template
    assert "showModal()" in js
    assert "closeFilterDrawer" in js


def test_admin_food_reviews_uses_a_non_table_empty_state() -> None:
    template = Path("app/web/templates/admin_food_reviews.html").read_text(
        encoding="utf-8"
    )

    assert "{% if runs %}" in template
    assert 'class="empty-state admin-review-empty-state"' in template
    assert '<tr><td colspan="6"><div class="empty-state">' not in template


def test_recipe_editor_template_keeps_all_formatting_controls_in_one_row() -> None:
    template = Path("app/web/templates/_version_edit_tabler.html").read_text(
        encoding="utf-8"
    )
    toolbar_start = template.index('data-rich-instructions-toolbar')
    toolbar_end = template.index('data-rich-instructions-editor', toolbar_start)
    toolbar = template[toolbar_start:toolbar_end]
    assert 'data-format-command="bold"' in template
    assert 'data-format-command="italic"' in template
    assert 'data-format-command="insertUnorderedList"' in toolbar
    assert 'data-format-command="insertOrderedList"' in toolbar
    assert 'data-format-block="h2"' in toolbar
    assert 'data-format-block="h3"' in toolbar
    assert template.count('data-format-command="insertUnorderedList"') == 1
    assert template.count('data-format-command="insertOrderedList"') == 1
    assert template.count('data-format-block="h2"') == 1
    assert template.count('data-format-block="h3"') == 1
    assert 'aria-label="Heading 2"' in toolbar
    assert 'aria-label="Heading 3"' in toolbar
    assert '>H2</span>' in toolbar
    assert '>H3</span>' in toolbar
    assert 'data-rich-toolbar-more-trigger' not in template
    assert 'data-rich-toolbar-more-menu' not in template
    assert 'data-editor-save-status' in template
    assert 'aria-label="Editor actions"' in template
    assert "Write the steps in the order you cook them." in template
    assert 'name="cooking_instructions"' in template
    assert 'data-rich-instructions-source data-instructions-field hidden' not in template
    for mojibake_marker in ("Ã", "ð", "â€", "ï¸"):
        assert mojibake_marker not in template


def test_recipe_editor_refreshed_controls_have_pinned_sprite_symbols() -> None:
    template = Path("app/web/templates/_version_edit_tabler.html").read_text(
        encoding="utf-8"
    )
    sprite_path = Path("app/web/static/vendor/tabler-icons/3.46.0/tabler-icons.svg")
    sprite_bytes = sprite_path.read_bytes()
    sprite = sprite_bytes.decode("utf-8")
    icon_macro = Path("app/web/templates/_tabler_icon.html").read_text(encoding="utf-8")
    sprite_hash = hashlib.sha256(sprite_bytes.replace(b"\r\n", b"\n")).hexdigest()[:12]

    assert (
        f"tabler-icons.svg?v={sprite_hash}#tabler-icon-{{{{ name }}}}" in icon_macro
    )

    refreshed_icons = {
        "arrow-left",
        "bold",
        "dots-vertical",
        "eye",
        "italic",
        "list",
        "list-numbers",
        "trash",
    }
    for icon_name in refreshed_icons:
        assert f'tabler_icon("{icon_name}")' in template
        assert f'id="tabler-icon-{icon_name}"' in sprite


@pytest.mark.asyncio
async def test_version_read_dispatcher_shows_tabler_recipe_with_preserved_actions():
    ctx = await _app_with_confirmed_recipe()
    try:
        async with ctx["session_factory"]() as session:
            version = (
                await session.execute(
                    select(RecipeVersion)
                    .where(RecipeVersion.id == ctx["version"].id)
                    .options(
                        selectinload(RecipeVersion.ingredients).selectinload(
                            RecipeIngredient.food_item
                        )
                    )
                )
            ).scalar_one()
            expected_preview = format_recipe_version_message(version)

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            page = await client.get(
                f"/versions/{ctx['version'].id}", cookies={"kbju_session": ctx["member_token"]}
            )

        assert page.status_code == 200
        assert 'class="recipe-shell recipe-ui recipe-version-read"' in page.text
        assert 'class="recipe-shell-skip-link" href="#main-content"' in page.text
        assert 'class="navbar d-print-none recipe-shell-header"' in page.text
        assert page.text.count('class="recipe-shell-primary-nav"') == 1
        assert 'aria-current="page"' in page.text
        assert 'class="page-wrapper recipe-shell-main" id="main-content"' in page.text
        assert "data-recipe-version-read" in page.text
        assert "data-version-read-layout" in page.text
        assert "data-version-read-main" in page.text
        assert "data-version-read-aside" in page.text
        assert "/static/vendor/tabler/1.4.0/tabler.min.css" in page.text
        assert "/static/recipe_shell_tabler.css" in page.text
        assert "/static/recipe_version_read_tabler.css" in page.text
        assert "/static/recipe_version_read.js" in page.text
        assert "/static/app.css" not in page.text
        assert "/static/app.js" not in page.text
        assert "/static/recipe_editor_tabler.css" not in page.text
        assert 'class="app-shell"' not in page.text
        assert 'class="desktop-sidebar"' not in page.text
        assert 'class="mobile-bottom-nav"' not in page.text
        assert 'class="mobile-topbar"' not in page.text
        assert "data-draft-form" not in page.text
        assert "data-food-selector-offcanvas" not in page.text
        assert "8 Jul 2026, 14:05" in page.text
        assert "8 Jul 2026, 14:09" in page.text
        assert "13:05:30" not in page.text
        assert ">Kcal<" in page.text
        assert ">Protein<" in page.text
        assert ">Fat<" in page.text
        assert ">Carbs<" in page.text
        assert "Per 100 g" in page.text
        assert "Nutrition summary" not in page.text
        assert "Recipe totals" in page.text
        assert "data-recipe-totals-dialog" in page.text
        assert f'href="/foods/{ctx["chicken"].id}"' in page.text
        assert "🥩 chicken breast raw skinless" in page.text
        assert "Total kcal" in page.text
        assert 'class="instruction-text rich-instructions-readonly"' in page.text
        assert "<p>Season.</p>" in page.text
        assert "\u041f\u0440\u0438\u044f\u0442\u043d\u043e\u0433\u043e" in page.text
        assert "Telegram preview" in page.text
        assert "data-version-read-external-actions" in page.text
        assert 'class="panel external-actions-panel share-export-panel"' not in page.text
        assert 'class="telegram-preview-disclosure"' in page.text
        assert '<details class="telegram-preview-disclosure">' in page.text
        assert 'data-telegram-preview' in page.text
        assert 'data-copy-preview' in page.text
        assert 'data-copy-status' in page.text
        assert 'data-macro-value="' in page.text
        assert 'data-macro-scale="' in page.text
        assert 'class="progress progress-sm mt-1 macro-bar"' in page.text
        assert 'class="progress-bar macro-bar-fill"' in page.text
        assert 'class="row g-2 recipe-nutrition-grid"' in page.text
        assert 'data-sticky-actions' not in page.text
        assert 'data-version-header' in page.text
        assert page.text.count(f"/versions/{ctx['version'].id}?edit=1") == 1
        assert "Final weight:" in page.text
        assert "Create this confirmed version" not in page.text
        assert "Preview the Telegram message" not in page.text
        assert (
            f'method="post" action="/versions/{ctx["version"].id}/post-to-telegram"'
            in page.text
        )
        assert (
            f'method="post" action="/versions/{ctx["version"].id}/export-fatsecret"'
            in page.text
        )
        assert (
            f'method="post" action="/versions/{ctx["version"].id}/fatsecret-diary"'
            in page.text
        )
        assert page.text.count('name="meal"') == 3
        assert 'name="meal" value="breakfast"' in page.text
        assert 'name="meal" value="lunch"' in page.text
        assert 'name="meal" value="dinner"' in page.text
        assert page.text.count("data-version-external-form") == 3
        assert "Cooking instructions:" in page.text
        assert "Saved notes are included in the Telegram preview." not in page.text
        assert expected_preview in page.text
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_list_pages_render_client_filter_hooks():
    ctx = await _app_with_confirmed_recipe()
    try:
        async with ctx["session_factory"]() as session:
            admin = User(
                telegram_user_id=300,
                username="admin",
                display_name="Admin",
                role=UserRole.ADMIN,
                is_active=True,
            )
            session.add(admin)
            await session.commit()
            await session.refresh(admin)

        admin_token = await _create_web_session(
            ctx["session_factory"],
            AuthService(
                AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids=set())
            ),
            admin.id,
        )

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            pages = [
                await client.get("/", cookies={"kbju_session": ctx["member_token"]}),
                await client.get("/recipes", cookies={"kbju_session": ctx["member_token"]}),
                await client.get("/foods", cookies={"kbju_session": ctx["member_token"]}),
                await client.get("/admin/users", cookies={"kbju_session": admin_token}),
            ]

        for page in pages:
            assert page.status_code == 200

        for page in (pages[2], pages[3]):
            assert "page-shell" in page.text
            assert "filter-control" in page.text
            assert 'type="search"' in page.text
            assert 'data-table-filter' in page.text
            assert 'data-filter-row' in page.text
            assert 'data-filter-empty' in page.text

        recipes_page = pages[1].text
        dashboard_page = pages[0].text
        foods_page = pages[2].text
        assert "recipe-shell" in recipes_page
        assert 'data-recipe-catalogue' in recipes_page
        assert 'type="search"' in recipes_page
        assert 'data-catalog-search' in recipes_page
        assert 'data-filter-row' in recipes_page
        assert 'data-filter-empty' in recipes_page
        assert 'class="recipe-shell recipe-ui recipe-catalogue recipe-home"' in dashboard_page
        assert 'data-recipe-home' in dashboard_page
        assert '/static/recipe_catalog_tabler.css' in dashboard_page
        assert '/static/recipe_home_tabler.css' in dashboard_page
        assert 'data-home-recipe-card' in dashboard_page
        assert 'href="/recipes/new"' in dashboard_page
        assert 'href="/recipes#new-recipe"' not in dashboard_page
        assert 'type="search"' not in dashboard_page
        assert 'data-table-filter' not in dashboard_page
        assert 'data-filter-empty' not in dashboard_page
        assert 'data-recipe-actions-toggle' not in dashboard_page
        for metric in ("kcal", "Protein", "Fat", "Carbs"):
            assert f"<dt>{metric}</dt>" in dashboard_page
        assert ">Confirmed</span>" in dashboard_page
        assert "Last changed" in dashboard_page
        assert "<time datetime=" in dashboard_page
        assert 'href="/recipes/new"' in recipes_page
        assert 'id="create-recipe-dialog"' not in recipes_page
        assert 'action="/recipes"' not in recipes_page
        assert "data-catalog" in recipes_page
        assert 'data-category-value="Meat dishes"' in recipes_page
        assert (
            '<option value="protein" data-sort-key="protein" '
            'data-sort-direction="asc">Protein low-high</option>'
            in recipes_page
        )
        assert "data-catalog-filter-toggle" in recipes_page
        assert "data-catalog-filter-panel" in recipes_page
        assert recipes_page.count('id="recipe-category-dialog"') == 1
        assert "data-recipe-category-trigger" in recipes_page
        assert 'data-recipe-version-count' in recipes_page
        assert "inline-category-form" not in recipes_page
        assert "<th>Organise</th>" not in recipes_page
        assert "<small>Versions</small>" not in recipes_page
        assert "Open a recipe family to review versions or continue editing." not in recipes_page
        assert 'id="recipe-icon-meat"' in recipes_page
        assert 'data-category-icon="recipe-icon-meat"' in recipes_page
        assert 'class="recipe-category-icon"' in recipes_page
        assert "<dt>kcal</dt>" in recipes_page
        assert "<dt>Protein</dt>" in recipes_page
        assert "<dt>Fat</dt>" in recipes_page
        assert "<dt>Carbs</dt>" in recipes_page
        assert "<small>Protein / 100 g</small>" not in recipes_page
        assert recipes_page.count('id="recipe-delete-dialog"') == 1
        assert "data-recipe-delete-trigger" in recipes_page
        assert "All versions of" in recipes_page
        assert "will be deleted. Are you sure?" in recipes_page
        assert 'id="create-food-dialog"' in foods_page
        assert 'data-ui-dialog-open="create-food-dialog"' in foods_page
        assert 'action="/foods"' in foods_page
        assert 'name="kcal_per_100g"' in foods_page
        assert "data-catalog" in foods_page
        assert 'data-category-value="Meat &amp; Poultry"' in foods_page
        assert 'data-sort-key="kcal"' in foods_page
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_dashboard_lists_six_unique_recent_active_families() -> None:
    ctx = await _app_with_confirmed_recipe()
    try:
        service = RecipeService()
        newest_at = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)
        ingredient = RecipeIngredientInput(
            food_item_id=ctx["chicken"].id,
            raw_text="chicken",
            mass_g=Decimal("100"),
        )

        async with ctx["session_factory"]() as session:
            chicken_family = await session.get(
                RecipeFamily, ctx["version"].recipe_family_id
            )
            assert chicken_family is not None
            second_version = await service.save_as_new_version(
                session,
                ctx["version"].id,
                title="Chicken",
                category="Other",
                final_weight_g=Decimal("95"),
                cooking_instructions="Cook again.",
                ingredients=[ingredient],
            )
            chicken_family.updated_at = newest_at
            second_version.updated_at = newest_at

            for index in range(1, 7):
                version = await service.create_family_with_draft_version(
                    session,
                    title=f"Recent recipe {index}",
                    category="Soups",
                    final_weight_g=Decimal("100"),
                    ingredients=[ingredient],
                    comment="Cook.",
                    created_by=ctx["member"].id,
                )
                family = await session.get(RecipeFamily, version.recipe_family_id)
                assert family is not None
                changed_at = newest_at - timedelta(days=index)
                family.updated_at = changed_at
                version.updated_at = changed_at

            archived_version = await service.create_family_with_draft_version(
                session,
                title="Archived newest recipe",
                category="Soups",
                final_weight_g=Decimal("100"),
                ingredients=[ingredient],
                comment="Cook.",
                created_by=ctx["member"].id,
            )
            archived_family = await session.get(
                RecipeFamily, archived_version.recipe_family_id
            )
            assert archived_family is not None
            archived_family.is_archived = True
            archived_family.updated_at = newest_at + timedelta(days=1)
            archived_version.updated_at = newest_at + timedelta(days=1)
            await session.commit()

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            response = await client.get(
                "/", cookies={"kbju_session": ctx["member_token"]}
            )

        assert response.status_code == 200
        titles = re.findall(r'data-home-recipe-title="([^"]+)"', response.text)
        assert titles == [
            "Chicken",
            "Recent recipe 1",
            "Recent recipe 2",
            "Recent recipe 3",
            "Recent recipe 4",
            "Recent recipe 5",
        ]
        assert response.text.count("data-home-recipe-card") == 6
        assert "Recent recipe 6" not in response.text
        assert "Archived newest recipe" not in response.text
        assert f'href="/versions/{second_version.id}"' in response.text
        assert f'href="/versions/{ctx["version"].id}"' not in response.text
        assert "2 active foods" in response.text
        assert "7 recipe families" in response.text
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_dashboard_is_role_safe_and_handles_empty_and_versionless_families() -> None:
    ctx = await _app_with_confirmed_recipe()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            member_page = await client.get(
                "/", cookies={"kbju_session": ctx["member_token"]}
            )
            readonly_page = await client.get(
                "/", cookies={"kbju_session": ctx["readonly_token"]}
            )

        async with ctx["session_factory"]() as session:
            member = await session.get(User, ctx["member"].id)
            assert member is not None
            member.role = UserRole.ADMIN
            await session.commit()

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            admin_page = await client.get(
                "/", cookies={"kbju_session": ctx["member_token"]}
            )

        assert 'href="/recipes/new"' in member_page.text
        assert 'href="/recipes/new"' in admin_page.text
        assert 'href="/recipes/new"' not in readonly_page.text
        assert "2 active foods" in member_page.text
        assert "1 recipe family" in member_page.text
        for page in (member_page, admin_page, readonly_page):
            assert "data-recipe-actions-toggle" not in page.text
            assert "data-recipe-archive-trigger" not in page.text
            assert "data-recipe-delete-trigger" not in page.text

        async with ctx["session_factory"]() as session:
            family = await session.get(RecipeFamily, ctx["version"].recipe_family_id)
            assert family is not None
            await session.delete(family)
            oil = await session.get(FoodItem, ctx["oil"].id)
            assert oil is not None
            oil.is_archived = True
            versionless = RecipeFamily(
                title="Recipe awaiting its first version",
                category="Other",
                created_by=ctx["member"].id,
            )
            session.add(versionless)
            await session.commit()
            await session.refresh(versionless)

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            versionless_page = await client.get(
                "/", cookies={"kbju_session": ctx["member_token"]}
            )

        assert versionless_page.status_code == 200
        assert "Recipe awaiting its first version" in versionless_page.text
        assert "No saved version" in versionless_page.text
        assert f'href="/recipes/{versionless.id}"' in versionless_page.text
        assert "Open latest" not in versionless_page.text
        assert "recipe-home-status" not in versionless_page.text
        assert versionless_page.text.count("<dd>&mdash;</dd>") == 4
        assert "1 active food" in versionless_page.text
        assert "1 recipe family" in versionless_page.text

        async with ctx["session_factory"]() as session:
            await session.delete(versionless)
            await session.commit()

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            empty_member = await client.get(
                "/", cookies={"kbju_session": ctx["member_token"]}
            )
            empty_readonly = await client.get(
                "/", cookies={"kbju_session": ctx["readonly_token"]}
            )

        assert "No recipes yet" in empty_member.text
        assert 'href="/recipes/new"' in empty_member.text
        assert "No recipes yet" in empty_readonly.text
        assert 'href="/recipes/new"' not in empty_readonly.text
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_fatsecret_export_button_is_disabled_after_success_and_open_link_is_hidden():
    ctx = await _app_with_confirmed_recipe()
    try:
        async with ctx["session_factory"]() as session:
            session.add(
                FatSecretExport(
                    recipe_version_id=ctx["version"].id,
                    requested_by=ctx["member"].id,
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
            await session.commit()

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            page = await client.get(
                f"/versions/{ctx['version'].id}", cookies={"kbju_session": ctx["member_token"]}
            )

        assert page.status_code == 200
        assert "Created in FatSecret" in page.text
        assert 'disabled aria-disabled="true"' in page.text
        assert "Food ID: 123456" in page.text
        assert "Open in FatSecret" not in page.text
        assert "https://foods.fatsecret.com" not in page.text
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_fatsecret_failed_export_keeps_create_button_active_and_shows_error():
    ctx = await _app_with_confirmed_recipe()
    try:
        async with ctx["session_factory"]() as session:
            session.add(
                FatSecretExport(
                    recipe_version_id=ctx["version"].id,
                    requested_by=ctx["member"].id,
                    status=FatSecretExportStatus.FAILED,
                    fatsecret_food_id=None,
                    request_payload={"food_name": "Chicken v1"},
                    response_payload={"error": "FatSecret rejected export"},
                    error_message="FatSecret rejected export",
                )
            )
            await session.commit()

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            page = await client.get(
                f"/versions/{ctx['version'].id}", cookies={"kbju_session": ctx["member_token"]}
            )

        assert page.status_code == 200
        assert 'action="/versions/' in page.text
        assert "/export-fatsecret" in page.text
        assert ">Create new food in FatSecret<" in page.text
        assert "FatSecret rejected export" in page.text
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_draft_version_page_shows_rich_instruction_editor_shell():
    ctx = await _app_with_confirmed_recipe()
    try:
        async with ctx["session_factory"]() as session:
            draft = await RecipeService().duplicate_as_draft(session, ctx["version"].id)
            await session.commit()
            await session.refresh(draft)

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            page = await client.get(
                f"/versions/{draft.id}", cookies={"kbju_session": ctx["member_token"]}
            )

        assert page.status_code == 200
        assert 'class="recipe-editor-page"' in page.text
        assert '/static/vendor/tabler/1.4.0/tabler.min.css' in page.text
        assert '/static/recipe_editor_tabler.css' in page.text
        assert '/static/app.css' not in page.text
        assert page.text.count('data-food-selector-offcanvas') == 1
        assert "Use the final cooked weight after draining" not in page.text
        assert "Emoji, Russian and English text" not in page.text
        assert "data-rich-instructions" in page.text
        assert "data-rich-instructions-composer" in page.text
        assert "data-rich-instructions-frame" not in page.text
        assert "data-rich-instructions-source" in page.text
        assert "data-instructions-field" in page.text
        assert 'name="cooking_instructions"' in page.text
        assert "data-rich-instructions-toolbar" in page.text
        assert "data-rich-instructions-editor" in page.text
        assert "data-rich-toolbar-more-trigger" not in page.text
        assert "data-rich-toolbar-more-menu" not in page.text
        assert 'aria-expanded="false"' in page.text
        assert "data-emoji-picker" not in page.text
        assert "data-insert-emoji" not in page.text
        assert 'aria-multiline="true"' in page.text
        assert 'aria-pressed="false"' in page.text
        assert 'type="button"' in page.text
        assert 'data-format-command="bold"' in page.text
        assert '#tabler-icon-bold' in page.text
        assert '#tabler-icon-italic' in page.text
        assert '#tabler-icon-list' in page.text
        assert '#tabler-icon-list-numbers' in page.text
        assert 'aria-label="Heading 2"' in page.text
        assert 'aria-label="Heading 3"' in page.text
        assert '>H2</span>' in page.text
        assert '>H3</span>' in page.text
        assert '>Bulleted list</button>' not in page.text
        assert '>Numbered list</button>' not in page.text
        assert 'aria-label="Bold"' in page.text
        assert 'aria-label="Italic"' in page.text
        assert 'aria-label="Bulleted list"' in page.text
        assert 'aria-label="Numbered list"' in page.text
        assert 'aria-label="Editor actions"' in page.text
        assert "Write the steps in the order you cook them." in page.text
        assert "data-editor-save-status" in page.text
        assert "Back to recipe history" in page.text
        assert "View saved version" not in page.text
        assert 'aria-label="Insert line break"' not in page.text
        assert 'data-insert-break' not in page.text
        assert 'data-format-command="undo"' not in page.text
        assert 'data-format-command="redo"' not in page.text
        assert 'aria-label="Undo"' not in page.text
        assert 'aria-label="Redo"' not in page.text
        assert 'aria-label="Insert flame"' not in page.text
        assert 'aria-label="Insert done marker"' not in page.text
        assert "data-instructions-toolbar" not in page.text
        assert "No Markdown" not in page.text
        assert 'data-draft-actions' in page.text
        assert '<h2 id="instructions-heading">Instructions</h2>' in page.text
        assert "Save draft" in page.text
        assert "data-version-ingredients" not in page.text
        assert "data-version-external-actions" not in page.text
        assert 'data-ingredient-undo' not in page.text
        assert 'id="final-weight-g"' in page.text
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_readonly_version_page_hides_mutating_recipe_actions():
    ctx = await _app_with_confirmed_recipe()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            page = await client.get(
                f"/versions/{ctx['version'].id}", cookies={"kbju_session": ctx["readonly_token"]}
            )

        assert page.status_code == 200
        assert "Cooking instructions" in page.text
        assert "Ingredients" in page.text
        assert "Telegram preview" in page.text
        assert "/duplicate" not in page.text
        assert "/post-to-telegram" not in page.text
        assert "/export-fatsecret" not in page.text
        assert "/fatsecret-diary" not in page.text
        assert "Edit this version" not in page.text
        assert "Create new food in FatSecret" not in page.text
        assert "Add 100 g to my diary" not in page.text
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_version_page_renders_rich_instruction_source_as_safe_display_html():
    ctx = await _app_with_confirmed_recipe()
    try:
        async with ctx["session_factory"]() as session:
            version = await session.get(RecipeVersion, ctx["version"].id)
            assert version is not None
            version.comment = "## Prep\n**Mix** _gently_\n- Salt\n<script>bad</script>"
            await session.commit()

        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            page = await client.get(
                f"/versions/{ctx['version'].id}", cookies={"kbju_session": ctx["member_token"]}
            )

        assert page.status_code == 200
        assert "<h2>Prep</h2>" in page.text
        assert "<strong>Mix</strong> <em>gently</em>" in page.text
        assert "<li>Salt</li>" in page.text
        assert "&lt;script&gt;bad&lt;/script&gt;" in page.text
        assert "<script>bad</script>" not in page.text
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_web_fatsecret_diary_route_uses_logged_in_users_telegram_id():
    ctx = await _app_with_confirmed_recipe()

    class FakeDiaryService:
        def __init__(self):
            self.calls = []

        async def add_version_to_diary(self, session, version_id, *, telegram_user_id, meal):
            self.calls.append(
                {
                    "version_id": version_id,
                    "telegram_user_id": telegram_user_id,
                    "meal": meal,
                }
            )
            return FatSecretDiaryAddResult(
                food_entry_id="entry-1",
                fatsecret_food_id="food-1",
                serving_id="serving-1",
                meal=meal,
                date_int=20642,
            )

    fake_service = FakeDiaryService()
    ctx["app"].state.fatsecret_diary_service = fake_service

    try:
        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            denied = await client.post(
                f"/versions/{ctx['version'].id}/fatsecret-diary",
                data={"meal": "lunch"},
                cookies={"kbju_session": ctx["readonly_token"]},
            )
            added = await client.post(
                f"/versions/{ctx['version'].id}/fatsecret-diary",
                data={"meal": "lunch"},
                cookies={"kbju_session": ctx["member_token"]},
                follow_redirects=False,
            )
            result_page = await client.get(
                added.headers["location"], cookies={"kbju_session": ctx["member_token"]}
            )

        assert denied.status_code == 403
        assert added.status_code == 303
        assert added.headers["location"].endswith("?fatsecret_diary=added&meal=lunch")
        assert fake_service.calls == [
            {
                "version_id": ctx["version"].id,
                "telegram_user_id": 100,
                "meal": "lunch",
            }
        ]
        assert "Added 100 g to FatSecret: lunch, today." in result_page.text
    finally:
        await ctx["engine"].dispose()


@pytest.mark.asyncio
async def test_web_fatsecret_diary_requires_telegram_mapping_and_reports_service_errors():
    no_telegram_ctx = await _app_with_confirmed_recipe(member_telegram_id=None)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=no_telegram_ctx["app"]), base_url="http://testserver"
        ) as client:
            missing_telegram = await client.post(
                f"/versions/{no_telegram_ctx['version'].id}/fatsecret-diary",
                data={"meal": "breakfast"},
                cookies={"kbju_session": no_telegram_ctx["member_token"]},
                follow_redirects=False,
            )
            missing_page = await client.get(
                missing_telegram.headers["location"],
                cookies={"kbju_session": no_telegram_ctx["member_token"]},
            )

        assert missing_telegram.status_code == 303
        assert "FatSecret diary needs a Telegram-linked web user." in missing_page.text
    finally:
        await no_telegram_ctx["engine"].dispose()

    ctx = await _app_with_confirmed_recipe()

    class FailingDiaryService:
        async def add_version_to_diary(self, session, version_id, *, telegram_user_id, meal):
            raise FatSecretClientError("FatSecret is not configured for your Telegram account")

    ctx["app"].state.fatsecret_diary_service = FailingDiaryService()

    try:
        async with AsyncClient(
            transport=ASGITransport(app=ctx["app"]), base_url="http://testserver"
        ) as client:
            failed = await client.post(
                f"/versions/{ctx['version'].id}/fatsecret-diary",
                data={"meal": "dinner"},
                cookies={"kbju_session": ctx["member_token"]},
                follow_redirects=False,
            )
            failed_page = await client.get(
                failed.headers["location"], cookies={"kbju_session": ctx["member_token"]}
            )

        assert failed.status_code == 303
        assert "FatSecret is not configured for your Telegram account" in failed_page.text
    finally:
        await ctx["engine"].dispose()


def test_label_scan_controls_reference_available_sprite_symbols():
    sprite = Path("app/web/static/vendor/tabler-icons/3.46.0/tabler-icons.svg").read_text()
    template = Path("app/web/templates/_food_selector_tabler.html").read_text()
    for name in ("camera", "upload", "scan"):
        assert f'tabler_icon("{name}")' in template
        assert f'id="tabler-icon-{name}"' in sprite

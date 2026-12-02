# ruff: noqa: E501

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import platform
import re
import socket
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from importlib.metadata import version as package_version
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
from uuid import UUID

import pytest
import uvicorn
from PIL import Image, ImageDraw
from playwright.sync_api import Browser, Page, expect, sync_playwright
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.db import Base
from app.integrations.gemini.image_generator import (
    GeneratedRecipeImage,
    RecipeImageIngredient,
)
from app.main import create_app
from app.models.foods import FoodAlias, FoodItem, FoodSource, FoodState
from app.models.integrations import (
    FatSecretExport,
    FatSecretExportStatus,
    TelegramChannelPost,
)
from app.models.recipes import (
    RecipeCoverSource,
    RecipeFamily,
    RecipeVersion,
    RecipeVersionStatus,
)
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings
from app.services.recipe_cover_images import RecipeCoverImageService
from app.services.recipe_organization import RecipeOrganizationService
from app.services.recipe_service import RecipeIngredientInput, RecipeService
from app.web.routes import SESSION_COOKIE

VIEWPORTS = [320, 390, 768, 1024, 1440]
EDITOR_VIEWPORTS = [320, 390, 430, 768, 1024, 1440]
RELEASE_VISUAL_VIEWPORTS = [390, 430, 768, 1024, 1440]
KEYBOARD_DOCK_VIEWPORTS = [320, 375, 390, 430]
KEYBOARD_ACTION_FOOTER_VIEWPORTS = [320, 390, 430]
CATALOGUE_VIEWPORTS = [320, 390, 768, 1024, 1199, 1200, 1440]
HOME_VIEWPORTS = [320, 390, 430, 768, 1024, 1440]
ROW_COUNTS = [1, 5, 20]
FAKE_VISUAL_VIEWPORT_SCRIPT = """
(() => {
  const viewport = new EventTarget();
  viewport.height = window.innerHeight;
  viewport.offsetTop = 0;
  Object.defineProperty(window, 'visualViewport', {
    configurable: true,
    value: viewport,
  });
  window.__setTestVisualViewport = ({ height, offsetTop = 0 }) => {
    viewport.height = height;
    viewport.offsetTop = offsetTop;
    viewport.dispatchEvent(new Event('resize'));
  };
})();
"""
CATALOGUE_ASSETS = (
    [
        "/static/vendor/tabler/1.4.0/tabler.min.css",
        "/static/recipe_shell_tabler.css",
        "/static/recipe_catalog_tabler.css",
    ],
    [
        "/static/vendor/tabler/1.4.0/tabler.min.js",
        "/static/recipe_catalog.js",
    ],
)
HOME_ASSETS = (
    [
        "/static/vendor/tabler/1.4.0/tabler.min.css",
        "/static/recipe_shell_tabler.css",
        "/static/recipe_catalog_tabler.css",
        "/static/recipe_home_tabler.css",
    ],
    [
        "/static/vendor/tabler/1.4.0/tabler.min.js",
    ],
)
LONG_ENGLISH_NAME = (
    "Stone-ground wholegrain porridge oats with roasted orchard apples and cinnamon"
)
LONG_RUSSIAN_NAME = (
    "Творог мягкий обезжиренный с натуральным йогуртом и лесными ягодами"
)
ARCHIVED_NAME = "Archived family pantry yoghurt"
SAFE_ALIASES = [
    'milk ||| cream & berries',
    'O\'Brien "farm" <reserve> — молочный',
]


def _fatsecret_food(name: str) -> dict[str, Any]:
    return {
        "food_id": "fatsecret-food-1",
        "food_name": name,
        "brand_name": "Test Pantry",
        "food_type": "Brand",
        "food_sub_categories": {"food_sub_category": ["Dairy"]},
        "servings": {
            "serving": {
                "serving_id": "serving-100g",
                "serving_description": "100 g",
                "metric_serving_amount": "100",
                "metric_serving_unit": "g",
                "calories": "123",
                "protein": "7.5",
                "fat": "4.5",
                "carbohydrate": "13.5",
                "fiber": "1.2",
            }
        },
    }


class ControlledFatSecretClient:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[tuple[str, str]] = []
        self.delays: dict[str, float] = {}
        self.suggestions: dict[str, list[str]] = {}
        self.search_results: dict[str, list[dict[str, Any]]] = {}

    def clear(self) -> None:
        with self._lock:
            self.calls.clear()

    def snapshot(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self.calls)

    async def autocomplete_foods(
        self,
        expression: str,
        *,
        max_results: int,
        region: str,
    ) -> list[str]:
        del max_results, region
        with self._lock:
            self.calls.append(("autocomplete", expression))
            delay = self.delays.get(expression, 0)
            suggestions = list(self.suggestions.get(expression, []))
        if delay:
            await asyncio.sleep(delay)
        return suggestions

    async def search_foods(
        self,
        expression: str,
        *,
        max_results: int,
        region: str,
        language: str,
    ) -> list[dict[str, Any]]:
        del max_results, region, language
        with self._lock:
            self.calls.append(("search", expression))
            return list(self.search_results.get(expression, []))


def _test_recipe_cover_bytes(seed: int = 0) -> bytes:
    image = Image.new("RGB", (1200, 675), (224, 143, 82))
    draw = ImageDraw.Draw(image)
    draw.ellipse((250, 70, 950, 620), fill=(176, 58 + seed % 30, 39))
    draw.ellipse((390, 170, 810, 560), fill=(226, 101, 53))
    draw.ellipse((540, 245, 660, 365), fill=(80, 133, 72))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class ControlledRecipeImageGenerator:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def generate(
        self,
        *,
        title: str,
        category: str,
        ingredients: list[RecipeImageIngredient],
        cooking_instructions: str | None,
    ) -> GeneratedRecipeImage:
        self.calls.append(
            {
                "title": title,
                "category": category,
                "ingredients": list(ingredients),
                "cooking_instructions": cooking_instructions,
            }
        )
        return GeneratedRecipeImage(
            image_bytes=_test_recipe_cover_bytes(len(self.calls)),
            mime_type="image/png",
        )


@dataclass
class EditorSite:
    base_url: str
    session_factory: Any
    member_token: str
    readonly_token: str
    admin_token: str
    version_ids: dict[str, str]
    family_ids: dict[str, str]
    history_version_ids: dict[int, list[str]]
    food_ids: dict[str, str]
    active_food_count: int
    fatsecret_client: ControlledFatSecretClient
    recipe_image_generator: ControlledRecipeImageGenerator
    recipe_cover_service: RecipeCoverImageService

    def token_for(self, role: str) -> str:
        return {
            "member": self.member_token,
            "readonly": self.readonly_token,
            "admin": self.admin_token,
        }[role]

    def version_id(self, row_count: int) -> str:
        return self.version_ids[f"rows_{row_count}"]

    def family_id(self, key: str) -> str:
        return self.family_ids[key]

    def history_versions(self, version_count: int) -> list[str]:
        return self.history_version_ids[version_count]


def _run_async(coroutine):
    result: list[Any] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            result.append(asyncio.run(coroutine))
        except BaseException as error:  # pragma: no cover - re-raised in the test thread
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    if errors:
        raise errors[0]
    return result[0]


def _prepare_home_visual_state(editor_site: EditorSite) -> None:
    """Keep Home baselines stable after editor tests mutate the shared site."""

    async def prepare() -> None:
        latest_home_time = datetime(2026, 7, 1, 12, 34, tzinfo=UTC)
        featured = {
            UUID(editor_site.family_id(f"catalogue_20_{item}")): latest_home_time
            - timedelta(minutes=20 - item)
            for item in range(15, 21)
        }
        fallback_time = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)

        async with editor_site.session_factory() as session:
            families = (await session.execute(select(RecipeFamily))).scalars().all()
            for family in families:
                if family.id in featured:
                    family.is_archived = False
                    family.updated_at = featured[family.id]
                    continue

                updated_at = family.updated_at
                cutoff = latest_home_time
                if updated_at.tzinfo is None:
                    cutoff = cutoff.replace(tzinfo=None)
                if updated_at > cutoff:
                    family.updated_at = fallback_time
            await session.commit()

    _run_async(prepare())


def _assert_no_document_overflow(page: Page) -> None:
    no_overflow = page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    offenders = page.evaluate(
        """
        () => Array.from(document.body.querySelectorAll('*'))
          .map(element => {
            const rect = element.getBoundingClientRect();
            const style = getComputedStyle(element);
            return {
              tag: element.tagName,
              id: element.id,
              className: typeof element.className === 'string' ? element.className : '',
              left: Math.round(rect.left),
              right: Math.round(rect.right),
              width: Math.round(rect.width),
              display: style.display,
              minWidth: style.minWidth,
            };
          })
          .filter(item => item.right > document.documentElement.clientWidth + 1)
          .slice(0, 10)
        """
    )
    assert no_overflow, offenders


def _assert_unique_dom_ids(page: Page) -> None:
    duplicates = page.evaluate(
        """
        () => {
          const counts = new Map();
          document.querySelectorAll('[id]').forEach((element) => {
            counts.set(element.id, (counts.get(element.id) || 0) + 1);
          });
          return [...counts.entries()].filter(([, count]) => count > 1);
        }
        """
    )
    assert duplicates == []


def _ordered_form_entries(form) -> list[tuple[str, str]]:
    return form.evaluate(
        """
        form => Array.from(
          new FormData(form).entries(),
          ([name, value]) => [name, String(value)],
        )
        """
    )


def _canonical_recipe_dom(locator) -> str:
    return locator.evaluate(
        """
        element => {
          const clone = element.cloneNode(true);
          clone.querySelectorAll('input[name="csrf_token"]').forEach((input) => {
            input.value = '__CSRF__';
            input.setAttribute('value', '__CSRF__');
          });
          const uuidPattern = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi;
          const normalizeValue = value => value.replace(uuidPattern, '__UUID__');
          const project = node => {
            if (node.nodeType === Node.TEXT_NODE) {
              const text = normalizeValue(node.data.replace(/\\s+/g, ' ').trim());
              return text ? ['#text', text] : null;
            }
            if (node.nodeType !== Node.ELEMENT_NODE) return null;
            const attributes = Array.from(node.attributes, attribute => {
              let value = normalizeValue(attribute.value);
              if (attribute.name === 'class') {
                value = value.split(/\\s+/).filter(Boolean).sort().join(' ');
              }
              return [attribute.name.toLowerCase(), value];
            }).sort(([left], [right]) => left.localeCompare(right));
            const children = Array.from(node.childNodes, project).filter(Boolean);
            return [node.tagName.toLowerCase(), attributes, children];
          };
          return JSON.stringify(project(clone));
        }
        """
    )


def _asset_paths(page: Page) -> tuple[list[str], list[str]]:
    styles = page.locator('link[rel~="stylesheet"][href]').evaluate_all(
        "elements => elements.map(element => new URL(element.href).pathname)"
    )
    scripts = page.locator("script[src]").evaluate_all(
        "elements => elements.map(element => new URL(element.src).pathname)"
    )
    return styles, scripts


def _loaded_css_js_paths(page: Page) -> list[str]:
    return page.evaluate(
        """
        () => performance.getEntriesByType('resource')
          .map((entry) => new URL(entry.name).pathname)
          .filter((path) => path.endsWith('.css') || path.endsWith('.js'))
        """
    )


def _assert_native_post_form(form, expected_path: str) -> None:
    expect(form).to_have_count(1)
    assert form.get_attribute("method").lower() == "post"
    assert urlsplit(form.get_attribute("action") or "").path == expected_path
    csrf = form.locator('input[name="csrf_token"]')
    expect(csrf).to_have_count(1)
    assert csrf.input_value()


def _visible_text_without_accessibility_copy(locator) -> str:
    return locator.evaluate(
        r"""
        element => {
          const clone = element.cloneNode(true);
          clone.querySelectorAll('.visually-hidden').forEach(node => node.remove());
          return (clone.textContent || '').replace(/\s+/g, ' ').trim();
        }
        """
    )


def _tabbable_descendant_count(root) -> int:
    return root.evaluate(
        """
        root => Array.from(
          root.querySelectorAll(
            'a[href], button, input, select, textarea, [tabindex]',
          ),
        ).filter(element => {
          if (!(element instanceof HTMLElement)) return false;
          if (element.matches(':disabled') || element.tabIndex < 0) return false;
          if (element.closest('[hidden], [aria-hidden="true"]')) return false;
          const style = getComputedStyle(element);
          return style.display !== 'none' &&
            style.visibility !== 'hidden' &&
            element.getClientRects().length > 0;
        }).length
        """
    )


def _recipe_menu_action_order(menu) -> list[str]:
    return menu.locator('[role="menuitem"]').evaluate_all(
        """
        items => items.map(item => {
          if (item.matches('[data-recipe-image-trigger]')) return 'image';
          if (item.matches('[data-recipe-category-trigger]')) return 'category';
          if (item.matches('[data-recipe-organization-trigger]')) return 'organization';
          if (item.matches('[data-recipe-copy-trigger]')) return 'copy';
          if (item.matches('[data-recipe-archive-trigger]')) return 'archive';
          if (item.closest('[data-recipe-restore-form]')) return 'restore';
          if (item.matches('[data-recipe-delete-trigger]')) return 'delete';
          return 'unknown';
        })
        """
    )


def _history_version_expectations(
    editor_site: EditorSite,
    version_count: int,
) -> dict[str, dict[str, Any]]:
    async def load() -> dict[str, dict[str, Any]]:
        version_ids = [UUID(value) for value in editor_site.history_versions(version_count)]
        async with editor_site.session_factory() as session:
            versions = (
                await session.execute(
                    select(RecipeVersion).where(RecipeVersion.id.in_(version_ids))
                )
            ).scalars().all()
        return {
            str(version.id): {
                "version_number": version.version_number,
                "status": version.status.value,
                "updated_at": version.updated_at.isoformat(),
                "metrics": [
                    ("Weight", f"{version.final_weight_g} g"),
                    ("kcal", f"{version.kcal_per_100g:.0f}"),
                    ("Protein", f"{version.protein_per_100g:.1f} g"),
                    ("Fat", f"{version.fat_per_100g:.1f} g"),
                    ("Carbs", f"{version.carbs_per_100g:.1f} g"),
                ],
            }
            for version in versions
        }

    return _run_async(load())


def _create_disposable_history_family(
    editor_site: EditorSite,
    version_count: int,
    *,
    title: str | None = None,
) -> tuple[str, list[str]]:
    async def create() -> tuple[str, list[str]]:
        async with editor_site.session_factory() as session:
            member = await session.scalar(select(User).where(User.username == "member"))
            food = await session.get(FoodItem, UUID(editor_site.food_ids["english"]))
            assert member is not None and food is not None
            ingredients = [
                RecipeIngredientInput(
                    food_item_id=food.id,
                    raw_text=food.canonical_name,
                    mass_g=Decimal("100"),
                )
            ]
            service = RecipeService()
            current = await service.create_family_with_draft_version(
                session,
                title=title or f"Disposable history {version_count} {time.time_ns()}",
                final_weight_g=Decimal("100"),
                ingredients=ingredients,
                comment="Disposable real-route deletion fixture.",
                created_by=member.id,
            )
            current = await service.confirm_version(session, current.id)
            versions = [current]
            for number in range(2, version_count + 1):
                current = await service.save_as_new_version(
                    session,
                    current.id,
                    final_weight_g=Decimal(str(100 + number)),
                    cooking_instructions=f"Disposable version {number}.",
                    ingredients=ingredients,
                )
                versions.append(current)
            await session.commit()
            return str(current.recipe_family_id), [str(version.id) for version in versions]

    return _run_async(create())


def _remove_disposable_history_family(editor_site: EditorSite, family_id: str) -> None:
    async def remove() -> None:
        while True:
            async with editor_site.session_factory() as session:
                version_id = await session.scalar(
                    select(RecipeVersion.id)
                    .where(RecipeVersion.recipe_family_id == UUID(family_id))
                    .order_by(RecipeVersion.version_number.desc())
                    .limit(1)
                )
                if version_id is None:
                    assert await session.get(RecipeFamily, UUID(family_id)) is None
                    return
                family_deleted = await RecipeService().delete_version(
                    session,
                    version_id,
                    recipe_family_id=UUID(family_id),
                )
                await session.commit()
                if family_deleted:
                    return

    _run_async(remove())


def _prepare_visual_baseline(page: Page) -> None:
    page.evaluate("() => document.fonts.ready")
    page.add_style_tag(
        content="""
        *, *::before, *::after {
          animation: none !important;
          caret-color: transparent !important;
          transition: none !important;
        }
        """
    )


def _pin_component_for_visual_capture(locator) -> None:
    width = locator.evaluate("element => element.getBoundingClientRect().width")
    locator.evaluate(
        """
        (element, captureWidth) => {
          element.style.setProperty('position', 'fixed', 'important');
          element.style.setProperty('inset', '8px auto auto 8px', 'important');
          element.style.setProperty('width', `${captureWidth}px`, 'important');
          element.style.setProperty('margin', '0', 'important');
          element.style.setProperty('z-index', '3000', 'important');
        }
        """,
        width,
    )


def _capture_keyboard_dock_audit(page: Page, width: int) -> None:
    root = os.environ.get("RECIPE_KEYBOARD_AUDIT_DIR")
    if not root:
        return
    output = Path(root)
    output.mkdir(parents=True, exist_ok=True)
    page.screenshot(
        path=output / f"editor-keyboard-{width}.png",
        animations="disabled",
        caret="hide",
        scale="css",
    )
    page.screenshot(
        path=output / f"editor-keyboard-{width}-full.png",
        full_page=True,
        animations="disabled",
        caret="hide",
        scale="css",
    )


def _capture_keyboard_footer_audit(page: Page, layer: str, width: int) -> None:
    root = os.environ.get("RECIPE_KEYBOARD_FOOTER_AUDIT_DIR")
    if not root:
        return
    output = Path(root)
    output.mkdir(parents=True, exist_ok=True)
    page.screenshot(
        path=output / f"{layer}-keyboard-{width}.png",
        clip={"x": 0, "y": 0, "width": width, "height": 500},
        animations="disabled",
        caret="hide",
        scale="css",
    )


def _compare_recipe_screenshot(
    page: Page,
    relative_path: str,
    *,
    full_page: bool = False,
    locator=None,
    max_differing_pixels: int = 0,
) -> None:
    baseline = Path("tests/visual_baselines/recipes") / relative_path
    update = os.environ.get("UPDATE_RECIPE_UI_SCREENSHOTS") == "1"
    if not update and not baseline.exists():
        pytest.skip("No local screenshot reference for this browser and layout")

    _prepare_visual_baseline(page)
    if locator is None:
        screenshot = page.screenshot(
            full_page=full_page,
            animations="disabled",
            caret="hide",
            scale="css",
        )
    else:
        screenshot = locator.screenshot(
            animations="disabled",
            caret="hide",
            scale="css",
        )
    actual = Path("test-results/recipe-ui") / relative_path
    if update:
        baseline.parent.mkdir(parents=True, exist_ok=True)
        baseline.write_bytes(screenshot)
        return
    baseline_bytes = baseline.read_bytes() if baseline.exists() else b""
    pixel_difference = None
    if baseline_bytes:
        pixel_difference = page.evaluate(
            """
            async ({ expected, actual }) => {
              const decode = async (encoded) => {
                const bytes = Uint8Array.from(
                  atob(encoded),
                  (character) => character.charCodeAt(0),
                );
                return createImageBitmap(new Blob([bytes], { type: 'image/png' }));
              };
              const [expectedImage, actualImage] = await Promise.all([
                decode(expected),
                decode(actual),
              ]);
              if (
                expectedImage.width !== actualImage.width
                || expectedImage.height !== actualImage.height
              ) {
                return {
                  dimensionsMatch: false,
                  expectedWidth: expectedImage.width,
                  expectedHeight: expectedImage.height,
                  actualWidth: actualImage.width,
                  actualHeight: actualImage.height,
                  differingPixels: expectedImage.width * expectedImage.height,
                  ratio: 1,
                };
              }
              const expectedCanvas = new OffscreenCanvas(
                expectedImage.width,
                expectedImage.height,
              );
              const actualCanvas = new OffscreenCanvas(
                actualImage.width,
                actualImage.height,
              );
              const expectedContext = expectedCanvas.getContext('2d');
              const actualContext = actualCanvas.getContext('2d');
              expectedContext.drawImage(expectedImage, 0, 0);
              actualContext.drawImage(actualImage, 0, 0);
              const expectedPixels = expectedContext.getImageData(
                0,
                0,
                expectedImage.width,
                expectedImage.height,
              ).data;
              const actualPixels = actualContext.getImageData(
                0,
                0,
                actualImage.width,
                actualImage.height,
              ).data;
              const diffCanvas = document.createElement('canvas');
              diffCanvas.width = actualImage.width;
              diffCanvas.height = actualImage.height;
              const diffContext = diffCanvas.getContext('2d');
              const diffImage = diffContext.createImageData(
                actualImage.width,
                actualImage.height,
              );
              let differingPixels = 0;
              let maxChannelDelta = 0;
              for (let index = 0; index < expectedPixels.length; index += 4) {
                const red = Math.abs(expectedPixels[index] - actualPixels[index]);
                const green = Math.abs(
                  expectedPixels[index + 1] - actualPixels[index + 1],
                );
                const blue = Math.abs(
                  expectedPixels[index + 2] - actualPixels[index + 2],
                );
                const alpha = Math.abs(
                  expectedPixels[index + 3] - actualPixels[index + 3],
                );
                const delta = Math.max(red, green, blue, alpha);
                maxChannelDelta = Math.max(maxChannelDelta, delta);
                const differs = delta > 16;
                if (differs) differingPixels += 1;
                diffImage.data[index] = differs ? 220 : 255;
                diffImage.data[index + 1] = differs ? 38 : 255;
                diffImage.data[index + 2] = differs ? 38 : 255;
                diffImage.data[index + 3] = 255;
              }
              diffContext.putImageData(diffImage, 0, 0);
              return {
                dimensionsMatch: true,
                expectedWidth: expectedImage.width,
                expectedHeight: expectedImage.height,
                actualWidth: actualImage.width,
                actualHeight: actualImage.height,
                differingPixels,
                maxChannelDelta,
                ratio: differingPixels / (expectedImage.width * expectedImage.height),
                diffImage: diffCanvas.toDataURL('image/png').split(',')[1],
              };
            }
            """,
            {
                "expected": base64.b64encode(baseline_bytes).decode("ascii"),
                "actual": base64.b64encode(screenshot).decode("ascii"),
            },
        )
    if (
        not pixel_difference
        or pixel_difference["differingPixels"] > max_differing_pixels
    ):
        actual.parent.mkdir(parents=True, exist_ok=True)
        actual.write_bytes(screenshot)
        if pixel_difference and pixel_difference.get("diffImage"):
            diff = actual.with_name(f"{actual.stem}.diff.png")
            diff.write_bytes(base64.b64decode(pixel_difference["diffImage"]))
        comparison_summary = (
            {
                key: value
                for key, value in pixel_difference.items()
                if key != "diffImage"
            }
            if pixel_difference
            else pixel_difference
        )
        raise AssertionError(
            f"Screenshot differs from {baseline}; actual written to {actual}. "
            f"Pixel difference: {comparison_summary}. Review it and rerun with "
            "UPDATE_RECIPE_UI_SCREENSHOTS=1 to accept."
        )


def _production_test_settings(*, upload_dir: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="production",
        app_base_url="https://test.local",
        app_allowed_hosts_raw="test.local",
        secret_key="recipe-editor-test-secret-" + "x" * 48,
        database_url=(
            "postgresql+psycopg://kbju:recipe_editor_test_password@postgres:5432/kbju"
        ),
        telegram_bot_token="123456:test-token",
        admin_telegram_user_ids_raw="100",
        allowed_telegram_user_ids_raw="100,200",
        telegram_update_mode="webhook",
        telegram_webhook_url="https://test.local/telegram/webhook",
        telegram_webhook_secret="w" * 64,
        telegram_bot_username="recipe_editor_test_bot",
        trust_proxy_headers=True,
        enable_fatsecret_autocomplete=True,
        upload_dir=str(upload_dir),
        gemini_api_key="test-gemini-key",
        gemini_model_image="gemini-image-test",
    )


async def _seed_site(session_factory, settings: Settings) -> dict[str, Any]:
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
        admin = User(
            telegram_user_id=300,
            username="admin",
            display_name="Administrator",
            role=UserRole.ADMIN,
            is_active=True,
        )
        session.add_all([member, readonly, admin])

        active_foods: list[FoodItem] = []
        for index in range(142):
            if index == 0:
                name = LONG_ENGLISH_NAME
            elif index == 1:
                name = LONG_RUSSIAN_NAME
            else:
                name = f"Local catalogue food {index + 1:03d}"
            food = FoodItem(
                canonical_name=name,
                category="Other",
                emoji="F",
                state=FoodState.GENERIC,
                kcal_per_100g=Decimal(str(80 + index)),
                protein_per_100g=Decimal(str(2 + (index % 17) / 10)),
                fat_per_100g=Decimal(str(1 + (index % 11) / 10)),
                carbs_per_100g=Decimal(str(10 + (index % 23) / 10)),
                fiber_per_100g=Decimal("1.5"),
                source=FoodSource.SEED,
                confidence=Decimal("0.900"),
            )
            active_foods.append(food)
            session.add(food)

        active_foods[0].aliases.extend(
            FoodAlias(alias=alias, language="en", is_default=False) for alias in SAFE_ALIASES
        )
        active_foods[1].aliases.append(
            FoodAlias(alias="русский творог", language="ru", is_default=False)
        )

        archived_food = FoodItem(
            canonical_name=ARCHIVED_NAME,
            category="Dairy & Eggs",
            emoji="A",
            state=FoodState.GENERIC,
            kcal_per_100g=Decimal("91"),
            protein_per_100g=Decimal("6.1"),
            fat_per_100g=Decimal("3.2"),
            carbs_per_100g=Decimal("9.5"),
            fiber_per_100g=Decimal("0"),
            source=FoodSource.SEED,
            confidence=Decimal("0.900"),
            is_archived=False,
        )
        session.add(archived_food)
        await session.flush()

        service = RecipeService()
        version_ids: dict[str, str] = {}
        version_records: dict[str, RecipeVersion] = {}
        family_ids: dict[str, str] = {}
        history_version_ids: dict[int, list[str]] = {}

        async def create_version(key: str, count: int, *, confirmed: bool) -> RecipeVersion:
            ingredients: list[RecipeIngredientInput] = []
            for index in range(count):
                food = archived_food if count >= 5 and index == 2 else active_foods[index]
                ingredients.append(
                    RecipeIngredientInput(
                        food_item_id=food.id,
                        raw_text=food.canonical_name,
                        mass_g=Decimal(str(50 + index)),
                    )
                )
            version = await service.create_family_with_draft_version(
                session,
                title=f"Editor fixture {key}",
                final_weight_g=Decimal(str(max(100, count * 60))),
                ingredients=ingredients,
                comment="Mix, cook, and cool.",
                created_by=member.id,
            )
            if confirmed:
                await service.confirm_version(session, version.id)
            version_ids[key] = str(version.id)
            version_records[key] = version
            family_ids[key] = str(version.recipe_family_id)
            return version

        for row_count in ROW_COUNTS:
            await create_version(f"rows_{row_count}", row_count, confirmed=True)
        await create_version("save_draft", 5, confirmed=False)
        await create_version("update_current", 5, confirmed=True)
        await create_version("save_new", 5, confirmed=True)

        async def create_history_family(version_count: int) -> None:
            ingredients = [
                RecipeIngredientInput(
                    food_item_id=active_foods[index].id,
                    raw_text=active_foods[index].canonical_name,
                    mass_g=Decimal(str(80 + index)),
                )
                for index in range(5)
            ]
            title = (
                f"History fixture {version_count}: {LONG_ENGLISH_NAME} / "
                f"{LONG_RUSSIAN_NAME}"
            )
            current = await service.create_family_with_draft_version(
                session,
                title=title,
                final_weight_g=Decimal("500"),
                ingredients=ingredients,
                comment=(
                    "Roast gently, then mix. "
                    "\u041c\u0435\u0434\u043b\u0435\u043d\u043d\u043e \u0437\u0430\u043f\u0435\u0447\u044c \u0438 \u043f\u0435\u0440\u0435\u043c\u0435\u0448\u0430\u0442\u044c."
                ),
                created_by=member.id,
            )
            current = await service.confirm_version(session, current.id)
            versions = [current]
            for index in range(1, version_count):
                current = await service.save_as_new_version(
                    session,
                    current.id,
                    final_weight_g=Decimal(str(500 + index)),
                    cooking_instructions=f"Revision {index + 1}: roast gently, then mix.",
                    ingredients=ingredients,
                )
                versions.append(current)

            key = f"history_{version_count}"
            family_ids[key] = str(current.recipe_family_id)
            history_version_ids[version_count] = [str(version.id) for version in versions]
            family = await session.get(RecipeFamily, current.recipe_family_id)
            assert family is not None
            family.category = "Soups" if version_count == 20 else "Other"
            if version_count == 5:
                family.is_archived = True
            await RecipeOrganizationService().replace(
                session,
                family,
                tags=["weeknight", f"versions-{version_count}"],
                planning_labels=["Dinner", "Batch cook"],
            )

            if version_count == 20:
                status_cycle = list(RecipeVersionStatus)
                for index, version in enumerate(versions):
                    version.status = status_cycle[index % len(status_cycle)]

        for version_count in ROW_COUNTS:
            await create_history_family(version_count)

        for group_count in ROW_COUNTS:
            for index in range(group_count):
                version = await service.create_family_with_draft_version(
                    session,
                    title=(
                        f"Catalogue group {group_count} item {index + 1}: "
                        f"{LONG_ENGLISH_NAME if index % 2 == 0 else LONG_RUSSIAN_NAME}"
                    ),
                    final_weight_g=Decimal(str(200 + index)),
                    ingredients=[
                        RecipeIngredientInput(
                            food_item_id=active_foods[index % 2].id,
                            raw_text=active_foods[index % 2].canonical_name,
                            mass_g=Decimal("100"),
                        )
                    ],
                    comment="Catalogue responsive characterization fixture.",
                    created_by=member.id,
                    category="Soups" if index % 2 == 0 else "Other",
                )
                version = await service.confirm_version(session, version.id)
                family_ids[f"catalogue_{group_count}_{index + 1}"] = str(
                    version.recipe_family_id
                )

        current_external = version_records["rows_1"]
        stale_external = version_records["rows_5"]
        failed_external = version_records["rows_20"]
        stale_external.content_revision = 2
        session.add_all(
            [
                TelegramChannelPost(
                    recipe_version_id=current_external.id,
                    channel_id="test-current-channel",
                    message_id="current-message",
                    synced_content_revision=current_external.content_revision,
                    payload={"state": "current"},
                ),
                FatSecretExport(
                    recipe_version_id=current_external.id,
                    content_revision=current_external.content_revision,
                    requested_by=member.id,
                    status=FatSecretExportStatus.SUCCESS,
                    fatsecret_food_id="fatsecret-current-food",
                    request_payload={"state": "current"},
                    response_payload={"ok": True},
                ),
                TelegramChannelPost(
                    recipe_version_id=stale_external.id,
                    channel_id="test-stale-channel",
                    message_id="stale-message",
                    synced_content_revision=1,
                    payload={"state": "stale"},
                ),
                FatSecretExport(
                    recipe_version_id=stale_external.id,
                    content_revision=1,
                    requested_by=member.id,
                    status=FatSecretExportStatus.SUCCESS,
                    fatsecret_food_id="fatsecret-stale-food",
                    request_payload={"state": "stale"},
                    response_payload={"ok": True},
                ),
                FatSecretExport(
                    recipe_version_id=failed_external.id,
                    content_revision=failed_external.content_revision,
                    requested_by=member.id,
                    status=FatSecretExportStatus.FAILED,
                    request_payload={"state": "failed"},
                    response_payload=None,
                    error_message="Deterministic FatSecret test failure",
                ),
            ]
        )

        fixed_time = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
        versions = (await session.execute(select(RecipeVersion))).scalars().all()
        for index, version in enumerate(versions):
            version.created_at = fixed_time + timedelta(minutes=index)
            version.updated_at = fixed_time + timedelta(minutes=index)
        families = (await session.execute(select(RecipeFamily))).scalars().all()
        for index, family in enumerate(families):
            family.created_at = fixed_time + timedelta(minutes=index)
            family.updated_at = fixed_time + timedelta(minutes=index)

        archived_food.is_archived = True
        await session.commit()

        auth = AuthService(AuthSettings.from_settings(settings))
        member_token = await auth.create_web_session(session, user_id=member.id)
        readonly_token = await auth.create_web_session(session, user_id=readonly.id)
        admin_token = await auth.create_web_session(session, user_id=admin.id)
        await session.commit()

        return {
            "member_token": member_token,
            "readonly_token": readonly_token,
            "admin_token": admin_token,
            "version_ids": version_ids,
            "family_ids": family_ids,
            "history_version_ids": history_version_ids,
            "food_ids": {
                "english": str(active_foods[0].id),
                "russian": str(active_foods[1].id),
                "third": str(active_foods[3].id),
                "archived": str(archived_food.id),
            },
        }


@pytest.fixture(scope="module")
def editor_site(tmp_path_factory: pytest.TempPathFactory) -> EditorSite:
    site_path = tmp_path_factory.mktemp("recipe-editor-site")
    database_path = site_path / "editor.sqlite3"
    upload_dir = site_path / "uploads"
    database_url = f"sqlite+aiosqlite:///{database_path.as_posix()}"
    engine = create_async_engine(database_url, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def initialize() -> None:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    _run_async(initialize())
    settings = _production_test_settings(upload_dir=upload_dir)
    seeded = _run_async(_seed_site(session_factory, settings))

    application = create_app(settings=settings, session_factory=session_factory)
    fatsecret_client = ControlledFatSecretClient()
    application.state.fatsecret_client = fatsecret_client
    recipe_image_generator = ControlledRecipeImageGenerator()
    recipe_cover_service = RecipeCoverImageService(
        settings,
        generator=recipe_image_generator,
    )
    application.state.recipe_cover_image_service = recipe_cover_service

    async def seed_recipe_cover() -> None:
        async with session_factory() as session:
            family = await session.get(
                RecipeFamily,
                UUID(seeded["family_ids"]["history_20"]),
            )
            assert family is not None
            original_updated_at = family.updated_at
            await recipe_cover_service.replace_with_upload(
                family,
                image_bytes=_test_recipe_cover_bytes(),
                declared_mime_type="image/png",
            )
            await session.commit()
            family.cover_image_updated_at = original_updated_at
            family.updated_at = original_updated_at
            await session.commit()

    _run_async(seed_recipe_cover())

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="off",
        )
    )
    server_thread = threading.Thread(
        target=server.run,
        kwargs={"sockets": [listener]},
        daemon=True,
    )
    server_thread.start()

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/ready", timeout=1) as response:
                if response.status == 200:
                    break
        except OSError:
            time.sleep(0.05)
    else:
        server.should_exit = True
        server_thread.join(timeout=5)
        raise RuntimeError("The recipe-editor test server did not become ready")

    yield EditorSite(
        base_url=base_url,
        session_factory=session_factory,
        member_token=seeded["member_token"],
        readonly_token=seeded["readonly_token"],
        admin_token=seeded["admin_token"],
        version_ids=seeded["version_ids"],
        family_ids=seeded["family_ids"],
        history_version_ids=seeded["history_version_ids"],
        food_ids=seeded["food_ids"],
        active_food_count=142,
        fatsecret_client=fatsecret_client,
        recipe_image_generator=recipe_image_generator,
        recipe_cover_service=recipe_cover_service,
    )

    server.should_exit = True
    server_thread.join(timeout=10)
    listener.close()
    _run_async(engine.dispose())


@pytest.fixture(scope="module")
def browser() -> Browser:
    with sync_playwright() as playwright:
        launched = playwright.chromium.launch(headless=True, args=["--lang=en-GB"])
        yield launched
        launched.close()


@pytest.fixture
def open_authenticated_page(browser: Browser, editor_site: EditorSite):
    contexts = []

    def open_page(
        path: str,
        *,
        role: str = "member",
        width: int = 390,
        height: int = 844,
        init_script: str | None = None,
    ) -> Page:
        context = browser.new_context(
            base_url=editor_site.base_url,
            viewport={"width": width, "height": height},
            reduced_motion="reduce",
            locale="en-GB",
            timezone_id="Europe/London",
            color_scheme="light",
            device_scale_factor=1,
        )
        context.add_cookies(
            [
                {
                    "name": SESSION_COOKIE,
                    "value": editor_site.token_for(role),
                    "url": editor_site.base_url,
                    "httpOnly": True,
                    "sameSite": "Lax",
                }
            ]
        )
        contexts.append(context)
        page = context.new_page()
        if init_script is not None:
            page.add_init_script(script=init_script)
        page.goto(path)
        return page

    yield open_page

    for context in contexts:
        context.close()


@pytest.mark.parametrize("width", VIEWPORTS)
@pytest.mark.parametrize("row_count", ROW_COUNTS)
def test_editor_real_route_layout_and_catalogue_characterisation(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
    row_count: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(row_count)}?edit=1",
        width=width,
        height=900 if width >= 768 else 844,
    )
    form = page.locator("[data-draft-form]")
    rows = form.locator("[data-ingredient-row]")
    expect(form).to_be_visible()
    expect(rows).to_have_count(row_count)
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )

    catalogue = form.locator("[data-food-catalog]")
    expect(catalogue).to_have_count(1)
    expect(form.locator('select[name="food_item_ids"]')).to_have_count(0)
    expect(form.locator('input[type="hidden"][name="food_item_ids"]')).to_have_count(
        row_count
    )
    expect(catalogue.locator("option")).to_have_count(editor_site.active_food_count + 1)
    assert page.locator("*").count() < 5000


def test_canonical_catalogue_aliases_are_safe_json_and_parsed_once(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=1024,
        height=900,
    )
    option = page.locator(
        f'[data-food-catalog] option[value="{editor_site.food_ids["english"]}"]'
    )
    raw_aliases = option.get_attribute("data-food-aliases")
    assert raw_aliases is not None
    assert sorted(json.loads(raw_aliases)) == sorted(SAFE_ALIASES)
    assert page.locator("script", has_text="reserve").count() == 0
    assert page.locator('[data-food-catalog][data-catalog-parse-count="1"]').count() == 1


def test_archived_referenced_food_is_retained_but_not_selectable(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    row = page.locator("[data-ingredient-row]", has_text=ARCHIVED_NAME)
    expect(row).to_have_count(1)
    expect(row.locator("[data-selected-food-name]")).to_be_visible()
    expect(row.locator("[data-selected-food-name]")).to_have_text(ARCHIVED_NAME)
    expect(row).to_contain_text("Archived")
    expect(row.locator('input[type="hidden"][name="food_item_ids"]')).to_have_value(
        editor_site.food_ids["archived"]
    )
    expect(
        page.locator(
            f'[data-food-catalog] option[value="{editor_site.food_ids["archived"]}"]'
        )
    ).to_have_count(0)
    row.locator('input[name="masses_g"]').fill("200")
    expect(row.locator("[data-nutrition-kcal]")).to_have_text("182")
    expect(row.locator("[data-nutrition-protein]")).to_have_text("12.2")
    assert Decimal(row.locator("[data-food-picker]").get_attribute("data-initial-food-kcal")) == Decimal("91")



def test_existing_row_nutrition_and_new_local_product_selection_work_together(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    rows = page.locator("[data-ingredient-row]")
    first = rows.first

    expect(first.locator("[data-nutrition-kcal]")).to_have_text("40")
    expect(first.locator("[data-nutrition-protein]")).to_have_text("1")
    expect(first.locator("[data-nutrition-fat]")).to_have_text("0.5")
    expect(first.locator("[data-nutrition-carbs]")).to_have_text("5")

    page.locator("[data-add-ingredient]").click()
    panel = page.locator("[data-food-selector-offcanvas]")
    expect(panel).to_be_visible()
    panel.locator("[data-food-search]").fill("Local catalogue food 006")
    panel.locator(
        '[data-food-results] [role="option"]',
        has_text="Local catalogue food 006",
    ).click()

    expect(rows).to_have_count(6)
    added = rows.nth(5)
    expect(added).to_be_visible()
    expect(added.locator("[data-selected-food-name]")).to_have_text(
        "Local catalogue food 006"
    )
    expect(added.locator('input[name="food_item_ids"]')).not_to_have_value("")
    expect(added.locator("[data-nutrition-kcal]")).to_have_text("—")
    added.locator('input[name="masses_g"]').fill("100")
    expect(added.locator("[data-nutrition-kcal]")).to_have_text("85")
    expect(added.locator("[data-nutrition-protein]")).to_have_text("2.5")
    expect(added.locator("[data-nutrition-fat]")).to_have_text("1.5")
    expect(added.locator("[data-nutrition-carbs]")).to_have_text("10.5")


def test_selector_initialisation_does_not_create_implicit_window_state(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    row = page.locator("[data-ingredient-row]").first
    row.locator("[data-food-choice]").click()
    expect(page.locator("[data-food-selector-offcanvas]")).to_be_visible()
    assert page.evaluate(
        "() => ['activeSelectionCommitted', 'activeCommit', 'activeDismiss']"
        ".filter(name => Object.prototype.hasOwnProperty.call(window, name))"
    ) == []


def test_useful_local_match_makes_zero_external_requests(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    editor_site.fatsecret_client.clear()
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    row = page.locator("[data-ingredient-row]").first
    row.locator("[data-food-choice]").click()
    search = page.locator("[data-food-selector-offcanvas] [data-food-search]")
    search.fill("stone-ground wholegrain")
    expect(page.locator('[data-food-results] [role="option"]')).not_to_have_count(0)
    page.wait_for_timeout(500)
    assert editor_site.fatsecret_client.snapshot() == []


def test_external_search_runs_after_a_local_miss(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    query = "zzzx pantry miss"
    editor_site.fatsecret_client.clear()
    editor_site.fatsecret_client.suggestions[query] = ["FatSecret pantry result"]
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    page.locator("[data-ingredient-row]").first.locator("[data-food-choice]").click()
    page.locator("[data-food-selector-offcanvas] [data-food-search]").fill(query)
    expect(page.get_by_role("button", name="FatSecret pantry result")).to_be_visible()
    assert ("autocomplete", query) in editor_site.fatsecret_client.snapshot()


def test_explicit_external_search_is_available_despite_local_matches(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    query = "stone-ground wholegrain"
    editor_site.fatsecret_client.clear()
    editor_site.fatsecret_client.suggestions[query] = ["Explicit FatSecret result"]
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    page.locator("[data-ingredient-row]").first.locator("[data-food-choice]").click()
    page.locator("[data-food-selector-offcanvas] [data-food-search]").fill(query)
    page.get_by_role("button", name="Search FatSecret").click()
    expect(page.get_by_role("button", name="Explicit FatSecret result")).to_be_visible()
    assert ("autocomplete", query) in editor_site.fatsecret_client.snapshot()


def test_stale_external_autocomplete_is_aborted_and_cannot_render(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    slow_query = "zzzx slow miss"
    fast_query = "zzzx fast miss"
    editor_site.fatsecret_client.clear()
    editor_site.fatsecret_client.delays[slow_query] = 1.0
    editor_site.fatsecret_client.suggestions[slow_query] = ["Stale suggestion"]
    editor_site.fatsecret_client.suggestions[fast_query] = ["Current suggestion"]
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    page.evaluate(
        """
        () => {
          const NativeAbortController = window.AbortController;
          window.__recipeEditorAbortCount = 0;
          window.AbortController = class extends NativeAbortController {
            abort(reason) {
              window.__recipeEditorAbortCount += 1;
              return super.abort(reason);
            }
          };
        }
        """
    )
    page.locator("[data-ingredient-row]").first.locator("[data-food-choice]").click()
    search = page.locator("[data-food-selector-offcanvas] [data-food-search]")
    search.fill(slow_query)
    page.wait_for_timeout(450)
    assert ("autocomplete", slow_query) in editor_site.fatsecret_client.snapshot()
    search.fill(fast_query)
    expect(page.get_by_role("button", name="Current suggestion")).to_be_visible()
    assert page.evaluate("window.__recipeEditorAbortCount") >= 1
    page.wait_for_timeout(1100)
    expect(page.get_by_role("button", name="Stale suggestion")).to_have_count(0)


def test_two_successive_replacements_stay_with_their_originating_rows(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    rows = page.locator("[data-ingredient-row]")
    first = rows.nth(0)
    second = rows.nth(1)

    first.locator("[data-food-choice]").click()
    search = page.locator("[data-food-selector-offcanvas] [data-food-search]")
    search.fill("Local catalogue food 004")
    page.locator('[data-food-results] [role="option"]', has_text="Local catalogue food 004").click()

    second.locator("[data-food-choice]").click()
    search.fill("stone-ground wholegrain")
    page.locator('[data-food-results] [role="option"]', has_text=LONG_ENGLISH_NAME).click()

    expect(first.locator('input[name="food_item_ids"]')).to_have_value(
        editor_site.food_ids["third"]
    )
    expect(second.locator('input[name="food_item_ids"]')).to_have_value(
        editor_site.food_ids["english"]
    )
    expect(first.locator("[data-selected-food-name]")).to_have_text(
        "Local catalogue food 004"
    )


def test_offcanvas_close_restores_the_opening_row_focus(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    choice = page.locator("[data-ingredient-row]").nth(1).locator("[data-food-choice]")
    choice.click()
    panel = page.locator("[data-food-selector-offcanvas]")
    expect(panel).to_be_visible()
    expect(panel.locator("[data-food-search]")).to_be_focused()
    panel.get_by_role("button", name="Close food selector").click()
    expect(panel).not_to_be_visible()
    expect(choice).to_be_focused()


def test_repeated_initialisation_reuses_the_same_editor_instance(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    assert page.evaluate(
        """
        () => {
          const editor = document.querySelector('[data-ingredient-editor]');
          return setupIngredientEditor(editor) === setupIngredientEditor(editor);
        }
        """
    )
    choice = page.locator("[data-ingredient-row]").first.locator("[data-food-choice]")
    choice.click()
    expect(page.locator("[data-food-selector-offcanvas].show")).to_have_count(1)
    page.locator("[data-food-selector-offcanvas] [data-food-search]").fill(
        "Local catalogue food 004"
    )
    page.locator('[data-food-results] [role="option"]', has_text="Local catalogue food 004").click()
    expect(choice.locator("[data-selected-food-name]")).to_have_text(
        "Local catalogue food 004"
    )


def test_two_editor_instances_keep_rows_catalogues_and_sessions_scoped(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=1024,
        height=900,
    )
    page.evaluate(
        """
        () => {
          const original = document.querySelector('[data-draft-form]');
          const clone = original.cloneNode(true);
          clone.id = `${original.id}-clone`;
          clone.dataset.syntheticEditor = '';
          const panel = clone.querySelector('[data-food-selector-offcanvas]');
          panel.id = `${panel.id}-clone`;
          panel.querySelector('[data-food-results]').id += '-clone';
          clone.querySelectorAll('[data-food-choice]').forEach(choice => {
            choice.setAttribute('aria-controls', panel.id);
          });
          original.after(clone);
          setupIngredientEditor(clone.querySelector('[data-ingredient-editor]'));
        }
        """
    )
    original = page.locator("[data-draft-form]").first
    clone = page.locator("[data-synthetic-editor]")
    clone.locator("[data-ingredient-row]").nth(1).locator("[data-food-choice]").click()
    expect(clone.locator("[data-food-selector-offcanvas]")).to_be_visible()
    expect(original.locator("[data-food-selector-offcanvas]")).not_to_be_visible()
    clone.locator("[data-food-selector-offcanvas] [data-food-search]").fill(
        "stone-ground wholegrain"
    )
    clone.locator('[data-food-results] [role="option"]', has_text=LONG_ENGLISH_NAME).click()
    expect(
        clone.locator("[data-ingredient-row]").nth(1).locator('input[name="food_item_ids"]')
    ).to_have_value(editor_site.food_ids["english"])
    expect(
        original.locator("[data-ingredient-row]").nth(1).locator('input[name="food_item_ids"]')
    ).to_have_value(editor_site.food_ids["russian"])


def test_hidden_catalogue_and_row_data_are_not_focusable_or_duplicate_controls(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(20)}?edit=1",
        width=768,
        height=900,
    )
    assert page.evaluate(
        """
        () => {
          const catalogue = document.querySelector('[data-food-catalog]');
          const hiddenRows = Array.from(document.querySelectorAll(
            'input[type="hidden"][name="food_item_ids"]'
          ));
          catalogue.focus();
          return {
            catalogueHidden: catalogue.hidden,
            catalogueAriaHidden: catalogue.getAttribute('aria-hidden'),
            catalogueTabIndex: catalogue.tabIndex,
            catalogueFocused: document.activeElement === catalogue,
            rowTabIndexes: [...new Set(hiddenRows.map(input => input.tabIndex))],
            namedSelects: document.querySelectorAll('select[name="food_item_ids"]').length,
          };
        }
        """
    ) == {
        "catalogueHidden": True,
        "catalogueAriaHidden": "true",
        "catalogueTabIndex": -1,
        "catalogueFocused": False,
        "rowTabIndexes": [-1],
        "namedSelects": 0,
    }


@pytest.mark.parametrize("width", VIEWPORTS)
def test_long_english_and_russian_names_wrap_without_row_overflow(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=width,
        height=900 if width >= 768 else 844,
    )
    for name in (LONG_ENGLISH_NAME, LONG_RUSSIAN_NAME):
        choice = page.locator("[data-food-choice]", has_text=name)
        expect(choice).to_be_visible()
        assert choice.evaluate("element => element.scrollWidth <= element.clientWidth")
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


def test_external_dialog_cancel_restores_suggestion_focus_and_resets(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    query = "zzzx dialog miss"
    suggestion = "Reviewed external yoghurt"
    editor_site.fatsecret_client.clear()
    editor_site.fatsecret_client.suggestions[query] = [suggestion]
    editor_site.fatsecret_client.search_results[suggestion] = [_fatsecret_food(suggestion)]
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=390,
        height=844,
    )
    page.locator("[data-ingredient-row]").first.locator("[data-food-choice]").click()
    page.locator("[data-food-selector-offcanvas] [data-food-search]").fill(query)
    suggestion_button = page.get_by_role("button", name=suggestion)
    expect(suggestion_button).to_be_visible()
    suggestion_button.click()
    dialog = page.locator("[data-fatsecret-food-dialog]")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Close FatSecret search")).to_be_focused()
    expect(dialog.get_by_role("button", name="Add to recipe")).to_be_visible()
    dialog.get_by_role("button", name="Close FatSecret search").click()
    expect(dialog).not_to_be_visible()
    expect(suggestion_button).to_be_focused()
    expect(dialog.locator("[data-fatsecret-candidate-list] article")).to_have_count(0)


def test_external_candidate_commit_preserves_the_five_aligned_controls(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    query = "zzzx candidate miss"
    suggestion = "Candidate replacement yoghurt"
    editor_site.fatsecret_client.clear()
    editor_site.fatsecret_client.suggestions[query] = [suggestion]
    editor_site.fatsecret_client.search_results[suggestion] = [_fatsecret_food(suggestion)]
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=1024,
        height=900,
    )
    first = page.locator("[data-ingredient-row]").first
    first.locator("[data-food-choice]").click()
    page.locator("[data-food-selector-offcanvas] [data-food-search]").fill(query)
    page.get_by_role("button", name=suggestion).click()
    page.locator("[data-fatsecret-food-dialog]").get_by_role(
        "button", name="Add to recipe"
    ).click()
    expect(first.locator('input[name="food_item_ids"]')).to_have_value("")
    expect(first.locator('[name="raw_texts"]')).to_have_value(
        f"Test Pantry — {suggestion}"
    )
    expect(first.locator('[name="ingredient_sources"]')).to_have_value("fatsecret")
    assert first.locator('[name="fatsecret_candidate_tokens"]').input_value()
    aligned_lengths = page.locator("[data-draft-form]").evaluate(
        """
        form => Object.fromEntries(
          ['food_item_ids', 'raw_texts', 'masses_g', 'ingredient_sources',
           'fatsecret_candidate_tokens'].map(
            name => [name, new FormData(form).getAll(name).length]
          )
        )
        """
    )
    assert set(aligned_lengths.values()) == {5}
    first.locator('input[name="masses_g"]').fill("200")
    expect(first.locator("[data-nutrition-kcal]")).to_have_text("246")
    expect(first.locator("[data-nutrition-protein]")).to_have_text("15")
    assert first.locator("[data-food-picker]").get_attribute("data-initial-fatsecret-kcal") == "123"



def test_validation_targets_visible_food_control_without_entering_pending_state(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f'/versions/{editor_site.version_ids["save_new"]}?edit=1',
        width=390,
        height=844,
    )
    requests = []
    page.on(
        "request",
        lambda request: requests.append(request)
        if request.method == "POST" and request.url.endswith("/save")
        else None,
    )
    first = page.locator("[data-ingredient-row]").first
    first.locator('input[name="food_item_ids"]').evaluate("input => input.value = ''")
    first.locator("[data-ingredient-source]").evaluate("input => input.value = 'local'")
    page.locator('button[value="save_new"]').click()

    choice = first.locator("[data-food-choice]")
    expect(page.locator("[data-form-error-summary]")).to_be_visible()
    expect(choice).to_have_attribute("aria-invalid", "true")
    expect(choice).to_be_focused()
    expect(page.locator("[data-draft-form]")).not_to_have_attribute(
        "data-submit-pending", "true"
    )
    assert requests == []


def test_pending_submission_preserves_one_action_and_rejects_a_duplicate(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f'/versions/{editor_site.version_ids["save_new"]}?edit=1',
        width=1024,
        height=900,
    )
    page.evaluate(
        """
        () => {
          const form = document.querySelector('[data-draft-form]');
          window.__pendingCapture = null;
          form.addEventListener('submit', event => {
            if (window.__pendingCapture) return;
            window.__pendingCapture = { starting: true };
            const duplicate = new SubmitEvent('submit', {
              bubbles: true,
              cancelable: true,
              submitter: form.querySelector('button[value="update_current"]'),
            });
            form.dispatchEvent(duplicate);
            window.__pendingCapture = {
              actions: new FormData(form).getAll('save_action'),
              allDisabled: Array.from(
                form.querySelectorAll('button[name="save_action"], [data-confirm-draft]')
              ).every(button => button.disabled),
              duplicatePrevented: duplicate.defaultPrevented,
              busy: form.getAttribute('aria-busy'),
            };
            event.preventDefault();
          });
        }
        """
    )
    page.locator('button[value="save_new"]').click()
    assert page.evaluate("window.__pendingCapture") == {
        "actions": ["save_new"],
        "allDisabled": True,
        "duplicatePrevented": True,
        "busy": "true",
    }
    expect(page.locator("[data-draft-form]")).not_to_have_attribute(
        "data-submit-pending", "true"
    )
    expect(page.locator('button[value="save_new"]')).to_be_enabled()


@pytest.mark.parametrize(
    ("fixture_key", "save_action", "expected_saved_state"),
    [
        ("save_draft", "save_draft", "draft_updated"),
        ("update_current", "update_current", r"(?:updated|unchanged)"),
        ("save_new", "save_new", "new_version"),
    ],
)
def test_supported_save_actions_use_exact_aligned_native_payloads(
    open_authenticated_page,
    editor_site: EditorSite,
    fixture_key: str,
    save_action: str,
    expected_saved_state: str,
) -> None:
    version_id = editor_site.version_ids[fixture_key]
    page = open_authenticated_page(
        f"/versions/{version_id}?edit=1",
        width=1024,
        height=900,
    )
    aligned_names = [
        "food_item_ids",
        "raw_texts",
        "masses_g",
        "ingredient_sources",
        "fatsecret_candidate_tokens",
    ]
    expected_aligned = page.locator("[data-draft-form]").evaluate(
        """
        (form, names) => Object.fromEntries(
          names.map(name => [name, new FormData(form).getAll(name)])
        )
        """,
        aligned_names,
    )
    submitted_payloads: list[dict[str, list[str]]] = []

    def capture(request) -> None:
        if request.method == "POST" and request.url.endswith("/save"):
            submitted_payloads.append(parse_qs(request.post_data or "", keep_blank_values=True))

    page.on("request", capture)
    if save_action == "update_current":
        page.locator("[data-confirm-draft]").click()
        expect(page.locator("[data-confirm-draft-dialog]")).to_be_visible()
        page.locator('button[value="update_current"]').click()
    else:
        page.locator(f'button[value="{save_action}"]').click()

    expect(page).to_have_url(
        re.compile(rf"/versions/[0-9a-f-]+\?recipe_saved={expected_saved_state}$")
    )
    assert len(submitted_payloads) == 1
    payload = submitted_payloads[0]
    assert payload["save_action"] == [save_action]
    for name in aligned_names:
        assert payload[name] == expected_aligned[name]
        assert len(payload[name]) == 5


@pytest.mark.parametrize("width", EDITOR_VIEWPORTS)
def test_readonly_real_route_has_no_editor_controls(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        role="readonly",
        width=width,
        height=900 if width >= 768 else 844,
    )
    expect(page.locator("[data-draft-form]")).to_have_count(0)
    expect(page.locator("[data-food-selector-offcanvas]")).to_have_count(0)
    expect(page.locator('button[name="save_action"]')).to_have_count(0)
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


@pytest.mark.parametrize("width", VIEWPORTS)
@pytest.mark.parametrize("surface", ["catalogue", "history", "version-read"])
def test_recipe_ui_real_route_overflow_characterisation(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
    surface: str,
) -> None:
    if surface == "catalogue":
        path = "/recipes"
        root = "[data-recipe-catalogue]"
    elif surface == "history":
        path = f"/recipes/{editor_site.family_id('history_20')}"
        root = "[data-recipe-history]"
    else:
        path = f"/versions/{editor_site.version_id(20)}"
        root = "[data-recipe-version-read]"

    page = open_authenticated_page(
        path,
        width=width,
        height=900 if width >= 768 else 844,
    )
    expect(page.locator(root)).to_be_visible()
    expect(page.locator("h1")).to_have_count(1)
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)


@pytest.mark.parametrize("width", VIEWPORTS)
def test_recipe_navigation_shell_is_shared_by_read_and_edit_modes(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    read = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    expect(read.locator('a[href="#main-content"]')).to_have_count(1)
    expect(read.locator(".sidebar-nav, .mobile-bottom-nav")).to_have_count(0)
    expect(read.locator('nav[aria-label="Primary navigation"]')).to_have_count(1)
    expect(
        read.locator('nav[aria-label="Primary navigation"] a[href="/recipes"]')
    ).to_have_attribute("aria-current", "page")

    editor = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=width,
        height=900 if width >= 768 else 844,
    )
    skip_link = editor.locator('a[href="#main-content"]')
    expect(skip_link).to_have_count(1)
    primary_navigation = editor.locator('nav[aria-label="Primary navigation"]')
    expect(primary_navigation).to_have_count(1)
    if width < 768:
        expect(primary_navigation).to_be_hidden()
        expect(editor.locator(".recipe-editor-focus-header")).to_be_visible()
        expect(editor.get_by_role("button", name="Editor actions")).to_be_visible()
        account_trigger = editor.locator(".recipe-shell-account-trigger")
        expect(account_trigger).to_have_count(1)
        expect(account_trigger).to_be_hidden()
        _assert_no_document_overflow(editor)
        return
    expect(primary_navigation).to_be_visible()
    primary_links = primary_navigation.locator("a")
    expect(primary_links).to_have_count(3)
    assert primary_links.evaluate_all(
        "links => links.map(link => [new URL(link.href).pathname, link.textContent.trim()])"
    ) == [
        ["/", "Home"],
        ["/foods", "Foods"],
        ["/recipes", "Recipes"],
    ]
    expect(
        primary_navigation.locator('a[href="/recipes"][aria-current="page"]')
    ).to_have_count(1)
    expect(primary_navigation.locator('[aria-current="page"]')).to_have_count(1)
    navigation_position = primary_navigation.evaluate(
        "element => getComputedStyle(element).position"
    )
    assert navigation_position == "static"
    for index in range(3):
        link_box = primary_links.nth(index).bounding_box()
        assert link_box is not None
        assert link_box["width"] >= 44
        assert link_box["height"] >= 44
        assert link_box["x"] >= 0
        assert link_box["x"] + link_box["width"] <= width
    account_button = editor.get_by_role("button", name=re.compile("Account", re.I))
    expect(account_button).to_have_count(1)
    account_box = account_button.bounding_box()
    assert account_box is not None
    assert account_box["width"] >= 44
    assert account_box["height"] >= 44
    _assert_no_document_overflow(editor)


@pytest.mark.parametrize("role", ["member", "admin"])
@pytest.mark.parametrize("width", [320, 768, 1440])
def test_recipe_shell_skip_link_account_and_role_navigation(
    open_authenticated_page,
    editor_site: EditorSite,
    role: str,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        role=role,
        width=width,
        height=900 if width >= 768 else 844,
    )
    page.evaluate(
        "document.activeElement instanceof HTMLElement && document.activeElement.blur()"
    )
    page.keyboard.press("Tab")
    skip_link = page.locator('a[href="#main-content"]')
    expect(skip_link).to_be_focused()
    expect(skip_link).to_be_visible()
    skip_box = skip_link.bounding_box()
    assert skip_box is not None
    assert skip_box["height"] >= 44
    assert skip_box["x"] >= 0
    assert skip_box["x"] + skip_box["width"] <= width
    page.keyboard.press("Enter")
    expect(page.locator("#main-content")).to_be_focused()

    if width < 768:
        account_button = page.get_by_role("button", name=re.compile("Account", re.I))
        expect(account_button).to_be_hidden()
        editor_menu = page.get_by_role("button", name="Editor actions")
        editor_menu.click()
        context_menu = page.locator(".recipe-editor-focus-header .dropdown-menu")
        expect(context_menu).to_be_visible()
        assert context_menu.evaluate(
            """menu => {
                const bounds = menu.getBoundingClientRect();
                const target = document.elementFromPoint(
                    Math.min(window.innerWidth - 1, bounds.left + 16),
                    Math.min(window.innerHeight - 1, bounds.top + 16),
                );
                return target !== null && menu.contains(target);
            }"""
        )
        page.keyboard.press("Escape")
        expect(page.locator(".recipe-editor-focus-header .dropdown-menu")).to_be_hidden()
        expect(editor_menu).to_be_focused()
    else:
        account_button = page.get_by_role("button", name=re.compile("Account", re.I))
        account_button.click()
        account_menu = page.get_by_role("menu", name="Account")
        expect(account_menu).to_be_visible()
        expect(account_menu).to_contain_text(role)
        admin_hrefs = account_menu.locator(
            'a[href="/admin/users"], a[href="/admin/integrations"], '
            'a[href="/admin/food-reviews"]'
        ).evaluate_all("links => links.map(link => new URL(link.href).pathname).sort()")
        assert admin_hrefs == (
            ["/admin/food-reviews", "/admin/integrations", "/admin/users"]
            if role == "admin"
            else []
        )
        logout_form = account_menu.locator('form[action="/logout"]')
        _assert_native_post_form(logout_form, "/logout")
        menu_targets = account_menu.locator("a:visible, button:visible")
        for index in range(menu_targets.count()):
            target_box = menu_targets.nth(index).bounding_box()
            assert target_box is not None
            assert target_box["width"] >= 44
            assert target_box["height"] >= 44
        expect(page.locator('form[action="/logout"]')).to_have_count(1)
        page.keyboard.press("Escape")
        expect(account_menu).to_be_hidden()
        expect(account_button).to_be_focused()
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)


def test_stage_1a_preserves_the_normalized_editor_form_dom(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=1440,
        height=900,
    )
    form = page.locator("[data-draft-form]")
    expect(form.locator('#recipe-title-input[name="title"]')).to_have_count(1)
    expect(form.locator('#recipe-category-input[name="category"]')).to_have_count(1)
    expect(form.locator('[name="final_weight_g"]')).to_have_count(1)
    expect(form.locator('[name="cooking_instructions"]')).to_have_count(1)
    expect(form.locator("[data-ingredient-row]")).to_have_count(5)
    expect(form.locator("[data-food-selector-offcanvas]")).to_have_count(1)
    expect(form.locator("[data-quick-food-dialog]")).to_have_count(1)
    expect(form.get_by_role("button", name="Create New Version")).to_have_count(1)
    expect(form.get_by_role("button", name="Update Recipe")).to_have_count(1)


@pytest.mark.parametrize(
    ("selector", "expected_digest"),
    [
        (
            ".recipe-editor-alerts",
            "50aac2695eaad55d5c491cc2026b501a3d5cacc7c0ff6e14f2a458ed9f48a103",
        ),
        (
            "[data-draft-live-metrics]",
            "5a5e568fa026acc75734cebd1148609cc2d94c1299b5a5a5c27ed42442471327",
        ),
        (
            "[data-recipe-totals-dialog]",
            "f35b38ac6b2eda2d1a41611d4e269df7e0647379d495e2651ffe4a1733bb4b94",
        ),
    ],
)
def test_stage_1b_preserves_shared_editor_region_dom(
    open_authenticated_page,
    editor_site: EditorSite,
    selector: str,
    expected_digest: str,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=1440,
        height=900,
    )
    normalized = _canonical_recipe_dom(page.locator(selector))
    assert hashlib.sha256(normalized.encode()).hexdigest() == expected_digest


@pytest.mark.parametrize("width", VIEWPORTS)
def test_stage_1b_shared_header_keeps_back_context_clear_of_actions(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=width,
        height=900 if width >= 768 else 844,
    )
    focus_header = page.locator("[data-version-header]")
    if width < 768:
        expect(focus_header).to_be_visible()
        back = focus_header.get_by_role("link", name="Back to recipe history")
        menu = focus_header.get_by_role("button", name="Editor actions")
        action_targets = focus_header.locator("a:visible, button:visible")
        expect(action_targets).to_have_count(2)
        for control in (back, menu):
            target_box = control.bounding_box()
            assert target_box is not None
            assert target_box["width"] >= 44
            assert target_box["height"] >= 44
            assert target_box["x"] >= 0
            assert target_box["x"] + target_box["width"] <= width
        menu.click()
        expect(focus_header.locator(".dropdown-menu")).to_be_visible()
        page.keyboard.press("Escape")
        expect(focus_header.locator(".dropdown-menu")).to_be_hidden()
        expect(menu).to_be_focused()
    else:
        expect(focus_header).to_be_hidden()
        desktop_heading = page.locator(".recipe-editor-desktop-heading")
        expect(desktop_heading).to_be_visible()
        back = desktop_heading.get_by_role("link", name="Back to recipe history")
        expect(back).to_be_visible()
    action_targets = page.locator(".recipe-editor-ledger-dock .recipe-editor-action-buttons .btn")
    expect(action_targets).to_have_count(2)
    for index in range(action_targets.count()):
        target_box = action_targets.nth(index).bounding_box()
        assert target_box is not None
        assert target_box["width"] >= 44
        assert target_box["height"] >= 44
        assert target_box["x"] >= 0
        assert target_box["x"] + target_box["width"] <= width
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= "
        "document.documentElement.clientWidth"
    )
    _assert_no_document_overflow(page)


def test_mobile_editor_actions_show_truthful_state_and_protect_leave(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    path = f"/versions/{editor_site.version_id(5)}?edit=1"
    page = open_authenticated_page(path, width=390, height=844)
    trigger = page.get_by_role("button", name="Editor actions")
    menu = page.get_by_role("menu", name="Editor actions")
    save_status = page.locator("[data-editor-save-status]")

    trigger.click()
    expect(menu).to_be_visible()
    expect(menu.get_by_text("Last saved", exact=True)).to_be_visible()
    expect(save_status).to_have_text("No unsaved changes")
    expect(menu.get_by_role("menuitem", name="View saved version")).to_have_count(1)
    expect(menu.get_by_role("menuitem", name="Back to recipe history")).to_have_count(1)
    expect(menu.get_by_role("menuitem", name="Discard new recipe")).to_have_count(0)
    for index in range(menu.get_by_role("menuitem").count()):
        bounds = menu.get_by_role("menuitem").nth(index).bounding_box()
        assert bounds is not None
        assert bounds["width"] >= 44
        assert bounds["height"] >= 44
        assert bounds["x"] >= 0
        assert bounds["x"] + bounds["width"] <= 390

    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(trigger).to_be_focused()

    title = page.locator("#recipe-title-input")
    title.fill(f"{title.input_value()} updated")
    expect(save_status).to_have_text("Unsaved changes")
    expect(save_status).to_have_attribute("data-state", "dirty")

    prompts: list[str] = []
    page.once("dialog", lambda dialog: (prompts.append(dialog.message), dialog.dismiss()))
    trigger.click()
    menu.get_by_role("menuitem", name="View saved version").click(no_wait_after=True)
    expect(page).to_have_url(re.compile(rf"{re.escape(path)}$"))
    assert prompts == ["You have unsaved changes. Leave the editor?"]


def test_mobile_editor_action_variants_for_draft_and_new_recipe(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    draft = open_authenticated_page(
        f"/versions/{editor_site.version_ids['save_draft']}",
        width=390,
        height=844,
    )
    draft.get_by_role("button", name="Editor actions").click()
    draft_menu = draft.get_by_role("menu", name="Editor actions")
    expect(draft_menu).to_be_visible()
    expect(draft.locator("[data-editor-save-status]")).to_have_text(
        "No unsaved changes"
    )
    expect(draft_menu.get_by_role("menuitem", name="Back to recipe history")).to_have_count(1)
    expect(draft_menu.get_by_role("menuitem", name="View saved version")).to_have_count(0)
    expect(draft_menu.get_by_role("menuitem", name="Discard new recipe")).to_have_count(0)

    new_recipe = open_authenticated_page("/recipes/new", width=390, height=844)
    new_recipe.get_by_role("button", name="Editor actions").click()
    new_menu = new_recipe.get_by_role("menu", name="Editor actions")
    expect(new_menu).to_be_visible()
    expect(new_menu).to_contain_text("Last saved")
    expect(new_menu).to_contain_text("Never")
    expect(new_recipe.locator("[data-editor-save-status]")).to_have_text(
        "Not saved yet"
    )
    expect(new_menu.get_by_role("menuitem", name="Discard new recipe")).to_have_count(1)
    expect(new_menu.get_by_role("menuitem", name="View saved version")).to_have_count(0)
    expect(new_menu.get_by_role("menuitem", name="Back to recipe history")).to_have_count(0)


@pytest.mark.parametrize(
    ("width", "transparent_shell"),
    [(320, True), (390, True), (768, False), (1440, False)],
)
def test_shared_account_trigger_hides_only_mobile_outer_shell(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
    transparent_shell: bool,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('rows_1')}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    trigger = page.locator(".recipe-shell-account-trigger")
    avatar = trigger.locator(".avatar")
    expect(trigger).to_be_visible()

    trigger_box = trigger.bounding_box()
    avatar_box = avatar.bounding_box()
    assert trigger_box is not None
    assert avatar_box is not None
    assert trigger_box["width"] >= 44
    assert trigger_box["height"] >= 44
    assert abs(avatar_box["width"] - 32) <= 1
    assert abs(avatar_box["height"] - 32) <= 1

    styles = trigger.evaluate(
        """
        element => {
          const styles = getComputedStyle(element);
          return {
            borderColor: styles.borderTopColor,
            borderWidth: parseFloat(styles.borderTopWidth),
            backgroundColor: styles.backgroundColor,
            boxShadow: styles.boxShadow,
          };
        }
        """
    )
    transparent_colors = {"transparent", "rgba(0, 0, 0, 0)"}
    if transparent_shell:
        assert styles["borderColor"] in transparent_colors
        assert styles["backgroundColor"] in transparent_colors
        assert styles["boxShadow"] == "none"
    else:
        assert styles["borderWidth"] >= 1
        assert styles["borderColor"] not in transparent_colors


def test_stage_1b_preserves_editor_organization_component_dom(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    version_id = editor_site.history_versions(5)[-1]
    page = open_authenticated_page(
        f"/versions/{version_id}?edit=1",
        width=1440,
        height=900,
    )
    expect(page.locator("[data-version-header] .recipe-organization-chips")).to_have_count(0)
    expect(page.locator("#recipe-category-input")).not_to_have_value("")
    expect(page.locator("#recipe-title-input")).not_to_have_value("")


def test_stage_1b_status_component_preserves_all_workflow_mappings(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    status_cycle = list(RecipeVersionStatus)
    for version_id, status in zip(
        editor_site.history_versions(20)[: len(status_cycle)], status_cycle, strict=True
    ):
        page = open_authenticated_page(
            f"/versions/{version_id}?edit=1",
            width=1440,
            height=900,
        )
        expect(page.locator(".recipe-editor-desktop-heading p")).to_contain_text(
            status.value.capitalize()
        )


def test_stage_1b_sync_notice_component_preserves_order_roles_and_text(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    query = urlencode(
        {
            "edit": "1",
            "fatsecret_diary": "added",
            "meal": "lunch",
            "fatsecret_diary_error": "Diary fixture error",
            "recipe_saved": "new_version",
            "telegram_sync": "queued",
            "fatsecret_sync": "exported",
            "telegram_sync_error": "Telegram fixture error",
            "fatsecret_sync_error": "FatSecret fixture error",
        }
    )
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?{query}",
        width=1440,
        height=900,
    )
    notices = page.locator(".recipe-editor-alerts > .alert")
    assert notices.evaluate_all(
        """
        elements => elements.map(element => ({
          classes: [...element.classList].sort(),
          role: element.getAttribute('role'),
          text: element.textContent.trim(),
        }))
        """
    ) == [
        {
            "classes": ["alert", "alert-success"],
            "role": "status",
            "text": "Added 100 g to FatSecret: lunch, today.",
        },
        {
            "classes": ["alert", "alert-danger"],
            "role": "alert",
            "text": "Diary fixture error",
        },
        {
            "classes": ["alert", "alert-success"],
            "role": "status",
            "text": "New recipe version saved and ready to use.",
        },
        {
            "classes": ["alert", "alert-success"],
            "role": "status",
            "text": "Telegram channel update queued.",
        },
        {
            "classes": ["alert", "alert-success"],
            "role": "status",
            "text": "Current recipe revision created in FatSecret.",
        },
        {
            "classes": ["alert", "alert-danger"],
            "role": "alert",
            "text": "Telegram fixture error",
        },
        {
            "classes": ["alert", "alert-danger"],
            "role": "alert",
            "text": "FatSecret fixture error",
        },
        {
            "classes": ["alert", "alert-warning"],
            "role": "status",
            "text": (
                "This version was updated locally. Synchronize the outdated "
                "external copies when you are ready."
            ),
        },
    ]


def test_stage_1b_metrics_and_totals_semantics_remain_exact(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=1440,
        height=900,
    )
    metrics = page.locator("[data-draft-live-metrics]")
    assert metrics.locator("[data-live-metric]").evaluate_all(
        """
        elements => elements.map(element => ({
          key: element.dataset.liveMetric,
          scale: element.dataset.macroScale,
          label: element.querySelector('.small').textContent.trim(),
          value: element.querySelector('[data-live-metric-value]').textContent.trim(),
        }))
        """
    ) == [
        {"key": "kcal", "scale": "500", "label": "Kcal", "value": "73"},
        {"key": "protein", "scale": "50", "label": "Protein", "value": "2.6"},
        {"key": "fat", "scale": "50", "label": "Fat", "value": "1.4"},
        {"key": "carbs", "scale": "50", "label": "Carbs", "value": "8.7"},
    ]
    expect(metrics.locator("[data-live-preview-status]")).to_have_attribute(
        "aria-live", "polite"
    )
    trigger = metrics.locator("[data-recipe-totals-open]")
    expect(trigger).to_have_count(1)
    expect(trigger).to_be_hidden()
    expect(page.locator("[data-recipe-totals-dialog]")).to_be_hidden()


def test_stage_1b_preserves_draft_header_branch(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_ids['save_draft']}",
        width=1440,
        height=900,
    )
    expect(page.locator("[data-recipe-editor-page]")).to_be_visible()
    expect(page.locator(".recipe-editor-desktop-heading p")).to_contain_text("Draft")
    expect(page.get_by_role("button", name="Save draft")).to_be_visible()
    expect(page.get_by_role("link", name="View saved version")).to_have_count(0)
    expect(
        page.locator('[data-version-header] a', has_text="Back to recipe history")
    ).to_have_count(1)


def test_stage_1b_shared_editor_components_are_role_neutral(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    paths = f"/versions/{editor_site.version_id(5)}?edit=1"
    member = open_authenticated_page(paths, role="member", width=1440, height=900)
    admin = open_authenticated_page(paths, role="admin", width=1440, height=900)
    selectors = [
        "[data-version-header]",
        ".recipe-editor-alerts",
        "[data-draft-live-metrics]",
        "[data-recipe-totals-dialog]",
    ]
    assert [_canonical_recipe_dom(member.locator(selector)) for selector in selectors] == [
        _canonical_recipe_dom(admin.locator(selector)) for selector in selectors
    ]


def test_recipe_ui_keyboard_dialog_characterisation(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    catalogue = open_authenticated_page("/recipes", width=390, height=844)
    create_trigger = catalogue.get_by_role("link", name="New recipe")
    create_trigger.click()
    expect(catalogue).to_have_url(re.compile(r"/recipes/new$"))
    expect(catalogue.locator("[data-recipe-editor-page]")).to_be_visible()
    catalogue.go_back()

    catalogue_item = catalogue.locator(
        '[data-recipe-family-item][data-family-archived="false"]'
    ).first
    catalogue_more = catalogue_item.locator("[data-recipe-actions-toggle]")
    category_trigger = catalogue_item.locator("[data-recipe-category-trigger]")
    catalogue_more.click()
    category_trigger.click()
    category_dialog = catalogue.locator("[data-recipe-category-dialog]")
    expect(category_dialog).to_be_visible()
    selected_category = category_dialog.locator('[role="option"][aria-selected="true"]')
    expect(selected_category).to_be_focused()
    selected_value = selected_category.get_attribute("data-category-value")
    catalogue.keyboard.press("ArrowDown")
    focused_category = category_dialog.locator('[role="option"]:focus')
    expect(focused_category).to_have_count(1)
    assert focused_category.get_attribute("data-category-value") != selected_value
    catalogue.keyboard.press("Escape")
    expect(category_dialog).to_be_hidden()
    expect(catalogue_more).to_be_focused()
    expect(category_dialog.locator("[data-recipe-category-dialog-recipe]")).to_be_empty()

    catalogue_organize_trigger = catalogue_item.locator(
        "[data-recipe-organization-trigger]"
    )
    catalogue_more.click()
    catalogue_organize_trigger.click()
    catalogue_organization_dialog = catalogue.locator(
        "[data-recipe-organization-dialog]"
    )
    expect(catalogue_organization_dialog).to_be_visible()
    expect(
        catalogue_organization_dialog.locator("[data-recipe-organization-tags]")
    ).to_be_focused()
    catalogue.keyboard.press("Escape")
    expect(catalogue_organization_dialog).to_be_hidden()
    expect(catalogue_more).to_be_focused()
    expect(
        catalogue_organization_dialog.locator("[data-recipe-organization-form]")
    ).to_have_attribute("action", "")
    expect(
        catalogue_organization_dialog.locator("[data-recipe-organization-name]")
    ).to_be_empty()

    archive_trigger = catalogue_item.locator("[data-recipe-archive-trigger]")
    catalogue_more.click()
    archive_trigger.click()
    archive_dialog = catalogue.locator("[data-recipe-archive-dialog]")
    expect(archive_dialog).to_be_visible()
    expect(archive_dialog.locator("[data-recipe-archive-close]")).to_be_focused()
    catalogue.keyboard.press("Escape")
    expect(archive_dialog).to_be_hidden()
    expect(catalogue_more).to_be_focused()

    delete_trigger = catalogue_item.locator("[data-recipe-delete-trigger]")
    catalogue_more.click()
    delete_trigger.click()
    delete_dialog = catalogue.locator("[data-recipe-delete-dialog]")
    expect(delete_dialog).to_be_visible()
    expect(delete_dialog.locator("[data-recipe-delete-close]")).to_be_focused()
    catalogue.keyboard.press("Escape")
    expect(delete_dialog).to_be_hidden()
    expect(catalogue_more).to_be_focused()

    history = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_5')}",
        width=390,
        height=844,
    )
    organize_trigger = history.locator("[data-recipe-organization-trigger]")
    organize_trigger.click()
    organization_dialog = history.locator("[data-recipe-organization-dialog]")
    expect(organization_dialog).to_be_visible()
    history.keyboard.press("Escape")
    expect(organization_dialog).to_be_hidden()
    expect(organize_trigger).to_be_focused()

    version_delete_trigger = history.locator(
        "[data-version-delete-trigger]:visible"
    ).first
    version_delete_trigger.click()
    version_delete_dialog = history.locator("[data-version-delete-dialog]")
    expect(version_delete_dialog).to_be_visible()
    expect(
        version_delete_dialog.locator("[data-version-delete-close]")
    ).to_be_focused()
    history.keyboard.press("Escape")
    expect(version_delete_dialog).to_be_hidden()
    expect(version_delete_trigger).to_be_focused()

    read = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}",
        width=390,
        height=844,
    )
    totals_trigger = read.locator("[data-recipe-totals-open]")
    totals_trigger.click()
    totals_dialog = read.locator("[data-recipe-totals-dialog]")
    expect(totals_dialog).to_be_visible()
    read.keyboard.press("Escape")
    expect(totals_dialog).to_be_hidden()
    expect(totals_trigger).to_be_focused()


def test_catalogue_card_refinement_exposes_semantic_identity_and_compact_facts(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page("/recipes?view=all", width=1440, height=900)
    family_id = editor_site.family_id("history_20")
    latest_version_id = editor_site.history_versions(20)[-1]
    latest = _history_version_expectations(editor_site, 20)[latest_version_id]
    title = (
        f"History fixture 20: {LONG_ENGLISH_NAME} / {LONG_RUSSIAN_NAME}"
    )
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    expect(item).to_have_count(1)

    heading = item.locator("h3")
    expect(heading).to_have_count(1)
    heading_id = heading.get_attribute("id")
    assert heading_id
    expect(item).to_have_attribute("aria-labelledby", heading_id)
    history_link = heading.locator(f'a[href="/recipes/{family_id}"]')
    expect(history_link).to_have_count(1)
    assert _visible_text_without_accessibility_copy(history_link) == title
    expect(history_link.locator(".visually-hidden")).to_have_text(
        "— version history"
    )
    expect(
        item.get_by_role(
            "link",
            name=f"{title} — version history",
            exact=True,
        )
    ).to_have_count(1)

    latest_link = item.locator(f'a[href="/versions/{latest_version_id}"]')
    expect(latest_link).to_have_count(1)
    assert _visible_text_without_accessibility_copy(latest_link) == (
        f"Open latest · v{latest['version_number']}"
    )
    expect(
        item.get_by_role(
            "link",
            name=(
                f"Open latest · v{latest['version_number']} for {title}"
            ),
            exact=True,
        )
    ).to_have_count(1)

    expect(item.locator(".recipe-family-status, [data-status-value]")).to_have_count(0)
    search_text = item.get_attribute("data-search-text")
    assert search_text is not None
    assert latest["status"] in search_text

    category = item.locator(".recipe-family-category [data-category-display]")
    expect(category).to_have_count(1)
    expect(category).to_have_text("Soups")
    assert category.evaluate(
        "element => element.closest('a, button, [role=menuitem]') === null"
    )
    expect(item.locator("[data-recipe-category-trigger]:visible")).to_have_count(0)
    expect(item.locator("[data-recipe-organization-display]")).to_have_count(0)
    expect(item).to_have_attribute("data-tags", "versions-20|||weeknight")
    planning_labels = item.get_attribute("data-planning-labels")
    assert planning_labels is not None
    assert set(planning_labels.split("|||")) == {"dinner", "batch cook"}

    expect(item.locator(".recipe-family-weight")).to_have_count(0)
    nutrition = item.locator(".recipe-family-macros")
    expect(nutrition.locator(".recipe-family-macros-label")).to_have_count(0)
    expect(nutrition.locator(".recipe-summary-metrics")).to_have_attribute(
        "aria-label", "Nutrition per 100 g"
    )
    version_count_classes = (
        item.locator("[data-recipe-version-count]").get_attribute("class") or ""
    ).split()
    category_classes = (
        item.locator(".recipe-family-category .recipe-category-badge").get_attribute(
            "class"
        )
        or ""
    ).split()
    assert "badge" not in version_count_classes
    assert "badge" not in category_classes
    assert nutrition.locator("dt").all_text_contents() == [
        label for label, _value in latest["metrics"][1:]
    ]
    assert nutrition.locator("dd").all_text_contents() == [
        value for _label, value in latest["metrics"][1:]
    ]


def test_catalogue_recipe_cover_rendering_dialog_and_role_contracts(
    browser: Browser,
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    family_id = editor_site.family_id("history_20")
    title = f"History fixture 20: {LONG_ENGLISH_NAME} / {LONG_RUSSIAN_NAME}"
    generator_call_count = len(editor_site.recipe_image_generator.calls)
    member = open_authenticated_page(
        "/recipes?view=all", role="member", width=1024, height=900
    )
    assert len(editor_site.recipe_image_generator.calls) == generator_call_count
    item = member.locator("[data-recipe-family-item]").filter(
        has=member.locator(f'a[href="/recipes/{family_id}"]')
    )
    cover = item.locator("[data-recipe-family-cover]")
    image = cover.locator("[data-recipe-cover-image]")
    expect(image).to_have_attribute("alt", f"Photo of {title}")
    expect(image).to_have_attribute("loading", "lazy")
    expect(image).to_have_attribute("width", "1200")
    expect(image).to_have_attribute("height", "675")
    expect(cover.locator(".recipe-family-cover-version")).to_have_text("v20")
    image_url = image.get_attribute("src")
    assert image_url and image_url.startswith(f"/recipes/{family_id}/cover?v=")
    item.scroll_into_view_if_needed()
    expect(image).to_have_js_property("complete", True)
    assert image.evaluate("element => element.naturalWidth") == 1200

    response = member.context.request.get(image_url, max_redirects=0)
    assert response.status == 200
    assert response.headers["content-type"].startswith("image/webp")
    assert response.headers["cache-control"] == "private, max-age=31536000, immutable"

    anonymous_context = browser.new_context(base_url=editor_site.base_url)
    try:
        anonymous = anonymous_context.request.get(image_url, max_redirects=0)
        assert anonymous.status == 303
        assert anonymous.headers["location"].startswith("/login?")
    finally:
        anonymous_context.close()

    toggle = item.locator("[data-recipe-actions-toggle]")
    toggle.click()
    image_trigger = item.locator("[data-recipe-image-trigger]")
    expect(image_trigger).to_have_text(re.compile(r"Change image"))
    image_trigger.click()
    dialog = member.locator("[data-recipe-image-dialog]")
    expect(dialog).to_be_visible()
    expect(dialog.locator("[data-recipe-image-name]")).to_have_text(title)
    expect(dialog.locator("[data-recipe-image-source]")).to_have_text("Uploaded")
    upload_form = dialog.locator("[data-recipe-image-upload-form]")
    generate_form = dialog.locator("[data-recipe-image-generate-form]")
    _assert_native_post_form(upload_form, f"/recipes/{family_id}/cover/upload")
    _assert_native_post_form(generate_form, f"/recipes/{family_id}/cover/generate")
    assert [name for name, _value in _ordered_form_entries(generate_form)] == [
        "csrf_token"
    ]
    assert upload_form.get_attribute("enctype") == "multipart/form-data"
    expect(dialog.locator("[data-recipe-image-generate-label]")).to_have_text(
        "Rerun Gemini"
    )
    member.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(toggle).to_be_focused()

    archived_id = editor_site.family_id("history_5")
    archived = member.locator("[data-recipe-family-item]").filter(
        has=member.locator(f'a[href="/recipes/{archived_id}"]')
    )
    expect(archived.locator("[data-recipe-cover-image]")).to_have_count(0)
    expect(archived.locator(".recipe-family-cover-placeholder")).to_have_attribute(
        "aria-label", re.compile("^No image for ")
    )

    readonly = open_authenticated_page(
        "/recipes?view=all", role="readonly", width=1024, height=900
    )
    expect(readonly.locator("[data-recipe-image-trigger]")).to_have_count(0)
    expect(readonly.locator("[data-recipe-image-dialog]")).to_have_count(0)
    readonly_image = readonly.locator(
        f'[data-recipe-family-item]:has(a[href="/recipes/{family_id}"]) '
        "[data-recipe-cover-image]"
    )
    expect(readonly_image).to_have_count(1)
    csrf = readonly.locator('meta[name="csrf-token"]').get_attribute("content")
    assert csrf
    forbidden = readonly.context.request.post(
        f"/recipes/{family_id}/cover/generate?view=all",
        form={"csrf_token": csrf},
        max_redirects=0,
    )
    assert forbidden.status == 403


def test_catalogue_recipe_cover_generate_rerun_and_upload_are_immediate_native_actions(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    title = "Disposable recipe cover actions"

    async def create_family() -> str:
        async with editor_site.session_factory() as session:
            member = await session.scalar(select(User).where(User.username == "member"))
            food = await session.scalar(select(FoodItem).where(FoodItem.is_archived.is_(False)))
            assert member is not None and food is not None
            version = await RecipeService().create_family_with_draft_version(
                session,
                title=title,
                final_weight_g=Decimal("300"),
                ingredients=[
                    RecipeIngredientInput(
                        food_item_id=food.id,
                        raw_text=food.canonical_name,
                        mass_g=Decimal("300"),
                    )
                ],
                comment="Cover action test.",
                created_by=member.id,
                category="Soups",
            )
            version = await RecipeService().confirm_version(session, version.id)
            await session.commit()
            return str(version.recipe_family_id)

    async def cover_state(family_id: str) -> tuple[str | None, str | None]:
        async with editor_site.session_factory() as session:
            family = await session.get(RecipeFamily, UUID(family_id))
            assert family is not None
            return family.cover_image_path, family.cover_image_source

    async def remove_family(family_id: str) -> None:
        async with editor_site.session_factory() as session:
            family = await session.get(RecipeFamily, UUID(family_id))
            if family is None:
                return
            path = family.cover_image_path
            await session.delete(family)
            await session.commit()
        await editor_site.recipe_cover_service.discard(path)

    family_id = _run_async(create_family())
    initial_call_count = len(editor_site.recipe_image_generator.calls)
    try:
        page = open_authenticated_page(
            "/recipes?view=all", role="member", width=390, height=844
        )
        item = page.locator("[data-recipe-family-item]").filter(
            has=page.locator(f'a[href="/recipes/{family_id}"]')
        )
        item.locator("[data-recipe-actions-toggle]").click()
        item.locator("[data-recipe-image-trigger]").click()
        dialog = page.locator("[data-recipe-image-dialog]")
        dialog_box = dialog.bounding_box()
        assert dialog_box is not None
        assert dialog_box["x"] >= 0
        assert dialog_box["x"] + dialog_box["width"] <= 390
        assert dialog.evaluate(
            "element => element.scrollWidth <= element.clientWidth + 1"
        )
        preview_box = dialog.locator(
            "[data-recipe-image-current]"
        ).bounding_box()
        options_box = dialog.locator(
            ".recipe-image-dialog-options"
        ).bounding_box()
        dialog_layout = dialog.locator(".recipe-image-dialog-body").evaluate(
            """
            element => ({
              rowGap: getComputedStyle(element).rowGap,
              gridRows: getComputedStyle(element).gridTemplateRows,
              scrollTop: element.scrollTop,
              clientHeight: element.clientHeight,
              scrollHeight: element.scrollHeight,
            })
            """
        )
        assert preview_box is not None and options_box is not None
        assert options_box["y"] >= preview_box["y"] + preview_box["height"] + 8, (
            dialog_layout,
            preview_box,
            options_box,
        )
        generate_form = dialog.locator("[data-recipe-image-generate-form]")
        generate = dialog.locator("[data-recipe-image-generate-submit]")
        expect(generate).to_be_enabled()
        expect(dialog.locator("[data-recipe-image-generate-label]")).to_have_text(
            "Generate with Gemini"
        )
        generate_form.evaluate(
            """
            form => {
              let dispatchingDuplicate = false;
              sessionStorage.removeItem('__recipeImageSubmissionCapture');
              form.addEventListener('submit', event => {
                if (dispatchingDuplicate) return;
                dispatchingDuplicate = true;
                const duplicate = new SubmitEvent('submit', {
                  bubbles: true,
                  cancelable: true,
                  submitter: event.submitter,
                });
                form.dispatchEvent(duplicate);
                dispatchingDuplicate = false;
                const dialog = form.closest('dialog');
                sessionStorage.setItem('__recipeImageSubmissionCapture', JSON.stringify({
                  duplicatePrevented: duplicate.defaultPrevented,
                  pending: form.getAttribute('data-submit-pending'),
                  busy: form.getAttribute('aria-busy'),
                  submitterDisabled: event.submitter.disabled,
                  allSubmittersDisabled: Array.from(
                    dialog.querySelectorAll('button[type=submit]')
                  ).every(button => button.disabled),
                  status: dialog.querySelector('[data-recipe-image-status]').textContent.trim(),
                }));
              });
            }
            """
        )
        with page.expect_request(
            lambda request: request.method == "POST"
            and urlsplit(request.url).path == f"/recipes/{family_id}/cover/generate"
        ) as generated_request:
            generate.click()
        request = generated_request.value
        assert [name for name, _value in parse_qsl(request.post_data or "")] == [
            "csrf_token"
        ]
        page.wait_for_url(re.compile(r"/recipes\?.*cover_saved=generated"))
        assert page.evaluate(
            "JSON.parse(sessionStorage.getItem('__recipeImageSubmissionCapture'))"
        ) == {
            "duplicatePrevented": True,
            "pending": "true",
            "busy": "true",
            "submitterDisabled": True,
            "allSubmittersDisabled": True,
            "status": "Gemini is generating and saving the image...",
        }
        expect(page.locator("[data-recipe-cover-notice]")).to_have_text(
            "Recipe image generated."
        )
        first_path, first_source = _run_async(cover_state(family_id))
        assert first_path and first_source == RecipeCoverSource.GEMINI.value
        assert editor_site.recipe_cover_service.resolve_path(first_path).is_file()
        assert len(editor_site.recipe_image_generator.calls) == initial_call_count + 1

        item = page.locator("[data-recipe-family-item]").filter(
            has=page.locator(f'a[href="/recipes/{family_id}"]')
        )
        expect(item.locator("[data-recipe-actions-toggle]")).to_be_focused()
        item.locator("[data-recipe-actions-toggle]").click()
        item.locator("[data-recipe-image-trigger]").click()
        expect(page.locator("[data-recipe-image-generate-label]")).to_have_text(
            "Rerun Gemini"
        )
        page.locator("[data-recipe-image-generate-submit]").click()
        page.wait_for_url(re.compile(r"/recipes\?.*cover_saved=generated"))
        second_path, second_source = _run_async(cover_state(family_id))
        assert second_path and second_source == RecipeCoverSource.GEMINI.value
        assert second_path != first_path
        assert not editor_site.recipe_cover_service.resolve_path(first_path).exists()
        assert len(editor_site.recipe_image_generator.calls) == initial_call_count + 2

        item = page.locator("[data-recipe-family-item]").filter(
            has=page.locator(f'a[href="/recipes/{family_id}"]')
        )
        item.locator("[data-recipe-actions-toggle]").click()
        item.locator("[data-recipe-image-trigger]").click()
        upload_input = page.locator("[data-recipe-image-file]")
        upload_input.set_input_files(
            {
                "name": "replacement.png",
                "mimeType": "image/png",
                "buffer": _test_recipe_cover_bytes(20),
            }
        )
        expect(page.locator("[data-recipe-image-source]")).to_have_text(
            "Ready to upload"
        )
        with page.expect_request(
            lambda request: request.method == "POST"
            and urlsplit(request.url).path == f"/recipes/{family_id}/cover/upload"
        ):
            page.locator("[data-recipe-image-upload-submit]").click()
        page.wait_for_url(re.compile(r"/recipes\?.*cover_saved=uploaded"))
        uploaded_path, uploaded_source = _run_async(cover_state(family_id))
        assert uploaded_path and uploaded_source == RecipeCoverSource.UPLOAD.value
        assert uploaded_path != second_path
        assert not editor_site.recipe_cover_service.resolve_path(second_path).exists()
        expect(page.locator("[data-recipe-cover-notice]")).to_have_text(
            "Recipe image uploaded."
        )
        uploaded_item = page.locator("[data-recipe-family-item]").filter(
            has=page.locator(f'a[href="/recipes/{family_id}"]')
        )
        expect(uploaded_item.locator("[data-recipe-cover-image]")).to_have_count(1)
        _assert_no_document_overflow(page)
    finally:
        _run_async(remove_family(family_id))


@pytest.mark.parametrize("role", ["member", "admin", "readonly"])
def test_catalogue_card_refinement_handles_a_family_without_versions(
    open_authenticated_page,
    editor_site: EditorSite,
    role: str,
) -> None:
    title = "Catalogue family without versions"

    async def create_family() -> str:
        async with editor_site.session_factory() as session:
            member = await session.scalar(
                select(User).where(User.username == "member")
            )
            assert member is not None
            family = RecipeFamily(
                title=title,
                category="Other",
                created_by=member.id,
                is_archived=False,
            )
            session.add(family)
            await session.flush()
            family_id = str(family.id)
            await session.commit()
            return family_id

    async def remove_family(family_id: str) -> None:
        async with editor_site.session_factory() as session:
            family = await session.get(RecipeFamily, UUID(family_id))
            if family is not None:
                await session.delete(family)
                await session.commit()

    family_id = _run_async(create_family())
    try:
        page = open_authenticated_page(
            "/recipes?view=all", role=role, width=390, height=844
        )
        item = page.locator("[data-recipe-family-item]").filter(
            has=page.locator(f'a[href="/recipes/{family_id}"]')
        )
        expect(item).to_have_count(1)
        heading = item.locator("h3")
        expect(heading).to_have_count(1)
        expect(item).to_have_attribute(
            "aria-labelledby", heading.get_attribute("id")
        )
        history_link = heading.locator(f'a[href="/recipes/{family_id}"]')
        assert _visible_text_without_accessibility_copy(history_link) == title
        expect(item.locator('a[href^="/versions/"]')).to_have_count(0)
        expect(item.get_by_text("No saved version", exact=True)).to_have_count(1)
        expect(item.locator("[data-status-value]")).to_have_count(0)
        expect(item.locator("[data-recipe-version-count]")).to_have_text(
            "0 versions"
        )
        expect(item.locator(".recipe-family-category [data-category-display]")).to_have_text(
            "Other"
        )
        assert item.locator(
            ".recipe-family-nutrition dt"
        ).all_text_contents() == ["kcal", "Protein", "Fat", "Carbs"]
        assert item.locator(
            ".recipe-family-nutrition dd"
        ).all_text_contents() == ["—", "—", "—", "—"]
        expect(item.locator(".recipe-family-weight")).to_have_count(0)
        toggle = item.locator("[data-recipe-actions-toggle]")
        if role == "readonly":
            expect(toggle).to_have_count(0)
            expect(item.locator("[data-recipe-actions-menu]")).to_have_count(0)
        else:
            expect(toggle).to_have_attribute(
                "aria-label", f"More actions for {title}"
            )
            assert _recipe_menu_action_order(
                item.locator("[data-recipe-actions-menu]")
            ) == ["image", "category", "organization", "archive", "delete"]
        _assert_no_document_overflow(page)
    finally:
        _run_async(remove_family(family_id))


@pytest.mark.parametrize("role", ["readonly", "member", "admin"])
def test_catalogue_card_refinement_more_menu_role_boundary_order_and_closed_tabs(
    open_authenticated_page,
    editor_site: EditorSite,
    role: str,
) -> None:
    page = open_authenticated_page(
        "/recipes?view=all", role=role, width=1440, height=900
    )
    root = page.locator("[data-recipe-catalogue]")
    items = root.locator("[data-recipe-family-item]")
    family_count = items.count()
    assert family_count > 20
    can_mutate = role in {"member", "admin"}

    expect(root.locator("[data-recipe-actions-toggle]")).to_have_count(
        family_count if can_mutate else 0
    )
    expect(root.locator("[data-recipe-actions-menu]")).to_have_count(
        family_count if can_mutate else 0
    )
    if not can_mutate:
        for selector in (
            "[data-recipe-category-trigger]",
            "[data-recipe-organization-trigger]",
            "[data-recipe-copy-trigger]",
            "[data-recipe-archive-trigger]",
            "[data-recipe-restore-form]",
            "[data-recipe-delete-trigger]",
        ):
            expect(root.locator(selector)).to_have_count(0)
        expect(root.locator(".recipe-family-category [data-category-display]")).to_have_count(
            family_count
        )
        return

    for family_key, is_archived, expected_order in (
        (
            "history_20",
            False,
            ["image", "category", "organization", "copy", "archive", "delete"],
        ),
        (
            "history_5",
            True,
            ["image", "category", "organization", "copy", "restore", "delete"],
        ),
    ):
        family_id = editor_site.family_id(family_key)
        item = items.filter(
            has=page.locator(f'a[href="/recipes/{family_id}"]')
        )
        expect(item).to_have_count(1)
        title = _visible_text_without_accessibility_copy(
            item.locator(f'a[href="/recipes/{family_id}"]')
        )
        toggle = item.locator("[data-recipe-actions-toggle]")
        menu = item.locator("[data-recipe-actions-menu]")
        expect(toggle).to_have_count(1)
        assert _visible_text_without_accessibility_copy(toggle) == "More"
        expect(toggle).to_have_attribute("aria-label", f"More actions for {title}")
        expect(toggle).to_have_attribute("aria-haspopup", "menu")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(menu).to_have_attribute("role", "menu")
        expect(menu).to_be_hidden()
        menu_id = menu.get_attribute("id")
        assert menu_id
        expect(toggle).to_have_attribute("aria-controls", menu_id)
        assert _recipe_menu_action_order(menu) == expected_order
        expect(menu.locator('[role="menuitem"]')).to_have_count(6)
        assert _tabbable_descendant_count(menu) == 0

        action_controls = item.locator(
            "[data-recipe-category-trigger], "
            "[data-recipe-organization-trigger], "
            "[data-recipe-copy-trigger], "
            "[data-recipe-archive-trigger], "
            "[data-recipe-restore-form] [role=menuitem], "
            "[data-recipe-delete-trigger]"
        )
        expect(action_controls).to_have_count(5)
        assert action_controls.evaluate_all(
            "controls => controls.every(control => Boolean(control.closest('[data-recipe-actions-menu]')))"
        )
        expect(item.locator("[data-recipe-archive-trigger]")).to_have_count(
            0 if is_archived else 1
        )
        expect(item.locator("[data-recipe-restore-form]")).to_have_count(
            1 if is_archived else 0
        )


def test_catalogue_card_refinement_more_menu_pointer_and_keyboard_lifecycle(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page("/recipes?view=all", width=390, height=844)
    family_id = editor_site.family_id("history_20")
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    toggle = item.locator("[data-recipe-actions-toggle]")
    menu = item.locator("[data-recipe-actions-menu]")
    first_item = menu.locator('[role="menuitem"]').first
    search = page.locator("[data-catalog-search]")

    toggle.click()
    expect(menu).to_be_visible()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    search.click()
    expect(menu).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    assert _tabbable_descendant_count(menu) == 0

    toggle.focus()
    toggle.press("Enter")
    expect(menu).to_be_visible()
    page.keyboard.press("ArrowDown")
    expect(first_item).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(toggle).to_be_focused()

    toggle.press("Space")
    expect(menu).to_be_visible()
    page.keyboard.press("ArrowDown")
    expect(first_item).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(toggle).to_be_focused()
    assert _tabbable_descendant_count(menu) == 0


@pytest.mark.parametrize("width", EDITOR_VIEWPORTS)
@pytest.mark.parametrize("role", ["member", "readonly"])
def test_catalogue_copy_confirmation_and_cancel(
    open_authenticated_page, editor_site: EditorSite, width: int, role: str
) -> None:
    family_id = editor_site.family_id("history_20")
    endpoint = f"/recipes/{family_id}/copy"
    page = open_authenticated_page("/recipes", role=role, width=width)
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    trigger = item.get_by_role("menuitem", name="Copy Recipe", include_hidden=True)
    dialog = page.get_by_role("dialog", name="Copy recipe?")
    if role == "readonly":
        expect(trigger).to_have_count(0)
        csrf_token = page.locator('meta[name="csrf-token"]').get_attribute("content")
        assert csrf_token
        assert page.request.post(
            endpoint, form={"csrf_token": csrf_token}, max_redirects=0
        ).status == 403
        _assert_no_document_overflow(page)
        return

    posts = []
    def record_copy_request(request):
        if request.method == "POST" and request.url.endswith(endpoint):
            posts.append(request)

    page.on("request", record_copy_request)
    toggle = item.locator("[data-recipe-actions-toggle]")
    toggle.press("Enter")
    expect(trigger).to_be_visible()
    trigger.press("Enter")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Copy of History fixture 20")
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    form = dialog.locator("form")
    _assert_native_post_form(form, endpoint)
    csrf_token = _ordered_form_entries(form)[0][1]
    assert page.request.post(endpoint, max_redirects=0).status == 403
    _assert_no_document_overflow(page)
    assert dialog.evaluate("element => element.scrollWidth <= element.clientWidth")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(toggle).to_be_focused()
    assert not posts
    assert page.request.post(
        f"/recipes/{UUID(int=1)}/copy", form={"csrf_token": csrf_token}, max_redirects=0
    ).status == 404


def test_catalogue_confirming_copy_opens_new_v1(open_authenticated_page, editor_site: EditorSite):
    family_id = editor_site.family_id("history_20")
    latest_id = editor_site.history_versions(20)[-1]
    page = open_authenticated_page("/recipes", width=390)
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    item.locator("[data-recipe-actions-toggle]").click()
    item.get_by_role("menuitem", name="Copy Recipe").click()
    page.get_by_role("button", name="Create copy").click()
    page.wait_for_url("**/versions/*")
    copied_id = urlsplit(page.url).path.rsplit("/", 1)[-1]
    assert copied_id != latest_id
    copied_family_id = None
    try:
        copied_family_url = page.get_by_role("link", name="Back to other versions").get_attribute("href")
        assert copied_family_url
        copied_family_id = copied_family_url.rsplit("/", 1)[-1]
        assert copied_family_id != family_id
        expect(page.get_by_role("heading", level=1)).to_contain_text("Copy of History fixture 20")
        expect(page.get_by_role("heading", level=1)).to_contain_text("v1")
        expect(page.locator("[data-recipe-instructions]")).to_have_text(
            "Revision 20: roast gently, then mix."
        )
        page.goto("/recipes")
        copy_item = page.locator("[data-recipe-family-item]").filter(
            has=page.locator(f'a[href="{copied_family_url}"]')
        )
        expect(copy_item.locator("[data-recipe-version-count]")).to_have_text("1 version")
        expect(copy_item.locator("[data-recipe-cover-image]")).to_have_count(0)
        expect(item.locator("[data-recipe-version-count]")).to_have_text("20 versions")
        expect(item.locator("[data-recipe-cover-image]")).to_have_count(1)
    finally:
        if copied_family_id and copied_family_id != family_id:
            _remove_disposable_history_family(editor_site, copied_family_id)


def test_catalogue_card_refinement_dialog_focus_and_native_action_contracts(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page("/recipes?view=all", width=390, height=844)
    family_id = editor_site.family_id("history_20")
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    toggle = item.locator("[data-recipe-actions-toggle]")
    menu = item.locator("[data-recipe-actions-menu]")

    toggle.click()
    item.locator("[data-recipe-category-trigger]").click()
    category_dialog = page.locator("[data-recipe-category-dialog]")
    category_form = category_dialog.locator("[data-recipe-category-form]")
    expect(category_dialog).to_be_visible()
    expect(menu).to_be_hidden()
    _assert_native_post_form(category_form, f"/recipes/{family_id}/category")
    category_entries = _ordered_form_entries(category_form)
    assert [name for name, _value in category_entries] == ["csrf_token", "category"]
    assert category_entries[1] == ["category", "Soups"]
    page.keyboard.press("Escape")
    expect(category_dialog).to_be_hidden()
    expect(toggle).to_be_focused()

    toggle.click()
    item.locator("[data-recipe-organization-trigger]").click()
    organization_dialog = page.locator("[data-recipe-organization-dialog]")
    organization_form = organization_dialog.locator(
        "[data-recipe-organization-form]"
    )
    expect(organization_dialog).to_be_visible()
    expect(menu).to_be_hidden()
    _assert_native_post_form(
        organization_form, f"/recipes/{family_id}/organization"
    )
    organization_entries = _ordered_form_entries(organization_form)
    assert [name for name, _value in organization_entries] == [
        "csrf_token",
        "tags",
        "planning_labels",
        "planning_labels",
    ]
    assert organization_entries[1:] == [
        ["tags", "versions-20, weeknight"],
        ["planning_labels", "Dinner"],
        ["planning_labels", "Batch cook"],
    ]
    page.keyboard.press("Escape")
    expect(organization_dialog).to_be_hidden()
    expect(toggle).to_be_focused()

    for action in ("copy", "archive", "delete"):
        toggle.click()
        item.locator(f"[data-recipe-{action}-trigger]").click()
        dialog = page.locator(f"[data-recipe-{action}-dialog]")
        form = dialog.locator(f"[data-recipe-{action}-form]")
        expect(dialog).to_be_visible()
        expect(menu).to_be_hidden()
        _assert_native_post_form(form, f"/recipes/{family_id}/{action}")
        assert [name for name, _value in _ordered_form_entries(form)] == [
            "csrf_token"
        ]
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(toggle).to_be_focused()

    archived_family_id = editor_site.family_id("history_5")
    archived_item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{archived_family_id}"]')
    )
    restore_form = archived_item.locator("[data-recipe-restore-form]")
    _assert_native_post_form(
        restore_form, f"/recipes/{archived_family_id}/restore"
    )
    assert [name for name, _value in _ordered_form_entries(restore_form)] == [
        "csrf_token"
    ]

    toggle.click()
    item.locator("[data-recipe-category-trigger]").click()
    expect(category_dialog).to_be_visible()
    item.evaluate(
        "element => { element.hidden = true; element.style.display = 'none'; }"
    )
    page.keyboard.press("Escape")
    expect(category_dialog).to_be_hidden()
    expect(page.locator("[data-catalog-search]")).to_be_focused()


def test_catalogue_card_refinement_direct_restore_posts_once_with_pending_state(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    title = "Disposable archived catalogue restore"

    async def create_family() -> str:
        async with editor_site.session_factory() as session:
            member = await session.scalar(
                select(User).where(User.username == "member")
            )
            assert member is not None
            family = RecipeFamily(
                title=title,
                category="Other",
                created_by=member.id,
                is_archived=True,
            )
            session.add(family)
            await session.flush()
            family_id = str(family.id)
            await session.commit()
            return family_id

    async def family_archived(family_id: str) -> bool | None:
        async with editor_site.session_factory() as session:
            family = await session.get(RecipeFamily, UUID(family_id))
            return family.is_archived if family is not None else None

    async def remove_family(family_id: str) -> None:
        async with editor_site.session_factory() as session:
            family = await session.get(RecipeFamily, UUID(family_id))
            if family is not None:
                await session.delete(family)
                await session.commit()

    family_id = _run_async(create_family())
    try:
        page = open_authenticated_page(
            "/recipes?view=archived", width=390, height=844
        )
        item = page.locator("[data-recipe-family-item]").filter(
            has=page.locator(f'a[href="/recipes/{family_id}"]')
        )
        toggle = item.locator("[data-recipe-actions-toggle]")
        toggle.click()
        restore_form = item.locator("[data-recipe-restore-form]")
        restore_submitter = restore_form.locator('button[type="submit"]')
        _assert_native_post_form(restore_form, f"/recipes/{family_id}/restore")
        assert [name for name, _value in _ordered_form_entries(restore_form)] == [
            "csrf_token"
        ]

        restore_form.evaluate(
            """
            form => {
              let dispatchingDuplicate = false;
              sessionStorage.removeItem('__restoreSubmissionCapture');
              form.addEventListener('submit', event => {
                if (dispatchingDuplicate) return;
                const submitter = event.submitter;
                const payload = Array.from(new FormData(form).entries());
                dispatchingDuplicate = true;
                const duplicate = new SubmitEvent('submit', {
                  bubbles: true,
                  cancelable: true,
                  submitter,
                });
                form.dispatchEvent(duplicate);
                dispatchingDuplicate = false;
                sessionStorage.setItem('__restoreSubmissionCapture', JSON.stringify({
                  payload,
                  duplicatePrevented: duplicate.defaultPrevented,
                  pending: form.getAttribute('data-submit-pending'),
                  busy: form.getAttribute('aria-busy'),
                  disabled: submitter.disabled,
                  submitterBusy: submitter.getAttribute('aria-busy'),
                  status: form.querySelector('[data-submit-status]')?.textContent.trim(),
                }));
              });
            }
            """
        )

        with page.expect_request(
            lambda request: request.method == "POST"
            and urlsplit(request.url).path == f"/recipes/{family_id}/restore"
        ) as request_info:
            restore_submitter.click()
        request = request_info.value
        posted_entries = parse_qsl(request.post_data or "", keep_blank_values=True)
        assert [name for name, _value in posted_entries] == ["csrf_token"]
        assert posted_entries[0][1]
        assert page.evaluate(
            "JSON.parse(sessionStorage.getItem('__restoreSubmissionCapture'))"
        ) == {
            "payload": [["csrf_token", posted_entries[0][1]]],
            "duplicatePrevented": True,
            "pending": "true",
            "busy": "true",
            "disabled": True,
            "submitterBusy": "true",
            "status": "Restoring recipe...",
        }
        page.wait_for_url("**/recipes")
        restored_item = page.locator("[data-recipe-family-item]").filter(
            has=page.locator(f'a[href="/recipes/{family_id}"]')
        )
        expect(restored_item).to_have_attribute("data-family-archived", "false")
        assert _run_async(family_archived(family_id)) is False
    finally:
        _run_async(remove_family(family_id))


@pytest.mark.parametrize(
    ("width", "expected_grid_columns", "expected_macro_columns", "max_card_height"),
    [
        (320, 1, 4, 550),
        (390, 1, 4, 416),
        (430, 1, 4, 430),
        (768, 2, 4, 450),
        (1024, 2, 4, 410),
        (1199, 2, 4, 410),
        (1200, 3, 4, 450),
        (1440, 3, 4, 380),
    ],
)
def test_catalogue_card_refinement_metrics_targets_and_overflow_at_all_widths(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
    expected_grid_columns: int,
    expected_macro_columns: int,
    max_card_height: int,
) -> None:
    page = open_authenticated_page(
        "/recipes?view=all", width=width, height=900 if width >= 768 else 844
    )
    family_id = editor_site.family_id("history_20")
    latest_version_id = editor_site.history_versions(20)[-1]
    latest = _history_version_expectations(editor_site, 20)[latest_version_id]
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    expect(item).to_be_visible()
    expect(item).to_contain_text(LONG_ENGLISH_NAME)
    expect(item).to_contain_text(LONG_RUSSIAN_NAME)
    assert item.locator(".recipe-family-nutrition dt").all_text_contents() == [
        label for label, _value in latest["metrics"][1:]
    ]
    assert item.locator(".recipe-family-nutrition dd").all_text_contents() == [
        value for _label, value in latest["metrics"][1:]
    ]
    expect(item.locator(".recipe-family-weight")).to_have_count(0)
    expect(item.locator(".recipe-family-macros-label")).to_have_count(0)
    expect(item.locator(".recipe-summary-metrics-compact")).to_have_attribute(
        "aria-label", "Nutrition per 100 g"
    )
    card_box = item.bounding_box()
    assert card_box is not None
    assert card_box["height"] <= max_card_height, {
        "width": width,
        "height": card_box["height"],
        "budget": max_card_height,
    }
    macro_column_count = item.locator(".recipe-summary-metrics-compact").evaluate(
        r"""
        element => getComputedStyle(element).gridTemplateColumns
          .trim().split(/\s+/).filter(Boolean).length
        """
    )
    assert macro_column_count == expected_macro_columns

    layout = item.evaluate(
        r"""
        element => ({
          display: getComputedStyle(element).display,
          fits: element.scrollWidth <= element.clientWidth + 1,
        })
        """
    )
    assert layout["display"] == "block", layout
    assert layout["fits"], layout
    expect(page.locator(".recipe-family-ledger-head")).to_have_count(0)
    family_list = page.locator("[data-recipe-family-list]")
    grid_columns = family_list.evaluate(
        r"""
        element => getComputedStyle(element).gridTemplateColumns
          .trim().split(/\s+/).filter(Boolean).length
        """
    )
    assert grid_columns == expected_grid_columns
    body_layout = item.locator(".recipe-family-card-body").evaluate(
        """
        element => ({
          display: getComputedStyle(element).display,
          templateAreas: getComputedStyle(element).gridTemplateAreas,
        })
        """
    )
    assert body_layout["display"] == "grid"
    assert '"identity actions"' in body_layout["templateAreas"]
    assert "nutrition" in body_layout["templateAreas"]
    cover_box = item.locator("[data-recipe-family-cover]").bounding_box()
    assert cover_box is not None
    assert cover_box["width"] == pytest.approx(card_box["width"] - 2, abs=1)
    expected_cover_ratio = 16 / 5
    assert cover_box["width"] / cover_box["height"] == pytest.approx(
        expected_cover_ratio, abs=0.05
    )

    title_styles = item.locator(".recipe-family-link").evaluate(
        """
        element => {
          const style = getComputedStyle(element);
          return [style.whiteSpace, style.textOverflow, style.overflowX];
        }
        """
    )
    assert title_styles[0] != "nowrap"
    assert title_styles[1] != "ellipsis"
    assert title_styles[2] != "hidden"

    toggle = item.locator("[data-recipe-actions-toggle]")
    toggle.click()
    menu = item.locator("[data-recipe-actions-menu]")
    expect(menu).to_be_visible()
    visible_targets = item.locator("a:visible, button:visible")
    assert visible_targets.count() >= 8
    for index in range(visible_targets.count()):
        target = visible_targets.nth(index)
        box = target.bounding_box()
        assert box is not None
        assert box["width"] >= 44, target.evaluate("element => element.outerHTML")
        assert box["height"] >= 44, target.evaluate("element => element.outerHTML")
        assert box["x"] >= -0.5
        assert box["x"] + box["width"] <= width + 0.5

    _assert_no_document_overflow(page)
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(toggle).to_be_focused()
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)


def test_catalogue_editable_mobile_390_matches_image_card_geometry(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page("/recipes?view=all", width=390, height=844)
    family_id = editor_site.family_id("history_20")
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    expect(item).to_be_visible()

    geometry = item.evaluate(
        """
        item => {
          const boxFor = element => {
            const box = element.getBoundingClientRect();
            return {
              left: box.left, top: box.top, right: box.right, bottom: box.bottom,
              width: box.width, height: box.height,
            };
          };
          const rect = selector => boxFor(item.querySelector(selector));
          const itemStyle = getComputedStyle(item);
          const body = item.querySelector('.recipe-family-card-body');
          const bodyStyle = getComputedStyle(body);
          const titleStyle = getComputedStyle(item.querySelector('.recipe-family-link'));
          return {
            item: boxFor(item),
            cover: rect('[data-recipe-family-cover]'),
            body: rect('.recipe-family-card-body'),
            identity: rect('.recipe-family-identity'),
            toggle: rect('[data-recipe-actions-toggle]'),
            context: rect('.recipe-family-context'),
            saved: rect('.recipe-family-saved'),
            nutrition: rect('.recipe-family-nutrition'),
            itemPadding: [
              itemStyle.paddingTop, itemStyle.paddingRight,
              itemStyle.paddingBottom, itemStyle.paddingLeft,
            ],
            bodyPadding: [
              bodyStyle.paddingTop, bodyStyle.paddingRight,
              bodyStyle.paddingBottom, bodyStyle.paddingLeft,
            ],
            bodyRowGap: bodyStyle.rowGap,
            titleFontSize: titleStyle.fontSize,
            titleFontWeight: titleStyle.fontWeight,
            bodyAreas: bodyStyle.gridTemplateAreas,
          };
        }
        """
    )

    assert geometry["itemPadding"] == ["0px", "0px", "0px", "0px"]
    assert geometry["bodyPadding"] == ["12px", "12px", "12px", "12px"]
    assert geometry["bodyRowGap"] == "4px"
    assert geometry["cover"]["top"] == pytest.approx(
        geometry["item"]["top"] + 1, abs=1
    )
    assert geometry["cover"]["width"] == pytest.approx(
        geometry["item"]["width"] - 2, abs=1
    )
    assert geometry["cover"]["width"] / geometry["cover"]["height"] == pytest.approx(
        16 / 5, abs=0.05
    )
    assert geometry["body"]["top"] == pytest.approx(geometry["cover"]["bottom"], abs=1)
    assert geometry["titleFontSize"] == "15px"
    assert geometry["titleFontWeight"] == "700"
    assert geometry["toggle"]["width"] == pytest.approx(44, abs=1)
    assert geometry["toggle"]["height"] >= 44
    assert '"identity actions"' in geometry["bodyAreas"]
    assert geometry["context"]["top"] >= geometry["identity"]["bottom"] + 3
    assert geometry["saved"]["top"] >= geometry["context"]["bottom"] + 3
    assert geometry["nutrition"]["top"] >= geometry["saved"]["bottom"] + 3
    item.scroll_into_view_if_needed()
    expect(item.locator("[data-recipe-cover-image]")).to_have_js_property(
        "complete", True
    )
    assert item.locator("[data-recipe-cover-image]").evaluate(
        "element => element.naturalWidth"
    ) == 1200
    list_columns = page.locator("[data-recipe-family-list]").evaluate(
        "element => getComputedStyle(element).gridTemplateColumns.split(/\\s+/).length"
    )
    assert list_columns == 1
    _assert_no_document_overflow(page)


@pytest.mark.parametrize("item_count", ROW_COUNTS)
def test_stage_4_catalogue_renders_one_semantic_item_for_1_5_20_families(
    open_authenticated_page,
    editor_site: EditorSite,
    item_count: int,
) -> None:
    page = open_authenticated_page("/recipes?view=all", width=1024, height=900)
    root = page.locator("[data-recipe-catalogue]")
    family_list = root.locator("[data-recipe-family-list]")
    expect(root).to_have_count(1)
    expect(family_list).to_have_count(1)
    expect(root.locator("table, .mobile-ledger-summary, .recipe-mobile-summary")).to_have_count(0)

    search = page.locator("[data-catalog-search]")
    search.fill(f"Catalogue group {item_count} item")
    visible_items = family_list.locator(
        "[data-recipe-family-item][data-filter-row]:visible"
    )
    expect(visible_items).to_have_count(item_count)
    expect(page.locator("[data-catalog-status]")).to_have_text(
        re.compile(rf"^{item_count} of \d+ items$")
    )
    for index in range(1, item_count + 1):
        family_id = editor_site.family_id(f"catalogue_{item_count}_{index}")
        item = visible_items.filter(has=page.locator(f'a[href="/recipes/{family_id}"]'))
        expect(item).to_have_count(1)
        expect(item.locator(f'a[href="/recipes/{family_id}"]')).to_have_count(1)
        expect(item.locator(".recipe-summary-metrics")).to_have_count(1)
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)


def test_stage_4_empty_catalogue_keeps_filtered_empty_state_hidden(
    open_authenticated_page,
) -> None:
    page = open_authenticated_page("/recipes", width=390, height=844)
    page.evaluate(
        """
        () => {
          const current = document.querySelector('[data-recipe-catalogue]');
          const replacement = current.cloneNode(true);
          replacement.removeAttribute('data-catalogue-ready');
          const list = replacement.querySelector('[data-recipe-family-list]');
          list.querySelectorAll('[data-recipe-family-item]').forEach(
            item => item.remove(),
          );
          const serverEmpty = document.createElement('li');
          serverEmpty.setAttribute('data-catalogue-server-empty', '');
          serverEmpty.textContent = 'No recipes yet';
          list.prepend(serverEmpty);
          current.replaceWith(replacement);
        }
        """
    )
    page.add_script_tag(url="/static/recipe_catalog.js?test=empty-catalogue")
    root = page.locator("[data-recipe-catalogue]")
    expect(root).to_have_attribute("data-catalogue-ready", "true")
    expect(root.locator("[data-catalogue-server-empty]")).to_be_visible()
    expect(root.locator("[data-filter-empty]")).to_be_hidden()
    expect(root.locator("[data-catalog-status]")).to_have_text("0 of 0 items")


def test_stage_4_catalogue_preserves_views_combined_filters_and_sort(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    active = open_authenticated_page("/recipes?view=active", width=390, height=844)
    active_root = active.locator("[data-recipe-catalogue]")
    expect(active_root).to_have_attribute("data-catalogue-ready", "true")
    active_rows = active_root.locator("[data-recipe-family-item][data-filter-row]")
    active_count = active_rows.count()
    assert active_count > 1
    expect(active_root.locator("[data-recipe-archive-trigger]")).to_have_count(
        active_count
    )
    expect(active_root.locator('form[action$="/restore"]')).to_have_count(0)

    archived = open_authenticated_page(
        "/recipes?view=archived", width=390, height=844
    )
    archived_root = archived.locator("[data-recipe-catalogue]")
    archived_rows = archived_root.locator(
        "[data-recipe-family-item][data-filter-row]"
    )
    archived_count = archived_rows.count()
    assert archived_count == 1
    expect(archived_root.locator("[data-recipe-archive-trigger]")).to_have_count(0)
    expect(archived_root.locator('form[action$="/restore"]')).to_have_count(1)
    expect(archived_rows.locator(
        f'a[href="/recipes/{editor_site.family_id("history_5")}"]'
    )).to_have_count(1)

    all_recipes = open_authenticated_page("/recipes?view=all", width=390, height=844)
    all_root = all_recipes.locator("[data-recipe-catalogue]")
    all_rows = all_root.locator("[data-recipe-family-item][data-filter-row]")
    assert all_rows.count() == active_count + archived_count

    filter_toggle = all_root.locator("[data-catalog-filter-toggle]")
    filter_panel = all_root.locator("[data-catalog-filter-panel]")
    expect(filter_toggle).to_have_count(1)
    expect(filter_toggle).to_have_attribute("aria-expanded", "false")
    panel_id = filter_panel.get_attribute("id")
    assert panel_id
    expect(filter_toggle).to_have_attribute("aria-controls", panel_id)
    expect(filter_panel).to_be_hidden()
    expect(all_root.locator("[data-catalog-sort-direction]")).to_have_count(0)

    filter_toggle.press("Enter")
    expect(filter_toggle).to_have_attribute("aria-expanded", "true")
    expect(filter_panel).to_be_visible()

    all_recipes.locator(
        '[data-category-filters] [data-category-value="Soups"]'
    ).click()
    all_recipes.locator(
        '[data-planning-filters] [data-planning-filter-value="dinner"]'
    ).click()
    all_recipes.locator('[data-tag-filters] [data-tag-filter-value="weeknight"]').click()
    visible_rows = all_root.locator(
        "[data-recipe-family-item][data-filter-row]:visible"
    )
    expect(visible_rows).to_have_count(1)
    assert visible_rows.locator(
        f'a[href="/recipes/{editor_site.family_id("history_20")}"]'
    ).count() > 0
    expect(all_recipes.locator("[data-catalog-status]")).to_have_text(
        re.compile(r"^1 of \d+ items$")
    )

    all_recipes.locator("[data-catalog-filter-clear]").click()
    for selector in (
        '[data-category-filters] [data-category-value=""]',
        '[data-planning-filters] [data-planning-filter-value=""]',
        '[data-tag-filters] [data-tag-filter-value=""]',
    ):
        expect(all_recipes.locator(selector)).to_have_attribute("aria-pressed", "true")
    expect(visible_rows).to_have_count(all_rows.count())
    sort_select = all_recipes.locator("[data-catalog-sort-select]")
    sort_select.select_option("name")
    ascending_names = all_rows.evaluate_all(
        "rows => rows.map(row => row.dataset.sortName)"
    )
    sort_select.select_option("name-desc")
    descending_names = all_rows.evaluate_all(
        "rows => rows.map(row => row.dataset.sortName)"
    )
    assert descending_names == list(reversed(ascending_names))

    all_recipes.locator(
        '[data-category-filters] [data-category-value=""]'
    ).focus()
    all_recipes.keyboard.press("Escape")
    expect(filter_panel).to_be_hidden()
    expect(filter_toggle).to_have_attribute("aria-expanded", "false")
    expect(filter_toggle).to_be_focused()

    invalid = open_authenticated_page("/recipes?view=not-a-view", width=390, height=844)
    expect(invalid.locator('a[href="/recipes?view=active"]')).to_have_attribute(
        "aria-current", "page"
    )
    expect(invalid.locator('form[action$="/restore"]')).to_have_count(0)


@pytest.mark.parametrize("width", [390, 430, 768, 1024, 1440])
def test_food_catalogue_drawer_and_compact_numeric_editor_are_responsive(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    height = 900 if width >= 768 else 844
    page = open_authenticated_page("/foods", width=width, height=height)
    catalogue = page.locator("[data-catalog]")
    filter_toggle = catalogue.locator("[data-catalog-filter-toggle]")
    filter_drawer = catalogue.locator("[data-catalog-filter-panel]")

    expect(filter_toggle).to_have_count(1)
    toggle_box = filter_toggle.bounding_box()
    assert toggle_box is not None
    assert toggle_box["width"] >= 44
    assert toggle_box["height"] >= 44
    expect(filter_drawer).to_be_hidden()
    filter_toggle.click()
    expect(filter_drawer).to_be_visible()
    expect(filter_toggle).to_have_attribute("aria-expanded", "true")

    category = filter_drawer.locator(
        '[data-category-value]:not([data-category-value=""])'
    ).first
    category.click()
    expect(filter_toggle.locator("[data-catalog-filter-count]")).to_have_text("1")
    filter_drawer.locator("[data-catalog-filter-clear]").click()
    expect(
        filter_drawer.locator('[data-category-value=""]')
    ).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    expect(filter_drawer).to_be_hidden()
    expect(filter_toggle).to_be_focused()
    _assert_no_document_overflow(page)

    detail = open_authenticated_page(
        f"/foods/{editor_site.food_ids['english']}", width=width, height=height
    )
    form = detail.locator(".food-profile-form")
    detail_page = detail.locator(".food-detail-page")
    usage_summary = detail.locator(".food-usage-summary")
    profile_card = detail.locator(".food-profile-card")
    nutrition_grid = form.locator(".food-detail-nutrition-grid")
    expect(form.locator('input[name="canonical_name"]')).to_be_visible()
    detail_page_box = detail_page.bounding_box()
    usage_box = usage_summary.bounding_box()
    profile_box = profile_card.bounding_box()
    assert detail_page_box is not None
    assert usage_box is not None
    assert profile_box is not None
    page_width = min(width, 1280)
    horizontal_gutter = 16 if width < 768 else 24
    expected_content_width = page_width - (horizontal_gutter * 2)
    assert abs(usage_box["width"] - expected_content_width) <= 1
    assert abs(profile_box["width"] - expected_content_width) <= 1
    nutrition_inputs = nutrition_grid.locator("input")
    expect(nutrition_inputs).to_have_count(5)
    nutrition_inputs.nth(1).fill("24.6")
    expect(nutrition_inputs.nth(1)).to_have_value("24.6")
    grid_columns = nutrition_grid.evaluate(
        "grid => getComputedStyle(grid).gridTemplateColumns.trim().split(/\\s+/).filter(Boolean).length"
    )
    assert grid_columns == (5 if width >= 768 else 2)
    for index in range(nutrition_inputs.count()):
        box = nutrition_inputs.nth(index).bounding_box()
        assert box is not None
        assert box["x"] >= 0
        assert box["x"] + box["width"] <= width
    save_button = form.get_by_role("button", name="Save changes")
    expect(save_button).to_be_visible()
    save_box = save_button.bounding_box()
    assert save_box is not None and save_box["height"] >= 44
    if width < 768:
        assert (
            save_button.evaluate(
                "button => getComputedStyle(button.parentElement).position"
            )
            == "sticky"
        )
    _assert_no_document_overflow(detail)

    readonly_detail = open_authenticated_page(
        f"/foods/{editor_site.food_ids['english']}",
        role="readonly",
        width=width,
        height=height,
    )
    expect(readonly_detail.get_by_role("button", name="Save changes")).to_have_count(0)
    _assert_no_document_overflow(readonly_detail)


@pytest.mark.parametrize("width", RELEASE_VISUAL_VIEWPORTS)
def test_food_catalogue_and_detail_visual_baselines(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    height = 900 if width >= 768 else 844
    catalogue = open_authenticated_page("/foods", width=width, height=height)
    expect(catalogue.locator("[data-catalog]")).to_be_visible()
    catalogue.locator("[data-catalog-search]").fill("Local catalogue food 003")
    _assert_no_document_overflow(catalogue)
    _compare_recipe_screenshot(
        catalogue,
        f"tabler/product/foods/catalogue-{width}.png",
    )

    detail = open_authenticated_page(
        f"/foods/{editor_site.food_ids['english']}", width=width, height=height
    )
    expect(detail.locator(".food-profile-form")).to_be_visible()
    _assert_no_document_overflow(detail)
    _compare_recipe_screenshot(
        detail,
        f"tabler/product/foods/detail-{width}.png",
        locator=detail.locator(".food-profile-card"),
    )


@pytest.mark.parametrize(
    ("width", "single_toolbar_row"),
    [
        (320, False),
        (390, False),
        (768, True),
        (1024, True),
        (1440, True),
    ],
)
def test_catalogue_search_sort_and_filter_toggle_share_a_compact_responsive_toolbar(
    open_authenticated_page,
    width: int,
    single_toolbar_row: bool,
) -> None:
    page = open_authenticated_page(
        "/recipes?view=all", width=width, height=900 if width >= 768 else 844
    )
    root = page.locator("[data-recipe-catalogue]")
    toolbar = root.locator("[data-catalog-toolbar]")
    search = toolbar.locator("[data-catalog-search]")
    sort = toolbar.locator("[data-catalog-sort-select]")
    toggle = toolbar.locator("[data-catalog-filter-toggle]")
    panel = toolbar.locator("[data-catalog-filter-panel]")

    expect(toolbar).to_have_count(1)
    expect(search).to_have_attribute("placeholder", "Filter recipes")
    expect(sort).to_have_count(1)
    expect(toggle).to_have_attribute("aria-label", "Show recipe filters")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(panel).to_be_hidden()

    geometry = toolbar.evaluate(
        """
        toolbar => {
          const rect = selector => {
            const box = toolbar.querySelector(selector).getBoundingClientRect();
            return {x: box.x, y: box.y, width: box.width, height: box.height,
                    right: box.right, bottom: box.bottom};
          };
          return {
            search: rect('[data-catalog-search]'),
            sort: rect('[data-catalog-sort-select]'),
            toggle: rect('[data-catalog-filter-toggle]'),
          };
        }
        """
    )
    assert geometry["search"]["height"] >= 44
    assert geometry["sort"]["height"] >= 44
    assert geometry["toggle"]["height"] >= 44
    assert geometry["toggle"]["width"] >= 44
    if single_toolbar_row:
        assert geometry["search"]["y"] == pytest.approx(
            geometry["sort"]["y"], abs=1
        )
        assert geometry["sort"]["y"] == pytest.approx(
            geometry["toggle"]["y"], abs=1
        )
    else:
        assert geometry["search"]["bottom"] <= geometry["sort"]["y"]
        assert geometry["sort"]["y"] == pytest.approx(
            geometry["toggle"]["y"], abs=1
        )

    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(toggle).to_have_attribute("aria-label", "Hide recipe filters")
    expect(panel).to_be_visible()
    _assert_no_document_overflow(page)


def test_stage_4_catalogue_preserves_exact_family_identity_metrics_and_actions(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page("/recipes?view=all", width=1440, height=900)
    root = page.locator("[data-recipe-catalogue]")
    items = root.locator("[data-recipe-family-item]")

    active_family_id = editor_site.family_id("history_20")
    latest_version_id = editor_site.history_versions(20)[-1]
    latest = _history_version_expectations(editor_site, 20)[latest_version_id]
    active_item = items.filter(
        has=page.locator(f'a[href="/recipes/{active_family_id}"]')
    )
    expect(active_item).to_have_count(1)
    family_link = active_item.locator(f'a[href="/recipes/{active_family_id}"]')
    expect(family_link).to_have_count(1)
    expect(family_link).to_contain_text("History fixture 20")
    expect(family_link).to_contain_text(LONG_ENGLISH_NAME)
    expect(family_link).to_contain_text(LONG_RUSSIAN_NAME)
    assert _visible_text_without_accessibility_copy(
        active_item.locator(f'a[href="/versions/{latest_version_id}"]')
    ) == f"Open latest · v{latest['version_number']}"
    expect(active_item.locator(".recipe-family-status, [data-status-value]")).to_have_count(0)
    expect(active_item.locator("[data-recipe-version-count]")).to_have_text(
        "20 versions"
    )
    expect(active_item.locator("[data-category-display]")).to_have_text("Soups")
    expect(active_item.locator("[data-recipe-organization-display]")).to_have_count(0)
    expect(active_item).to_have_attribute("data-tags", "versions-20|||weeknight")
    planning_labels = active_item.get_attribute("data-planning-labels")
    assert planning_labels is not None
    assert set(planning_labels.split("|||")) == {"dinner", "batch cook"}
    metrics = active_item.locator(".recipe-family-nutrition")
    assert metrics.locator("dt").all_text_contents() == [
        label for label, _value in latest["metrics"][1:]
    ]
    assert metrics.locator("dd").all_text_contents() == [
        value for _label, value in latest["metrics"][1:]
    ]
    expect(active_item.locator(".recipe-family-weight")).to_have_count(0)
    expect(
        active_item.locator(
            f'[data-recipe-category-trigger][data-category-action="/recipes/{active_family_id}/category"]'
        )
    ).to_have_count(1)
    expect(
        active_item.locator(
            f'[data-recipe-organization-trigger][data-organization-action="/recipes/{active_family_id}/organization"]'
        )
    ).to_have_count(1)
    expect(
        active_item.locator(
            f'[data-recipe-archive-trigger][data-archive-action="/recipes/{active_family_id}/archive"]'
        )
    ).to_have_count(1)
    expect(
        active_item.locator(
            f'[data-recipe-delete-trigger][data-delete-action="/recipes/{active_family_id}/delete"]'
        )
    ).to_have_count(1)

    archived_family_id = editor_site.family_id("history_5")
    archived_item = items.filter(
        has=page.locator(f'a[href="/recipes/{archived_family_id}"]')
    )
    expect(archived_item).to_have_count(1)
    expect(archived_item.get_by_text("Family archived", exact=True)).to_have_count(1)
    expect(archived_item.locator("[data-category-display]")).to_have_text("Other")
    restore = archived_item.locator(
        f'form[action="/recipes/{archived_family_id}/restore"]'
    )
    _assert_native_post_form(restore, f"/recipes/{archived_family_id}/restore")
    expect(archived_item.locator("[data-recipe-archive-trigger]")).to_have_count(0)


@pytest.mark.parametrize(
    ("width", "expected_columns"),
    [
        (320, 1),
        (390, 1),
        (768, 2),
        (1024, 2),
        (1199, 2),
        (1200, 3),
        (1440, 3),
    ],
)
def test_stage_4_catalogue_uses_mobile_column_and_two_column_photo_grid_without_overflow(
    open_authenticated_page,
    width: int,
    expected_columns: int,
) -> None:
    page = open_authenticated_page(
        "/recipes?view=all", width=width, height=900 if width >= 768 else 844
    )
    root = page.locator("[data-recipe-catalogue]")
    expect(root).to_be_visible()
    expect(page.locator("main#main-content")).to_have_count(1)
    expect(root.locator("h1")).to_have_count(1)
    expect(root.locator("[data-recipe-family-list]")).to_have_count(1)
    breadcrumb = root.locator('nav[aria-label="Breadcrumb"]')
    expect(breadcrumb).to_have_count(1)
    expect(breadcrumb.locator('[aria-current="page"]')).to_have_text("Recipes")
    expect(
        page.locator(
            'nav[aria-label="Primary navigation"] a[href="/recipes"]'
            '[aria-current="page"]'
        )
    ).to_have_count(1)

    page.locator("[data-catalog-search]").fill("Catalogue group 20 item")
    visible_items = root.locator(
        "[data-recipe-family-item][data-filter-row]:visible"
    )
    expect(visible_items).to_have_count(20)
    first_item = visible_items.first
    second_item = visible_items.nth(1)
    measurement = root.locator("[data-recipe-family-list]").evaluate(
        """
        list => {
          const items = Array.from(
            list.querySelectorAll('[data-recipe-family-item]:not([hidden])')
          );
          const columns = getComputedStyle(list).gridTemplateColumns
            .trim().split(/\\s+/).filter(Boolean);
          const item = items[0];
          const second = items[1];
          const itemBox = item.getBoundingClientRect();
          const secondBox = second.getBoundingClientRect();
          const familyLink = item.querySelector('a[href^="/recipes/"]').getBoundingClientRect();
          const metrics = item.querySelector('.recipe-family-nutrition').getBoundingClientRect();
          const cover = item.querySelector('[data-recipe-family-cover]').getBoundingClientRect();
          return {
            display: getComputedStyle(item).display,
            listDisplay: getComputedStyle(list).display,
            listColumnCount: columns.length,
            item: {x: itemBox.x, y: itemBox.y, width: itemBox.width, height: itemBox.height},
            second: {x: secondBox.x, y: secondBox.y, width: secondBox.width, height: secondBox.height},
            familyLink: {y: familyLink.y, height: familyLink.height},
              metrics: {y: metrics.y, width: metrics.width},
              cover: {width: cover.width, height: cover.height},
              hasPlaceholder: item.querySelector('[data-recipe-family-cover]')
                .classList.contains('is-placeholder'),
          };
        }
        """
    )
    assert measurement["display"] == "block", measurement
    assert measurement["listDisplay"] == "grid", measurement
    assert measurement["listColumnCount"] == expected_columns, measurement
    if measurement["hasPlaceholder"]:
        assert measurement["cover"]["height"] == pytest.approx(72, abs=1)
    else:
        assert measurement["cover"]["width"] / measurement["cover"][
            "height"
        ] == pytest.approx(16 / 5, abs=0.05)
    assert (
        measurement["metrics"]["y"]
        >= measurement["familyLink"]["y"] + measurement["familyLink"]["height"] - 1
    ), measurement
    if expected_columns == 1:
        assert measurement["second"]["x"] == pytest.approx(
            measurement["item"]["x"], abs=1
        )
        assert measurement["second"]["y"] >= (
            measurement["item"]["y"] + measurement["item"]["height"] + 10
        )
    else:
        assert measurement["second"]["y"] == pytest.approx(
            measurement["item"]["y"], abs=1
        )
        assert measurement["second"]["x"] >= (
            measurement["item"]["x"] + measurement["item"]["width"] + 10
        )
    expect(root.locator(".recipe-family-ledger-head")).to_have_count(0)
    expect(first_item.locator("[data-recipe-family-cover]")).to_have_count(1)
    expect(second_item.locator("[data-recipe-family-cover]")).to_have_count(1)

    title_styles = first_item.locator('a[href^="/recipes/"]').evaluate(
        """
        element => {
          const style = getComputedStyle(element);
          return [style.whiteSpace, style.textOverflow, style.overflowX];
        }
        """
    )
    assert title_styles[0] != "nowrap"
    assert title_styles[1] != "ellipsis"
    assert title_styles[2] != "hidden"
    expect(root).to_contain_text(LONG_ENGLISH_NAME)
    expect(root).to_contain_text(LONG_RUSSIAN_NAME)

    visible_targets = page.locator(
        'nav[aria-label="Primary navigation"] a:visible, '
        '.recipe-shell-header button:visible, '
        '[data-recipe-catalogue] [data-recipe-family-item] a:visible, '
        '[data-recipe-catalogue] [data-recipe-family-item] button:visible'
    )
    assert visible_targets.count() > 20
    for index in range(visible_targets.count()):
        target = visible_targets.nth(index)
        box = target.bounding_box()
        assert box is not None
        assert box["width"] >= 44, target.evaluate("element => element.outerHTML")
        assert box["height"] >= 44, target.evaluate("element => element.outerHTML")
        assert box["x"] >= -0.5
        assert box["x"] + box["width"] <= width + 0.5

    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)


@pytest.mark.parametrize("role", ["readonly", "member", "admin"])
def test_stage_4_catalogue_preserves_exact_role_and_family_action_boundaries(
    open_authenticated_page,
    role: str,
) -> None:
    page = open_authenticated_page(
        "/recipes?view=all", role=role, width=1440, height=900
    )
    root = page.locator("[data-recipe-catalogue]")
    items = root.locator("[data-recipe-family-item]")
    can_mutate = role in {"member", "admin"}
    family_count = items.count()
    archived_count = root.locator(
        '[data-recipe-family-item][data-family-archived="true"]'
    ).count()
    active_count = family_count - archived_count
    assert family_count > 20
    assert archived_count == 1

    expect(page.get_by_role("link", name="New recipe")).to_have_count(
        1 if can_mutate else 0
    )
    expect(root.locator("[data-recipe-category-trigger]")).to_have_count(
        family_count if can_mutate else 0
    )
    expect(root.locator("[data-recipe-image-trigger]")).to_have_count(
        family_count if can_mutate else 0
    )
    expect(root.locator("[data-recipe-organization-trigger]")).to_have_count(
        family_count if can_mutate else 0
    )
    expect(root.locator("[data-recipe-copy-trigger]")).to_have_count(
        family_count if can_mutate else 0
    )
    expect(root.locator("[data-recipe-archive-trigger]")).to_have_count(
        active_count if can_mutate else 0
    )
    expect(root.locator('form[action$="/restore"]')).to_have_count(
        archived_count if can_mutate else 0
    )
    expect(root.locator("[data-recipe-delete-trigger]")).to_have_count(
        family_count if can_mutate else 0
    )
    expect(root.locator("[data-version-delete-trigger]")).to_have_count(0)
    for dialog_selector in (
        "[data-recipe-image-dialog]",
        "[data-recipe-category-dialog]",
        "[data-recipe-organization-dialog]",
        "[data-recipe-copy-dialog]",
        "[data-recipe-archive-dialog]",
        "[data-recipe-delete-dialog]",
    ):
        expect(page.locator(dialog_selector)).to_have_count(1 if can_mutate else 0)

    for index in range(family_count):
        item = items.nth(index)
        expect(item.locator('a[href^="/recipes/"]')).to_have_count(1)
        expect(item.locator("[data-recipe-category-trigger]")).to_have_count(
            1 if can_mutate else 0
        )
        expect(item.locator("[data-recipe-organization-trigger]")).to_have_count(
            1 if can_mutate else 0
        )
        expect(item.locator("[data-recipe-delete-trigger]")).to_have_count(
            1 if can_mutate else 0
        )
        is_archived = item.get_attribute("data-family-archived") == "true"
        expect(item.locator("[data-recipe-archive-trigger]")).to_have_count(
            1 if can_mutate and not is_archived else 0
        )
        expect(item.locator('form[action$="/restore"]')).to_have_count(
            1 if can_mutate and is_archived else 0
        )

    if not can_mutate:
        expect(root.locator('form[action$="/category"]')).to_have_count(0)
        expect(root.locator('form[action$="/organization"]')).to_have_count(0)
        expect(root.locator('form[action$="/archive"]')).to_have_count(0)
        expect(root.locator('form[action$="/delete"]')).to_have_count(0)
    expect(page.locator('nav[aria-label="Primary navigation"]')).to_have_count(1)
    _assert_native_post_form(page.locator('form[action="/logout"]'), "/logout")


@pytest.mark.parametrize(
    ("action", "expected_status"),
    [
        ("copy", "Copying recipe..."),
        ("archive", "Archiving recipe..."),
        ("delete", "Deleting recipe..."),
    ],
)
def test_stage_4_catalogue_confirmations_reset_focus_and_block_duplicates(
    open_authenticated_page,
    editor_site: EditorSite,
    action: str,
    expected_status: str,
) -> None:
    family_id = editor_site.family_id("history_20")
    page = open_authenticated_page("/recipes?view=all", width=390, height=844)
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    toggle = item.locator("[data-recipe-actions-toggle]")
    trigger = item.locator(f"[data-recipe-{action}-trigger]")
    dialog = page.locator(f"[data-recipe-{action}-dialog]")
    close = dialog.locator(f"[data-recipe-{action}-close]").first
    form = dialog.locator(f"[data-recipe-{action}-form]")
    name = dialog.locator(f"[data-recipe-{action}-name]")
    expected_path = f"/recipes/{family_id}/{action}"

    toggle.click()
    trigger.click()
    expect(dialog).to_be_visible()
    expect(close).to_be_focused()
    _assert_native_post_form(form, expected_path)
    assert [field for field, _value in _ordered_form_entries(form)] == ["csrf_token"]
    expect(name).not_to_have_text("")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(toggle).to_be_focused()
    expect(form).to_have_attribute("action", "")
    expect(name).to_have_text("")

    toggle.click()
    trigger.click()
    dialog.evaluate(
        "dialog => dialog.dispatchEvent(new MouseEvent('click', { bubbles: true }))"
    )
    expect(dialog).to_be_hidden()
    expect(toggle).to_be_focused()

    toggle.click()
    trigger.click()
    result = form.evaluate(
        """
        form => {
          const controllerPrevented = [];
          let nativeSubmissions = 0;
          form.addEventListener('submit', event => {
            controllerPrevented.push(event.defaultPrevented);
            if (!event.defaultPrevented) nativeSubmissions += 1;
            event.preventDefault();
          });
          const submitter = form.querySelector('button[type="submit"]');
          const first = new SubmitEvent('submit', {
            bubbles: true, cancelable: true, submitter,
          });
          form.dispatchEvent(first);
          const duplicate = new SubmitEvent('submit', {
            bubbles: true, cancelable: true, submitter,
          });
          form.dispatchEvent(duplicate);
          return {
            controllerPrevented,
            nativeSubmissions,
            duplicatePrevented: duplicate.defaultPrevented,
            pending: form.getAttribute('data-submit-pending'),
            busy: form.getAttribute('aria-busy'),
            disabled: submitter.disabled,
            submitterBusy: submitter.getAttribute('aria-busy'),
            status: form.querySelector('[data-submit-status]')?.textContent.trim(),
          };
        }
        """
    )
    assert result == {
        "controllerPrevented": [False, True],
        "nativeSubmissions": 1,
        "duplicatePrevented": True,
        "pending": "true",
        "busy": "true",
        "disabled": True,
        "submitterBusy": "true",
        "status": expected_status,
    }


def test_stage_4_catalogue_category_and_organization_forms_are_native_and_reset(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    family_id = editor_site.family_id("history_20")
    page = open_authenticated_page("/recipes?view=all", width=390, height=844)
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    toggle = item.locator("[data-recipe-actions-toggle]")

    category_trigger = item.locator("[data-recipe-category-trigger]")
    toggle.click()
    category_trigger.click()
    category_dialog = page.locator("[data-recipe-category-dialog]")
    category_form = category_dialog.locator("[data-recipe-category-form]")
    _assert_native_post_form(category_form, f"/recipes/{family_id}/category")
    expect(category_form.locator('[name="category"]')).to_have_value("Soups")
    selected = category_dialog.locator('[role="option"][aria-selected="true"]')
    expect(selected).to_be_focused()
    expect(page.locator("body")).to_have_class(re.compile(r"\bhas-open-dialog\b"))
    assert page.locator("body").evaluate(
        "element => getComputedStyle(element).overflow"
    ) == "hidden"
    page.keyboard.press("End")
    expect(category_dialog.locator('[role="option"]:focus')).to_have_count(1)
    expect(category_form.locator('[name="category"]')).to_have_value("Other")
    expect(category_dialog.locator('[role="option"][aria-selected="true"]')).to_have_text(
        re.compile(r"Other")
    )
    page.keyboard.press("Escape")
    expect(category_dialog).to_be_hidden()
    expect(page.locator("body")).not_to_have_class(
        re.compile(r"\bhas-open-dialog\b")
    )
    expect(toggle).to_be_focused()
    expect(category_form).to_have_attribute("action", "")

    organization_trigger = item.locator("[data-recipe-organization-trigger]")
    toggle.click()
    organization_trigger.click()
    organization_dialog = page.locator("[data-recipe-organization-dialog]")
    organization_form = organization_dialog.locator(
        "[data-recipe-organization-form]"
    )
    _assert_native_post_form(
        organization_form, f"/recipes/{family_id}/organization"
    )
    tags = organization_form.locator("[data-recipe-organization-tags]")
    expect(tags).to_be_focused()
    expect(tags).to_have_value("versions-20, weeknight")
    assert organization_form.locator(
        'input[name="planning_labels"]:checked'
    ).evaluate_all("inputs => inputs.map(input => input.value)") == [
        "Dinner",
        "Batch cook",
    ]
    organization_box = organization_dialog.bounding_box()
    assert organization_box is not None
    planning_inputs = organization_form.locator('input[name="planning_labels"]')
    expect(planning_inputs).to_have_count(7)
    for index in range(planning_inputs.count()):
        checkbox = planning_inputs.nth(index)
        box = checkbox.bounding_box()
        assert box is not None
        assert box["x"] >= organization_box["x"]
        assert box["x"] + box["width"] <= (
            organization_box["x"] + organization_box["width"]
        )
    organization_submit = organization_form.locator(
        "[data-recipe-organization-submit]"
    )
    expect(organization_submit).to_be_visible()
    submit_box = organization_submit.bounding_box()
    assert submit_box is not None
    assert submit_box["y"] >= organization_box["y"]
    assert submit_box["y"] + submit_box["height"] <= 844
    tags.fill("cancelled mutation")
    page.keyboard.press("Escape")
    expect(organization_dialog).to_be_hidden()
    expect(toggle).to_be_focused()
    expect(organization_form).to_have_attribute("action", "")
    toggle.click()
    organization_trigger.click()
    expect(tags).to_have_value("versions-20, weeknight")


def test_stage_4_category_save_disables_all_controls_blocks_duplicates_and_uses_visible_focus_fallback(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    family_id = editor_site.family_id("history_20")
    page = open_authenticated_page("/recipes?view=all", width=390, height=844)
    page.locator("[data-catalog-filter-toggle]").click()
    soups_filter = page.locator(
        '[data-category-filters] [data-category-value="Soups"]'
    )
    soups_filter.click()
    expect(soups_filter).to_have_attribute("aria-pressed", "true")
    page.locator("[data-catalog-filter-panel]").get_by_role(
        "button", name="Done"
    ).click()
    expect(page.locator("[data-catalog-filter-panel]")).to_be_hidden()

    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    expect(item).to_be_visible()
    item.locator("[data-recipe-actions-toggle]").click()
    item.locator("[data-recipe-category-trigger]").click()
    dialog = page.locator("[data-recipe-category-dialog]")
    form = dialog.locator("[data-recipe-category-form]")
    page.keyboard.press("End")
    expect(form.locator('[name="category"]')).to_have_value("Other")

    intercepted = []
    page.route("**/recipes/*/category", lambda route: intercepted.append(route))
    submit = dialog.locator("[data-recipe-category-submit]")
    submit.click()
    expect(dialog).to_have_attribute("aria-busy", "true")
    controls = dialog.locator(
        'button, input[type="submit"], input[type="image"]'
    )
    assert controls.count() > 3
    for index in range(controls.count()):
        expect(controls.nth(index)).to_be_disabled()
    expect(submit).to_have_attribute("aria-busy", "true")
    assert len(intercepted) == 1
    request = intercepted[0].request
    assert request.headers["x-requested-with"] == "recipe-category-picker"
    assert 'name="category"\r\n\r\nOther' in (request.post_data or "")

    form.evaluate(
        "form => form.dispatchEvent(new SubmitEvent('submit', {bubbles: true, cancelable: true}))"
    )
    assert len(intercepted) == 1
    intercepted[0].fulfill(status=204)

    expect(dialog).to_be_hidden()
    expect(item).to_be_hidden()
    expect(page.locator("[data-catalog-filter-toggle]")).to_be_focused()
    expect(page.locator("body")).not_to_have_class(
        re.compile(r"\bhas-open-dialog\b")
    )


@pytest.mark.parametrize("version_count", ROW_COUNTS)
def test_stage_3_history_renders_one_semantic_item_for_1_5_20_versions(
    open_authenticated_page,
    editor_site: EditorSite,
    version_count: int,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id(f'history_{version_count}')}",
        width=1024,
        height=900,
    )
    root = page.locator("[data-recipe-history]")
    items = root.locator("[data-recipe-version-item]")
    expect(root).to_have_count(1)
    expect(items).to_have_count(version_count)
    expect(root.locator(".mobile-ledger-summary, .version-mobile-summary")).to_have_count(0)
    expect(root.locator("table")).to_have_count(0)
    expect(root.locator('a[href^="/versions/"]')).to_have_count(version_count)
    assert items.evaluate_all(
        "items => items.every(item => item.matches('[data-filter-row]'))"
    )
    for version_id in editor_site.history_versions(version_count):
        item = items.filter(has=page.locator(f'a[href="/versions/{version_id}"]'))
        expect(item).to_have_count(1)
        expect(item.locator(f'a[href="/versions/{version_id}"]')).to_have_count(1)
        expect(item.locator(".recipe-summary-metrics")).to_have_count(1)
        expect(item.locator("[data-version-delete-trigger]")).to_have_count(1)
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)


@pytest.mark.parametrize("width", [320, 390, 768, 1024, 1199, 1200, 1440])
def test_stage_3_history_sort_controller_is_root_scoped_and_exact(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_5')}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    root = page.locator("[data-recipe-history]")
    rows = root.locator("[data-recipe-version-item]")
    expect(root).to_have_attribute("data-history-ready", "true")
    sort_select = root.locator("[data-catalog-sort-select]")
    expect(sort_select).to_have_value("version-desc")
    assert rows.evaluate_all(
        "items => items.map(item => item.dataset.sortVersion)"
    ) == ["5", "4", "3", "2", "1"]
    sort_select.select_option("version-asc")
    assert rows.evaluate_all(
        "items => items.map(item => item.dataset.sortVersion)"
    ) == ["1", "2", "3", "4", "5"]
    sort_select.select_option("version-desc")
    assert rows.evaluate_all(
        "items => items.map(item => item.dataset.sortVersion)"
    ) == ["5", "4", "3", "2", "1"]
    expect(root.locator("[data-catalog-sort-direction]")).to_have_count(0)
    expect(root.locator("[data-catalog-status]")).to_have_text(
        "5 versions sorted Newest version first"
    )
    _assert_no_document_overflow(page)


def test_stage_3_history_preserves_status_category_organization_and_metrics(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_20')}",
        width=1440,
        height=900,
    )
    root = page.locator("[data-recipe-history]")
    items = root.locator("[data-recipe-version-item]")
    expected = _history_version_expectations(editor_site, 20)
    statuses: list[str] = []
    for version_id, version in expected.items():
        item = items.filter(has=page.locator(f'a[href="/versions/{version_id}"]'))
        expect(item).to_have_count(1)
        expect(item.locator(f'a[href="/versions/{version_id}"]')).to_have_text(
            f"v{version['version_number']}"
        )
        status = item.locator(".badge").filter(has_text=re.compile(
            rf"^{re.escape(version['status'])}$"
        ))
        expect(status).to_have_count(1)
        statuses.append(version["status"])
        time_element = item.locator("time")
        expect(time_element).to_have_count(1)
        expect(time_element).to_have_attribute("datetime", version["updated_at"])
        metrics = item.locator(".recipe-summary-metrics")
        assert metrics.locator("dt").all_text_contents() == [
            label for label, _value in version["metrics"]
        ]
        assert metrics.locator("dd").all_text_contents() == [
            value for _label, value in version["metrics"]
        ]
    assert set(statuses) == {
        "draft",
        "needs_clarification",
        "confirmed",
        "posted",
        "fatsecret_created",
        "archived",
    }
    expect(root.locator("h1")).to_contain_text(LONG_ENGLISH_NAME)
    expect(root.locator("h1")).to_contain_text(LONG_RUSSIAN_NAME)
    expect(root.locator("[data-recipe-category]")).to_have_text("Soups")
    assert root.locator("[data-recipe-organization-display] .badge").all_text_contents() == [
        "Dinner",
        "Batch cook",
        "versions-20",
        "weeknight",
    ]

    archived_family = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_5')}",
        width=1440,
        height=900,
    )
    archived_root = archived_family.locator("[data-recipe-history]")
    expect(archived_root.locator("h1 + .badge")).to_have_text("archived")
    expect(archived_root.locator("[data-recipe-category]")).to_have_text("Other")


@pytest.mark.parametrize("ingredient_count", ROW_COUNTS)
def test_version_read_real_route_characterises_1_5_20_ingredients(
    open_authenticated_page,
    editor_site: EditorSite,
    ingredient_count: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(ingredient_count)}",
        width=1024,
        height=900,
    )
    expect(page.locator(".ingredient-summary-row")).to_have_count(ingredient_count)
    expect(page.locator("[data-recipe-totals-open]")).to_have_count(1)
    expect(page.locator("[data-recipe-totals-dialog]")).to_have_count(1)
    _assert_no_document_overflow(page)
    if ingredient_count >= 5:
        ingredient_list = page.locator(".ingredient-summary-list")
        expect(ingredient_list).to_contain_text(LONG_ENGLISH_NAME)
        expect(ingredient_list).to_contain_text(LONG_RUSSIAN_NAME)
        expect(ingredient_list).to_contain_text(ARCHIVED_NAME)


def test_recipe_ui_real_route_form_and_action_contract_characterisation(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    catalogue = open_authenticated_page(
        "/recipes?view=all", width=1440, height=900
    )
    expect(catalogue.locator("[data-ui-dialog-form]")).to_have_count(0)
    expect(catalogue.get_by_role("link", name="New recipe")).to_have_attribute(
        "href", "/recipes/new"
    )

    active_family_id = editor_site.family_id("history_20")
    archived_family_id = editor_site.family_id("history_5")
    assert catalogue.locator(
        f'[data-recipe-category-trigger][data-category-action="/recipes/{active_family_id}/category"]'
    ).count() == 1
    assert catalogue.locator(
        f'[data-recipe-organization-trigger][data-organization-action="/recipes/{active_family_id}/organization"]'
    ).count() == 1
    assert catalogue.locator(
        f'[data-recipe-archive-trigger][data-archive-action="/recipes/{active_family_id}/archive"]'
    ).count() == 1
    assert catalogue.locator(
        f'[data-recipe-delete-trigger][data-delete-action="/recipes/{active_family_id}/delete"]'
    ).count() == 1
    restore_forms = catalogue.locator(
        f'form[action="/recipes/{archived_family_id}/restore"]'
    )
    _assert_native_post_form(
        restore_forms,
        f"/recipes/{archived_family_id}/restore",
    )

    history_version_ids = editor_site.history_versions(5)
    comparison_path = (
        f"/recipes/{archived_family_id}?from_version={history_version_ids[-2]}"
        f"&to_version={history_version_ids[-1]}"
    )
    history = open_authenticated_page(comparison_path, width=1440, height=900)
    assert history.locator(
        f'[data-recipe-organization-trigger][data-organization-action="/recipes/{archived_family_id}/organization"]'
    ).count() == 1
    for version_id in history_version_ids:
        assert history.locator(
            "[data-version-delete-trigger]"
            f'[data-delete-action="/recipes/{archived_family_id}/versions/{version_id}/delete"]'
        ).count() == 1
    compare_form = history.locator(".recipe-comparison-form")
    expect(compare_form).to_have_count(1)
    assert compare_form.get_attribute("method").lower() == "get"
    assert compare_form.get_attribute("action") == (
        f"/recipes/{archived_family_id}#version-comparison"
    )
    assert compare_form.locator('select[name="from_version"]').input_value() == (
        history_version_ids[-2]
    )
    assert compare_form.locator('select[name="to_version"]').input_value() == (
        history_version_ids[-1]
    )

    version_id = editor_site.version_id(5)
    read = open_authenticated_page(
        f"/versions/{version_id}", width=1440, height=900
    )
    _assert_native_post_form(
        read.locator(f'form[action="/versions/{version_id}/post-to-telegram"]'),
        f"/versions/{version_id}/post-to-telegram",
    )
    _assert_native_post_form(
        read.locator(f'form[action="/versions/{version_id}/export-fatsecret"]'),
        f"/versions/{version_id}/export-fatsecret",
    )
    diary_form = read.locator(
        f'form[action="/versions/{version_id}/fatsecret-diary"]'
    )
    _assert_native_post_form(diary_form, f"/versions/{version_id}/fatsecret-diary")
    assert diary_form.locator('button[name="meal"]').evaluate_all(
        "buttons => buttons.map(button => button.value)"
    ) == ["breakfast", "lunch", "dinner"]


def test_version_read_real_route_characterises_external_copy_states_without_sync(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    editor_site.fatsecret_client.clear()

    current = open_authenticated_page(
        f"/versions/{editor_site.version_id(1)}", width=1440, height=900
    )
    expect(current.get_by_text("Telegram is current", exact=True)).to_be_visible()
    expect(current.get_by_text("Created in FatSecret", exact=True)).to_be_visible()
    expect(current.get_by_text("Food ID: fatsecret-current-food", exact=True)).to_be_visible()
    expect(current.locator('form[action$="/export-fatsecret"]')).to_have_count(0)

    stale = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}", width=1440, height=900
    )
    expect(stale.get_by_text("Update Telegram post", exact=True)).to_be_visible()
    expect(
        stale.get_by_text("Export revised food to FatSecret", exact=True)
    ).to_be_visible()
    expect(
        stale.get_by_text(
            "This version was updated locally. Synchronize the outdated external "
            "copies when you are ready.",
            exact=True,
        )
    ).to_be_visible()

    failed = open_authenticated_page(
        f"/versions/{editor_site.version_id(20)}", width=1440, height=900
    )
    expect(failed.locator(".fatsecret-panel .badge")).to_have_text("failed")
    expect(failed.get_by_text("Last error: Deterministic FatSecret test failure")).to_be_visible()
    expect(failed.get_by_text("Create new food in FatSecret", exact=True)).to_be_visible()

    assert editor_site.fatsecret_client.snapshot() == []


@pytest.mark.parametrize("role", ["readonly", "member", "admin"])
def test_recipe_ui_real_route_role_action_boundaries(
    open_authenticated_page,
    editor_site: EditorSite,
    role: str,
) -> None:
    can_mutate = role in {"member", "admin"}
    catalogue = open_authenticated_page(
        "/recipes?view=all", role=role, width=1440, height=900
    )
    expect(catalogue.get_by_role("link", name="New recipe")).to_have_count(
        1 if can_mutate else 0
    )
    if can_mutate:
        assert catalogue.locator("[data-recipe-category-trigger]").count() > 0
        assert catalogue.locator("[data-recipe-organization-trigger]").count() > 0
        assert catalogue.locator("[data-recipe-delete-trigger]").count() > 0
    else:
        expect(catalogue.locator("[data-recipe-category-trigger]")).to_have_count(0)
        expect(catalogue.locator("[data-recipe-organization-trigger]")).to_have_count(0)
        expect(catalogue.locator("[data-recipe-delete-trigger]")).to_have_count(0)
        expect(catalogue.locator("[data-recipe-archive-trigger]")).to_have_count(0)
    expect(catalogue.locator("[data-version-delete-trigger]")).to_have_count(0)

    history = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_5')}",
        role=role,
        width=1440,
        height=900,
    )
    if can_mutate:
        assert history.locator("[data-version-delete-trigger]").count() > 0
    else:
        expect(history.locator("[data-version-delete-trigger]")).to_have_count(0)
    expect(history.locator("[data-recipe-delete-trigger]")).to_have_count(0)

    read = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}",
        role=role,
        width=1440,
        height=900,
    )
    expected_forms = 1 if can_mutate else 0
    expect(read.locator('form[action$="/post-to-telegram"]')).to_have_count(
        expected_forms
    )
    expect(read.locator('form[action$="/export-fatsecret"]')).to_have_count(
        expected_forms
    )
    expect(read.locator('form[action$="/fatsecret-diary"]')).to_have_count(
        expected_forms
    )
    expect(read.locator("[data-recipe-delete-trigger]")).to_have_count(0)
    expect(read.locator("[data-version-delete-trigger]")).to_have_count(0)

    admin_links = catalogue.locator(
        'a[href="/admin/users"], a[href="/admin/integrations"], '
        'a[href="/admin/food-reviews"]'
    )
    admin_hrefs = admin_links.evaluate_all(
        "links => links.map(link => new URL(link.href).pathname).sort()"
    )
    assert admin_hrefs == (
        [
            "/admin/food-reviews",
            "/admin/integrations",
            "/admin/users",
        ]
        if role == "admin"
        else []
    )
    expect(
        catalogue.locator(
            'nav[aria-label="Primary navigation"] '
            'a[href="/recipes"][aria-current="page"]'
        )
    ).to_have_count(1)
    logout_forms = catalogue.locator('form[action="/logout"]')
    _assert_native_post_form(logout_forms, "/logout")


def test_stage_2_version_read_adopts_the_shared_recipe_components(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    version_id = editor_site.version_id(5)
    family_id = editor_site.family_id("rows_5")
    query = urlencode(
        {
            "recipe_saved": "updated",
            "telegram_sync": "posted",
            "fatsecret_sync_error": "Frozen FatSecret error",
        }
    )
    read = open_authenticated_page(
        f"/versions/{version_id}?{query}", width=1440, height=900
    )
    root = read.locator("[data-recipe-version-read]")
    expect(root).to_have_count(1)
    expect(read.locator("body.recipe-shell.recipe-version-read")).to_have_count(1)

    header = root.locator(".page-header.recipe-page-header[data-version-header]")
    expect(header).to_have_count(1)
    expect(header.locator("h1")).to_have_text("Editor fixture rows_5 v1")
    breadcrumb = header.locator('nav[aria-label="Breadcrumb"]')
    expect(breadcrumb).to_have_count(1)
    expect(breadcrumb.locator('[aria-current="page"]')).to_have_text(
        "Editor fixture rows_5 v1"
    )
    expect(
        breadcrumb.locator(f'a.btn[href="/recipes/{family_id}"]')
    ).to_have_text(re.compile("Back to other versions"))
    status = header.get_by_text("confirmed", exact=True)
    expect(status).to_have_count(1)
    assert {
        "badge",
        "bg-green-lt",
        "text-green-lt-fg",
    }.issubset(set((status.get_attribute("class") or "").split()))

    alerts = root.locator(".recipe-editor-alerts > .alert")
    expect(alerts).to_have_count(4)
    assert [text.strip() for text in alerts.all_inner_texts()] == [
        "Version updated and nutrition recalculated.",
        "Posted to Telegram.",
        "Frozen FatSecret error",
        (
            "This version was updated locally. Synchronize the outdated external "
            "copies when you are ready."
        ),
    ]
    assert alerts.evaluate_all(
        "items => items.map(item => [item.getAttribute('role'), item.className])"
    ) == [
        ["status", "alert alert-success"],
        ["status", "alert alert-success"],
        ["alert", "alert alert-danger"],
        ["status", "alert alert-warning"],
    ]
    expect(root.locator(".notice, .status-badge, .metrics-section")).to_have_count(0)

    read_metrics = root.locator('section.card[aria-label="Nutrition per 100 g"]')
    expect(read_metrics).to_have_count(1)
    expect(read_metrics.locator("[data-macro-value][data-macro-scale]")).to_have_count(4)
    expect(read_metrics.locator("[data-draft-live-metrics]")).to_have_count(0)
    expect(root.locator("[data-recipe-totals-dialog]")).to_have_count(1)

    editor = open_authenticated_page(
        f"/versions/{version_id}?edit=1", width=1440, height=900
    )
    metric_projection = """
        items => items.map(item => ({
          label: item.querySelector('.small')?.textContent.trim(),
          value: item.getAttribute('data-macro-value'),
          scale: item.getAttribute('data-macro-scale'),
        }))
    """
    assert read_metrics.locator("[data-macro-value]").evaluate_all(
        metric_projection
    ) == editor.locator(
        '[data-draft-live-metrics] [data-macro-value]'
    ).evaluate_all(metric_projection)
    assert _canonical_recipe_dom(
        root.locator("[data-recipe-totals-dialog]")
    ) == _canonical_recipe_dom(editor.locator("[data-recipe-totals-dialog]"))

    organization_version_id = editor_site.history_versions(5)[-1]
    organization = open_authenticated_page(
        f"/versions/{organization_version_id}",
        role="readonly",
        width=1440,
        height=900,
    )
    organization_header = organization.locator("[data-version-header]")
    expect(organization_header.get_by_text("archived", exact=True)).to_have_count(1)
    chips = organization_header.locator(".recipe-organization-chips .badge")
    assert [text.strip() for text in chips.all_inner_texts()] == [
        "Dinner",
        "Batch cook",
        "versions-5",
        "weeknight",
    ]


@pytest.mark.parametrize("ingredient_count", ROW_COUNTS)
def test_stage_2_version_read_has_one_semantic_item_per_ingredient(
    open_authenticated_page,
    editor_site: EditorSite,
    ingredient_count: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(ingredient_count)}",
        width=768,
        height=900,
    )
    root = page.locator("[data-recipe-version-read]")
    ingredient_list = root.locator("[data-version-ingredients]")
    ingredients = ingredient_list.locator("[data-version-ingredient]")
    expect(ingredient_list).to_have_count(1)
    expect(ingredients).to_have_count(ingredient_count)
    ledger_head = root.locator(".version-read-ingredient-ledger-head")
    expect(ledger_head).to_be_visible()
    assert ledger_head.locator(
        ".version-read-ingredient-ledger-metrics > span"
    ).all_text_contents() == ["Mass", "Kcal", "Protein", "Fat", "Carbs", "Total"]
    expect(ingredient_list.locator('a[href^="/foods/"]')).to_have_count(
        ingredient_count
    )
    assert ingredients.evaluate_all(
        """
        items => items.map(item =>
          Array.from(item.querySelectorAll('dt'), term => term.textContent.trim())
        )
        """
    ) == [
        ["Mass", "Kcal", "Protein", "Fat", "Carbs", "Total"]
        for _ in range(ingredient_count)
    ]
    expect(root.locator("[data-recipe-instructions]")).to_have_text(
        "Mix, cook, and cool."
    )
    if ingredient_count >= 5:
        expect(ingredient_list).to_contain_text(LONG_ENGLISH_NAME)
        expect(ingredient_list).to_contain_text(LONG_RUSSIAN_NAME)
        archived_link = ingredient_list.locator(
            f'a[href="/foods/{editor_site.food_ids["archived"]}"]'
        )
        expect(archived_link).to_have_count(1)
        expect(
            archived_link.locator("xpath=following-sibling::*[normalize-space()='Archived']")
        ).to_be_visible()
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)


@pytest.mark.parametrize("role", ["readonly", "member", "admin"])
def test_stage_2_version_read_preserves_exact_role_and_native_form_contracts(
    open_authenticated_page,
    editor_site: EditorSite,
    role: str,
) -> None:
    version_id = editor_site.version_id(5)
    family_id = editor_site.family_id("rows_5")
    page = open_authenticated_page(
        f"/versions/{version_id}?edit=1" if role == "readonly" else f"/versions/{version_id}",
        role=role,
        width=1440,
        height=900,
    )
    root = page.locator("[data-recipe-version-read]")
    expect(root).to_have_count(1)
    expect(root.locator("[data-draft-form]")).to_have_count(0)
    expect(root.locator(f'a[href="/recipes/{family_id}"]')).to_have_count(1)
    can_mutate = role in {"member", "admin"}
    expect(root.locator(f'a[href="/versions/{version_id}?edit=1"]')).to_have_count(
        1 if can_mutate else 0
    )

    forms = {
        "telegram": root.locator(
            f'form[action="/versions/{version_id}/post-to-telegram"]'
        ),
        "fatsecret": root.locator(
            f'form[action="/versions/{version_id}/export-fatsecret"]'
        ),
        "diary": root.locator(
            f'form[action="/versions/{version_id}/fatsecret-diary"]'
        ),
    }
    for form in forms.values():
        expect(form).to_have_count(1 if can_mutate else 0)
    if can_mutate:
        for form_name in ("telegram", "fatsecret"):
            form = forms[form_name]
            _assert_native_post_form(form, urlsplit(form.get_attribute("action") or "").path)
            entries = _ordered_form_entries(form)
            assert len(entries) == 1
            assert entries[0][0] == "csrf_token"
            assert entries[0][1]
        diary = forms["diary"]
        _assert_native_post_form(diary, f"/versions/{version_id}/fatsecret-diary")
        submitters = diary.locator('button[type="submit"][name="meal"]')
        assert submitters.evaluate_all(
            "buttons => buttons.map(button => button.value)"
        ) == ["breakfast", "lunch", "dinner"]
        for meal in ("breakfast", "lunch", "dinner"):
            assert diary.locator(f'button[value="{meal}"]').evaluate(
                """
                button => Array.from(
                  new FormData(button.form, button).entries(),
                  ([name, value]) => [name, String(value)],
                )
                """
            ) == [
                ["csrf_token", diary.locator('input[name="csrf_token"]').input_value()],
                ["meal", meal],
            ]

    expect(root.locator("[data-recipe-category-trigger]")).to_have_count(0)
    expect(root.locator("[data-recipe-organization-trigger]")).to_have_count(0)
    expect(root.locator("[data-recipe-delete-trigger]")).to_have_count(0)
    expect(root.locator("[data-version-delete-trigger]")).to_have_count(0)
    expect(root.locator('form[action$="/delete"]')).to_have_count(0)
    expect(page.locator('form[action="/logout"]')).to_have_count(1)
    admin_links = page.locator(
        'a[href="/admin/users"], a[href="/admin/integrations"], '
        'a[href="/admin/food-reviews"]'
    )
    expect(admin_links).to_have_count(3 if role == "admin" else 0)


def test_stage_2_external_form_pending_state_preserves_meal_and_blocks_duplicates(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}", width=390, height=844
    )
    form = page.locator(
        f'form[action="/versions/{editor_site.version_id(5)}/fatsecret-diary"]'
    )
    expect(form).to_have_attribute("data-version-external-form", "")
    result = form.evaluate(
        """
        form => {
          const payloads = [];
          form.addEventListener('submit', event => {
            if (!event.defaultPrevented) {
              payloads.push(Array.from(
                new FormData(form).entries(),
                ([name, value]) => [name, String(value)],
              ));
            }
            event.preventDefault();
          });
          const submitter = form.querySelector('button[value="lunch"]');
          const first = new SubmitEvent('submit', {
            bubbles: true,
            cancelable: true,
            submitter,
          });
          form.dispatchEvent(first);
          const duplicate = new SubmitEvent('submit', {
            bubbles: true,
            cancelable: true,
            submitter,
          });
          form.dispatchEvent(duplicate);
          return {
            payload: payloads[0],
            duplicatePrevented: duplicate.defaultPrevented,
            pending: form.getAttribute('data-submit-pending'),
            busy: form.getAttribute('aria-busy'),
            disabled: Array.from(
              form.querySelectorAll('button[type="submit"]'),
              button => button.disabled,
            ),
            mirror: Array.from(
              form.querySelectorAll('[data-pending-submitter-mirror]'),
              input => [input.name, input.value],
            ),
            status: form.querySelector('[data-submit-status]')?.textContent.trim(),
          };
        }
        """
    )
    csrf = form.locator('input[name="csrf_token"]').input_value()
    assert result == {
        "payload": [["csrf_token", csrf], ["meal", "lunch"]],
        "duplicatePrevented": True,
        "pending": "true",
        "busy": "true",
        "disabled": [True, True, True],
        "mirror": [["meal", "lunch"]],
        "status": "Submitting...",
    }


def test_stage_2_version_read_copy_and_macro_controllers_are_page_scoped(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}", width=390, height=844
    )
    page.evaluate(
        """
        () => Object.defineProperty(navigator, 'clipboard', {
          configurable: true,
          value: {
            writeText: async text => {
              document.documentElement.dataset.copiedRecipeText = text;
            },
          },
        })
        """
    )
    page.get_by_text("Telegram preview", exact=True).click()
    copy = page.locator("[data-copy-preview]")
    copy.click()
    expect(page.locator("[data-copy-status]")).to_have_text("Copied")
    assert "Editor fixture rows_5" in page.locator("html").get_attribute(
        "data-copied-recipe-text"
    )
    macro_items = page.locator("[data-recipe-version-read] [data-macro-value]")
    expect(macro_items).to_have_count(4)
    assert macro_items.evaluate_all(
        "items => items.every(item => item.dataset.macroReady === 'true')"
    )
    assert page.locator("[data-recipe-version-read]").get_attribute(
        "data-version-read-ready"
    ) == "true"


@pytest.mark.parametrize("width", [390, 1440])
def test_stage_2_version_read_skip_link_and_totals_dialog_focus_lifecycle(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    page.evaluate(
        "document.activeElement instanceof HTMLElement && document.activeElement.blur()"
    )
    page.keyboard.press("Tab")
    skip_link = page.get_by_role("link", name="Skip to main content")
    expect(skip_link).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#main-content")).to_be_focused()

    trigger = page.locator("[data-recipe-totals-open]")
    dialog = page.locator("[data-recipe-totals-dialog]")
    close = dialog.locator("[data-recipe-totals-close]")
    expect(dialog).to_be_hidden()
    trigger.click()
    expect(dialog).to_be_visible()
    expect(close).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()

    trigger.click()
    expect(close).to_be_focused()
    dialog.evaluate(
        "dialog => dialog.dispatchEvent(new MouseEvent('click', { bubbles: true }))"
    )
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    trigger.click()
    close.click()
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    _assert_unique_dom_ids(page)


@pytest.mark.parametrize("width", VIEWPORTS)
def test_stage_2_version_read_targets_long_content_and_overflow(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(20)}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    root = page.locator("[data-recipe-version-read]")
    expect(root).to_be_visible()
    expect(root.locator("h1")).to_have_count(1)
    expect(root.locator("[data-version-ingredient]")).to_have_count(20)
    expect(root).to_contain_text(LONG_ENGLISH_NAME)
    expect(root).to_contain_text(LONG_RUSSIAN_NAME)
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)

    first_metrics = root.locator("[data-version-ingredient]").first.locator(
        ".version-read-ingredient-metrics"
    )
    metric_layout = first_metrics.evaluate(
        """
        metrics => {
          const columns = getComputedStyle(metrics).gridTemplateColumns
            .trim().split(/\\s+/).filter(Boolean);
          const valueTops = Array.from(
            metrics.querySelectorAll('dd'),
            value => value.getBoundingClientRect().top,
          );
          return { columns: columns.length, valueTops };
        }
        """
    )
    assert metric_layout["columns"] == 6, metric_layout
    assert max(metric_layout["valueTops"]) - min(metric_layout["valueTops"]) <= 1
    ledger_head = root.locator(".version-read-ingredient-ledger-head")
    if width >= 768:
        expect(ledger_head).to_be_visible()
    else:
        expect(ledger_head).to_be_hidden()

    controls = page.locator(
        'nav[aria-label="Primary navigation"] a:visible, '
        '.recipe-shell-header button:visible, '
        '[data-recipe-version-read] a.btn:visible, '
        '[data-recipe-version-read] button:visible, '
        '[data-recipe-version-read] summary:visible'
    )
    assert controls.count() > 8
    for index in range(controls.count()):
        box = controls.nth(index).bounding_box()
        assert box is not None
        assert box["width"] >= 44, controls.nth(index).evaluate("el => el.outerHTML")
        assert box["height"] >= 44, controls.nth(index).evaluate("el => el.outerHTML")
        assert box["x"] >= 0
        assert box["x"] + box["width"] <= width + 0.5

    long_text_styles = root.locator("h1, [data-version-ingredient] h3").evaluate_all(
        """
        elements => elements.map(element => {
          const style = getComputedStyle(element);
          return [style.whiteSpace, style.textOverflow, style.overflowX];
        })
        """
    )
    assert all(
        white_space != "nowrap"
        and text_overflow != "ellipsis"
        and overflow_x != "hidden"
        for white_space, text_overflow, overflow_x in long_text_styles
    )


@pytest.mark.parametrize(
    ("width", "expected_columns"),
    [(1024, 1), (1199, 1), (1200, 2), (1440, 2)],
)
def test_stage_2_version_read_uses_the_measured_1200px_two_column_breakpoint(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
    expected_columns: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(20)}", width=width, height=900
    )
    layout = page.locator("[data-version-read-layout]")
    main = layout.locator("[data-version-read-main]")
    aside = layout.locator("[data-version-read-aside]")
    expect(layout).to_have_count(1)
    expect(main).to_have_count(1)
    expect(aside).to_have_count(1)
    main_box = main.bounding_box()
    aside_box = aside.bounding_box()
    assert main_box is not None and aside_box is not None
    measurements = {"main": main_box, "aside": aside_box, "viewport": width}
    if expected_columns == 1:
        assert abs(main_box["x"] - aside_box["x"]) <= 1, measurements
        assert abs(main_box["width"] - aside_box["width"]) <= 1, measurements
        assert aside_box["y"] > main_box["y"] + 44, measurements
    else:
        assert abs(main_box["y"] - aside_box["y"]) <= 1, measurements
        assert main_box["x"] + main_box["width"] < aside_box["x"], measurements
        assert main_box["width"] >= 600, measurements
        assert aside_box["width"] >= 300, measurements
    _assert_no_document_overflow(page)


@pytest.mark.parametrize(
    ("width", "expected_layout"),
    [
        (320, "card"),
        (390, "card"),
        (768, "card"),
        (1024, "card"),
        (1199, "card"),
        (1200, "ledger"),
        (1440, "ledger"),
    ],
)
def test_stage_3_history_uses_measured_1200px_ledger_breakpoint_without_overflow(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
    expected_layout: str,
) -> None:
    family_id = editor_site.family_id("history_20")
    page = open_authenticated_page(
        f"/recipes/{family_id}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    root = page.locator("[data-recipe-history]")
    expect(root).to_be_visible()
    expect(page.locator("main#main-content")).to_have_count(1)
    expect(root.locator("h1")).to_have_count(1)
    expect(root.locator("[data-history-list]")).to_have_count(1)
    expect(root.locator("[data-recipe-version-item]")).to_have_count(20)
    breadcrumb = root.locator('nav[aria-label="Breadcrumb"]')
    expect(breadcrumb).to_have_count(1)
    expect(breadcrumb.locator('a[href="/recipes"]')).to_have_count(1)
    expect(breadcrumb.locator('[aria-current="page"]')).to_contain_text(
        "History fixture 20"
    )
    expect(
        page.locator(
            'nav[aria-label="Primary navigation"] a[href="/recipes"]'
            '[aria-current="page"]'
        )
    ).to_have_count(1)

    first_item = root.locator("[data-recipe-version-item]").first
    measurement = first_item.evaluate(
        """
        item => {
          const columns = getComputedStyle(item).gridTemplateColumns
            .trim().split(/\\s+/).filter(Boolean);
          const link = item.querySelector('a[href^="/versions/"]')?.getBoundingClientRect();
          const metrics = item.querySelector('.recipe-summary-metrics')?.getBoundingClientRect();
          return {
            display: getComputedStyle(item).display,
            columnCount: columns.length,
            link: link && {x: link.x, y: link.y, width: link.width, height: link.height},
            metrics: metrics && {
              x: metrics.x, y: metrics.y, width: metrics.width, height: metrics.height,
            },
          };
        }
        """
    )
    assert measurement["display"] == "grid", measurement
    assert measurement["link"] is not None and measurement["metrics"] is not None
    ledger_head = root.locator(".recipe-history-ledger-head")
    if expected_layout == "card":
        expect(ledger_head).to_be_hidden()
        assert measurement["columnCount"] >= 2, measurement
        assert (
            measurement["metrics"]["y"]
            >= measurement["link"]["y"] + measurement["link"]["height"] - 1
        ), measurement
    else:
        expect(ledger_head).to_be_visible()
        assert measurement["columnCount"] >= 4, measurement
        link_center = measurement["link"]["y"] + measurement["link"]["height"] / 2
        metrics_center = (
            measurement["metrics"]["y"] + measurement["metrics"]["height"] / 2
        )
        assert abs(metrics_center - link_center) <= 1, measurement

    title_styles = root.locator("h1").evaluate(
        """
        element => {
          const style = getComputedStyle(element);
          return [style.whiteSpace, style.textOverflow, style.overflowX];
        }
        """
    )
    assert title_styles[0] != "nowrap"
    assert title_styles[1] != "ellipsis"
    assert title_styles[2] != "hidden"
    expect(root).to_contain_text(LONG_ENGLISH_NAME)
    expect(root).to_contain_text(LONG_RUSSIAN_NAME)

    visible_targets = page.locator(
        'nav[aria-label="Primary navigation"] a:visible, '
        '.recipe-shell-header button:visible, '
        '[data-recipe-history] a:visible, '
        '[data-recipe-history] button:visible, '
        '[data-recipe-history] select:visible'
    )
    assert visible_targets.count() > 20
    for index in range(visible_targets.count()):
        target = visible_targets.nth(index)
        box = target.bounding_box()
        assert box is not None
        assert box["width"] >= 44, target.evaluate("element => element.outerHTML")
        assert box["height"] >= 44, target.evaluate("element => element.outerHTML")
        assert box["x"] >= -0.5
        assert box["x"] + box["width"] <= width + 0.5

    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)


@pytest.mark.parametrize("width", [320, 390])
@pytest.mark.parametrize("role", ["member", "readonly"])
def test_stage_3_history_mobile_header_matches_refined_penpot_layout(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
    role: str,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_5')}",
        role=role,
        width=width,
        height=844,
    )
    root = page.locator("[data-recipe-history]")
    header = root.locator(".recipe-history-family-header")
    title = header.locator("h1")
    category = header.locator("[data-recipe-category]")
    organization = header.locator("[data-recipe-organization-display]")
    archived = header.locator(".recipe-page-title-line > .badge")
    action = header.locator("[data-recipe-organization-trigger]")
    card = root.locator(".recipe-history-card")

    expect(category).to_be_visible()
    expect(organization).to_be_hidden()
    expect(archived).to_be_hidden()
    expect(action).to_have_count(1 if role == "member" else 0)

    measurements = page.evaluate(
        """
        ({header, title, category, action, card, shell}) => {
          const rect = element => {
            const box = element.getBoundingClientRect();
            return {x: box.x, y: box.y, width: box.width, height: box.height,
                    right: box.right, bottom: box.bottom};
          };
          return {
            header: rect(header),
            title: rect(title),
            category: rect(category),
            action: action ? rect(action) : null,
            card: rect(card),
            shell: rect(shell),
            titleFontSize: parseFloat(getComputedStyle(title).fontSize),
          };
        }
        """,
        {
            "header": header.element_handle(),
            "title": title.element_handle(),
            "category": category.element_handle(),
            "action": action.element_handle() if role == "member" else None,
            "card": card.element_handle(),
            "shell": page.locator(".recipe-shell-header").element_handle(),
        },
    )

    assert measurements["header"]["y"] - measurements["shell"]["bottom"] <= 9
    assert abs(measurements["titleFontSize"] - 19) <= 0.1
    assert abs(measurements["card"]["x"] - 8) <= 1
    assert abs(width - measurements["card"]["right"] - 8) <= 1
    assert abs(width - measurements["category"]["right"] - 8) <= 1
    header_gap = measurements["card"]["y"] - measurements["header"]["bottom"]
    assert 6 <= header_gap <= 10, measurements

    if role == "member":
        action_box = measurements["action"]
        assert action_box is not None
        assert abs(action_box["width"] - 96) <= 1
        assert abs(width - action_box["right"] - 8) <= 1
        assert action_box["x"] - measurements["title"]["right"] >= 7
        assert abs(action_box["y"] - measurements["title"]["y"]) <= 1
        assert 3 <= action_box["y"] - measurements["category"]["bottom"] <= 5
    else:
        assert measurements["title"]["width"] >= width - 17

    _assert_no_document_overflow(page)


@pytest.mark.parametrize("width", [320, 390])
def test_stage_3_history_short_title_keeps_mobile_header_compact(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('rows_1')}",
        role="member",
        width=width,
        height=844,
    )
    header = page.locator(".recipe-history-family-header")
    title = header.locator("h1")
    action = header.locator("[data-recipe-organization-trigger]")
    card = page.locator(".recipe-history-card")

    title_box = title.bounding_box()
    action_box = action.bounding_box()
    header_box = header.bounding_box()
    card_box = card.bounding_box()
    assert title_box is not None
    assert action_box is not None
    assert header_box is not None
    assert card_box is not None

    assert abs(action_box["width"] - 96) <= 1
    assert abs(action_box["y"] - title_box["y"]) <= 1
    assert (
        abs(
            header_box["y"]
            + header_box["height"]
            - action_box["y"]
            - action_box["height"]
        )
        <= 1
    )
    assert 6 <= card_box["y"] - header_box["y"] - header_box["height"] <= 10
    _assert_no_document_overflow(page)


@pytest.mark.parametrize("width", [768, 1024, 1440])
def test_stage_3_history_desktop_action_aligns_with_recipe_title(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_5')}",
        role="member",
        width=width,
        height=900,
    )
    header = page.locator(".recipe-history-family-header")
    title = header.locator("h1")
    action = header.locator("[data-recipe-organization-trigger]")
    card = page.locator(".recipe-history-card")

    title_box = title.bounding_box()
    action_box = action.bounding_box()
    header_box = header.bounding_box()
    card_box = card.bounding_box()
    assert title_box is not None
    assert action_box is not None
    assert header_box is not None
    assert card_box is not None

    assert abs(action_box["y"] - title_box["y"]) <= 1
    assert action_box["x"] - title_box["x"] - title_box["width"] >= 15
    assert 15 <= card_box["y"] - header_box["y"] - header_box["height"] <= 17
    _assert_no_document_overflow(page)


@pytest.mark.parametrize("role", ["readonly", "member", "admin"])
def test_stage_3_history_preserves_exact_role_and_destructive_boundaries(
    open_authenticated_page,
    editor_site: EditorSite,
    role: str,
) -> None:
    family_id = editor_site.family_id("history_5")
    version_ids = editor_site.history_versions(5)
    page = open_authenticated_page(
        f"/recipes/{family_id}", role=role, width=1440, height=900
    )
    root = page.locator("[data-recipe-history]")
    items = root.locator("[data-recipe-version-item]")
    can_mutate = role in {"member", "admin"}
    expect(items).to_have_count(5)
    expect(root.locator("[data-recipe-delete-trigger]")).to_have_count(0)
    expect(root.locator("[data-recipe-archive-trigger]")).to_have_count(0)
    expect(root.locator("[data-version-delete-form]")).to_have_count(
        1 if can_mutate else 0
    )
    expect(root.locator("[data-recipe-category-trigger]")).to_have_count(0)
    expect(root.locator("[data-recipe-organization-trigger]")).to_have_count(
        1 if can_mutate else 0
    )
    expect(root.locator("[data-recipe-organization-dialog]")).to_have_count(
        1 if can_mutate else 0
    )
    expect(root.locator("[data-version-delete-dialog]")).to_have_count(
        1 if can_mutate else 0
    )
    expect(root.locator("[data-version-delete-trigger]")).to_have_count(
        5 if can_mutate else 0
    )

    for index, version_id in enumerate(version_ids, start=1):
        item = items.filter(has=page.locator(f'a[href="/versions/{version_id}"]'))
        trigger = item.locator("[data-version-delete-trigger]")
        expect(trigger).to_have_count(1 if can_mutate else 0)
        if can_mutate:
            expect(trigger).to_have_attribute(
                "data-delete-action",
                f"/recipes/{family_id}/versions/{version_id}/delete",
            )
            expect(trigger).to_have_attribute("data-version-number", str(index))
            expect(trigger).to_have_attribute("aria-label", f"Delete version {index}")

    if can_mutate:
        organization_trigger = root.locator("[data-recipe-organization-trigger]")
        expect(organization_trigger).to_have_attribute(
            "data-organization-action", f"/recipes/{family_id}/organization"
        )
        assert json.loads(
            organization_trigger.get_attribute("data-recipe-tags") or "null"
        ) == ["versions-5", "weeknight"]
        assert json.loads(
            organization_trigger.get_attribute("data-planning-labels") or "null"
        ) == ["Dinner", "Batch cook"]
    else:
        expect(root.locator('form[action$="/organization"]')).to_have_count(0)
        expect(root.locator('form[action*="/versions/"][action$="/delete"]')).to_have_count(0)


def test_stage_3_history_preserves_exact_comparison_get_contract_and_errors(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    family_id = editor_site.family_id("history_5")
    version_ids = editor_site.history_versions(5)
    from_version, to_version = version_ids[-2:]
    page = open_authenticated_page(f"/recipes/{family_id}", width=1440, height=900)
    compare_link = page.get_by_role("link", name="Compare versions")
    expect(compare_link).to_have_attribute(
        "href",
        f"/recipes/{family_id}?from_version={from_version}"
        f"&to_version={to_version}#version-comparison",
    )
    compare_link.click()
    expect(page).to_have_url(
        re.compile(
            rf"/recipes/{family_id}\?from_version={from_version}"
            rf"&to_version={to_version}#version-comparison$"
        )
    )
    root = page.locator("[data-recipe-history]")
    comparison = root.locator("[data-version-comparison]")
    expect(comparison).to_have_count(1)
    form = comparison.locator("form")
    expect(form).to_have_count(1)
    assert form.get_attribute("method").lower() == "get"
    assert form.get_attribute("action") == f"/recipes/{family_id}#version-comparison"
    assert _ordered_form_entries(form) == [
        ["from_version", from_version],
        ["to_version", to_version],
    ]
    assert form.locator('select[name="from_version"] option').evaluate_all(
        "options => options.map(option => option.value)"
    ) == version_ids
    assert form.locator('select[name="to_version"] option').evaluate_all(
        "options => options.map(option => option.value)"
    ) == version_ids
    expect(form.get_by_role("button", name="Compare")).to_have_count(1)
    expect(
        comparison.get_by_role("link", name="Close comparison")
    ).to_have_attribute("href", f"/recipes/{family_id}")
    expect(comparison.locator(f'a[href="/versions/{from_version}"]')).to_have_count(1)
    expect(comparison.locator(f'a[href="/versions/{to_version}"]')).to_have_count(1)
    _assert_no_document_overflow(page)

    missing_pair = page.request.get(
        f"/recipes/{family_id}?from_version={from_version}", max_redirects=0
    )
    assert missing_pair.status == 400
    assert missing_pair.json() == {"detail": "Choose two recipe versions"}
    same_version = page.request.get(
        f"/recipes/{family_id}?from_version={from_version}&to_version={from_version}",
        max_redirects=0,
    )
    assert same_version.status == 400
    assert same_version.json() == {"detail": "Choose two different recipe versions"}
    foreign_version = editor_site.history_versions(1)[0]
    wrong_family = page.request.get(
        f"/recipes/{family_id}?from_version={from_version}&to_version={foreign_version}",
        max_redirects=0,
    )
    assert wrong_family.status == 404
    assert wrong_family.json() == {
        "detail": "Recipe version not found in this family"
    }


@pytest.mark.parametrize("width", [390, 1440])
def test_stage_3_history_organization_dialog_cancel_reset_and_focus(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    family_id = editor_site.family_id("history_5")
    page = open_authenticated_page(
        f"/recipes/{family_id}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    root = page.locator("[data-recipe-history]")
    expect(root).to_have_count(1)
    trigger = root.locator("[data-recipe-organization-trigger]")
    dialog = root.locator("[data-recipe-organization-dialog]")
    form = dialog.locator("[data-recipe-organization-form]")
    trigger.click()
    expect(dialog).to_be_visible()
    tags = form.locator("[data-recipe-organization-tags]")
    expect(tags).to_be_focused()
    _assert_native_post_form(form, f"/recipes/{family_id}/organization")
    expect(tags).to_have_value("versions-5, weeknight")
    checked_labels = form.locator('input[name="planning_labels"]:checked')
    assert checked_labels.evaluate_all(
        "inputs => inputs.map(input => input.value)"
    ) == ["Dinner", "Batch cook"]

    tags.fill("temporary, cancelled")
    form.locator('input[name="planning_labels"][value="Dinner"]').uncheck()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    trigger.click()
    expect(tags).to_have_value("versions-5, weeknight")
    expect(form.locator('input[name="planning_labels"][value="Dinner"]')).to_be_checked()
    dialog.evaluate(
        "dialog => dialog.dispatchEvent(new MouseEvent('click', { bubbles: true }))"
    )
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()


@pytest.mark.parametrize("width", [390, 1440])
def test_stage_3_history_version_delete_dialog_focus_pending_and_native_submit(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    family_id = editor_site.family_id("history_5")
    version_id = editor_site.history_versions(5)[1]
    page = open_authenticated_page(
        f"/recipes/{family_id}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    root = page.locator("[data-recipe-history]")
    expect(root).to_have_count(1)
    item = root.locator("[data-recipe-version-item]").filter(
        has=page.locator(f'a[href="/versions/{version_id}"]')
    )
    trigger = item.locator("[data-version-delete-trigger]")
    dialog = root.locator("[data-version-delete-dialog]")
    close = dialog.locator("[data-version-delete-close]").first
    form = dialog.locator("[data-version-delete-form]")

    trigger.click()
    expect(dialog).to_be_visible()
    expect(close).to_be_focused()
    expect(dialog.locator("[data-version-delete-name]")).to_have_text("v2")
    _assert_native_post_form(
        form, f"/recipes/{family_id}/versions/{version_id}/delete"
    )
    assert [name for name, _value in _ordered_form_entries(form)] == ["csrf_token"]
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    expect(form).to_have_attribute("action", "")
    expect(dialog.locator("[data-version-delete-name]")).to_have_text("")

    trigger.click()
    dialog.evaluate(
        "dialog => dialog.dispatchEvent(new MouseEvent('click', { bubbles: true }))"
    )
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()

    trigger.click()
    result = form.evaluate(
        """
        form => {
          const controllerPrevented = [];
          let nativeSubmissions = 0;
          form.addEventListener('submit', event => {
            controllerPrevented.push(event.defaultPrevented);
            if (!event.defaultPrevented) nativeSubmissions += 1;
            event.preventDefault();
          });
          const submitter = form.querySelector('button[type="submit"]');
          const first = new SubmitEvent('submit', {
            bubbles: true, cancelable: true, submitter,
          });
          form.dispatchEvent(first);
          const duplicate = new SubmitEvent('submit', {
            bubbles: true, cancelable: true, submitter,
          });
          form.dispatchEvent(duplicate);
          return {
            controllerPrevented,
            nativeSubmissions,
            duplicatePrevented: duplicate.defaultPrevented,
            formPending: form.getAttribute('data-submit-pending'),
            formBusy: form.getAttribute('aria-busy'),
            submitterDisabled: submitter.disabled,
            submitterBusy: submitter.getAttribute('aria-busy'),
            status: form.querySelector('[data-submit-status]')?.textContent.trim(),
          };
        }
        """
    )
    assert result == {
        "controllerPrevented": [False, True],
        "nativeSubmissions": 1,
        "duplicatePrevented": True,
        "formPending": "true",
        "formBusy": "true",
        "submitterDisabled": True,
        "submitterBusy": "true",
        "status": "Deleting version...",
    }


def test_stage_3_history_successfully_deletes_middle_disposable_version(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    family_id, version_ids = _create_disposable_history_family(editor_site, 3)
    deleted_version_id = version_ids[1]
    page = open_authenticated_page(f"/recipes/{family_id}", width=390, height=844)
    item = page.locator("[data-recipe-version-item]").filter(
        has=page.locator(f'a[href="/versions/{deleted_version_id}"]')
    )
    item.locator("[data-version-delete-trigger]").click()
    dialog = page.locator("[data-version-delete-dialog]")
    form = dialog.locator("[data-version-delete-form]")
    csrf = form.locator('input[name="csrf_token"]').input_value()
    expected_path = f"/recipes/{family_id}/versions/{deleted_version_id}/delete"
    with page.expect_request(
        lambda request: request.method == "POST"
        and urlsplit(request.url).path == expected_path
    ) as request_info:
        dialog.get_by_role("button", name="Delete version", exact=True).click()
    assert parse_qsl(request_info.value.post_data or "", keep_blank_values=True) == [
        ("csrf_token", csrf)
    ]
    expect(page).to_have_url(re.compile(rf"/recipes/{family_id}$"))
    expect(page.locator("[data-recipe-version-item]")).to_have_count(2)
    expect(page.locator(f'a[href="/versions/{deleted_version_id}"]')).to_have_count(0)

    async def remaining() -> tuple[bool, list[tuple[str, int]]]:
        async with editor_site.session_factory() as session:
            family = await session.get(RecipeFamily, UUID(family_id))
            versions = (
                await session.execute(
                    select(RecipeVersion)
                    .where(RecipeVersion.recipe_family_id == UUID(family_id))
                    .order_by(RecipeVersion.version_number)
                )
            ).scalars().all()
            return family is not None, [
                (str(version.id), version.version_number) for version in versions
            ]

    family_exists, remaining_versions = _run_async(remaining())
    assert family_exists is True
    assert remaining_versions == [(version_ids[0], 1), (version_ids[2], 2)]
    _remove_disposable_history_family(editor_site, family_id)


def test_stage_3_history_successfully_deletes_final_disposable_version_and_family(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    family_id, version_ids = _create_disposable_history_family(editor_site, 1)
    version_id = version_ids[0]

    async def add_cover() -> tuple[str, Path]:
        async with editor_site.session_factory() as session:
            family = await session.get(RecipeFamily, UUID(family_id))
            assert family is not None
            replacement = await editor_site.recipe_cover_service.replace_with_upload(
                family,
                image_bytes=_test_recipe_cover_bytes(),
                declared_mime_type="image/png",
            )
            await session.commit()
            return replacement.current_path, editor_site.recipe_cover_service.resolve_path(
                replacement.current_path
            )

    cover_path, cover_file = _run_async(add_cover())
    assert cover_path
    assert cover_file.is_file()
    page = open_authenticated_page(f"/recipes/{family_id}", width=1440, height=900)
    page.locator("[data-version-delete-trigger]").click()
    dialog = page.locator("[data-version-delete-dialog]")
    with page.expect_request(
        lambda request: request.method == "POST"
        and urlsplit(request.url).path
        == f"/recipes/{family_id}/versions/{version_id}/delete"
    ):
        dialog.get_by_role("button", name="Delete version", exact=True).click()
    expect(page).to_have_url(re.compile(r"/recipes$"))
    expect(page.locator("[data-recipe-history]")).to_have_count(0)

    async def deleted() -> tuple[bool, bool]:
        async with editor_site.session_factory() as session:
            family = await session.get(RecipeFamily, UUID(family_id))
            version = await session.get(RecipeVersion, UUID(version_id))
            return family is None, version is None

    assert _run_async(deleted()) == (True, True)
    assert not cover_file.exists()


def test_recipe_ui_stage_3_history_asset_inventory(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    family_id = editor_site.family_id("history_5")
    version_ids = editor_site.history_versions(5)
    expected_assets = (
        [
            "/static/vendor/tabler/1.4.0/tabler.min.css",
            "/static/recipe_shell_tabler.css",
            "/static/recipe_history_tabler.css",
        ],
        [
            "/static/vendor/tabler/1.4.0/tabler.min.js",
            "/static/recipe_history.js",
        ],
    )
    paths = [
        f"/recipes/{family_id}",
        f"/recipes/{family_id}?from_version={version_ids[-2]}"
        f"&to_version={version_ids[-1]}",
    ]
    for path in paths:
        page = open_authenticated_page(path, width=1024, height=900)
        assert _asset_paths(page) == expected_assets
        assert sorted(_loaded_css_js_paths(page)) == sorted(
            [*expected_assets[0], *expected_assets[1]]
        )
        assert "/static/app.css" not in _loaded_css_js_paths(page)
        assert "/static/app.js" not in _loaded_css_js_paths(page)
        statuses = page.evaluate(
            """
            async paths => Promise.all(paths.map(async path => {
              const response = await fetch(path, {cache: 'no-store'});
              return [path, response.status];
            }))
            """,
            [*expected_assets[0], *expected_assets[1]],
        )
        assert statuses == [
            [asset_path, 200]
            for asset_path in [*expected_assets[0], *expected_assets[1]]
        ]


def test_recipe_ui_stage_2_asset_inventory(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    unified_product_assets = (
        [
            "/static/vendor/tabler/1.4.0/tabler.min.css",
            "/static/recipe_shell_tabler.css",
            "/static/app.css",
        ],
        [
            "/static/vendor/tabler/1.4.0/tabler.min.js",
            "/static/app.js",
        ],
    )
    tabler_version_read_assets = (
        [
            "/static/vendor/tabler/1.4.0/tabler.min.css",
            "/static/recipe_shell_tabler.css",
            "/static/recipe_version_read_tabler.css",
        ],
        [
            "/static/vendor/tabler/1.4.0/tabler.min.js",
            "/static/recipe_version_read.js",
        ],
    )
    tabler_editor_assets = (
        [
            "/static/vendor/tabler/1.4.0/tabler.min.css",
            "/static/recipe_shell_tabler.css",
            "/static/recipe_editor_tabler.css",
        ],
        [
            "/static/vendor/tabler/1.4.0/tabler.min.js",
            "/static/app.js",
            "/static/recipe_editor_image.js",
        ],
    )
    cases = [
        (
            f"/versions/{editor_site.version_id(5)}",
            "member",
            tabler_version_read_assets,
        ),
        (
            f"/versions/{editor_site.version_id(5)}?edit=1",
            "member",
            tabler_editor_assets,
        ),
        (
            f"/versions/{editor_site.version_ids['save_draft']}",
            "member",
            tabler_editor_assets,
        ),
        (
            f"/versions/{editor_site.version_ids['save_draft']}?edit=1",
            "readonly",
            tabler_version_read_assets,
        ),
        ("/", "member", HOME_ASSETS),
        ("/foods", "member", unified_product_assets),
        ("/admin/users", "admin", unified_product_assets),
    ]
    for path, role, expected_assets in cases:
        page = open_authenticated_page(path, role=role, width=1024, height=900)
        assert _asset_paths(page) == expected_assets
        assert sorted(_loaded_css_js_paths(page)) == sorted(
            [*expected_assets[0], *expected_assets[1]]
        )
        asset_statuses = page.evaluate(
            """
            async (paths) => Promise.all(paths.map(async (path) => {
              const response = await fetch(path, { cache: 'no-store' });
              return [path, response.status];
            }))
            """,
            [*expected_assets[0], *expected_assets[1]],
        )
        assert asset_statuses == [
            [asset_path, 200]
            for asset_path in [*expected_assets[0], *expected_assets[1]]
        ]


def test_recipe_page_assets_are_exact_and_full_page_creation_uses_editor_assets(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    version_id = editor_site.version_id(5)
    family_id = editor_site.family_id("history_5")
    unified_product_assets = (
        [
            "/static/vendor/tabler/1.4.0/tabler.min.css",
            "/static/recipe_shell_tabler.css",
            "/static/app.css",
        ],
        [
            "/static/vendor/tabler/1.4.0/tabler.min.js",
            "/static/app.js",
        ],
    )
    recipe_assets = {
        "/": HOME_ASSETS,
        "/recipes?view=all": CATALOGUE_ASSETS,
        "/recipes/new": (
            [
                "/static/vendor/tabler/1.4.0/tabler.min.css",
                "/static/recipe_shell_tabler.css",
                "/static/recipe_editor_tabler.css",
            ],
            [
                "/static/vendor/tabler/1.4.0/tabler.min.js",
                "/static/app.js",
                "/static/recipe_editor_image.js",
            ],
        ),
        f"/recipes/{family_id}": (
            [
                "/static/vendor/tabler/1.4.0/tabler.min.css",
                "/static/recipe_shell_tabler.css",
                "/static/recipe_history_tabler.css",
            ],
            [
                "/static/vendor/tabler/1.4.0/tabler.min.js",
                "/static/recipe_history.js",
            ],
        ),
        f"/versions/{version_id}": (
            [
                "/static/vendor/tabler/1.4.0/tabler.min.css",
                "/static/recipe_shell_tabler.css",
                "/static/recipe_version_read_tabler.css",
            ],
            [
                "/static/vendor/tabler/1.4.0/tabler.min.js",
                "/static/recipe_version_read.js",
            ],
        ),
        f"/versions/{version_id}?edit=1": (
            [
                "/static/vendor/tabler/1.4.0/tabler.min.css",
                "/static/recipe_shell_tabler.css",
                "/static/recipe_editor_tabler.css",
            ],
            [
                "/static/vendor/tabler/1.4.0/tabler.min.js",
                "/static/app.js",
                "/static/recipe_editor_image.js",
            ],
        ),
    }
    for path, expected_assets in recipe_assets.items():
        page = open_authenticated_page(path, width=1024, height=900)
        assert _asset_paths(page) == expected_assets
        assert sorted(_loaded_css_js_paths(page)) == sorted(
            [*expected_assets[0], *expected_assets[1]]
        )
        loaded = [*expected_assets[0], *expected_assets[1]]
        assert "/static/recipe_create_legacy.css" not in loaded
        assert "/static/recipe_create_legacy.js" not in loaded

    out_of_scope_routes = (
        ("/login", "member"),
        ("/foods", "member"),
        (f"/foods/{editor_site.food_ids['english']}", "member"),
        ("/admin/users", "admin"),
        ("/admin/integrations", "admin"),
        ("/admin/food-reviews", "admin"),
    )
    for path, role in out_of_scope_routes:
        page = open_authenticated_page(path, role=role, width=1024, height=900)
        assert _asset_paths(page) == unified_product_assets
        assert all(
            asset
            not in {
                "/static/recipe_catalog_tabler.css",
                "/static/recipe_create_legacy.css",
                "/static/recipe_history_tabler.css",
                "/static/recipe_version_read_tabler.css",
                "/static/recipe_editor_tabler.css",
                "/static/recipe_catalog.js",
                "/static/recipe_create_legacy.js",
                "/static/recipe_history.js",
                "/static/recipe_version_read.js",
            }
            for asset in _loaded_css_js_paths(page)
        )


def test_shared_recipe_shell_has_explicit_page_asset_blocks() -> None:
    source = Path("app/web/templates/base_tabler.html").read_text(encoding="utf-8")
    for block_name in ("body_class", "page_styles", "content", "page_scripts"):
        assert f"{{% block {block_name}" in source
    assert "/static/recipe_shell_tabler.css" in source
    assert "/static/recipe_editor_tabler.css" not in source
    assert "/static/app.js" not in source


def test_migrated_recipe_templates_do_not_reference_retired_legacy_owners() -> None:
    template_root = Path("app/web/templates")
    migrated_templates = [
        template_root / "recipes.html",
        template_root / "recipe_detail.html",
        template_root / "version_detail.html",
        template_root / "_version_edit_tabler.html",
        template_root / "_version_read_tabler.html",
        *sorted((template_root / "components" / "recipes").glob("*.html")),
    ]
    source = "\n".join(
        template.read_text(encoding="utf-8") for template in migrated_templates
    )

    for retired_owner in (
        "recipes-page",
        "catalog-ledger",
        "compact-catalog-table",
        "recipe-catalog-table",
        "recipe-catalog-row",
        "recipe-mobile-summary",
        "recipe-family-page",
        "version-timeline-card",
        "version-ledger-table",
        "version-catalog-row",
        "version-mobile-summary",
        "mobile-ledger-summary",
        "version-page",
        "version-workspace",
        "recipe-editor-bottom-nav",
        "recipe-editor-navbar",
    ):
        assert retired_owner not in source, (
            f"migrated recipe markup reintroduced retired owner {retired_owner}"
        )


def test_global_script_does_not_reintroduce_retired_recipe_initializers() -> None:
    source = Path("app/web/static/app.js").read_text(encoding="utf-8")

    for retired_initializer in (
        "foodPickerId",
        "setupFoodPicker(",
        "setupSharedFoodSelector(",
        "setupLegacyIngredientEditor(",
        "setupRecipeOrganizationDialog(",
        "setupRecipeCategoryPicker(",
        "setupRecipeDeleteDialog(",
        "setupRecipeArchiveDialog(",
        "setupVersionDeleteDialog(",
        "setupTelegramPreviewCopy(",
        "setupVersionStickyLayout(",
        "recipe-editor-bottom-nav",
    ):
        assert retired_initializer not in source, (
            f"global script reintroduced retired recipe owner {retired_initializer}"
        )


def test_recipe_visual_environment_matches_the_approved_manifest(
    browser: Browser,
) -> None:
    path = Path("tests/visual_baselines/recipes/environment.json")
    if not path.exists():
        pytest.skip("No local screenshot environment manifest")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert platform.platform() == manifest["platform"]
    assert package_version("playwright") == manifest["playwright"]
    assert browser.version == manifest["chromium"]


@pytest.mark.parametrize(
    "template_name",
    [
        "foods.html",
        "food_detail.html",
        "login.html",
        "admin_users.html",
        "admin_integrations.html",
        "admin_food_reviews.html",
        "admin_food_review_detail.html",
        "telegram_food_resolver.html",
    ],
)
def test_out_of_scope_templates_remain_owned_by_the_legacy_shell(
    template_name: str,
) -> None:
    source = (Path("app/web/templates") / template_name).read_text(encoding="utf-8")
    assert '{% extends "base.html" %}' in source
    assert "base_tabler.html" not in source
    assert "page_styles" not in source
    assert "page_scripts" not in source
    assert "/static/recipe_" not in source


def test_dashboard_is_owned_by_the_recipe_tabler_shell() -> None:
    source = Path("app/web/templates/dashboard.html").read_text(encoding="utf-8")

    assert '{% extends "base_tabler.html" %}' in source
    assert '{% extends "base.html" %}' not in source
    assert "/static/recipe_catalog_tabler.css" in source
    assert "/static/recipe_home_tabler.css" in source
    assert "page_scripts" not in source
    assert "/static/app.js" not in source


@pytest.mark.parametrize("width", HOME_VIEWPORTS)
def test_home_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    _prepare_home_visual_state(editor_site)
    page = open_authenticated_page(
        "/", width=width, height=900 if width >= 768 else 844
    )
    expect(page.locator("[data-recipe-home]")).to_be_visible()
    expect(page.locator("[data-home-recipe-card]")).to_have_count(6)
    expect(page.get_by_role("link", name="New recipe")).to_be_visible()
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(page, f"tabler/home/home-{width}.png")


@pytest.mark.parametrize("width", [390, 1440])
def test_home_readonly_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    _prepare_home_visual_state(editor_site)
    page = open_authenticated_page(
        "/", role="readonly", width=width, height=900 if width >= 768 else 844
    )
    expect(page.locator("[data-recipe-home]")).to_be_visible()
    expect(page.locator("[data-home-recipe-card]")).to_have_count(6)
    expect(page.get_by_role("link", name="New recipe")).to_have_count(0)
    expect(page.locator("[data-recipe-actions-toggle]")).to_have_count(0)
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(page, f"tabler/home/home-{width}-readonly.png")


@pytest.mark.parametrize("width", RELEASE_VISUAL_VIEWPORTS)
def test_stage_2_version_read_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    expect(page.locator("[data-recipe-version-read]")).to_be_visible()
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        f"tabler/version-read/version-read-{width}.png",
    )


@pytest.mark.parametrize("width", CATALOGUE_VIEWPORTS)
def test_recipe_catalogue_active_member_card_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        "/recipes?view=all", width=width, height=900 if width >= 768 else 844
    )
    family_id = editor_site.family_id("history_20")
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    expect(item).to_be_visible()
    _pin_component_for_visual_capture(item)
    expect(item.locator("[data-recipe-cover-image]")).to_have_js_property(
        "complete", True
    )
    assert item.locator("[data-recipe-cover-image]").evaluate(
        "element => element.naturalWidth"
    ) == 1200
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        f"tabler/catalogue/cards/active-member-{width}.png",
        locator=item,
    )


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize(
    ("variant", "role", "family_key"),
    [
        ("archived-member", "member", "history_5"),
        ("active-readonly", "readonly", "history_20"),
    ],
)
def test_recipe_catalogue_card_role_and_archive_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
    variant: str,
    role: str,
    family_key: str,
) -> None:
    page = open_authenticated_page(
        "/recipes?view=all",
        role=role,
        width=width,
        height=900 if width >= 768 else 844,
    )
    family_id = editor_site.family_id(family_key)
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    expect(item).to_be_visible()
    _pin_component_for_visual_capture(item)
    if family_key == "history_20":
        expect(item.locator("[data-recipe-cover-image]")).to_have_js_property(
            "complete", True
        )
        assert item.locator("[data-recipe-cover-image]").evaluate(
            "element => element.naturalWidth"
        ) == 1200
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        f"tabler/catalogue/cards/{variant}-{width}.png",
        locator=item,
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_recipe_catalogue_active_menu_open_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        "/recipes?view=all", width=width, height=900 if width >= 768 else 844
    )
    family_id = editor_site.family_id("history_20")
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    expect(item).to_be_visible()
    _pin_component_for_visual_capture(item)
    expect(item.locator("[data-recipe-cover-image]")).to_have_js_property(
        "complete", True
    )
    assert item.locator("[data-recipe-cover-image]").evaluate(
        "element => element.naturalWidth"
    ) == 1200
    item.locator("[data-recipe-actions-toggle]").click()
    menu = item.locator("[data-recipe-actions-menu]")
    expect(menu).to_be_visible()
    _assert_no_document_overflow(page)
    region_id = f"recipe-menu-baseline-region-{width}"
    item.evaluate(
        """
        (item, regionId) => {
          const menu = item.querySelector('[data-recipe-actions-menu]');
          const itemBox = item.getBoundingClientRect();
          const menuBox = menu.getBoundingClientRect();
          const padding = 8;
          const left = Math.max(0, Math.min(itemBox.left, menuBox.left) - padding);
          const top = Math.max(0, Math.min(itemBox.top, menuBox.top) - padding);
          const right = Math.min(
            document.documentElement.clientWidth,
            Math.max(itemBox.right, menuBox.right) + padding,
          );
          const bottom = Math.max(itemBox.bottom, menuBox.bottom) + padding;
          const region = document.createElement('span');
          region.id = regionId;
          Object.assign(region.style, {
            position: 'absolute',
            display: 'block',
            left: `${left + window.scrollX}px`,
            top: `${top + window.scrollY}px`,
            width: `${right - left}px`,
            height: `${bottom - top}px`,
            pointerEvents: 'none',
          });
          document.body.append(region);
        }
        """,
        region_id,
    )
    _compare_recipe_screenshot(
        page,
        f"tabler/catalogue/cards/active-menu-open-{width}.png",
        locator=page.locator(f"#{region_id}"),
    )


@pytest.mark.parametrize("width", RELEASE_VISUAL_VIEWPORTS)
def test_stage_4_recipe_catalogue_visual_baseline(
    open_authenticated_page,
    width: int,
) -> None:
    page = open_authenticated_page(
        "/recipes", width=width, height=900 if width >= 768 else 844
    )
    page.locator("[data-catalog-search]").fill("Catalogue group 5 item")
    _compare_recipe_screenshot(
        page,
        f"tabler/catalogue/catalogue-{width}.png",
        max_differing_pixels=1,
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_recipe_catalogue_filter_panel_visual_baseline(
    open_authenticated_page,
    width: int,
) -> None:
    page = open_authenticated_page(
        "/recipes", width=width, height=900 if width >= 768 else 844
    )
    page.locator("[data-catalog-search]").fill("Catalogue group 5 item")
    toggle = page.locator("[data-catalog-filter-toggle]")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(page.locator("[data-catalog-filter-panel]")).to_be_visible()
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        f"tabler/catalogue/catalogue-{width}-filters-open.png",
    )


def test_stage_4_recipe_catalogue_mobile_bottom_visual_baseline(
    open_authenticated_page,
) -> None:
    page = open_authenticated_page("/recipes", width=390, height=844)
    page.locator("[data-catalog-search]").fill("Catalogue group 5 item")
    target = page.locator("[data-filter-row]:visible").last
    target.evaluate("element => element.scrollIntoView({ block: 'center' })")
    _compare_recipe_screenshot(
        page,
        "tabler/catalogue/catalogue-390-bottom.png",
    )


@pytest.mark.parametrize(
    "dialog_name", ["image", "category", "organization", "archive", "delete"]
)
def test_stage_4_recipe_catalogue_dialog_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
    dialog_name: str,
) -> None:
    page = open_authenticated_page("/recipes", width=390, height=844)
    selectors = {
        "image": (
            "[data-recipe-image-trigger]",
            "[data-recipe-image-dialog]",
        ),
        "category": (
            "[data-recipe-category-trigger]",
            "[data-recipe-category-dialog]",
        ),
        "organization": (
            "[data-recipe-organization-trigger]",
            "[data-recipe-organization-dialog]",
        ),
        "archive": (
            "[data-recipe-archive-trigger]",
            "[data-recipe-archive-dialog]",
        ),
        "delete": (
            "[data-recipe-delete-trigger]",
            "[data-recipe-delete-dialog]",
        ),
    }
    trigger_selector, dialog_selector = selectors[dialog_name]
    family_id = editor_site.family_id("history_20")
    item = page.locator("[data-recipe-family-item]").filter(
        has=page.locator(f'a[href="/recipes/{family_id}"]')
    )
    expect(item).to_be_visible()
    item.evaluate(
        "element => element.scrollIntoView({ block: 'center', inline: 'nearest' })"
    )
    item.locator("[data-recipe-actions-toggle]").click()
    item.locator(trigger_selector).click()
    expect(page.locator(dialog_selector)).to_be_visible()
    if dialog_name == "archive":
        # The menu click can leave the pointer over the confirmation button.
        page.mouse.move(0, 0)
    _compare_recipe_screenshot(
        page,
        f"tabler/catalogue/catalogue-390-{dialog_name}-dialog.png",
    )


@pytest.mark.parametrize(
    ("role", "width"),
    [("readonly", 390), ("admin", 1440)],
)
def test_stage_4_recipe_catalogue_role_visual_baselines(
    open_authenticated_page,
    role: str,
    width: int,
) -> None:
    page = open_authenticated_page(
        "/recipes?view=all",
        role=role,
        width=width,
        height=900 if width >= 768 else 844,
    )
    page.locator("[data-catalog-search]").fill("Catalogue group 5 item")
    expect(page.locator("[data-recipe-catalogue]")).to_have_count(1)
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        f"tabler/catalogue/catalogue-{width}-{role}.png",
        max_differing_pixels=1,
    )


@pytest.mark.parametrize("width", VIEWPORTS)
def test_stage_3_recipe_history_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_5')}",
        width=width,
        height=900 if width >= 768 else 844,
    )
    expect(page.locator("[data-recipe-history]")).to_be_visible()
    _assert_unique_dom_ids(page)
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        f"tabler/history/history-{width}.png",
    )


def test_stage_3_recipe_history_short_title_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('rows_1')}", width=390, height=844
    )
    expect(page.locator("[data-recipe-history]")).to_be_visible()
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        "tabler/history/history-390-short-title.png",
    )


def test_stage_3_recipe_history_mobile_bottom_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_20')}", width=390, height=844
    )
    expect(page.locator("[data-recipe-history]")).to_have_count(1)
    target = page.locator("[data-recipe-version-item]").last
    target.evaluate("element => element.scrollIntoView({ block: 'center' })")
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        "tabler/history/history-390-bottom.png",
    )


@pytest.mark.parametrize(
    ("role", "width"),
    [("readonly", 390), ("admin", 1440)],
)
def test_stage_3_recipe_history_role_visual_baselines(
    open_authenticated_page,
    editor_site: EditorSite,
    role: str,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/recipes/{editor_site.family_id('history_5')}",
        role=role,
        width=width,
        height=900 if width >= 768 else 844,
    )
    expect(page.locator("[data-recipe-history]")).to_have_count(1)
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        f"tabler/history/history-{width}-{role}.png",
    )


def test_stage_3_recipe_history_interaction_visual_baselines(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    family_id = editor_site.family_id("history_5")
    history = open_authenticated_page(
        f"/recipes/{family_id}", width=390, height=844
    )
    expect(history.locator("[data-recipe-history]")).to_have_count(1)
    history.locator("[data-version-delete-trigger]:visible").first.click()
    expect(history.locator("[data-version-delete-dialog]")).to_be_visible()
    _compare_recipe_screenshot(
        history,
        "tabler/history/history-390-version-delete-dialog.png",
    )

    version_ids = editor_site.history_versions(5)
    for width in (390, 1440):
        comparison = open_authenticated_page(
            f"/recipes/{family_id}?from_version={version_ids[-2]}"
            f"&to_version={version_ids[-1]}#version-comparison",
            width=width,
            height=900 if width >= 768 else 844,
        )
        expect(comparison.locator("[data-version-comparison]")).to_be_visible()
        _assert_no_document_overflow(comparison)
        _compare_recipe_screenshot(
            comparison,
            f"tabler/history/history-{width}-comparison.png",
        )


def test_stage_2_recipe_version_read_totals_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}", width=390, height=844
    )
    page.locator("[data-recipe-totals-open]").click()
    expect(page.locator("[data-recipe-totals-dialog]")).to_be_visible()
    _compare_recipe_screenshot(
        page,
        "tabler/version-read/version-read-390-totals-dialog.png",
    )


def test_stage_2_recipe_version_read_mobile_bottom_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}", width=390, height=844
    )
    target = page.locator("[data-version-read-external-actions]")
    target.evaluate("element => element.scrollIntoView({ block: 'center' })")
    expect(target).to_be_visible()
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        "tabler/version-read/version-read-390-bottom.png",
    )


def test_full_page_recipe_creation_flow_smoke(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    editor = page.locator("[data-recipe-editor-page]")
    expect(editor).to_be_visible()

    editor.locator("#recipe-title-input").fill("Full-page creation smoke")
    editor.get_by_text("Cooked recipe weight", exact=True).click()
    editor.locator('input[name="final_weight_g"]').fill("100")
    editor.locator("[data-add-ingredient]").click()
    search = editor.locator("[data-food-search]").first
    search.fill("stone-ground wholegrain")
    editor.locator('[data-food-results] [role="option"]', has_text=LONG_ENGLISH_NAME).click()
    editor.locator('input[name="masses_g"]').first.fill("100")
    editor.get_by_role("button", name="Create Recipe").click()
    expect(page).to_have_url(re.compile(r"/versions/[0-9a-f-]+\?recipe_saved=created$"))

    async def count_created() -> int:
        async with editor_site.session_factory() as session:
            return (
                await session.execute(
                    select(func.count(RecipeFamily.id)).where(
                        RecipeFamily.title == "Full-page creation smoke"
                    )
                )
            ).scalar_one()

    assert _run_async(count_created()) == 1


def test_native_keyboard_resize_viewport_is_scoped_to_recipe_editors(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    version_id = editor_site.version_id(5)
    route_expectations = [
        (f"/versions/{version_id}", False),
        ("/foods", False),
        ("/recipes/new", True),
        (f"/versions/{version_id}?edit=1", True),
    ]

    for path, expected in route_expectations:
        page = open_authenticated_page(path, width=390, height=844)
        content = page.locator('meta[name="viewport"]').get_attribute("content")
        assert content is not None
        requests_native_resize = "interactive-widget=resizes-content" in content
        assert requests_native_resize is expected, {
            "path": path,
            "viewport": content,
            "expected_native_resize": expected,
        }


@pytest.mark.parametrize("width", KEYBOARD_DOCK_VIEWPORTS)
def test_mobile_keyboard_keeps_compact_live_nutrition_above_focused_weight(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=width,
        height=844,
        init_script=FAKE_VISUAL_VIEWPORT_SCRIPT,
    )
    focused_weight = page.locator('input[name="masses_g"]').last
    focused_weight.evaluate("element => element.scrollIntoView({ block: 'end' })")
    focused_weight.focus()
    page.evaluate("window.__setTestVisualViewport({ height: 500, offsetTop: 0 })")
    expect(page.locator("body")).to_have_class(re.compile(r"\bis-keyboard-open\b"))
    page.evaluate(
        "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    _capture_keyboard_dock_audit(page, width)

    dock = page.locator(".recipe-editor-ledger-dock")
    actionbar = dock.locator(".recipe-editor-actionbar")
    metrics = dock.locator("[data-draft-live-metrics]")
    assert dock.evaluate("element => getComputedStyle(element).position") == "fixed"
    dock_box = dock.bounding_box()
    focused_box = focused_weight.bounding_box()
    assert dock_box is not None and focused_box is not None
    assert dock_box["y"] + dock_box["height"] == pytest.approx(500, abs=1)
    assert focused_box["y"] + focused_box["height"] <= dock_box["y"] - 11
    expect(actionbar).to_be_hidden()
    expect(metrics.locator("[data-live-metric]")).to_have_count(4)
    for index in range(4):
        expect(metrics.locator("[data-live-metric]").nth(index)).to_be_visible()
    _assert_no_document_overflow(page)

    page.locator('input[name="masses_g"]').first.evaluate(
        """
        input => {
          input.value = '100';
          input.dispatchEvent(new Event('input', { bubbles: true }));
        }
        """
    )
    expect(
        metrics.locator('[data-live-metric="kcal"] [data-live-metric-value]')
    ).to_have_text("86")
    expect(
        metrics.locator('[data-live-metric="protein"] [data-live-metric-value]')
    ).to_have_text("2.9")
    expect(
        metrics.locator('[data-live-metric="fat"] [data-live-metric-value]')
    ).to_have_text("1.6")
    expect(
        metrics.locator('[data-live-metric="carbs"] [data-live-metric-value]')
    ).to_have_text("10.4")

    page.evaluate("window.__setTestVisualViewport({ height: 844, offsetTop: 0 })")
    expect(page.locator("body")).not_to_have_class(re.compile(r"\bis-keyboard-open\b"))
    expect(actionbar).to_be_visible()
    restored_box = dock.bounding_box()
    assert restored_box is not None
    assert restored_box["y"] + restored_box["height"] == pytest.approx(844, abs=1)


def test_keyboard_compact_dock_state_is_phone_only(
    open_authenticated_page,
    editor_site: EditorSite,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=768,
        height=900,
        init_script=FAKE_VISUAL_VIEWPORT_SCRIPT,
    )
    page.locator('input[name="masses_g"]').first.focus()
    page.evaluate("window.__setTestVisualViewport({ height: 500, offsetTop: 0 })")
    expect(page.locator("body")).to_have_class(re.compile(r"\bis-keyboard-open\b"))
    page.evaluate(
        "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    expect(page.locator(".recipe-editor-actionbar")).to_be_visible()
    _assert_no_document_overflow(page)
    _capture_keyboard_dock_audit(page, 768)


@pytest.mark.parametrize("width", EDITOR_VIEWPORTS)
def test_unified_new_recipe_editor_focus_mode_clearance_and_picker_keyboard(
    open_authenticated_page,
    width: int,
) -> None:
    height = 900 if width >= 768 else 844
    page = open_authenticated_page("/recipes/new", width=width, height=height)
    editor = page.locator("[data-recipe-editor-page]")
    expect(editor).to_be_visible()
    expect(page.locator(".recipe-shell-header")).to_be_hidden() if width < 768 else expect(
        page.locator(".recipe-shell-header")
    ).to_be_visible()
    expect(page.locator(".recipe-editor-focus-header")).to_be_visible() if width < 768 else expect(
        page.locator(".recipe-editor-focus-header")
    ).to_be_hidden()
    editor.locator("#recipe-title-input").fill(LONG_ENGLISH_NAME)
    _assert_no_document_overflow(page)

    delete_button = page.locator("[data-add-ingredient]")
    delete_box = delete_button.bounding_box()
    assert delete_box is not None
    assert delete_box["width"] >= 44
    assert delete_box["height"] >= 44

    trigger = page.locator("[data-add-ingredient]")
    trigger.click()
    chooser = page.locator("[data-food-selector-offcanvas]")
    expect(chooser).to_be_visible()
    expect(chooser.locator("[data-food-search]")).to_be_focused()
    expect(chooser.locator("[data-food-results-label]")).to_have_text(re.compile("Recent Ingredients|Your foods"))
    expect(chooser.get_by_role("button", name="Search FatSecret")).to_be_visible()
    expect(chooser.get_by_role("button", name="Add New Product")).to_be_visible()
    chooser.locator("[data-food-search]").fill("stone-ground wholegrain")
    expect(chooser.get_by_role("button", name="Search FatSecret")).to_be_enabled()
    expect(chooser.locator('[data-food-results] [role="option"]')).to_contain_text(
        LONG_ENGLISH_NAME
    )
    page.keyboard.press("Escape")
    expect(chooser).to_be_hidden()
    expect(trigger).to_be_focused()

    instructions = page.locator(".recipe-instructions-card")
    instructions.scroll_into_view_if_needed()
    instructions_editor = page.locator("[data-rich-instructions-editor]")
    long_instructions = (
        f"{LONG_ENGLISH_NAME}\n{LONG_RUSSIAN_NAME}\n"
        "Bake at 180 °C for 35 minutes; rest for 10 minutes."
    )
    instructions_editor.fill(long_instructions)
    expect(page.locator('[name="cooking_instructions"]')).to_have_value(
        re.compile(re.escape(LONG_RUSSIAN_NAME))
    )
    formatting_controls = page.locator(
        "[data-rich-instructions-toolbar] > .btn-group > button"
    )
    expect(formatting_controls).to_have_count(6)
    for index in range(formatting_controls.count()):
        control_box = formatting_controls.nth(index).bounding_box()
        assert control_box is not None
        assert control_box["width"] >= 44
        assert control_box["height"] >= 44
    minimum_height = instructions_editor.evaluate(
        "element => Number.parseFloat(getComputedStyle(element).minHeight)"
    )
    assert minimum_height >= (208 if width >= 768 else 176)
    instructions_editor.focus()
    page.wait_for_timeout(180)
    assert page.locator("[data-rich-instructions-composer]").evaluate(
        "element => getComputedStyle(element).borderTopColor"
    ) == "rgb(6, 103, 185)"
    dock_box = page.locator(".recipe-editor-ledger-dock").bounding_box()
    instruction_box = instructions.bounding_box()
    writing_box = instructions_editor.bounding_box()
    assert dock_box is not None and instruction_box is not None
    assert writing_box is not None
    assert dock_box["y"] + dock_box["height"] <= height + 1
    assert instruction_box["y"] < dock_box["y"]
    assert writing_box["y"] + writing_box["height"] <= dock_box["y"] + 1
    _assert_no_document_overflow(page)


def _open_quick_product_editor(page: Page) -> None:
    page.locator("[data-add-ingredient]").click()
    chooser = page.locator("[data-food-selector-offcanvas]")
    expect(chooser).to_be_visible()
    chooser.get_by_role("button", name="Add New Product").click()
    expect(page.locator("[data-quick-food-dialog]")).to_be_visible()


def _set_test_visual_viewport_height(page: Page, height: int) -> None:
    page.evaluate(
        "(nextHeight) => window.__setTestVisualViewport({ "
        "height: nextHeight, offsetTop: 0 })",
        height,
    )
    page.evaluate(
        "new Promise(resolve => requestAnimationFrame(() => "
        "requestAnimationFrame(resolve)))"
    )


@pytest.mark.parametrize("width", KEYBOARD_ACTION_FOOTER_VIEWPORTS)
def test_mobile_keyboard_keeps_chooser_actions_visible_and_results_scrollable(
    open_authenticated_page,
    width: int,
) -> None:
    page = open_authenticated_page(
        "/recipes/new",
        width=width,
        height=844,
        init_script=FAKE_VISUAL_VIEWPORT_SCRIPT,
    )
    page.route(
        "**/api/foods/fatsecret/autocomplete?*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"suggestions": [], "region": "US"}),
        ),
    )
    page.locator("[data-add-ingredient]").click()
    chooser = page.locator("[data-food-selector-offcanvas]")
    search = chooser.locator("[data-food-search]")
    results = chooser.locator(".food-selector-results-shell")
    actions = chooser.locator(".food-selector-actions")
    external_button = chooser.get_by_role("button", name="Search FatSecret")
    add_button = chooser.get_by_role("button", name="Add New Product")
    expect(chooser).to_be_visible()
    expect(search).to_be_focused()

    _set_test_visual_viewport_height(page, 500)
    expect(page.locator("body")).to_have_class(re.compile(r"\bis-keyboard-open\b"))
    expect(search).to_be_focused()

    chooser_box = chooser.bounding_box()
    actions_box = actions.bounding_box()
    assert chooser_box is not None and actions_box is not None
    assert chooser_box["height"] == pytest.approx(500, abs=1)
    assert actions_box["y"] + actions_box["height"] <= 501
    for label in ("Search FatSecret", "Add New Product"):
        target_box = chooser.get_by_role("button", name=label).bounding_box()
        assert target_box is not None
        assert target_box["height"] >= 44

    scroll_contract = results.evaluate(
        "element => ({ "
        "overflowY: getComputedStyle(element).overflowY, "
        "clientHeight: element.clientHeight, "
        "scrollHeight: element.scrollHeight })"
    )
    assert scroll_contract["overflowY"] == "auto"
    assert scroll_contract["scrollHeight"] > scroll_contract["clientHeight"] > 0
    results.evaluate("element => { element.scrollTop = element.scrollHeight; }")
    assert results.evaluate("element => element.scrollTop") > 0
    stacking_contract = chooser.evaluate(
        "element => { "
        "const results = element.querySelector('.food-selector-results-shell'); "
        "const actions = element.querySelector('.food-selector-actions'); "
        "return { "
        "resultsPosition: getComputedStyle(results).position, "
        "resultsZIndex: getComputedStyle(results).zIndex, "
        "actionsPosition: getComputedStyle(actions).position, "
        "actionsZIndex: getComputedStyle(actions).zIndex }; }"
    )
    assert stacking_contract == {
        "resultsPosition": "relative",
        "resultsZIndex": "0",
        "actionsPosition": "relative",
        "actionsZIndex": "1",
    }
    expect(search).to_be_focused()
    _assert_no_document_overflow(page)
    _capture_keyboard_footer_audit(page, "chooser", width)

    search.fill("Local")
    expect(external_button).to_be_enabled()
    external_button.click()
    expect(chooser.locator("[data-food-selector-status]")).to_have_text(
        "No FatSecret suggestions found."
    )
    add_button.click()
    quick_dialog = page.locator("[data-quick-food-dialog]")
    expect(quick_dialog).to_be_visible()
    quick_dialog.get_by_role("button", name="Cancel").click()
    expect(quick_dialog).not_to_be_visible()
    expect(chooser).to_be_visible()
    expect(add_button).to_be_focused()

    _set_test_visual_viewport_height(page, 844)
    expect(page.locator("body")).not_to_have_class(re.compile(r"\bis-keyboard-open\b"))
    restored_box = chooser.bounding_box()
    assert restored_box is not None
    assert restored_box["height"] == pytest.approx(844, abs=1)
    expect(add_button).to_be_focused()


@pytest.mark.parametrize("width", KEYBOARD_ACTION_FOOTER_VIEWPORTS)
def test_mobile_keyboard_keeps_quick_product_actions_visible_and_content_scrollable(
    open_authenticated_page,
    width: int,
) -> None:
    page = open_authenticated_page(
        "/recipes/new",
        width=width,
        height=844,
        init_script=FAKE_VISUAL_VIEWPORT_SCRIPT,
    )
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    shell = dialog.locator(".quick-food-shell")
    content = dialog.locator(".quick-food-content")
    footer = dialog.locator(".quick-food-footer")
    name = dialog.get_by_label("Product name")
    expect(name).to_be_focused()

    _set_test_visual_viewport_height(page, 500)
    expect(page.locator("body")).to_have_class(re.compile(r"\bis-keyboard-open\b"))
    expect(name).to_be_focused()

    dialog_box = dialog.bounding_box()
    shell_box = shell.bounding_box()
    footer_box = footer.bounding_box()
    assert dialog_box is not None and shell_box is not None and footer_box is not None
    assert dialog_box["height"] == pytest.approx(500, abs=1)
    assert shell_box["height"] == pytest.approx(500, abs=1)
    assert footer_box["y"] + footer_box["height"] <= 501
    for label in ("Cancel", "Create and use"):
        target_box = dialog.get_by_role("button", name=label).bounding_box()
        assert target_box is not None
        assert target_box["height"] >= 44

    scroll_contract = content.evaluate(
        "element => ({ "
        "overflowY: getComputedStyle(element).overflowY, "
        "clientHeight: element.clientHeight, "
        "scrollHeight: element.scrollHeight })"
    )
    assert scroll_contract["overflowY"] == "auto"
    assert scroll_contract["scrollHeight"] > scroll_contract["clientHeight"] > 0
    content.evaluate("element => { element.scrollTop = element.scrollHeight; }")
    assert content.evaluate("element => element.scrollTop") > 0
    stacking_contract = dialog.evaluate(
        "element => { "
        "const content = element.querySelector('.quick-food-content'); "
        "const footer = element.querySelector('.quick-food-footer'); "
        "return { "
        "contentPosition: getComputedStyle(content).position, "
        "contentZIndex: getComputedStyle(content).zIndex, "
        "footerPosition: getComputedStyle(footer).position, "
        "footerZIndex: getComputedStyle(footer).zIndex }; }"
    )
    assert stacking_contract == {
        "contentPosition": "relative",
        "contentZIndex": "0",
        "footerPosition": "relative",
        "footerZIndex": "1",
    }
    expect(name).to_be_focused()
    _assert_no_document_overflow(page)
    _capture_keyboard_footer_audit(page, "quick-product", width)

    dialog.get_by_role("button", name="Create and use").click()
    expect(dialog.get_by_role("alert")).to_be_visible()
    expect(name).to_be_focused()
    validated_footer_box = footer.bounding_box()
    assert validated_footer_box is not None
    assert validated_footer_box["y"] + validated_footer_box["height"] <= 501

    _set_test_visual_viewport_height(page, 844)
    expect(page.locator("body")).not_to_have_class(re.compile(r"\bis-keyboard-open\b"))
    restored_box = dialog.bounding_box()
    assert restored_box is not None
    assert restored_box["height"] == pytest.approx(844, abs=1)
    expect(name).to_be_focused()

    dialog.get_by_role("button", name="Cancel").click()
    chooser = page.locator("[data-food-selector-offcanvas]")
    expect(dialog).not_to_be_visible()
    expect(chooser).to_be_visible()
    expect(chooser.get_by_role("button", name="Add New Product")).to_be_focused()


@pytest.mark.parametrize("dismissal", ["header", "cancel", "escape"])
def test_quick_product_dismiss_restores_add_product_focus(
    open_authenticated_page,
    dismissal: str,
) -> None:
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    chooser = page.locator("[data-food-selector-offcanvas]")
    opener = chooser.get_by_role("button", name="Add New Product")

    if dismissal == "header":
        dialog.get_by_role("button", name="Close product editor").click()
    elif dismissal == "cancel":
        dialog.get_by_role("button", name="Cancel").click()
    else:
        page.keyboard.press("Escape")

    expect(dialog).not_to_be_visible()
    expect(chooser).to_be_visible()
    expect(opener).to_be_focused()


def test_quick_product_tabs_have_roving_keyboard_semantics(
    open_authenticated_page,
) -> None:
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    manual = dialog.get_by_role("tab", name="Manual")
    scan = dialog.get_by_role("tab", name="Scan label")

    expect(manual).to_have_attribute("tabindex", "0")
    expect(scan).to_have_attribute("tabindex", "-1")
    manual_controls = manual.get_attribute("aria-controls")
    scan_controls = scan.get_attribute("aria-controls")
    assert manual_controls
    assert scan_controls
    expect(dialog.locator(f"#{manual_controls}")).to_have_attribute(
        "aria-labelledby", manual.get_attribute("id")
    )
    expect(dialog.locator(f"#{scan_controls}")).to_have_attribute(
        "aria-labelledby", scan.get_attribute("id")
    )

    manual.focus()
    page.keyboard.press("ArrowRight")
    expect(scan).to_be_focused()
    expect(scan).to_have_attribute("aria-selected", "true")
    expect(dialog.get_by_role("tabpanel", name="Scan label")).to_be_visible()

    page.keyboard.press("ArrowRight")
    expect(manual).to_be_focused()
    page.keyboard.press("End")
    expect(scan).to_be_focused()
    page.keyboard.press("Home")
    expect(manual).to_be_focused()


def _fill_quick_product_manual_fields(dialog) -> None:
    dialog.get_by_label("Product name").fill("New yoghurt")
    dialog.locator('[data-quick-food-field="kcal_per_100g"]').fill("73")
    dialog.locator('[data-quick-food-field="protein_per_100g"]').fill("10.2")
    dialog.locator('[data-quick-food-field="fat_per_100g"]').fill("0.4")
    dialog.locator('[data-quick-food-field="carbs_per_100g"]').fill("7.1")


def test_quick_product_success_restores_the_ingredient_trigger_without_refocusing_nested_opener(
    open_authenticated_page,
) -> None:
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    row = page.locator("[data-ingredient-row]").first
    choice = row.locator("[data-food-choice]")
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    chooser = page.locator("[data-food-selector-offcanvas]")
    nested_opener = chooser.locator("[data-quick-food-open]")
    nested_opener.evaluate(
        """
        button => {
          window.quickFoodNestedOpenerFocusCount = 0;
          button.addEventListener("focus", () => {
            window.quickFoodNestedOpenerFocusCount += 1;
          });
        }
        """
    )
    captured_payloads = []

    def fulfill_quick_create(route) -> None:
        captured_payloads.append(route.request.post_data_json)
        route.fulfill(
            status=201,
            content_type="application/json",
            body=json.dumps(
                {
                    "id": "33333333-3333-3333-3333-333333333333",
                    "name": "New yoghurt",
                    "emoji": "🥣",
                    "category": "Dairy",
                    "kcal_per_100g": "73",
                    "protein_per_100g": "10.2",
                    "fat_per_100g": "0.4",
                    "carbs_per_100g": "7.1",
                    "fiber_per_100g": "0",
                }
            ),
        )

    page.route("**/api/foods/quick-create", fulfill_quick_create)
    _fill_quick_product_manual_fields(dialog)
    dialog.get_by_role("button", name="Create and use").click()

    expect(dialog).not_to_be_visible()
    expect(chooser).not_to_be_visible()
    expect(row.locator('input[name="masses_g"]')).to_be_focused()
    expect(choice.locator("[data-selected-food-name]")).to_have_text("New yoghurt")
    expect(row.locator('input[name="food_item_ids"]')).to_have_value(
        "33333333-3333-3333-3333-333333333333"
    )
    assert page.evaluate("window.quickFoodNestedOpenerFocusCount") == 0
    assert captured_payloads == [
        {
            "name": "New yoghurt",
            "kcal_per_100g": "73",
            "protein_per_100g": "10.2",
            "fat_per_100g": "0.4",
            "carbs_per_100g": "7.1",
            "fiber_per_100g": "",
            "mode": "manual",
            "label_photo_id": None,
        }
    ]


def test_quick_product_scan_validation_focuses_the_global_error(
    open_authenticated_page,
) -> None:
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    dialog.get_by_role("tab", name="Scan label").click()
    dialog.get_by_role("button", name="Create and use").click()

    alert = dialog.get_by_role("alert")
    expect(alert).to_be_visible()
    expect(alert).to_contain_text("Read and review a label photo")
    expect(alert).to_be_focused()


def test_quick_product_missing_manual_value_focuses_the_specific_field(
    open_authenticated_page,
) -> None:
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    dialog.locator('[data-quick-food-field="kcal_per_100g"]').fill("73")
    dialog.locator('[data-quick-food-field="protein_per_100g"]').fill("10.2")
    dialog.locator('[data-quick-food-field="fat_per_100g"]').fill("0.4")
    dialog.locator('[data-quick-food-field="carbs_per_100g"]').fill("7.1")
    dialog.get_by_role("button", name="Create and use").click()

    expect(dialog.get_by_role("alert")).to_be_visible()
    expect(dialog.get_by_label("Product name")).to_be_focused()


def test_quick_product_ignores_and_rejects_stale_scan_response(
    open_authenticated_page,
) -> None:
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    pending_extracts = []

    def hold_extract(route) -> None:
        pending_extracts.append(route)

    def fulfill_rejection(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"status": "rejected"}),
        )

    page.route("**/api/foods/label-photo/extract", hold_extract)
    page.route("**/api/foods/label-photo/*/reject", fulfill_rejection)
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    dialog.get_by_role("tab", name="Scan label").click()
    dialog.locator("[data-quick-food-photo]").set_input_files(
        {
            "name": "label.png",
            "mimeType": "image/png",
            "buffer": base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
            ),
        }
    )
    dialog.get_by_role("button", name="Read Nutrition Label").click()
    assert len(pending_extracts) == 1
    expect(dialog).to_have_attribute("aria-busy", "true")
    expect(dialog.locator("[data-quick-food-processing]")).to_be_visible()
    expect(dialog.locator("[data-quick-food-processing]")).to_contain_text("Reading nutrition label")
    for close_button in dialog.locator("[data-quick-food-close]").all():
        expect(close_button).to_be_enabled()
    for tab in dialog.get_by_role("tab").all():
        expect(tab).to_be_disabled()
    for field in dialog.locator("[data-quick-food-field]").all():
        expect(field).to_be_disabled()
    expect(dialog.locator("[data-quick-food-photo]")).to_be_disabled()
    expect(dialog.locator("[data-quick-food-camera]")).to_be_disabled()
    expect(dialog.locator("[data-quick-food-extract]")).to_be_disabled()
    expect(dialog.locator("[data-quick-food-submit]")).to_be_disabled()

    dialog.get_by_role("button", name="Close product editor").click()
    chooser = page.locator("[data-food-selector-offcanvas]")
    opener = chooser.get_by_role("button", name="Add New Product")
    expect(opener).to_be_focused()
    opener.click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_label("Product name")).to_have_value("")
    expect(dialog.locator("[data-quick-food-photo]")).to_have_value("")
    expect(dialog.locator("[data-quick-food-camera]")).to_have_value("")
    expect(dialog.locator("[data-quick-food-selected-photo]")).to_have_text("")
    expect(dialog.locator("[data-quick-food-photo-preview]")).to_be_hidden()
    expect(dialog.locator("[data-quick-food-processing]")).to_be_hidden()

    stale_label_id = "44444444-4444-4444-4444-444444444444"
    with page.expect_request(
        f"**/api/foods/label-photo/{stale_label_id}/reject"
    ) as reject_info:
        pending_extracts[0].fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "label_photo_id": stale_label_id,
                    "confidence": "0.82",
                    "needs_review": True,
                    "warnings": ["Confirm the carbohydrate value."],
                    "extraction": {
                        "food_name": "Stale yoghurt",
                        "kcal_per_100g": "73",
                        "protein_per_100g": "10.2",
                        "fat_per_100g": "0.4",
                        "carbs_per_100g": "7.1",
                        "fiber_per_100g": "0",
                    },
                },
            ),
        )
    rejected_request = reject_info.value

    expect(dialog.get_by_label("Product name")).to_have_value("")
    expect(dialog.locator("[data-quick-food-review]")).not_to_be_visible()
    expect(dialog.locator("[data-quick-food-status]")).to_have_text("")
    assert rejected_request.url.endswith(
        f"/api/foods/label-photo/{stale_label_id}/reject"
    )
    assert rejected_request.headers.get("x-csrf-token")


def test_quick_product_create_is_single_flight_and_locks_dismissal(
    open_authenticated_page,
) -> None:
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    row = page.locator("[data-ingredient-row]").first
    pending_creates = []

    def hold_create(route) -> None:
        pending_creates.append(route)

    page.route("**/api/foods/quick-create", hold_create)
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    _fill_quick_product_manual_fields(dialog)
    submit = dialog.get_by_role("button", name="Create and use")
    submit.evaluate("button => { button.click(); button.click(); }")
    assert len(pending_creates) == 1
    expect(dialog).to_have_attribute("aria-busy", "true")

    for close_button in dialog.locator("[data-quick-food-close]").all():
        expect(close_button).to_be_disabled()
    for tab in dialog.get_by_role("tab").all():
        expect(tab).to_be_disabled()
    for field in dialog.locator("[data-quick-food-field]").all():
        expect(field).to_be_disabled()
    expect(dialog.locator("[data-quick-food-photo]")).to_be_disabled()
    expect(dialog.locator("[data-quick-food-camera]")).to_be_disabled()
    expect(dialog.locator("[data-quick-food-extract]")).to_be_disabled()
    expect(submit).to_be_disabled()

    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    pending_creates[0].fulfill(
        status=201,
        content_type="application/json",
        body=json.dumps(
            {
                "id": "55555555-5555-5555-5555-555555555555",
                "name": "New yoghurt",
                "emoji": "🥣",
                "category": "Dairy",
                "kcal_per_100g": "73",
                "protein_per_100g": "10.2",
                "fat_per_100g": "0.4",
                "carbs_per_100g": "7.1",
                "fiber_per_100g": "0",
            }
        ),
    )

    expect(dialog).not_to_be_visible()
    expect(row.locator('input[name="masses_g"]')).to_be_focused()
    expect(row.locator('input[name="food_item_ids"]')).to_have_value(
        "55555555-5555-5555-5555-555555555555"
    )
    assert len(pending_creates) == 1


def test_quick_product_create_failure_preserves_values_and_retries_once(
    open_authenticated_page,
) -> None:
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    row = page.locator("[data-ingredient-row]").first
    create_requests = []

    def fulfill_create(route) -> None:
        create_requests.append(route.request)
        if len(create_requests) == 1:
            route.fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps({"detail": "Temporary staging failure"}),
            )
            return
        route.fulfill(
            status=201,
            content_type="application/json",
            body=json.dumps(
                {
                    "id": "66666666-6666-6666-6666-666666666666",
                    "name": "New yoghurt",
                    "emoji": "🥣",
                    "category": "Dairy",
                    "kcal_per_100g": "73",
                    "protein_per_100g": "10.2",
                    "fat_per_100g": "0.4",
                    "carbs_per_100g": "7.1",
                    "fiber_per_100g": "0",
                }
            ),
        )

    page.route("**/api/foods/quick-create", fulfill_create)
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    _fill_quick_product_manual_fields(dialog)
    submit = dialog.get_by_role("button", name="Create and use")
    submit.click()

    alert = dialog.get_by_role("alert")
    expect(alert).to_have_text("Temporary staging failure")
    expect(alert).to_be_focused()
    expect(dialog.get_by_label("Product name")).to_have_value("New yoghurt")
    expect(dialog.locator('[data-quick-food-field="kcal_per_100g"]')).to_have_value(
        "73"
    )
    expect(dialog.locator('[data-quick-food-field="protein_per_100g"]')).to_have_value(
        "10.2"
    )
    expect(dialog.locator('[data-quick-food-field="fat_per_100g"]')).to_have_value(
        "0.4"
    )
    expect(dialog.locator('[data-quick-food-field="carbs_per_100g"]')).to_have_value(
        "7.1"
    )
    for close_button in dialog.locator("[data-quick-food-close]").all():
        expect(close_button).to_be_enabled()
    for tab in dialog.get_by_role("tab").all():
        expect(tab).to_be_enabled()
    for field in dialog.locator("[data-quick-food-field]").all():
        expect(field).to_be_enabled()
    expect(dialog.locator("[data-quick-food-photo]")).to_be_enabled()
    expect(dialog.locator("[data-quick-food-extract]")).to_be_enabled()
    expect(submit).to_be_enabled()

    submit.click()
    expect(dialog).not_to_be_visible()
    expect(row.locator('input[name="masses_g"]')).to_be_focused()
    expect(row.locator('input[name="food_item_ids"]')).to_have_value(
        "66666666-6666-6666-6666-666666666666"
    )
    assert len(create_requests) == 2


@pytest.mark.parametrize("width", EDITOR_VIEWPORTS)
@pytest.mark.parametrize("source", ["photo", "camera"])
def test_quick_product_manual_and_scan_review_flow(
    open_authenticated_page,
    width: int,
    source: str,
) -> None:
    page = open_authenticated_page(
        "/recipes/new", width=width, height=900 if width >= 768 else 844
    )
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    expect(dialog.get_by_role("tab", name="Manual")).to_have_attribute(
        "aria-selected", "true"
    )
    expect(dialog.get_by_label("Product name")).to_be_focused()
    expect(dialog.locator('[data-quick-food-field="kcal_per_100g"]')).to_be_visible()
    expect(dialog.locator('[data-quick-food-field="protein_per_100g"]')).to_be_visible()
    expect(dialog.locator('[data-quick-food-field="fat_per_100g"]')).to_be_visible()
    expect(dialog.locator('[data-quick-food-field="carbs_per_100g"]')).to_be_visible()
    expect(dialog.locator('[data-quick-food-field="fiber_per_100g"]')).to_be_visible()

    dialog.get_by_role("tab", name="Scan label").click()
    expect(dialog.locator("[data-quick-food-panel=scan]")).to_be_visible()
    expect(dialog.get_by_text("Take photo", exact=True)).to_be_visible()
    expect(dialog.get_by_text("Upload image", exact=True)).to_be_visible()
    assert dialog.locator("[data-quick-food-photo]").get_attribute("capture") is None
    expect(dialog.locator("[data-quick-food-camera]")).to_have_attribute("capture", "environment")
    camera = dialog.locator("[data-quick-food-camera]")
    camera.focus()
    expect(camera).to_be_focused()
    page.keyboard.press("Tab")
    expect(dialog.locator("[data-quick-food-photo]")).to_be_focused()
    for control in dialog.locator(".quick-food-upload").all():
        box = control.bounding_box()
        assert box and box["width"] >= 44 and 44 <= box["height"] <= 56
        expect(control.locator("svg")).to_have_count(1)
    extract_requests = []
    page.on("request", lambda request: extract_requests.append(request) if request.url.endswith("/api/foods/label-photo/extract") else None)
    page.route(
        "**/api/foods/label-photo/extract",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "label_photo_id": "11111111-1111-1111-1111-111111111111",
                    "confidence": "0.82",
                    "needs_review": True,
                    "warnings": ["Confirm the carbohydrate value."],
                    "extraction": {
                        "food_name": "Scanned yoghurt",
                        "kcal_per_100g": "73",
                        "protein_per_100g": "10.2",
                        "fat_per_100g": "0.4",
                        "carbs_per_100g": "7.1",
                        "fiber_per_100g": "0",
                    },
                }
            ),
        ),
    )
    dialog.locator(f"[data-quick-food-{source}]").set_input_files(
        {
            "name": "label.png",
            "mimeType": "image/png",
            "buffer": base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
            ),
        }
    )
    preview = dialog.locator("[data-quick-food-photo-preview]")
    expect(preview).to_be_visible()
    expect(preview).to_have_js_property("complete", True)
    assert preview.evaluate("el => el.naturalWidth > 0")
    original_preview = preview.get_attribute("src")
    dialog.get_by_role("button", name="Read Nutrition Label").click()
    expect(dialog.locator("[data-quick-food-review]")).to_be_visible()
    expect(dialog.locator("[data-quick-food-confidence]")).to_have_text(
        "Confidence 82%"
    )
    expect(dialog.locator("[data-quick-food-warnings]")).to_contain_text(
        "Confirm the carbohydrate value."
    )
    expect(dialog.get_by_label("Product name")).to_have_value("Scanned yoghurt")
    assert len(extract_requests) == 1
    assert b'filename="label.png"' in extract_requests[0].post_data_buffer
    assert extract_requests[0].headers.get("x-csrf-token")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    _assert_no_document_overflow(page)

    # A different source must invalidate the old review before it can be saved.
    rejected = []
    def reject_previous(route):
        rejected.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body='{"status":"rejected"}')
    page.route("**/api/foods/label-photo/*/reject", reject_previous)
    other_source = "camera" if source == "photo" else "photo"
    replacement = BytesIO()
    Image.new("RGB", (2, 1), "white").save(replacement, format="PNG")
    dialog.locator(f"[data-quick-food-{other_source}]").set_input_files(
        {"name": "replacement.png", "mimeType": "image/png", "buffer": replacement.getvalue()}
    )
    expect(dialog.locator("[data-quick-food-review]")).to_be_hidden()
    expect(preview).to_be_visible()
    expect(preview).to_have_js_property("naturalWidth", 2)
    assert preview.get_attribute("src") != original_preview
    expect(dialog.get_by_label("Product name")).to_have_value("")
    expect(dialog.locator("[data-quick-food-selected-photo]")).to_have_text("replacement.png")
    assert dialog.locator(f"[data-quick-food-{source}]").input_value() == ""
    dialog.get_by_role("button", name="Create and use").click()
    expect(dialog.get_by_role("alert")).to_contain_text("Read and review a label photo")
    assert len(rejected) == 1
    # Canceling the native picker must retain the last selected image.
    replacement = BytesIO()
    Image.new("RGB", (2, 1), "white").save(replacement, format="PNG")
    dialog.locator(f"[data-quick-food-{other_source}]").set_input_files([])
    dialog.get_by_role("button", name="Read Nutrition Label").click()
    expect(dialog.locator("[data-quick-food-review]")).to_be_visible()
    expect(dialog.get_by_label("Product name")).to_have_value("Scanned yoghurt")
    _assert_no_document_overflow(page)
    assert len(extract_requests) == 2
    assert b'filename="replacement.png"' in extract_requests[1].post_data_buffer


@pytest.mark.parametrize("width", RELEASE_VISUAL_VIEWPORTS)
def test_new_recipe_editor_visual_baseline(
    open_authenticated_page,
    width: int,
) -> None:
    page = open_authenticated_page(
        "/recipes/new", width=width, height=900 if width >= 768 else 844
    )
    page.locator("#recipe-title-input").fill("Weeknight chicken soup")
    page.locator('input[name="final_weight_g"]').fill("450")
    page.locator("[data-add-ingredient]").click()
    chooser = page.locator("[data-food-selector-offcanvas]")
    chooser.locator("[data-food-search]").fill("stone-ground wholegrain")
    chooser.locator('[data-food-results] [role="option"]').first.click()
    page.locator('input[name="masses_g"]').first.fill("300")
    page.locator("[data-rich-instructions-editor]").fill(
        "Simmer gently until cooked."
    )
    page.wait_for_timeout(350)
    page.evaluate("window.scrollTo(0, 0)")
    _assert_no_document_overflow(page)
    _compare_recipe_screenshot(
        page,
        f"tabler/critical/new-editor-{width}.png",
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_product_chooser_and_creation_modes_visual_baselines(
    open_authenticated_page,
    width: int,
) -> None:
    page = open_authenticated_page(
        "/recipes/new", width=width, height=900 if width >= 768 else 844
    )
    page.locator("[data-add-ingredient]").click()
    chooser = page.locator("[data-food-selector-offcanvas]")
    expect(chooser).to_be_visible()
    _compare_recipe_screenshot(page, f"tabler/critical/chooser-{width}.png")
    chooser.get_by_role("button", name="Add New Product").click()
    dialog = page.locator("[data-quick-food-dialog]")
    expect(dialog).to_be_visible()
    dialog.get_by_label("Product name").fill("New yoghurt")
    dialog.locator('[data-quick-food-field="kcal_per_100g"]').fill("73")
    dialog.locator('[data-quick-food-field="protein_per_100g"]').fill("10.2")
    dialog.locator('[data-quick-food-field="fat_per_100g"]').fill("0.4")
    dialog.locator('[data-quick-food-field="carbs_per_100g"]').fill("7.1")
    _compare_recipe_screenshot(page, f"tabler/critical/product-manual-{width}.png")
    dialog.get_by_role("tab", name="Scan label").click()
    _compare_recipe_screenshot(page, f"tabler/critical/product-scan-{width}.png")
    page.route(
        "**/api/foods/label-photo/extract",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "label_photo_id": "22222222-2222-2222-2222-222222222222",
                    "confidence": "0.82",
                    "needs_review": True,
                    "warnings": ["Confirm the carbohydrate value."],
                    "extraction": {
                        "food_name": "Scanned yoghurt",
                        "kcal_per_100g": "73",
                        "protein_per_100g": "10.2",
                        "fat_per_100g": "0.4",
                        "carbs_per_100g": "7.1",
                        "fiber_per_100g": "0",
                    },
                }
            ),
        ),
    )
    dialog.locator("[data-quick-food-photo]").set_input_files(
        {
            "name": "label.png",
            "mimeType": "image/png",
            "buffer": base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
            ),
        }
    )
    dialog.get_by_role("button", name="Read Nutrition Label").click()
    expect(dialog.locator("[data-quick-food-review]")).to_be_visible()
    expect(dialog.locator("[data-quick-food-confidence]")).to_have_text(
        "Confidence 82%"
    )
    expect(dialog.locator("[data-quick-food-warnings]")).to_contain_text(
        "Confirm the carbohydrate value."
    )
    _compare_recipe_screenshot(
        page,
        f"tabler/critical/product-scan-review-{width}.png",
    )


@pytest.mark.parametrize("width", RELEASE_VISUAL_VIEWPORTS)
def test_recipe_editor_visual_baseline(
    open_authenticated_page,
    editor_site: EditorSite,
    width: int,
) -> None:
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1",
        width=width,
        height=900 if width >= 768 else 844,
    )
    _compare_recipe_screenshot(
        page,
        f"tabler/editor/editor-{width}-closed.png",
        full_page=True,
    )
    if width in {390, 1440}:
        instructions_editor = page.locator("[data-rich-instructions-editor]")
        instructions_editor.scroll_into_view_if_needed()
        instructions_editor.focus()
        _compare_recipe_screenshot(
            page,
            f"tabler/editor/editor-{width}-instructions-focused.png",
            locator=page.locator(".recipe-instructions-card"),
        )
        page.evaluate("window.scrollTo(0, 0)")
        if width < 768:
            page.get_by_role("button", name="Editor actions").click()
            expect(page.locator(".recipe-editor-focus-header .dropdown-menu")).to_be_visible()
            open_state = "editor-menu-open"
        else:
            account_button = page.get_by_role("button", name=re.compile("Account", re.I))
            account_button.click()
            expect(page.get_by_role("menu", name="Account")).to_be_visible()
            open_state = "account-open"
        _compare_recipe_screenshot(
            page,
            f"tabler/editor/editor-{width}-{open_state}.png",
        )
        page.keyboard.press("Escape")
        page.locator("[data-ingredient-row]").first.locator("[data-food-choice]").click()
        expect(page.locator("[data-food-selector-offcanvas]")).to_be_visible()
        _compare_recipe_screenshot(
            page,
            f"tabler/editor/editor-{width}-selector-open.png",
        )


def test_quick_product_scan_preview_and_processing_recover_after_error(open_authenticated_page):
    page = open_authenticated_page("/recipes/new", width=390, height=844)
    pending = []
    page.route("**/api/foods/label-photo/extract", lambda route: pending.append(route))
    _open_quick_product_editor(page)
    dialog = page.locator("[data-quick-food-dialog]")
    dialog.get_by_role("tab", name="Scan label").click()
    label = Image.new("RGB", (800, 400), "white")
    draw = ImageDraw.Draw(label)
    for n, line in enumerate(["NUTRITION PER 100 g", "Energy 380 kcal", "Protein 12 g", "Fat 8 g", "Carbohydrate 60 g", "Fibre 10 g"]):
        draw.text((20, 15 + n * 60), line, fill="black", font_size=30)
    buffer = BytesIO()
    label.save(buffer, format="PNG")
    dialog.locator("[data-quick-food-photo]").set_input_files({"name":"nutrition-label.png", "mimeType":"image/png", "buffer":buffer.getvalue()})
    preview = dialog.locator("[data-quick-food-photo-preview]")
    expect(preview).to_be_visible()
    expect(preview).to_have_js_property("naturalWidth", 800)
    if os.getenv("KBJU_LABEL_CAPTURE_DIR"):
        folder = Path(os.environ["KBJU_LABEL_CAPTURE_DIR"])
        folder.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(folder / "preview-mobile.png"))
    dialog.get_by_role("button", name="Read Nutrition Label").click()
    processing = dialog.locator("[data-quick-food-processing]")
    expect(processing).to_be_visible()
    expect(processing).to_contain_text("Reading nutrition label")
    expect(preview).to_be_visible()
    if os.getenv("KBJU_LABEL_CAPTURE_DIR"):
        page.screenshot(path=str(folder / "processing-mobile.png"))
    pending[0].fulfill(status=503, content_type="application/json", body='{"detail":"Label reader is temporarily unavailable"}')
    expect(dialog.get_by_role("alert")).to_contain_text("temporarily unavailable")
    expect(processing).to_be_hidden()
    expect(preview).to_be_visible()
    expect(dialog.get_by_role("button", name="Read Nutrition Label")).to_be_enabled()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    for width in EDITOR_VIEWPORTS:
        page.set_viewport_size({"width":width,"height":900 if width >= 768 else 844})
        _assert_no_document_overflow(page)
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
        if os.getenv("KBJU_LABEL_CAPTURE_DIR") and width == 1440:
            page.screenshot(path=str(folder / "preview-desktop.png"))


def test_recipe_ingredient_chooser_accepts_escape_while_opening(open_authenticated_page):
    page = open_authenticated_page("/recipes/new")
    add = page.locator("[data-add-ingredient]")
    chooser = page.locator("[data-food-selector-offcanvas]")

    # Deliver Escape in the same frame as the click, before Tabler finishes showing.
    assert add.evaluate(
        """button => {
            button.focus();
            button.click();
            const panel = document.querySelector("[data-food-selector-offcanvas]");
            const opening = panel.classList.contains("showing");
            document.activeElement.dispatchEvent(new KeyboardEvent("keydown", {
                key: "Escape", bubbles: true, cancelable: true
            }));
            return opening;
        }"""
    )

    expect(chooser).to_be_hidden()
    expect(page.locator("[data-ingredient-row]")).to_have_count(0)
    expect(add).to_be_focused()
    expect(page.locator(".offcanvas-backdrop")).to_have_count(0)


@pytest.mark.parametrize("width", EDITOR_VIEWPORTS)
def test_refined_recipe_creation_empty_entry_and_amount_contributions(open_authenticated_page, width):
    page = open_authenticated_page("/recipes/new", width=width, height=900 if width >= 768 else 844)
    expect(page.locator('input[name="tags"]')).to_have_count(0)
    expect(page.locator("summary").get_by_text("Planning", exact=True)).to_be_visible()
    page.locator(".recipe-editor-organization summary").click()
    expect(page.locator('input[name="planning_labels"]').first).to_be_visible()
    expect(page.locator("[data-ingredient-row]")).to_have_count(0)
    add = page.locator("[data-add-ingredient]")
    expect(add).to_contain_text("Add first ingredient")
    expect(page.locator("[data-live-preview-status]")).to_be_visible()
    expect(page.locator("[data-live-preview-status]")).to_contain_text("Add an ingredient")
    add.click()
    chooser = page.locator("[data-food-selector-offcanvas]")
    expect(chooser).to_be_visible()
    page.keyboard.press("Escape")
    expect(add).to_be_focused()
    expect(page.locator("[data-ingredient-row]")).to_have_count(0)
    add.click()
    chooser.locator("[data-food-search]").fill("stone-ground wholegrain")
    chooser.locator('[data-food-results] [role="option"]', has_text=LONG_ENGLISH_NAME).click()
    row = page.locator("[data-ingredient-row]").first
    grams = row.locator('input[name="masses_g"]')
    expect(grams).to_be_focused()
    assert abs(add.bounding_box()["x"] - row.bounding_box()["x"]) <= 8
    expect(row.locator("[data-nutrition-kcal]")).to_have_text("—")
    grams.fill("100")
    expect(row.locator("[data-nutrition-kcal]")).to_have_text("80")
    grams.fill("200")
    expect(row.locator("[data-nutrition-kcal]")).to_have_text("160")
    expect(row.locator("[data-nutrition-protein]")).to_have_text("4")
    expect(row.locator("[data-food-change-label]")).to_be_visible()
    page.locator('input[name="final_weight_g"]').fill("200")
    expect(page.locator('[data-live-metric="kcal"] [data-live-metric-value]')).to_have_text("80")
    expect(page.locator("[data-live-preview-status]")).to_contain_text("200 g cooked recipe")
    row.locator("[data-food-choice]").click()
    chooser.locator("[data-food-search]").fill("Local catalogue food 006")
    chooser.locator('[data-food-results] [role="option"]').first.click()
    expect(row.locator("[data-nutrition-kcal]")).to_have_text("170")
    grams.fill("0")
    expect(row.locator("[data-nutrition-kcal]")).to_have_text("—")
    expect(page.locator('[data-live-metric="kcal"] [data-live-metric-value]')).to_have_text("—")
    grams.fill("")
    expect(row.locator("[data-nutrition-kcal]")).to_have_text("—")
    assert row.locator("[data-food-picker]").get_attribute("data-initial-food-kcal") == "85"
    row.locator("[data-remove-ingredient]").click()
    expect(page.locator("[data-ingredient-row]")).to_have_count(0)
    expect(add).to_contain_text("Add first ingredient")
    expect(add).to_be_focused()
    _assert_no_document_overflow(page)


def test_ingredient_contributions_are_scaled_in_server_render_without_javascript(browser, editor_site):
    context = browser.new_context(base_url=editor_site.base_url, java_script_enabled=False)
    try:
        context.add_cookies([{"name":SESSION_COOKIE, "value":editor_site.member_token, "url":editor_site.base_url}])
        page = context.new_page()
        page.goto(f"/versions/{editor_site.version_id(5)}?edit=1")
        first = page.locator("[data-ingredient-row]").first
        expect(first.locator('input[name="masses_g"]')).to_have_value("50")
        expect(first.locator("[data-nutrition-kcal]")).to_have_text("40")
        expect(first.locator("[data-nutrition-protein]")).to_have_text("1")
        archived = page.locator("[data-ingredient-row]", has_text=ARCHIVED_NAME)
        expect(archived.locator("[data-nutrition-kcal]")).to_have_text("47")
    finally:
        context.close()


@pytest.mark.parametrize("width", EDITOR_VIEWPORTS)
def test_editor_image_upload_preview_cancel_and_focus(open_authenticated_page, width):
    page = open_authenticated_page("/recipes/new", width=width, height=900)
    trigger = page.locator("[data-editor-cover-open]")
    expect(trigger).to_have_text(re.compile("Add image"))
    trigger.click()
    dialog = page.locator("[data-editor-cover-dialog]")
    expect(dialog).to_be_visible()
    assert dialog.evaluate("el => getComputedStyle(el).backgroundColor") == "rgb(255, 255, 255)"
    expect(dialog.locator("[data-editor-cover-generate]")).to_be_disabled()
    dialog.locator("[data-editor-cover-file]").set_input_files(
        {"name": "synthetic-cover.png", "mimeType": "image/png", "buffer": _test_recipe_cover_bytes()}
    )
    expect(dialog.locator("[data-editor-cover-use]")).to_be_enabled()
    expect(dialog.locator("[data-editor-cover-preview]")).to_be_visible()
    capture_dir = os.getenv("KBJU_EDITOR_IMAGE_CAPTURE_DIR")
    if capture_dir and width in (390, 1440):
        Path(capture_dir).mkdir(parents=True, exist_ok=True)
        dialog.screenshot(path=str(Path(capture_dir) / f"image-sheet-{width}.png"))
    expect(page.locator('input[name="cover_token"]')).to_have_value("")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    expect(page.locator('input[name="cover_token"]')).to_have_value("")
    trigger.click()
    dialog.locator("[data-editor-cover-file]").set_input_files(
        {"name": "synthetic-cover.png", "mimeType": "image/png", "buffer": _test_recipe_cover_bytes()}
    )
    expect(dialog.locator("[data-editor-cover-use]")).to_be_enabled()
    dialog.locator("[data-editor-cover-use]").click()
    expect(dialog).to_be_hidden()
    expect(page.locator('input[name="cover_token"]')).not_to_have_value("")
    expect(page.locator("[data-editor-cover-thumbnail]")).to_be_visible()
    expect(trigger).to_have_text(re.compile("Change image"))
    if capture_dir and width in (390, 1440):
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path=str(Path(capture_dir) / f"image-selection-{width}.png"))
    page.locator("[data-editor-cover-undo]").click()
    expect(page.locator('input[name="cover_token"]')).to_have_value("")
    expect(page.locator("[data-editor-cover-thumbnail]")).to_be_hidden()
    _assert_no_document_overflow(page)


def test_editor_image_generation_name_busy_errors_and_context(open_authenticated_page, editor_site):
    page = open_authenticated_page("/recipes/new", width=390, height=900)
    page.locator("#recipe-title-input").fill("Vegetable soup")
    page.locator("[data-editor-cover-open]").click()
    dialog = page.locator("[data-editor-cover-dialog]")
    generate = dialog.locator("[data-editor-cover-generate]")
    expect(generate).to_be_enabled()
    requests = []
    page.route("**/api/recipes/cover/generate", lambda route: requests.append(route))
    generate.click()
    expect(dialog.locator("[data-editor-cover-status]")).to_contain_text("Generating")
    expect(generate).to_be_disabled()
    page.wait_for_function("document.querySelector('[data-editor-cover-dialog]').getAttribute('aria-busy') === 'true'")
    assert requests and requests[0].request.post_data_json["title"] == "Vegetable soup"
    requests[0].fulfill(status=503, content_type="application/json", body='{"detail":"Please try again."}')
    expect(dialog.locator("[data-editor-cover-error]")).to_have_text("Please try again.")
    expect(generate).to_be_enabled()
    page.unroute("**/api/recipes/cover/generate")
    generate.click()
    expect(dialog.locator("[data-editor-cover-use]")).to_be_enabled(timeout=15000)
    assert editor_site.recipe_image_generator.calls[-1]["title"] == "Vegetable soup"
    dialog.locator("[data-editor-cover-use]").click()
    expect(page.locator("[data-editor-cover-thumbnail]")).to_be_visible()
    expect(page.locator("#recipe-title-input")).to_have_value("Vegetable soup")
    page.locator("#recipe-title-input").fill("   ")
    page.locator("[data-editor-cover-open]").click()
    expect(generate).to_be_disabled()


@pytest.mark.parametrize("width", EDITOR_VIEWPORTS)
def test_readonly_recipe_has_no_editor_image_mutations(open_authenticated_page, editor_site, width):
    page = open_authenticated_page(f"/versions/{editor_site.version_id(5)}?edit=1", role="readonly", width=width, height=900)
    expect(page.locator("[data-editor-cover-open]")).to_have_count(0)
    expect(page.locator("[data-editor-cover-dialog]")).to_have_count(0)
    _assert_no_document_overflow(page)

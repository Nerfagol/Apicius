"""Real FastAPI + disposable SQLite + built React workflow checks (no live providers)."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

from app.schemas.llm import NutritionLabelExtractResult

# Reuse the established rich synthetic dataset and controlled provider clients,
# but load the module separately so the legacy test module remains untouched.
_spec = importlib.util.spec_from_file_location(
    "react_incumbent_fixture", Path(__file__).with_name("test_web_recipe_editor_real_route.py")
)
legacy = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = legacy
_spec.loader.exec_module(legacy)
browser = legacy.browser
open_authenticated_page = legacy.open_authenticated_page
WIDTHS = [320, 390, 430, 768, 1024, 1199, 1200, 1440]
ARTIFACTS = Path("outputs/react-migration")


@pytest.fixture(scope="module")
def editor_site(tmp_path_factory):
    original = legacy._production_test_settings
    original_create = legacy.create_app

    def create_react_app(*args, **kwargs):
        application = original_create(*args, **kwargs)

        class Extractor:
            async def extract_nutrition_label(self, image_bytes, *, mime_type):
                return NutritionLabelExtractResult(
                    food_name="Synthetic reviewed label",
                    kcal_per_100g="150",
                    protein_per_100g="10",
                    fat_per_100g="5",
                    carbs_per_100g="15",
                    fiber_per_100g="2",
                    confidence="0.95",
                    warnings=["Synthetic fixture"],
                )

        application.state.label_photo_extractor = Extractor()
        return application

    def settings(**kwargs):
        result = original(**kwargs)
        result.frontend_engine = "react"
        result.app_allowed_hosts_raw = "127.0.0.1,localhost,test.local"
        return result

    legacy._production_test_settings = settings
    legacy.create_app = create_react_app
    try:
        yield from legacy.editor_site.__wrapped__(tmp_path_factory)
    finally:
        legacy._production_test_settings = original
        legacy.create_app = original_create


def no_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), page.evaluate(
        """() => Array.from(document.querySelectorAll('body *'))
          .filter(e=>e.getBoundingClientRect().right>innerWidth+1).slice(0,6)
          .map(e=>[e.tagName,e.className,e.getBoundingClientRect().right])"""
    )


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("role", ["member", "readonly"])
def test_react_real_pages_responsive_and_role_safe(
    open_authenticated_page, editor_site, width, role
):
    page = open_authenticated_page("/recipes", role=role, width=width)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    expect(page.get_by_role("heading", name="Recipes", exact=True)).to_be_visible()
    placeholder = page.get_by_role("searchbox").first.evaluate(
        "element => ({color:getComputedStyle(element,'::placeholder').color,"
        "opacity:getComputedStyle(element,'::placeholder').opacity})"
    )
    assert placeholder == {"color": "rgb(91, 100, 114)", "opacity": "1"}
    no_overflow(page)
    if width in [390, 1440] and role == "member":
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(ARTIFACTS / f"catalogue-{width}.png"), full_page=False)
    assert page.get_by_role("link", name="New recipe", exact=True).count() == (role == "member")
    if role == "readonly":
        assert page.get_by_role("button", name="Manage", exact=False).count() == 0
    paths = [
        ("/", "Your recent recipes"),
        (f"/recipes/{editor_site.family_id('history_20')}", None),
        (f"/versions/{editor_site.version_id(5)}", None),
        ("/foods", "Foods and synonyms"),
        (f"/foods/{editor_site.food_ids['english']}", None),
    ]
    for path, heading in paths:
        page.goto(path)
        expect(page.locator("main h1")).to_be_visible()
        if heading:
            expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        no_overflow(page)
    page.goto(f"/recipes/{editor_site.family_id('history_20')}")
    expect(page.get_by_role("heading", name="Version history", exact=True)).to_be_visible()
    for metric in ["Weight", "kcal", "Protein", "Fat", "Carbs"]:
        expect(page.locator(".version-row").first.get_by_text(metric, exact=True)).to_be_visible()
    for target in page.get_by_role("button", name="Delete version", exact=False).all():
        rect = target.bounding_box()
        assert rect["width"] >= 44 and rect["height"] >= 44
    if width in [390, 1440] and role == "member":
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(ARTIFACTS / f"history-{width}.png"), full_page=False)
    if role == "member":
        page.goto(f"/versions/{editor_site.version_id(5)}?edit=1")
        expect(page.get_by_label("Recipe name", exact=True)).to_be_visible()
        no_overflow(page)
        expect(page.locator(".editor-focus-header")).to_be_visible() if width < 768 else expect(
            page.locator(".app-header")
        ).to_be_visible()
        for metric in ["Weight", "kcal", "Protein", "Fat", "Carbs"]:
            expect(page.locator(".editor-footer").get_by_text(metric, exact=True)).to_be_visible()
        if width in [390, 1440]:
            page.screenshot(path=str(ARTIFACTS / f"editor-top-{width}.png"), full_page=False)
        last = page.get_by_role("textbox", name="Cooking instructions", exact=True)
        last.scroll_into_view_if_needed()
        last.focus()
        no_overflow(page)
        if width in [390, 1440]:
            page.screenshot(path=str(ARTIFACTS / f"editor-{width}.png"), full_page=False)
    assert not errors, errors


def test_react_create_review_save_and_history(open_authenticated_page, editor_site):
    page = open_authenticated_page("/recipes/new", width=390)
    expect(page.get_by_label("Recipe name", exact=True)).to_be_visible()
    page.get_by_label("Recipe name", exact=True).fill("React disposable recipe")
    page.get_by_role("button", name="Add first ingredient", exact=False).click()
    expect(page.get_by_role("dialog", name="Choose Product")).to_be_visible()
    page.get_by_role("searchbox", name="Search local foods").fill("Local catalogue food 003")
    page.locator(".editor-food-result").filter(has_text="Local catalogue food 003").click()
    page.locator(".editor-ingredient input[type=number]").fill("100")
    page.get_by_label("Cooked recipe weight in grams").fill("80")
    page.get_by_role("textbox", name="Cooking instructions", exact=True).fill(
        "Cook gently.\nServe warm."
    )
    page.get_by_role("button", name="Create Recipe", exact=True).click()
    expect(page.get_by_role("heading", name="React disposable recipe", exact=True)).to_be_visible()
    assert "/versions/" in page.url and "edit=1" not in page.url
    expect(page.get_by_text("confirmed", exact=True)).to_be_visible()
    page.get_by_role("link", name="Edit recipe", exact=True).click()
    expect(page.get_by_label("Recipe name", exact=True)).to_have_value("React disposable recipe")
    page.get_by_label("Recipe name", exact=True).fill("React disposable revised")
    page.get_by_role("button", name="Create New Version", exact=True).click()
    expect(page.get_by_role("heading", name="React disposable revised", exact=True)).to_be_visible()
    page.get_by_role("link", name="Version history", exact=True).click()
    expect(page.get_by_role("heading", name="Version history", exact=True)).to_be_visible()
    assert page.locator(".version-row").count() == 2
    page.get_by_role("button", name="Delete version 1", exact=True).click()
    expect(page.get_by_role("dialog", name="Confirm action")).to_be_visible()
    page.get_by_role("button", name="Confirm", exact=True).click()
    expect(page.locator(".version-row")).to_have_count(1)
    expect(page.locator(".version-row").get_by_text("v1", exact=True)).to_be_visible()
    page.goto("/recipes")
    page.get_by_role("button", name="Manage React disposable revised", exact=True).click()
    page.get_by_role("button", name="Delete recipe", exact=True).click()
    page.get_by_role("button", name="Confirm", exact=True).click()
    expect(page.get_by_role("heading", name="Recipes", exact=True)).to_be_visible()
    assert page.get_by_role("link", name="React disposable revised", exact=True).count() == 0


@pytest.mark.parametrize("width", [390, 1440])
def test_react_copy_recipe_opens_independent_v1(open_authenticated_page, editor_site, width):
    source_family_id = editor_site.family_id("history_20")
    source_version_id = editor_site.history_versions(20)[-1]
    page = open_authenticated_page("/recipes", width=width)
    manage = page.get_by_role("button", name=re.compile(r"^Manage History fixture 20:"))
    manage.click()
    page.get_by_role("button", name="Copy Recipe", exact=True).click()
    confirmation = page.get_by_role("dialog").filter(has_text="Copy of History fixture 20")
    expect(confirmation).to_be_visible()
    no_overflow(page)
    with page.expect_response(f"**/recipes/{source_family_id}/copy") as result:
        confirmation.get_by_role("button", name=re.compile(r"^(Confirm|Create copy)$")).click()
    assert result.value.ok and result.value.request.method == "POST"
    page.wait_for_url(re.compile(r"/versions/[^/?]+\?recipe_saved=copied$"))
    assert source_version_id not in page.url
    copied_heading = page.get_by_role("heading", name=re.compile(r"^Copy of History fixture 20:"))
    expect(copied_heading).to_be_visible()
    expect(page.get_by_text("Revision 20: roast gently, then mix.", exact=True)).to_be_visible()
    history = page.get_by_role("link", name="Version history", exact=True)
    history_url = history.get_attribute("href")
    assert history_url and history_url != f"/recipes/{source_family_id}"
    try:
        history.click()
        expect(page.locator(".version-row")).to_have_count(1)
        expect(page.locator(".version-row").get_by_text("v1", exact=True)).to_be_visible()
        assert page.request.get(history_url + "/cover").status == 404
        assert page.request.get(f"/recipes/{source_family_id}/cover").status == 200
    finally:
        legacy._remove_disposable_history_family(editor_site, history_url.rsplit("/", 1)[-1])


def test_react_copy_confirmation_wraps_a_long_title_at_320(open_authenticated_page, editor_site):
    title = "Recipe" + "x" * 93
    family_id, _ = legacy._create_disposable_history_family(editor_site, 1, title=title)
    try:
        page = open_authenticated_page("/recipes", width=320)
        page.get_by_role("button", name=f"Manage {title}", exact=True).click()
        page.get_by_role("button", name="Copy Recipe", exact=True).click()
        dialog = page.get_by_role("dialog", name="Copy Recipe", exact=True)
        expect(dialog).to_contain_text(title)
        assert dialog.evaluate(
            "element => element.scrollWidth <= element.clientWidth"
        ), dialog.evaluate("element => [element.clientWidth, element.scrollWidth]")
    finally:
        legacy._remove_disposable_history_family(editor_site, family_id)


def test_react_admin_pages_and_login_return_path(open_authenticated_page, editor_site):
    page = open_authenticated_page("/admin/users", role="admin", width=390)
    expect(page.get_by_role("heading", name="Users", exact=True)).to_be_visible()
    for path in ["/admin/integrations", "/admin/food-reviews"]:
        page.goto(path)
        expect(page.locator("main h1")).to_be_visible()
        no_overflow(page)
    page.context.clear_cookies()
    page.goto(f"/versions/{editor_site.version_id(1)}?edit=1")
    expect(page.get_by_role("button", name="Continue", exact=True)).to_be_visible()
    assert (
        page.locator('input[name="next"]').input_value()
        == f"/versions/{editor_site.version_id(1)}?edit=1"
    )


def test_react_label_and_pending_image_real_api(open_authenticated_page):
    page = open_authenticated_page("/recipes/new", width=390)
    expect(page.get_by_label("Recipe name", exact=True)).to_be_visible()
    page.get_by_label("Recipe name", exact=True).fill("Pending image and reviewed label")
    page.get_by_role("button", name="Add image", exact=True).click()
    image_dialog = page.get_by_role("dialog", name="Recipe image", exact=True)
    image_dialog.get_by_label("Upload image", exact=True).set_input_files(
        {
            "name": "synthetic.png",
            "mimeType": "image/png",
            "buffer": legacy._test_recipe_cover_bytes(),
        }
    )
    expect(image_dialog.get_by_role("button", name="Use image", exact=True)).to_be_enabled()
    expect(image_dialog.get_by_alt_text("Recipe image preview")).to_be_visible()
    image_dialog.get_by_role("button", name="Use image", exact=True).click()
    expect(page.get_by_alt_text("Selected recipe image")).to_be_visible()
    page.get_by_role("button", name="Undo selection", exact=True).click()
    expect(page.get_by_alt_text("Selected recipe image")).to_have_count(0)
    page.get_by_role("button", name="Add first ingredient", exact=False).click()
    page.get_by_role("button", name="Add New Product", exact=True).click()
    page.get_by_role("tab", name="Scan label", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Upload image", exact=True).set_input_files(
        {
            "name": "synthetic-label.png",
            "mimeType": "image/png",
            "buffer": legacy._test_recipe_cover_bytes(),
        }
    )
    preview = dialog.get_by_alt_text("Selected nutrition label")
    expect(preview).to_be_visible()
    expect(preview).to_have_attribute("src", __import__("re").compile("^data:image/"))
    assert preview.evaluate("image=>image.complete && image.naturalWidth > 0")
    dialog.get_by_role("button", name="Read Nutrition Label", exact=True).click()
    expect(dialog.get_by_text("Review every extracted value", exact=True)).to_be_visible()
    expect(dialog.locator(".quick-food-review-hint").first).to_contain_text("Extracted")
    dialog.get_by_label("Calories (kcal)", exact=True).fill("155")
    expect(dialog.locator(".quick-food-review-hint").filter(has_text="Corrected")).to_have_count(1)
    dialog.get_by_role("button", name="Accept and use", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("button", name="Synthetic reviewed label", exact=False)).to_be_visible()
    no_overflow(page)


@pytest.mark.parametrize("width", [320, 390, 430, 768, 1024, 1440])
def test_modern_editor_keeps_fields_and_actions_clear_at_each_width(
    open_authenticated_page, editor_site, width
):
    page = open_authenticated_page(f"/versions/{editor_site.version_id(5)}?edit=1", width=width)
    expect(page.get_by_label("Recipe name", exact=True)).to_be_visible()
    no_overflow(page)
    expect(page.locator(".editor-mass-unit").first).to_have_text("g")
    expect(page.locator(".editor-mass-unit").first).to_be_visible()
    field = page.get_by_role("textbox", name="Cooking instructions", exact=True)
    field.scroll_into_view_if_needed()
    field.focus()
    field_rect = field.bounding_box()
    save_rect = page.locator(".editor-footer").bounding_box()
    horizontally_overlapping = (
        field_rect["x"] < save_rect["x"] + save_rect["width"]
        and save_rect["x"] < field_rect["x"] + field_rect["width"]
    )
    assert not horizontally_overlapping or (
        field_rect["y"] + field_rect["height"] <= save_rect["y"] + 1
    )
    if width >= 1024:
        assert not horizontally_overlapping, "Desktop estimate must sit beside the editing canvas"
    else:
        expect(page.get_by_role("button", name="Update Recipe", exact=True)).to_be_in_viewport()
    for name in ["Bold", "Italic", "Bulleted list", "Numbered list", "Heading 2", "Heading 3"]:
        control = page.get_by_role("button", name=name, exact=True)
        expect(control).to_have_attribute("title", name)
        if width < 768:
            rect = control.bounding_box()
            assert rect["width"] >= 44 and rect["height"] >= 44
    # Confirm the standard shell/focus header boundary survives the new composition.
    if width < 768:
        expect(page.locator(".editor-focus-header")).to_be_visible()
        expect(page.locator(".app-header")).not_to_be_visible()
    else:
        expect(page.locator(".app-header")).to_be_visible()
        expect(page.locator(".editor-focus-header")).not_to_be_visible()
    no_overflow(page)


def test_add_ingredient_works_on_android_http_origin(browser, editor_site):
    from urllib.parse import urlsplit

    # Keep the browser's real, insecure emulator origin while forwarding transport
    # to the disposable local server. Host-header-only tests miss this distinction.
    address = "http://10.0.2.2:18188"
    context = browser.new_context(
        base_url=address,
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
    )
    context.add_cookies(
        [
            {
                "name": "kbju_session",
                "value": editor_site.member_token,
                "url": address,
                "httpOnly": True,
                "sameSite": "Lax",
            }
        ]
    )
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def forward(route):
            parsed = urlsplit(route.request.url)
            target = editor_site.base_url + parsed.path
            if parsed.query:
                target += "?" + parsed.query
            route.fulfill(response=route.fetch(url=target))

        page.route("**/*", forward)
        page.goto("/recipes/new")
        expect(page.get_by_role("button", name="Add first ingredient", exact=False)).to_be_visible()
        assert page.evaluate("window.isSecureContext") is False
        assert page.evaluate("typeof crypto.randomUUID") == "undefined"
        page.get_by_role("button", name="Add first ingredient", exact=False).tap()
        expect(page.get_by_role("dialog", name="Choose Product")).to_be_visible()
        page.get_by_role("searchbox", name="Search local foods").fill("Local catalogue food 003")
        page.locator(".editor-food-result").filter(has_text="Local catalogue food 003").tap()
        expect(page.get_by_label("Amount (g)", exact=True)).to_be_focused()
        page.get_by_role("button", name="Add ingredient", exact=False).tap()
        expect(page.get_by_role("dialog", name="Choose Product")).to_be_visible()
        assert page.locator(".editor-ingredient").count() == 2
        assert not errors, errors
    finally:
        context.close()


def test_react_browser_draft_recovery_and_undo(open_authenticated_page):
    page = open_authenticated_page("/recipes/new", width=390)
    page.on("dialog", lambda dialog: dialog.accept())
    page.get_by_label("Recipe name", exact=True).fill("Recover this local draft")
    page.get_by_role("button", name="Add first ingredient", exact=False).click()
    page.get_by_role("searchbox", name="Search local foods").fill("Local catalogue food 003")
    page.locator(".editor-food-result").filter(has_text="Local catalogue food 003").click()
    page.get_by_label("Amount (g)", exact=True).fill("142.5")
    page.get_by_role("button", name="Delete ingredient 1", exact=True).click()
    page.get_by_role("button", name="Undo removal", exact=True).click()
    expect(page.get_by_label("Amount (g)", exact=True)).to_have_value("142.5")
    page.reload()
    expect(page.get_by_role("region", name="Unsaved browser draft")).to_be_visible()
    expect(page.get_by_label("Recipe name", exact=True)).to_have_value("")
    page.get_by_role("button", name="Restore draft", exact=True).click()
    expect(page.get_by_label("Recipe name", exact=True)).to_have_value("Recover this local draft")
    expect(page.get_by_label("Amount (g)", exact=True)).to_have_value("142.5")
    no_overflow(page)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS / "everyday-editor-390.png"), full_page=True)


@pytest.mark.parametrize("width", [320, 390, 430, 768, 1024, 1440])
@pytest.mark.parametrize("role", ["member", "readonly"])
def test_react_everyday_foods_and_cooking_layout(open_authenticated_page, editor_site, width, role):
    page = open_authenticated_page("/foods", width=width, role=role)
    page.set_default_timeout(5000)
    expect(page.get_by_label("Filter foods", exact=True)).to_be_visible()
    page.get_by_label("Filter foods", exact=True).fill("Local catalogue food 003")
    page.get_by_role("combobox", name="Sort by").select_option("protein")
    link = page.get_by_role("link", name="Local catalogue food 003", exact=False).first
    link.click()
    page.goto("/foods")
    expect(page.get_by_label("Filter foods", exact=True)).to_have_value("Local catalogue food 003")
    expect(page.get_by_role("combobox", name="Sort by")).to_have_value("protein")
    no_overflow(page)
    page.get_by_role("button", name="Clear filters", exact=True).click()
    no_overflow(page)
    if width in [390, 1440] and role == "member":
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(ARTIFACTS / f"everyday-foods-{width}.png"), full_page=False)
    page.goto(f"/versions/{editor_site.version_id(5)}")
    page.get_by_role("link", name="Cooking view", exact=True).click()
    expect(page.get_by_role("heading", name="Cooking instructions", exact=True)).to_be_visible()
    expect(page.locator(".app-header")).to_be_hidden()
    expect(page.get_by_role("link", name="Edit recipe", exact=True)).to_have_count(0)
    expect(page.locator(".cooking-ingredients li").first).to_contain_text("g")
    no_overflow(page)
    if width in [390, 1440] and role == "member":
        page.screenshot(path=str(ARTIFACTS / f"everyday-cooking-{width}.png"), full_page=True)
    page.get_by_role("link", name="Back to recipe", exact=True).click()
    expect(page.locator(".app-header")).to_be_visible()


def test_react_catalogue_scroll_reset_and_url_override(open_authenticated_page, editor_site):
    page = open_authenticated_page("/foods", width=390)
    expect(page.get_by_label("Filter foods", exact=True)).to_be_visible()
    page.evaluate("scrollTo(0, 650)")
    assert page.evaluate("scrollY") > 600
    page.goto(f"/foods/{editor_site.food_ids['english']}")
    page.goto("/foods")
    page.wait_for_function("() => scrollY > 600")
    page.goto("/foods?q=Local%20catalogue%20food%20003")
    expect(page.get_by_label("Filter foods", exact=True)).to_have_value("Local catalogue food 003")
    page.wait_for_function("() => scrollY === 0")
    page.goto("/foods")
    expect(page.get_by_label("Filter foods", exact=True)).to_have_value("Local catalogue food 003")
    assert page.evaluate("scrollY") == 0


@pytest.mark.parametrize("width", [320, 390, 430, 768, 1024, 1440])
def test_react_quick_product_dialog_controls_and_fields(open_authenticated_page, width):
    page = open_authenticated_page("/recipes/new", width=width)
    page.get_by_role("button", name="Add first ingredient", exact=False).click()
    page.get_by_role("button", name="Add New Product", exact=True).click()
    dialog = page.get_by_role("dialog", name="Add New Product", exact=True)
    expect(dialog).to_be_visible()
    tabs = dialog.get_by_role("tab")
    bounds = [tab.bounding_box() for tab in tabs.all()]
    assert abs(bounds[0]["width"] - bounds[1]["width"]) < 1
    assert all(rect["width"] >= 110 and rect["height"] >= 44 for rect in bounds)
    expect(dialog.get_by_role("group", name="Nutrition per 100 g")).to_be_visible()
    for label in ["Calories (kcal)", "Protein (g)", "Fat (g)", "Carbs (g)", "Fibre (g, optional)"]:
        control = dialog.get_by_role("spinbutton", name=label, exact=True)
        assert control.bounding_box()["height"] >= 44
        assert control.evaluate("e => parseFloat(getComputedStyle(e).fontSize)") >= 16
    protein = dialog.get_by_role("spinbutton", name="Protein (g)", exact=True).bounding_box()
    fat = dialog.get_by_role("spinbutton", name="Fat (g)", exact=True).bounding_box()
    carbs = dialog.get_by_role("spinbutton", name="Carbs (g)", exact=True).bounding_box()
    fibre = dialog.get_by_role("spinbutton", name="Fibre (g, optional)", exact=True).bounding_box()
    assert abs(protein["y"] - fat["y"]) < 1
    assert abs(carbs["y"] - fibre["y"]) < 1
    no_overflow(page)
    assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
    if width in [390, 1440]:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(ARTIFACTS / f"quick-product-manual-{width}.png"))
    dialog.get_by_role("tab", name="Scan label", exact=True).click()
    for action in dialog.locator(".quick-food-photo-action").all():
        rect = action.bounding_box()
        assert rect["width"] >= 110 and rect["height"] >= 44
    with page.expect_file_chooser() as selection:
        dialog.locator(".quick-food-photo-action").filter(has_text="Upload image").click()
    selection.value.set_files(
        {
            "name": "nutrition-label.png",
            "mimeType": "image/png",
            "buffer": legacy._test_recipe_cover_bytes(),
        }
    )
    expect(dialog.get_by_alt_text("Selected nutrition label")).to_be_visible()
    expect(dialog.get_by_label("Take photo", exact=True)).to_have_attribute(
        "capture", "environment"
    )
    assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
    no_overflow(page)
    if width in [390, 1440]:
        page.screenshot(path=str(ARTIFACTS / f"quick-product-scan-{width}.png"))
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("dialog", name="Choose Product", exact=True)).to_be_visible()


@pytest.mark.parametrize("width", [320, 390, 430, 768, 1024, 1440])
def test_react_product_validation_duplicates_keyboard_and_recent_order(
    open_authenticated_page, width
):
    page = open_authenticated_page("/recipes/new", width=width)
    page.on("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Add first ingredient", exact=False).click()
    chooser = page.get_by_role("dialog", name="Choose Product", exact=True)
    expect(chooser.locator(".editor-food-pin")).to_have_count(0)
    expect(chooser.locator(".editor-food-result").first).to_be_visible()
    no_overflow(page)
    if width in [390, 1440]:
        page.screenshot(path=str(ARTIFACTS / f"product-chooser-{width}.png"))
    chooser.get_by_role("button", name="Add New Product", exact=True).click()
    dialog = page.get_by_role("dialog", name="Add New Product", exact=True)
    dialog.get_by_role("button", name="Create and use", exact=True).click()
    name = dialog.get_by_role("textbox", name="Product name", exact=True)
    expect(name).to_be_focused()
    expect(name).to_have_attribute("aria-invalid", "true")
    name.fill("A separate browser food")
    name.press("Enter")
    kcal = dialog.get_by_role("spinbutton", name="Calories (kcal)", exact=True)
    expect(kcal).to_be_focused()
    kcal.fill("0")
    kcal.press("Enter")
    protein = dialog.get_by_role("spinbutton", name="Protein (g)", exact=True)
    expect(protein).to_be_focused()
    protein.fill("101")
    dialog.get_by_role("button", name="Create and use", exact=True).click()
    expect(protein).to_be_focused()
    expect(protein).to_have_attribute("aria-invalid", "true")
    protein.fill("0")
    expect(protein).not_to_have_attribute("aria-invalid", "true")
    fibre = dialog.get_by_role("spinbutton", name="Fibre (g, optional)", exact=True)
    fibre.focus()
    fibre.press("Enter")
    expect(dialog).to_be_visible()
    expect(fibre).not_to_be_focused()
    name.fill("Local catalogue food 003")
    reuse = dialog.get_by_role("button", name="Use existing Local catalogue food 003", exact=True)
    expect(reuse).to_be_visible()
    no_overflow(page)
    assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
    if width in [390, 1440]:
        page.screenshot(path=str(ARTIFACTS / f"product-duplicates-errors-{width}.png"))
    reuse.click()
    expect(dialog).to_have_count(0)
    expect(
        page.get_by_role("button", name="Change Local catalogue food 003", exact=True)
    ).to_be_visible()


@pytest.mark.parametrize("width", [320, 390, 430, 768, 1024, 1440])
def test_react_instructions_workspace_roundtrip(open_authenticated_page, width):
    page = open_authenticated_page("/recipes/new", width=width)
    page.get_by_label("Recipe name", exact=True).fill(f"Instructions workspace {width}")
    field = page.get_by_role("textbox", name="Cooking instructions", exact=True)
    field.fill("Stir gently.")
    field.press("Control+A")
    field.evaluate("""element => {
      const clipboard = new DataTransfer();
      clipboard.setData('text/html', '<p><img src="https://invalid.example/photo.jpg"></p>');
      element.dispatchEvent(new ClipboardEvent('paste', {
        bubbles: true, cancelable: true, clipboardData: clipboard
      }));
    }""")
    expect(field).to_have_text("Stir gently.")
    field.press("Control+A")
    page.get_by_role("button", name="Bold", exact=True).click()
    expect(page.get_by_role("button", name="Bold", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    page.get_by_role("button", name="Heading 2", exact=True).click()
    expect(page.get_by_role("button", name="Heading 2", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    page.get_by_role("button", name="Expand instructions", exact=True).click()
    dialog = page.get_by_role("dialog", name="Expanded instructions", exact=True)
    expanded = dialog.get_by_role("textbox", name="Cooking instructions", exact=True)
    expect(expanded).to_contain_text("Stir gently.")
    expanded.focus()
    expanded.press("Control+A")
    expanded.evaluate("""element => {
      const clipboard = new DataTransfer();
      clipboard.setData('text/html', [
        '<h2 style="color:red">Prepare</h2>',
        '<p style="font-size:40px">Chop <b class="copied">gently</b>.</p>',
        '<ol><li>Heat</li><li>Serve</li></ol>',
        '<img src="https://invalid.example/paste.jpg" onerror="alert(1)">',
        '<script>window.pasteExecuted=true</script>'
      ].join(''));
      clipboard.setData('text/plain', 'Prepare\\nChop gently.\\n1. Heat\\n2. Serve');
      element.dispatchEvent(new ClipboardEvent('paste', {
        bubbles: true, cancelable: true, clipboardData: clipboard
      }));
    }""")
    expect(expanded.locator("h2")).to_have_text("Prepare")
    expect(expanded.locator("li")).to_have_count(2)
    assert expanded.locator("script,img,[style],[class]").count() == 0
    assert page.evaluate("window.pasteExecuted") is None
    dialog.get_by_role("button", name="Preview instructions", exact=True).click()
    preview = dialog.get_by_role("region", name="Instructions preview", exact=True)
    expect(preview.get_by_role("heading", name="Prepare", exact=True)).to_be_visible()
    expect(preview.locator("li")).to_have_count(2)
    assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
    no_overflow(page)
    if width in [390, 1440]:
        page.screenshot(path=str(ARTIFACTS / f"instructions-preview-{width}.png"))
    dialog.get_by_role("button", name="Continue writing", exact=True).click()
    if width in [390, 1440]:
        page.screenshot(path=str(ARTIFACTS / f"instructions-expanded-{width}.png"))
    dialog.get_by_role("button", name="Close Expanded instructions", exact=True).click()
    expect(page.get_by_role("button", name="Expand instructions", exact=True)).to_be_focused()
    page.get_by_role("button", name="Edit source", exact=True).click()
    source = page.get_by_role("textbox", name="Cooking instructions source", exact=True)
    expect(source).to_have_value("## Prepare\nChop **gently**.\n1. Heat\n2. Serve")
    page.get_by_role("button", name="Rich text", exact=True).click()
    page.get_by_role("button", name="Add first ingredient", exact=False).click()
    page.get_by_role("searchbox", name="Search local foods").fill("Local catalogue food 003")
    page.locator(".editor-food-result").filter(has_text="Local catalogue food 003").click()
    page.get_by_label("Amount (g)", exact=True).fill("100")
    page.get_by_label("Cooked recipe weight in grams").fill("80")
    page.get_by_role("button", name="Create Recipe", exact=True).click()
    expect(
        page.get_by_role("heading", name=f"Instructions workspace {width}", exact=True)
    ).to_be_visible()
    expect(page.locator(".rich-instructions h2")).to_have_text("Prepare")
    expect(page.locator(".rich-instructions li")).to_have_count(2)


@pytest.fixture(scope="module")
def channel_site(tmp_path_factory):
    original = legacy._production_test_settings

    def settings(**kwargs):
        result = original(**kwargs)
        result.telegram_private_channel_id = -100123456789
        return result

    # This app only enqueues database jobs. No Telegram worker runs in the fixture.
    legacy._production_test_settings = settings
    try:
        yield from editor_site.__wrapped__(tmp_path_factory)
    finally:
        legacy._production_test_settings = original


@pytest.fixture
def open_channel_page(browser, channel_site):
    yield from legacy.open_authenticated_page.__wrapped__(browser, channel_site)


def channel_job_count(site, version_id):
    from sqlalchemy import select

    from app.models.telegram import TelegramOutbox, TelegramOutboxEventType

    async def count():
        async with site.session_factory() as session:
            events = (
                (
                    await session.execute(
                        select(TelegramOutbox).where(
                            TelegramOutbox.event_type
                            == TelegramOutboxEventType.CHANNEL_VERSION_PUBLISH
                        )
                    )
                )
                .scalars()
                .all()
            )
            return sum(event.payload.get("version_id") == version_id for event in events)

    return legacy._run_async(count())


@pytest.mark.parametrize("width", [320, 390, 430, 768, 1024, 1440])
def test_react_save_then_review_channel_without_automatic_publish(
    open_channel_page, channel_site, width
):
    version_id = channel_site.version_id(5)
    baseline = channel_job_count(channel_site, version_id)
    page = open_channel_page(f"/versions/{version_id}?edit=1", width=width)
    page.get_by_label("Recipe name", exact=True).fill(f"Review channel {width}")
    footer = page.locator(".editor-footer")
    expect(footer.get_by_role("button")).to_have_count(3)
    action = footer.get_by_role("button", name="Save and post to channel", exact=True)
    expect(action).to_be_enabled()
    action.scroll_into_view_if_needed()
    no_overflow(page)
    if width in [390, 1440]:
        page.screenshot(path=str(ARTIFACTS / f"channel-editor-{width}.png"))
    action.click()
    dialog = page.get_by_role("dialog", name="Review channel post", exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.locator(".message-preview")).to_contain_text(f"Review channel {width}")
    assert "review_channel=1" in page.url
    assert channel_job_count(channel_site, version_id) == baseline
    no_overflow(page)
    assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
    if width in [390, 1440]:
        page.screenshot(path=str(ARTIFACTS / f"channel-review-{width}.png"))
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_have_count(0)
    assert "review_channel" not in page.url
    expect(page.get_by_role("heading", name=f"Review channel {width}", exact=True)).to_be_visible()
    assert channel_job_count(channel_site, version_id) == baseline
    page.get_by_role("link", name="Edit recipe", exact=True).click()
    page.get_by_label("Recipe name", exact=True).fill(f"Approved channel {width}")
    page.get_by_role("button", name="Save and post to channel", exact=True).click()
    dialog = page.get_by_role("dialog", name="Review channel post", exact=True)
    expect(dialog).to_be_visible()
    assert channel_job_count(channel_site, version_id) == baseline
    dialog.get_by_role("button", name="Post to channel", exact=True).click()
    expect(dialog).to_have_count(0)
    page.wait_for_url("**/*telegram_sync=queued*")
    assert channel_job_count(channel_site, version_id) == baseline + 1


def test_react_new_recipe_save_channel_and_readonly_gate(open_channel_page, channel_site):
    page = open_channel_page("/recipes/new", width=390)
    page.get_by_label("Recipe name", exact=True).fill("New saved channel review")
    page.get_by_role("button", name="Add first ingredient", exact=False).click()
    page.get_by_role("searchbox", name="Search local foods").fill("Local catalogue food 003")
    page.locator(".editor-food-result").filter(has_text="Local catalogue food 003").click()
    page.get_by_label("Amount (g)", exact=True).fill("100")
    page.get_by_label("Cooked recipe weight in grams").fill("80")
    expect(page.locator(".editor-footer").get_by_role("button")).to_have_count(2)
    page.get_by_role("button", name="Save and post to channel", exact=True).click()
    dialog = page.get_by_role("dialog", name="Review channel post", exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.locator(".message-preview")).to_contain_text("New saved channel review")
    version_id = page.url.split("/versions/")[1].split("?")[0]
    assert channel_job_count(channel_site, version_id) == 0
    for width in [320, 390, 430, 768, 1024, 1440]:
        readonly = open_channel_page(
            f"/versions/{version_id}?edit=1&review_channel=1", role="readonly", width=width
        )
        expect(
            readonly.get_by_role("dialog", name="Review channel post", exact=True)
        ).to_have_count(0)
        expect(
            readonly.get_by_role("button", name="Save and post to channel", exact=True)
        ).to_have_count(0)
        no_overflow(readonly)
    assert channel_job_count(channel_site, version_id) == 0


def test_keyboard_save_dock_stays_visible_while_scrolling_ingredients(
    open_authenticated_page, editor_site
):
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1", width=390
    )
    page.add_init_script("""Object.defineProperty(window, 'visualViewport', {
        configurable: true,
        value: Object.assign(new EventTarget(), {height: window.innerHeight, offsetTop: 0})
    });""")
    page.reload()
    grams = page.locator('.editor-mass-input input').first
    grams.focus()
    page.evaluate("""() => {
        window.visualViewport.height = 413;
        window.visualViewport.dispatchEvent(new Event('resize'));
    }""")
    footer = page.locator('.editor-footer')
    expect(footer).to_have_class('editor-footer editor-keyboard-open')
    assert footer.evaluate("e => getComputedStyle(e).position") == 'fixed'
    for scroll in [0, 350, 700]:
        page.evaluate('(y) => window.scrollTo(0,y)', scroll)
        box = footer.bounding_box()
        assert box['y'] >= 0 and abs(box['y'] + box['height'] - 413) <= 2
        expect(footer.get_by_role('button', name='Save', exact=True)).to_be_visible()
        assert box['height'] <= 64
    page.evaluate("""() => {
        window.visualViewport.height = window.innerHeight;
        window.visualViewport.dispatchEvent(new Event('resize'));
    }""")
    expect(footer).not_to_have_class('editor-footer editor-keyboard-open')
    expect(page.locator('.editor-footer-metrics')).to_be_visible()


@pytest.mark.parametrize("width", [320, 390, 430, 768, 1024, 1440])
def test_focused_writing_keeps_toolbar_separate_and_done_retains_edits(
    open_authenticated_page, editor_site, width
):
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1", width=width
    )
    page.get_by_role("button", name="Expand instructions", exact=True).click()
    dialog = page.get_by_role("dialog", name="Expanded instructions", exact=True)
    field = dialog.get_by_role("textbox", name="Cooking instructions", exact=True)
    field.fill("Mix gently and serve warm.")
    field.evaluate("""e => {
        const r = document.createRange(); r.selectNodeContents(e);
        const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
        e.dispatchEvent(new KeyboardEvent('keyup', {bubbles:true}));
    }""")
    if width < 768:
        style = dialog.get_by_role("combobox", name="Text style")
        style.dispatch_event("pointerdown")
        field.evaluate("""e => {
            const s = window.getSelection(); s.collapseToStart();
            e.dispatchEvent(new FocusEvent('blur'));
            document.dispatchEvent(new Event('selectionchange'));
        }""")
        style.select_option("h2")
        assert page.evaluate("getSelection().toString()") == "Mix gently and serve warm."
        expect(field.locator("h2")).to_have_text("Mix gently and serve warm.")
        style.select_option("p")
        expect(field.locator("h2")).to_have_count(0)
        expect(field).to_have_text("Mix gently and serve warm.")
        style.select_option("ul")
        expect(field.locator("li")).to_have_text("Mix gently and serve warm.")
        style.select_option("p")
        expect(field.locator("li")).to_have_count(0)
        expect(field).to_have_text("Mix gently and serve warm.")
        toolbar = dialog.get_by_role("group", name="Instruction formatting")
        bounds, dock = dialog.bounding_box(), toolbar.bounding_box()
        assert abs(bounds["y"] + bounds["height"] - page.viewport_size["height"]) <= 2
        assert dock["y"] + dock["height"] <= bounds["y"] + bounds["height"]
        assert dock["height"] <= 52
        for button in toolbar.get_by_role("button").all():
            if button.is_visible():
                rect = button.bounding_box()
                assert rect["width"] >= 44 and rect["height"] >= 44
    else:
        dialog.get_by_role("button", name="Heading 2", exact=True).click()
        expect(field.locator("h2")).to_have_text("Mix gently and serve warm.")
        source = dialog.get_by_role("button", name="Edit source", exact=True)
        assert source.evaluate("e => e.scrollWidth <= e.clientWidth")
        source.click()
        expect(dialog.get_by_role("textbox", name="Cooking instructions source")).to_have_value(
            "## Mix gently and serve warm."
        )
        rich = dialog.get_by_role("button", name="Rich text", exact=True)
        assert rich.evaluate("e => e.scrollWidth <= e.clientWidth")
        rich.click()
    no_overflow(page)
    dialog.get_by_role("button", name="Done writing", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("textbox", name="Cooking instructions", exact=True)).to_have_text(
        "Mix gently and serve warm."
    )
    expect(page.get_by_role("button", name="Expand instructions", exact=True)).to_be_focused()


def test_editor_prevents_vertical_pull_to_refresh_without_changing_catalogue(
    open_authenticated_page, editor_site
):
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1", width=390
    )
    expect(page.locator("html")).to_have_css("overscroll-behavior-y", "none")
    page.locator(".editor-focus-header a").first.click()
    expect(page.locator(".editor-workspace")).to_have_count(0)
    expect(page.locator("html")).to_have_css("overscroll-behavior-y", "auto")


@pytest.mark.parametrize("width", [320, 390, 430, 768, 1024, 1440])
def test_keyboard_keeps_live_calories_and_protein_without_growing_dock(
    open_authenticated_page, editor_site, width
):
    page = open_authenticated_page(
        f"/versions/{editor_site.version_id(5)}?edit=1", width=width
    )
    page.add_init_script("""Object.defineProperty(window, 'visualViewport', {
        configurable: true,
        value: Object.assign(new EventTarget(), {height: innerHeight, offsetTop: 0})
    });""")
    page.reload()
    grams = page.locator(".editor-mass-input input").first
    grams.focus()
    page.evaluate("""() => {
        visualViewport.height = 413;
        visualViewport.dispatchEvent(new Event('resize'));
    }""")
    compact = page.get_by_role(
        "group", name="Estimated calories and protein per 100 g cooked"
    )
    footer = page.locator(".editor-footer")
    if width < 1024:
        expect(compact).to_be_visible()
        for amount in ["250", "750", "9999999"]:
            grams.fill(amount)
            expected = footer.locator(".editor-footer-metrics dd").all_text_contents()
            values = compact.locator("dd").all_text_contents()
            assert float(values[0]) == float(expected[1])
            assert float(values[1]) == float(expected[2])
            assert len(values[1].split(".")[-1]) == 1
            assert footer.bounding_box()["height"] <= 64
            for button in footer.get_by_role("button").all():
                rect = button.bounding_box()
                assert rect["width"] >= 44 and rect["height"] >= 44
            no_overflow(page)
        for scroll in [0, 450, 850]:
            page.evaluate("y => scrollTo(0,y)", scroll)
            bounds = compact.bounding_box()
            assert bounds["y"] >= 0 and bounds["y"] + bounds["height"] <= 413
        page.locator("#final-weight-g").fill("")
        expect(compact.locator("dd")).to_have_text(["—", "—"])
    else:
        expect(compact).to_have_count(0)
        expect(footer.locator(".editor-footer-metrics")).to_be_visible()

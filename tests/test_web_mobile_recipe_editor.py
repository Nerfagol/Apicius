# ruff: noqa: E501

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect, sync_playwright


@pytest.fixture
def page() -> Page:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        browser_page = browser.new_page()
        yield browser_page
        browser.close()


def _load_css(page: Page, *, width: int, height: int = 720) -> None:
    page.set_viewport_size({"width": width, "height": height})
    page.add_style_tag(path=str(Path("app/web/static/app.css").resolve()))


def _load_recipe_catalogue_css(
    page: Page, *, width: int, height: int = 720
) -> None:
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate('document.body.className = "recipe-shell recipe-ui recipe-catalogue"')
    for asset in (
        "app/web/static/vendor/tabler/1.4.0/tabler.min.css",
        "app/web/static/recipe_shell_tabler.css",
        "app/web/static/recipe_catalog_tabler.css",
    ):
        page.add_style_tag(path=str(Path(asset).resolve()))


def _load_recipe_editor_css(page: Page, *, width: int, height: int = 720) -> None:
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate('document.body.className = "recipe-shell recipe-editor"')
    for asset in (
        "app/web/static/vendor/tabler/1.4.0/tabler.min.css",
        "app/web/static/recipe_shell_tabler.css",
        "app/web/static/recipe_editor_tabler.css",
    ):
        page.add_style_tag(path=str(Path(asset).resolve()))


def _load_product_ui_css(page: Page, *, width: int, height: int = 720) -> None:
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate('document.body.className = "recipe-shell product-ui is-auth-screen"')
    for asset in (
        "app/web/static/vendor/tabler/1.4.0/tabler.min.css",
        "app/web/static/recipe_shell_tabler.css",
        "app/web/static/app.css",
    ):
        page.add_style_tag(path=str(Path(asset).resolve()))


def _has_page_horizontal_overflow(page: Page) -> bool:
    return page.evaluate(
        "document.documentElement.scrollWidth > document.documentElement.clientWidth"
    )


def _mount_quick_food_dialog(
    page: Page,
    *,
    width: int,
    height: int = 720,
    direction: str = "ltr",
):
    page.set_content(
        """
        <aside class="offcanvas offcanvas-end food-selector-drawer"></aside>
        <dialog class="quick-food-dialog" aria-labelledby="quick-food-title">
          <div class="quick-food-shell">
            <header class="quick-food-header">
              <div>
                <h2 id="quick-food-title">Add New Product</h2>
                <p>Create a local food and use it in this ingredient.</p>
              </div>
              <button type="button" class="btn" aria-label="Close product editor">Close</button>
            </header>
            <div class="quick-food-tabs" role="tablist" aria-label="Product creation method">
              <button type="button" class="quick-food-tab" role="tab" aria-selected="false" tabindex="-1">Manual</button>
              <button type="button" class="quick-food-tab is-active" role="tab" aria-selected="true" tabindex="0">Scan label</button>
            </div>
            <div class="quick-food-content">
              <section role="tabpanel" aria-label="Scan label">
                <label class="quick-food-upload">
                  <strong>Take or choose a label photo</strong>
                  <span>JPEG, PNG, or WebP · up to 10 MB and 40 MP</span>
                  <input type="file" data-quick-food-photo>
                </label>
                <button type="button" class="btn btn-outline-primary w-100" data-quick-food-extract>Read Nutrition Label</button>
                <div class="quick-food-review-note">
                  <strong>Review the extracted values</strong>
                  <ul><li>Confirm the carbohydrate value.</li></ul>
                </div>
              </section>
              <div class="quick-food-fields">
                <label class="recipe-editor-field quick-food-name">
                  <span>Product name</span>
                  <input class="form-control" type="text">
                </label>
                <div class="quick-food-nutrient-grid">
                  <label class="recipe-editor-field"><span>Calories</span><input class="form-control" type="number"></label>
                  <label class="recipe-editor-field"><span>Protein</span><input class="form-control" type="number"></label>
                  <label class="recipe-editor-field"><span>Fat</span><input class="form-control" type="number"></label>
                  <label class="recipe-editor-field"><span>Carbs</span><input class="form-control" type="number"></label>
                  <label class="recipe-editor-field"><span>Fibre</span><input class="form-control" type="number"></label>
                </div>
              </div>
            </div>
            <footer class="quick-food-footer">
              <button type="button" class="btn btn-outline-secondary">Cancel</button>
              <button type="button" class="btn btn-primary">Create and use</button>
            </footer>
          </div>
        </dialog>
        """
    )
    page.evaluate("(direction) => { document.documentElement.dir = direction; }", direction)
    _load_recipe_editor_css(page, width=width, height=height)
    dialog = page.locator(".quick-food-dialog")
    dialog.evaluate("element => element.showModal()")
    return dialog


@pytest.mark.parametrize("width", [320, 390, 768, 1440])
def test_quick_food_dialog_geometry_and_targets_match_supported_viewports(
    page: Page,
    width: int,
) -> None:
    height = 720 if width >= 768 else 844
    dialog = _mount_quick_food_dialog(page, width=width, height=height)
    dialog_box = dialog.bounding_box()
    assert dialog_box is not None
    assert dialog_box["x"] >= -1
    assert dialog_box["x"] + dialog_box["width"] <= width + 1
    assert dialog_box["y"] >= -1
    assert dialog_box["y"] + dialog_box["height"] <= height + 1

    targets = [
        dialog.get_by_role("button", name="Close product editor"),
        dialog.get_by_role("tab", name="Manual"),
        dialog.get_by_role("tab", name="Scan label"),
        dialog.locator(".quick-food-upload"),
        dialog.locator("[data-quick-food-extract]"),
        dialog.get_by_role("button", name="Cancel"),
        dialog.get_by_role("button", name="Create and use"),
    ]
    for target in targets:
        box = target.bounding_box()
        assert box is not None
        assert box["height"] >= 44

    grid_columns = dialog.locator(".quick-food-nutrient-grid").evaluate(
        "element => getComputedStyle(element).gridTemplateColumns.split(' ').length"
    )
    assert grid_columns == (1 if width < 360 else 2)
    expected_radius = "0px" if width < 768 else "8px"
    assert dialog.evaluate("element => getComputedStyle(element).borderRadius") == expected_radius
    footer_box = dialog.locator(".quick-food-footer").bounding_box()
    assert footer_box is not None
    assert footer_box["y"] + footer_box["height"] <= dialog_box["y"] + dialog_box["height"] + 1
    assert not _has_page_horizontal_overflow(page)


def test_quick_food_tabs_and_upload_have_visible_focus_and_disabled_states(
    page: Page,
) -> None:
    dialog = _mount_quick_food_dialog(page, width=390, height=844)
    active_tab = dialog.get_by_role("tab", name="Scan label")
    active_tab.focus()
    tab_style = active_tab.evaluate(
        "element => ({ color: getComputedStyle(element).color, outline: getComputedStyle(element).outlineStyle })"
    )
    assert tab_style == {"color": "rgb(6, 103, 185)", "outline": "solid"}

    upload = dialog.locator(".quick-food-upload")
    photo = dialog.locator("[data-quick-food-photo]")
    photo.focus()
    assert upload.evaluate("element => getComputedStyle(element).outlineStyle") == "solid"

    active_tab.evaluate("element => { element.disabled = true; }")
    disabled_opacity = float(
        active_tab.evaluate("element => getComputedStyle(element).opacity")
    )
    assert 0.55 <= disabled_opacity < 1
    photo.evaluate("element => { element.disabled = true; }")
    assert upload.evaluate("element => getComputedStyle(element).cursor") == "not-allowed"
    upload_opacity = float(upload.evaluate("element => getComputedStyle(element).opacity"))
    assert 0.55 <= upload_opacity < 1


def test_quick_food_selector_edges_follow_inline_start_in_rtl(page: Page) -> None:
    dialog = _mount_quick_food_dialog(
        page,
        width=768,
        height=720,
        direction="rtl",
    )
    drawer_edges = page.locator(".food-selector-drawer").evaluate(
        """
        element => ({
          left: getComputedStyle(element).borderLeftWidth,
          right: getComputedStyle(element).borderRightWidth,
        })
        """
    )
    assert drawer_edges == {"left": "0px", "right": "1px"}
    list_padding = dialog.locator(".quick-food-review-note ul").evaluate(
        """
        element => ({
          left: getComputedStyle(element).paddingLeft,
          right: getComputedStyle(element).paddingRight,
        })
        """
    )
    assert list_padding == {"left": "0px", "right": "16px"}


@pytest.mark.parametrize("width", [320, 390, 768, 1440])
def test_login_hero_and_form_use_available_width(page: Page, width: int) -> None:
    page.set_content(
        """
        <main class="app-main">
          <section class="auth-layout">
            <div class="auth-hero"><h1>Open your recipe dashboard</h1><p>Manage recipes.</p></div>
            <form class="auth-panel"><label>Login code<input value="123456"></label><button>Continue</button></form>
          </section>
        </main>
        """
    )
    _load_css(page, width=width, height=900)

    layout = page.locator(".auth-layout").bounding_box()
    hero = page.locator(".auth-hero").bounding_box()
    panel = page.locator(".auth-panel").bounding_box()
    assert hero["width"] >= 250
    assert panel["width"] >= 250
    assert hero["x"] >= layout["x"] - 1
    assert panel["x"] + panel["width"] <= layout["x"] + layout["width"] + 1
    assert not _has_page_horizontal_overflow(page)


def test_product_login_copy_is_readable_on_the_neutral_hero(page: Page) -> None:
    page.set_content(
        """
        <main class="recipe-shell-main">
          <section class="auth-layout">
            <div class="auth-hero">
              <p class="eyebrow">Family KBJU</p>
              <h1>Open your recipe dashboard</h1>
              <p>Enter the one-time code from Telegram.</p>
            </div>
            <form class="auth-panel"><label>Login code<input value="123456"></label><button>Continue</button></form>
          </section>
        </main>
        """
    )
    _load_product_ui_css(page, width=320, height=568)

    assert page.locator(".auth-hero h1").evaluate(
        "element => getComputedStyle(element).color"
    ) == "rgb(31, 41, 55)"
    assert page.locator(".auth-hero p:last-child").evaluate(
        "element => getComputedStyle(element).color"
    ) == "rgb(92, 102, 117)"


def test_recipe_shell_uses_the_available_width_with_a_mobile_scrollbar(page: Page) -> None:
    page.set_content('<main class="recipe-shell-main" style="min-height: 80rem">Content</main>')
    page.set_viewport_size({"width": 320, "height": 568})
    page.evaluate('document.body.className = "recipe-shell"')
    for asset in (
        "app/web/static/vendor/tabler/1.4.0/tabler.min.css",
        "app/web/static/recipe_shell_tabler.css",
    ):
        page.add_style_tag(path=str(Path(asset).resolve()))
    page.add_style_tag(content="html { overflow-y: scroll; scrollbar-gutter: stable; }")

    assert page.evaluate("document.documentElement.clientWidth") < 320
    assert not _has_page_horizontal_overflow(page)


def test_new_recipe_organization_disclosure_has_a_touch_safe_target(page: Page) -> None:
    page.set_content(
        """
        <details class="recipe-editor-organization">
          <summary>Tags and planning</summary>
          <div class="recipe-editor-organization-fields">Fields</div>
        </details>
        """
    )
    _load_recipe_editor_css(page, width=320, height=568)

    summary = page.locator(".recipe-editor-organization summary").bounding_box()
    assert summary is not None
    assert summary["height"] >= 44
    assert page.locator(".recipe-editor-organization summary").evaluate(
        "element => getComputedStyle(element).display"
    ) == "list-item"


@pytest.mark.parametrize("width", [320, 390, 768, 1440])
def test_recipe_creation_errors_fit_and_remain_announced(page: Page, width: int) -> None:
    page.set_content(
        """
        <div class="recipe-editor-page" data-recipe-editor-page>
          <header class="recipe-editor-focus-header"><button>Back</button><strong>New Recipe</strong><button>Menu</button></header>
          <form class="version-edit-form" data-draft-form>
            <div class="container-xl recipe-editor-form-shell">
              <div class="alert alert-danger form-error-summary" role="alert">
                <strong>Check the recipe details.</strong>
                <ul><li><a href="#recipe-title-input">Enter a recipe name.</a></li><li><a href="#ingredients-heading">At least one ingredient is required.</a></li></ul>
              </div>
              <main class="recipe-editor-main">
                <section class="recipe-editor-section recipe-details-section"><div class="recipe-editor-section-heading"><h2>Recipe Details</h2></div><label class="recipe-editor-field">Name<input class="form-control" id="recipe-title-input" value="Saved value"></label></section>
                <section class="recipe-editor-section recipe-ingredient-card"><div class="recipe-editor-section-heading"><h2 id="ingredients-heading">Ingredients</h2></div></section>
              </main>
            </div>
            <section class="recipe-editor-ledger-dock"><div class="recipe-editor-dock-inner"><div class="recipe-editor-actionbar"><div class="recipe-editor-action-buttons"><button class="btn btn-primary">Create Recipe</button></div></div></div></section>
          </form>
        </div>
          </div>
        """
    )
    _load_recipe_editor_css(page, width=width, height=900)

    dialog = page.locator(".recipe-editor-page")
    alert = page.get_by_role("alert")
    expect(dialog).to_be_visible()
    expect(alert).to_be_visible()
    box = dialog.bounding_box()
    assert box["x"] >= 0
    assert box["x"] + box["width"] <= width
    assert not _has_page_horizontal_overflow(page)


def test_creation_dialog_opens_closes_and_protects_unsaved_changes(page: Page) -> None:
    page.set_content(
        """
        <button data-ui-dialog-open="create-dialog">Create</button>
        <dialog class="ui-dialog" id="create-dialog" data-ui-dialog>
          <div class="ui-dialog-shell">
            <header class="ui-dialog-header"><h2>Create food</h2><button data-ui-dialog-close>Close</button></header>
            <form data-ui-dialog-form><input name="name"><button type="submit">Save</button></form>
          </div>
        </dialog>
        """
    )
    _load_css(page, width=390, height=844)
    page.add_script_tag(path=str(Path("app/web/static/app.js").resolve()))
    page.evaluate("document.dispatchEvent(new Event('DOMContentLoaded'))")

    trigger = page.get_by_role("button", name="Create")
    dialog = page.locator("[data-ui-dialog]")
    trigger.click()
    expect(dialog).to_be_visible()
    expect(page.get_by_role("heading", name="Create food")).to_be_visible()

    page.locator('input[name="name"]').fill("Chicken")
    confirmations: list[str] = []
    page.on("dialog", lambda prompt: (confirmations.append(prompt.message), prompt.accept()))
    page.get_by_role("button", name="Close").click()
    expect(dialog).to_be_hidden()
    assert confirmations == ["Discard your unsaved changes?"]

    trigger.click()
    expect(page.locator('input[name="name"]')).to_have_value("")


@pytest.mark.parametrize("width", [320, 390, 768, 1024])
def test_telegram_food_resolver_fits_supported_viewports(page: Page, width: int) -> None:
    page.set_content(
        """
        <main class="app-main"><div class="page-shell telegram-resolver-page">
          <section class="page-header"><div><p class="eyebrow">Telegram recipe</p>
            <h1>Resolve a deliberately long unresolved ingredient name</h1>
            <p class="page-lede">Choose reviewed nutrition for 125 g.</p>
            <a class="button-link secondary">Return to Telegram</a></div></section>
          <section class="panel"><h2>Use a local food</h2><form><label>Food
            <select><option>A long local food name that still needs to fit</option></select></label>
            <button>Use local food</button></form></section>
          <section class="panel"><h2>Search FatSecret</h2><div class="inline-form">
            <label>Search <input type="search" value="ingredient"></label>
            <button class="secondary">Search</button></div></section>
          <section class="panel"><h2>Create food manually</h2><form class="grid-form">
            <label>Name <input value="ingredient"></label>
            <label>kcal / 100 g <input type="number"></label>
            <label>Protein / 100 g <input type="number"></label>
            <label>Fat / 100 g <input type="number"></label>
            <label>Carbs / 100 g <input type="number"></label>
            <button>Create and use food</button></form></section>
        </div></main>
        """
    )
    _load_css(page, width=width, height=900)

    assert not _has_page_horizontal_overflow(page)
    shell = page.locator(".telegram-resolver-page").bounding_box()
    for box in page.locator("input, select, button, .button-link").all():
        bounds = box.bounding_box()
        assert bounds["x"] >= shell["x"]
        assert bounds["x"] + bounds["width"] <= shell["x"] + shell["width"] + 1


def test_mobile_toolbar_keeps_all_formatting_controls_inline(page: Page) -> None:
    page.set_content(
        """
        <form>
          <div class="rich-instructions" data-rich-instructions>
            <div class="rich-instructions-composer" data-rich-instructions-composer>
              <div class="rich-instructions-editor" data-rich-instructions-editor contenteditable="true" hidden></div>
              <div class="rich-instructions-toolbar" data-rich-instructions-toolbar hidden>
                <div class="rich-toolbar-group">
                  <button type="button" class="rich-toolbar-button" data-format-command="bold" aria-pressed="false">B</button>
                  <button type="button" class="rich-toolbar-button" data-format-command="italic" aria-pressed="false">I</button>
                  <button type="button" class="rich-toolbar-button" data-format-command="insertUnorderedList" aria-label="Bulleted list" aria-pressed="false">U</button>
                  <button type="button" class="rich-toolbar-button" data-format-command="insertOrderedList" aria-label="Numbered list" aria-pressed="false">O</button>
                  <button type="button" class="rich-toolbar-button" data-format-block="h2" aria-label="Heading 2" aria-pressed="false">H2</button>
                  <button type="button" class="rich-toolbar-button" data-format-block="h3" aria-label="Heading 3" aria-pressed="false">H3</button>
                </div>
              </div>
            </div>
            <textarea data-rich-instructions-source>Example text</textarea>
            <p data-rich-instructions-status></p>
          </div>
        </form>
        """
    )
    _load_css(page, width=320)
    page.add_script_tag(path=str(Path("app/web/static/app.js").resolve()))
    page.evaluate("document.dispatchEvent(new Event('DOMContentLoaded'))")
    page.evaluate(
        "window.commandCalls = []; document.execCommand = (command, _ui, value) => { "
        "window.commandCalls.push([command, value]); return true; };"
    )

    toolbar = page.locator("[data-rich-instructions-toolbar]")
    controls = toolbar.locator(".rich-toolbar-button")
    expect(controls).to_have_count(6)
    for control in controls.all():
        expect(control).to_be_visible()
        bounds = control.bounding_box()
        assert bounds is not None
        assert bounds["width"] >= 44
        assert bounds["height"] >= 44
    assert toolbar.evaluate("element => element.scrollWidth <= element.clientWidth")

    toolbar.get_by_role("button", name="Bulleted list").click()
    assert ["insertUnorderedList", None] in page.evaluate("window.commandCalls")

    toolbar.get_by_role("button", name="Heading 2").click()
    assert ["formatBlock", "h2"] in page.evaluate("window.commandCalls")

    page.set_viewport_size({"width": 960, "height": 720})
    for control in controls.all():
        expect(control).to_be_visible()
    assert toolbar.evaluate("element => element.scrollWidth <= element.clientWidth")


def test_mobile_emoji_picker_stays_inside_the_viewport(page: Page) -> None:
    page.set_content(
        """
        <div class="rich-toolbar-emoji">
          <button type="button">Emoji</button>
          <div class="emoji-picker is-open" role="dialog">
            <button type="button">🙂</button>
          </div>
        </div>
        """
    )
    _load_css(page, width=320, height=568)

    picker = page.locator(".emoji-picker")
    expect(picker).to_be_visible()
    box = picker.bounding_box()
    assert box["x"] >= 0
    assert box["y"] >= 0
    assert box["x"] + box["width"] <= 320
    assert box["y"] + box["height"] <= 568


@pytest.mark.parametrize(("width", "height"), [(320, 568), (390, 844)])
def test_rich_popovers_stay_between_sticky_draft_panels(
    page: Page, width: int, height: int
) -> None:
    page.set_content(
        """
        <header class="navbar recipe-shell-header" style="position:fixed;top:0;right:0;left:0;height:64px">Top</header>
        <div class="recipe-editor-page" style="padding-top:204px;padding-bottom:140px">
          <section class="recipe-page-header" data-version-header style="position:fixed;top:64px;right:0;left:0;height:52px">Header</section>
          <section data-draft-live-metrics style="position:fixed;top:116px;right:0;left:0;height:80px">Preview</section>
          <form><div class="rich-instructions" data-rich-instructions>
            <div class="rich-instructions-composer" data-rich-instructions-composer>
              <div class="rich-instructions-editor" data-rich-instructions-editor contenteditable="true" hidden></div>
              <div class="rich-instructions-toolbar" data-rich-instructions-toolbar hidden>
                <div class="rich-toolbar-group rich-toolbar-emoji">
                  <button type="button" data-emoji-picker-trigger aria-expanded="false">Emoji</button>
                  <div class="emoji-picker" data-emoji-picker hidden>
                    <div class="emoji-picker-section"><p class="emoji-picker-heading">Recipe</p><div class="emoji-picker-grid">
                      <button type="button" class="emoji-picker-option" data-insert-emoji="🙂" aria-label="Insert emoji smile">🙂</button>
                      <button type="button" class="emoji-picker-option" data-insert-emoji="🔥" aria-label="Insert emoji fire">🔥</button>
                      <button type="button" class="emoji-picker-option" data-insert-emoji="✨" aria-label="Insert emoji sparkle">✨</button>
                      <button type="button" class="emoji-picker-option" data-insert-emoji="✅" aria-label="Insert emoji check">✅</button>
                    </div></div>
                  </div>
                </div>
              </div>
            </div>
            <textarea data-rich-instructions-source>Draft text</textarea><p data-rich-instructions-status></p>
          </div></form>
          <div class="recipe-editor-actionbar" data-draft-actions style="position:fixed;right:0;bottom:68px;left:0;height:64px">Actions</div>
          <nav class="recipe-shell-primary-nav" style="position:fixed;right:0;bottom:0;left:0;height:68px">Navigation</nav>
        </div>
        """
    )
    _load_recipe_editor_css(page, width=width, height=height)
    page.add_script_tag(path=str(Path("app/web/static/app.js").resolve()))
    page.evaluate("document.dispatchEvent(new Event('DOMContentLoaded'))")

    top_panel = page.locator("[data-draft-live-metrics]").bounding_box()
    bottom_panel = page.locator("[data-draft-actions]").bounding_box()
    emoji_trigger = page.locator("[data-emoji-picker-trigger]")
    emoji_trigger.click()
    emoji_picker = page.locator("[data-emoji-picker]")
    expect(emoji_picker).to_have_class(re.compile("rich-viewport-popover"))
    emoji_box = emoji_picker.bounding_box()
    assert emoji_box["y"] >= top_panel["y"] + top_panel["height"]
    assert emoji_box["y"] + emoji_box["height"] <= bottom_panel["y"]
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    expect(emoji_picker.get_by_role("button", name="Insert emoji smile")).to_be_visible()

    emoji_picker.get_by_role("button", name="Insert emoji smile").click()
    page.wait_for_timeout(180)
    assert emoji_picker.evaluate("element => element.parentElement.classList.contains('rich-toolbar-emoji')")

    emoji_trigger.click()
    page.keyboard.press("Escape")
    expect(emoji_trigger).to_be_focused()

@pytest.mark.parametrize("width", [320, 390, 768, 1440])
def test_recipe_archive_actions_remain_touch_safe(page: Page, width: int) -> None:
    page.set_content(
        """
        <div data-recipe-catalogue>
          <div class="recipe-family-item" data-recipe-family-item>
            <div class="recipe-family-actions">
              <button class="btn btn-icon btn-outline-secondary" data-recipe-archive-trigger aria-label="Archive recipe"><svg></svg></button>
              <form><button class="btn btn-icon btn-outline-secondary" aria-label="Restore recipe"><svg></svg></button></form>
              <button class="btn btn-icon btn-outline-danger" data-recipe-delete-trigger aria-label="Delete recipe"><svg></svg></button>
            </div>
          </div>
        </div>
        """
    )
    _load_recipe_catalogue_css(page, width=width)

    for label in ("Archive recipe", "Restore recipe", "Delete recipe"):
        box = page.get_by_role("button", name=label).bounding_box()
        assert box["width"] >= 44
        assert box["height"] >= 44
    assert not _has_page_horizontal_overflow(page)


@pytest.mark.parametrize("width", [320, 390, 768, 1440])
def test_recipe_organization_controls_fit_supported_viewports(page: Page, width: int) -> None:
    page.set_content(
        """
        <main class="page-wrapper"><div class="container-xl" data-recipe-catalogue>
          <div class="recipe-family-item" data-recipe-family-item>
            <div class="recipe-organization-chips" data-recipe-organization-display>
              <span class="badge bg-azure-lt text-azure-lt-fg">Dinner</span>
              <span class="badge bg-secondary-lt text-secondary-lt-fg">family favourite</span>
              <span class="badge bg-secondary-lt text-secondary-lt-fg">a long household tag that must wrap safely</span>
            </div>
            <button class="btn btn-outline-secondary" data-recipe-organization-trigger aria-label="Organise recipe"><svg></svg></button>
          </div>
          <dialog class="recipe-catalogue-dialog recipe-organization-dialog-tabler" data-recipe-organization-dialog open>
            <form class="card recipe-catalogue-dialog-card">
              <header class="card-header"><h2 class="card-title">Tags and planning</h2>
                <button class="btn btn-icon btn-outline-secondary" aria-label="Close"></button></header>
              <div class="card-body recipe-organization-fields-tabler">
                <label class="form-label">Tags<input class="form-control" value="family favourite, weeknight"></label>
                <fieldset class="recipe-planning-fieldset"><legend class="form-label">Meal-planning labels</legend>
                  <div class="recipe-planning-options-tabler">
                    <label class="form-check recipe-planning-option-tabler"><input class="form-check-input" type="checkbox" checked><span class="form-check-label">Dinner</span></label>
                    <label class="form-check recipe-planning-option-tabler"><input class="form-check-input" type="checkbox"><span class="form-check-label">Freezer-friendly</span></label>
                  </div>
                </fieldset>
              </div>
              <footer class="card-footer"><button class="btn btn-outline-secondary">Cancel</button><button class="btn btn-primary">Save organisation</button></footer>
            </form>
          </dialog>
        </div></main>
        """
    )
    _load_recipe_catalogue_css(page, width=width, height=900)

    expect(page.locator(".recipe-organization-dialog-tabler")).to_be_visible()
    dialog_box = page.locator(".recipe-organization-dialog-tabler").bounding_box()
    assert dialog_box["x"] >= 0
    assert dialog_box["x"] + dialog_box["width"] <= width
    trigger_box = page.get_by_role("button", name="Organise recipe").bounding_box()
    assert trigger_box["width"] >= 44
    assert trigger_box["height"] >= 44
    assert not _has_page_horizontal_overflow(page)


def test_recipe_catalog_combines_tag_and_planning_filters(page: Page) -> None:
    page.set_content(
        """
        <section data-recipe-catalogue data-catalog data-sort-default="name" data-sort-direction-default="asc">
          <input data-catalog-search>
          <span data-catalog-status></span>
          <div data-planning-filters>
            <button data-planning-filter-value="" aria-pressed="true">All planning</button>
            <button data-planning-filter-value="dinner" aria-pressed="false">Dinner</button>
          </div>
          <div data-tag-filters>
            <button data-tag-filter-value="" aria-pressed="true">All tags</button>
            <button data-tag-filter-value="quick" aria-pressed="false">Quick</button>
          </div>
          <ul data-recipe-family-list>
            <li data-recipe-family-item data-filter-row data-search-text="Soup dinner quick" data-category="Soups"
                data-planning-labels="dinner" data-tags="quick" data-sort-name="soup">Soup</li>
            <li data-recipe-family-item data-filter-row data-search-text="Cake snack baking" data-category="Baking"
                data-planning-labels="snack" data-tags="weekend" data-sort-name="cake">Cake</li>
            <li data-filter-empty hidden>No matching recipes</li>
          </ul>
        </section>
        """
    )
    page.add_script_tag(path=str(Path("app/web/static/recipe_catalog.js").resolve()))
    page.evaluate("document.dispatchEvent(new Event('DOMContentLoaded'))")

    page.get_by_role("button", name="Dinner").click()
    page.get_by_role("button", name="Quick").click()
    assert page.locator("[data-filter-row]", has_text="Soup").is_visible()
    assert page.locator("[data-filter-row]", has_text="Cake").is_hidden()
    expect(page.locator("[data-catalog-status]")).to_have_text("1 of 2 items")


@pytest.mark.parametrize("width", [320, 390, 768, 1280])
def test_food_review_and_maintenance_cards_fit_supported_viewports(
    page: Page, width: int
) -> None:
    page.set_content(
        """
        <main class="app-main"><div class="page-shell admin-review-page">
          <section class="page-header"><div><p class="eyebrow">Food integrity</p>
            <h1>Monthly review</h1><p class="page-lede">Candidate evidence and proposals</p>
          </div><a class="button-link secondary">All reviews</a></section>
          <section class="review-proposal-stack">
            <article class="panel review-proposal-card">
              <header class="section-heading-row"><h2>Semantic duplicate merge</h2>
                <span class="status-pill">pending</span></header>
              <p>A deliberately long Gemini explanation must wrap without widening the page.</p>
              <div class="table-wrap"><table class="compact-catalog-table review-comparison-table">
                <thead><tr><th>Food</th><th>kcal</th><th>Protein</th><th>Fat</th><th>Carbs</th></tr></thead>
                <tbody>
                  <tr class="is-review-target"><td><span class="review-food-name">Long authoritative household food name<span class="review-target-badge">Suggested target</span></span></td><td class="review-nutrition-value">120</td><td class="review-nutrition-value">23.0</td><td class="review-nutrition-value">2.6</td><td class="review-nutrition-value">0.0</td></tr>
                  <tr><td>Similar household food</td><td class="review-nutrition-value">118</td><td class="review-nutrition-value">22.5</td><td class="review-nutrition-value">2.8</td><td class="review-nutrition-value">0.4</td></tr>
                </tbody>
              </table></div>
              <aside class="review-warning-list"><strong>Warnings</strong><ul><li>Check the nutrition difference before merging.</li></ul></aside>
              <div class="review-proposal-actions"><form><button>Approve</button></form><form><button class="secondary">Reject</button></form></div>
            </article>
            <article class="panel review-proposal-card">
              <header class="section-heading-row"><h2>Exact duplicate merge</h2>
                <span class="status-pill">pending</span></header>
              <div class="review-proposal-actions">
                <form class="confirmation-card">
                  <div class="confirmation-copy"><strong>Final confirmation</strong>
                    <p>Execute this exact duplicate merge now?</p></div>
                  <div class="review-confirmation-actions">
                    <a class="button-link secondary">Cancel</a>
                    <button class="danger-button">Confirm and execute</button>
                  </div>
                </form>
              </div>
            </article>
            <article class="panel danger-zone"><h2>Catalog maintenance</h2>
              <form class="grid-form"><label>Target<select><option>Authoritative food</option></select></label>
              <label>Confirm<input value="Duplicate food"></label><button class="danger-button">Merge duplicate</button></form>
            </article>
          </section>
        </div></main>
        """
    )
    _load_css(page, width=width)

    assert not _has_page_horizontal_overflow(page)
    for button in page.locator("button").all():
        box = button.bounding_box()
        assert box is not None
        assert box["height"] >= 44
    review_shell = page.locator(".admin-review-page").bounding_box()
    proposal_stack = page.locator(".review-proposal-stack").bounding_box()
    assert proposal_stack["width"] == pytest.approx(review_shell["width"], abs=1)
    assert page.locator(".review-target-badge").is_visible()
    for value in page.locator(".review-nutrition-value").all():
        assert value.evaluate("element => getComputedStyle(element).whiteSpace") == "nowrap"
    confirmation = page.locator(".confirmation-card").bounding_box()
    confirmation_actions = page.locator(".review-confirmation-actions").bounding_box()
    assert confirmation_actions["x"] >= confirmation["x"]
    assert confirmation_actions["x"] + confirmation_actions["width"] <= (
        confirmation["x"] + confirmation["width"]
    )


def test_food_review_action_updates_card_without_moving_viewport(page: Page) -> None:
    initial_markup = """
        <div id="spacer" style="height: 900px"></div>
        <article id="proposal-example" data-review-proposal style="height: 500px">
          <form method="post" action="/approve" data-preserve-review-position><button>Approve</button></form>
        </article>
        <div style="height: 1200px"></div>
        """

    confirmation_markup = """
        <div id="spacer" style="height: 900px"></div>
        <article id="proposal-example" data-review-proposal style="height: 600px">
          <strong>Final confirmation</strong>
          <a href="/cancel" data-preserve-review-position>Cancel</a>
        </article>
        <div style="height: 1200px"></div>
        """

    def handle_review_request(route):
        markup = confirmation_markup if route.request.method == "POST" else initial_markup
        route.fulfill(body=markup, content_type="text/html")

    page.route(
        "http://review.test/**",
        handle_review_request,
    )
    page.goto("http://review.test/admin/food-reviews/example")
    page.set_viewport_size({"width": 390, "height": 700})
    page.add_script_tag(path=str(Path("app/web/static/app.js").resolve()))
    page.evaluate("document.dispatchEvent(new Event('DOMContentLoaded'))")
    page.evaluate("window.scrollTo(0, 800)")
    original_top = page.locator("#proposal-example").bounding_box()["y"]

    page.get_by_role("button", name="Approve").click()
    expect(page.get_by_text("Final confirmation")).to_be_visible()

    updated_top = page.locator("#proposal-example").bounding_box()["y"]
    assert updated_top == pytest.approx(original_top, abs=2)
    assert page.evaluate("window.scrollY") == 800

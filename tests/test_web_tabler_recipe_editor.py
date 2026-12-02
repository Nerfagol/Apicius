# ruff: noqa: E501

import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import Page, expect, sync_playwright


@pytest.fixture
def page() -> Page:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        browser_page = browser.new_page()
        yield browser_page
        browser.close()


def _row(index: int, food_id: str, name: str) -> str:
    mass = "100" if food_id else ""
    return f"""
      <div class="list-group-item recipe-ingredient-row" data-ingredient-row data-ingredient-row-index="{index}">
        <div class="recipe-ingredient-food food-picker" data-food-picker data-initial-food-id="{food_id}" data-initial-food-name="{name}" data-initial-food-emoji="C" data-initial-food-category="Meat" data-initial-food-kcal="120.0" data-initial-food-protein="23.0" data-initial-food-fat="2.6" data-initial-food-carbs="0.0" data-initial-food-fiber="0.0" data-initial-food-archived="false">
          <input type="hidden" id="ingredient-{index}-food" name="food_item_ids" value="{food_id}" data-food-id data-original-food-id="{food_id}" tabindex="-1" aria-hidden="true">
          <input type="hidden" name="ingredient_sources" value="local" data-ingredient-source tabindex="-1" aria-hidden="true">
          <input type="hidden" name="fatsecret_candidate_tokens" value="" data-fatsecret-candidate-token tabindex="-1" aria-hidden="true">
          <input type="hidden" name="raw_texts" value="{name}" data-raw-text-input tabindex="-1" aria-hidden="true">
          <button type="button" class="selected-food" data-selected-food data-food-choice data-change-food><span class="avatar avatar-sm" data-selected-food-emoji></span><span class="selected-food-copy"><strong data-selected-food-name></strong><small data-selected-food-meta></small><span data-archived-food-badge hidden>Archived</span></span></button>
        </div>
        <div class="recipe-ingredient-amount"><div class="input-group input-group-flat"><input class="form-control" id="ingredient-{index}-mass" name="masses_g" value="{mass}"><span class="input-group-text">g</span></div></div>
        <div class="recipe-ingredient-nutrition"><div class="recipe-ingredient-metric" data-label="Kcal"><span data-nutrition-kcal>120.0</span></div><div class="recipe-ingredient-metric" data-label="Protein"><span data-nutrition-protein>23.0</span></div><div class="recipe-ingredient-metric" data-label="Fat"><span data-nutrition-fat>2.6</span></div><div class="recipe-ingredient-metric" data-label="Carbs"><span data-nutrition-carbs>0.0</span></div></div>
        <div class="recipe-ingredient-actions" data-selected-food-actions>
          <button class="btn btn-icon recipe-ingredient-delete" type="button" data-remove-ingredient aria-label="Delete ingredient">Delete</button>
        </div>
        <span data-food-search-status></span>
      </div>
    """


def _markup() -> str:
    return f"""
      <base href="http://testserver/">
      <header class="navbar recipe-shell-header">Family KBJU</header>
      <main class="recipe-shell-main"><div class="recipe-editor-page">
        <header class="recipe-editor-focus-header" data-version-header><button type="button">Back</button><div class="recipe-editor-focus-title"><strong>Recipe Editor</strong></div><button type="button">Menu</button></header>
        <section class="container-xl recipe-editor-desktop-heading">Recipe header</section>
        <form class="version-edit-form" data-draft-form>
          <div class="container-xl recipe-editor-form-shell">
            <main class="recipe-editor-main" style="min-height: 1600px">
              <div class="rich-instructions-toolbar">Toolbar</div>
              <section class="card card-sm recipe-ingredient-card"><div data-ingredient-editor>
                <div class="recipe-ingredient-grid-head"><span>Ingredient</span><span>Amount</span><span>Kcal</span><span>Protein</span><span>Fat</span><span>Carbs</span><span>Actions</span></div>
                <div class="list-group list-group-flush" data-ingredient-body>{_row(1, 'chicken', 'chicken breast')}{_row(2, '', '')}</div>
                <template data-row-template>{_row(3, '', '').replace('data-ingredient-row', 'data-template-row', 1)}</template>
                <button type="button" class="btn btn-outline-secondary" data-add-ingredient>Add ingredient</button>
                <input class="form-control" id="final-weight-g" name="final_weight_g" value="430">
                <span data-row-status></span>
              </div></section>
            </main>
          </div>
          <section class="recipe-editor-ledger-dock"><div class="container-xl recipe-editor-dock-inner">
            <aside class="recipe-editor-aside"><section class="card card-sm recipe-editor-nutrition-preview" data-draft-live-metrics aria-label="Nutrition per 100 g"><div class="card-header"><h2 class="card-title">Per 100 g</h2><p data-live-preview-status>Preview updates as you edit.</p></div><div class="card-body"><div class="row g-2 recipe-nutrition-grid"><div class="col-6 col-md-3" data-live-metric="kcal" data-macro-value="28" data-macro-scale="500"><span data-live-metric-value>28</span></div><div class="col-6 col-md-3" data-live-metric="protein" data-macro-value="5.3" data-macro-scale="50"><span data-live-metric-value>5.3</span></div><div class="col-6 col-md-3" data-live-metric="fat" data-macro-value="0.6" data-macro-scale="50"><span data-live-metric-value>0.6</span></div><div class="col-6 col-md-3" data-live-metric="carbs" data-macro-value="0" data-macro-scale="50"><span data-live-metric-value>0.0</span></div></div></div></section></aside>
            <div class="recipe-editor-actionbar" data-draft-actions><div class="recipe-editor-action-buttons"><button class="btn btn-outline-primary">Create New Version</button><button class="btn btn-primary">Update Recipe</button></div></div>
          </div></section>
          <aside id="test-food-selector" class="offcanvas offcanvas-end food-selector-drawer" tabindex="-1" data-food-selector-offcanvas><div class="offcanvas-header food-selector-header"><button type="button" class="btn-close" data-bs-dismiss="offcanvas" aria-label="Close food selector"></button></div><div class="offcanvas-body food-selector-body"><div data-food-combobox><input class="form-control" data-food-search role="combobox" aria-expanded="false"></div><select hidden aria-hidden="true" tabindex="-1" data-food-catalog><option value="">Choose food</option><option value="chicken" data-food-name="chicken breast" data-food-emoji="C" data-food-category="Meat" data-food-aliases='["pollo"]' data-kcal-per-100g="120.0" data-protein-per-100g="23.0" data-fat-per-100g="2.6" data-carbs-per-100g="0.0" data-fiber-per-100g="0.0">chicken breast</option><option value="oil" data-food-name="olive oil" data-food-emoji="O" data-food-category="Fats" data-food-aliases='["extra virgin"]' data-kcal-per-100g="884.0" data-protein-per-100g="0.0" data-fat-per-100g="100.0" data-carbs-per-100g="0.0" data-fiber-per-100g="0.0">olive oil</option></select><div class="food-selector-results-shell"><div class="list-group" data-food-results></div><p data-food-selector-status></p><div data-external-food-suggestions></div></div><div class="food-selector-actions"><button type="button" data-external-food-search disabled>Search FatSecret explicitly</button></div></div></aside>
          <dialog class="fatsecret-food-dialog" data-fatsecret-food-dialog aria-labelledby="fatsecret-food-dialog-title"><div class="card fatsecret-food-dialog-shell"><div class="card-header fatsecret-food-dialog-header"><div><p class="text-uppercase text-secondary small mb-1">External review</p><h2 class="card-title" id="fatsecret-food-dialog-title">Choose from FatSecret</h2><p data-fatsecret-dialog-query></p></div><button type="button" class="btn btn-icon btn-outline-secondary" data-fatsecret-dialog-close>Close</button></div><div class="card-body fatsecret-food-dialog-body"><div class="alert alert-info fatsecret-dialog-source-note"><strong data-fatsecret-dialog-region>US</strong> dataset</div><p class="fatsecret-dialog-status" data-fatsecret-dialog-status></p><div class="list-group fatsecret-candidate-list" data-fatsecret-candidate-list></div></div><div class="card-footer fatsecret-food-dialog-actions"><button type="button" class="btn btn-outline-secondary" data-fatsecret-dialog-close>Cancel</button></div></div></dialog>
        </form>
      </div></main>
      <nav class="recipe-shell-primary-nav">Navigation</nav>
    """


def _load(page: Page, width: int, *, scripts: bool = False) -> None:
    page.set_viewport_size({"width": width, "height": 844})
    page.set_content(f'<body class="recipe-shell recipe-editor">{_markup()}</body>')
    page.add_style_tag(
        path=str(Path("app/web/static/vendor/tabler/1.4.0/tabler.min.css").resolve())
    )
    page.add_style_tag(path=str(Path("app/web/static/recipe_shell_tabler.css").resolve()))
    page.add_style_tag(path=str(Path("app/web/static/recipe_editor_tabler.css").resolve()))
    if scripts:
        page.add_script_tag(
            path=str(Path("app/web/static/vendor/tabler/1.4.0/tabler.min.js").resolve())
        )
        page.add_script_tag(path=str(Path("app/web/static/app.js").resolve()))
        page.evaluate("document.dispatchEvent(new Event('DOMContentLoaded'))")


@pytest.mark.parametrize("width", [390, 768, 1024, 1440])
def test_tabler_editor_breakpoints_and_sticky_contract(page: Page, width: int) -> None:
    _load(page, width)
    row = page.locator("[data-ingredient-row]").first
    nutrition = page.locator("[data-draft-live-metrics]")
    dock = page.locator(".recipe-editor-ledger-dock")
    actionbar = page.locator("[data-draft-actions]")

    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    if width < 768:
        expect(page.locator(".recipe-shell-header")).to_be_hidden()
        expect(page.locator("[data-version-header]")).to_be_visible()
        assert page.locator("[data-version-header]").evaluate(
            "element => getComputedStyle(element).position"
        ) == "sticky"
    else:
        expect(page.locator(".recipe-shell-header")).to_be_visible()
        expect(page.locator("[data-version-header]")).to_be_hidden()
    assert page.locator(".rich-instructions-toolbar").evaluate(
        "element => getComputedStyle(element).position"
    ) == "static"
    assert dock.evaluate("element => getComputedStyle(element).position") == "fixed"
    assert dock.bounding_box()["y"] + dock.bounding_box()["height"] == pytest.approx(
        844, abs=1
    )
    assert nutrition.evaluate("element => getComputedStyle(element).position") == "static"

    columns = row.evaluate(
        "element => getComputedStyle(element).gridTemplateColumns"
    ).split()
    if width < 768:
        assert len(columns) == 3
        assert columns[-1] == "44px"
        assert row.evaluate("element => getComputedStyle(element).gridTemplateAreas") != "none"
    else:
        assert len(columns) == 4
        assert float(columns[0].removesuffix("px")) >= 160
        assert columns[1] == "104px"
        assert float(columns[2].removesuffix("px")) >= 224
        assert columns[3] == "44px"

    assert actionbar.evaluate("element => getComputedStyle(element).position") == "static"
    page.evaluate(
        """
        () => {
          document.documentElement.style.setProperty('--keyboard-inset', '344px');
          document.body.classList.add('is-keyboard-open');
        }
        """
    )
    if width < 768:
        assert dock.evaluate("element => getComputedStyle(element).position") == "fixed"
        assert dock.evaluate("element => getComputedStyle(element).bottom") == "344px"
        expect(actionbar).to_be_hidden()
    else:
        assert dock.evaluate("element => getComputedStyle(element).position") == "static"
        expect(actionbar).to_be_visible()
    assert actionbar.evaluate("element => getComputedStyle(element).position") == "static"


def test_selected_food_hover_uses_the_editor_soft_action_surface(
    page: Page,
) -> None:
    _load(page, 390)
    choice = page.locator("[data-food-choice]").first
    background_before = choice.evaluate(
        "element => getComputedStyle(element).backgroundColor"
    )
    choice.hover()

    assert choice.evaluate(
        "element => getComputedStyle(element).backgroundColor"
    ) != background_before
    assert choice.evaluate("element => getComputedStyle(element).color") == "rgb(6, 103, 185)"


def test_recipe_asset_cache_keys_match_their_content() -> None:
    shell_template = Path("app/web/templates/base_tabler.html").read_text(
        encoding="utf-8"
    )
    version_template = Path("app/web/templates/version_detail.html").read_text(
        encoding="utf-8"
    )
    new_recipe_template = Path("app/web/templates/recipe_new.html").read_text(
        encoding="utf-8"
    )
    history_template = Path("app/web/templates/recipe_detail.html").read_text(
        encoding="utf-8"
    )
    catalogue_template = Path("app/web/templates/recipes.html").read_text(
        encoding="utf-8"
    )
    legacy_template = Path("app/web/templates/base.html").read_text(encoding="utf-8")
    assets = [
        (
            "/static/app.css",
            Path("app/web/static/app.css"),
            [legacy_template],
        ),
        (
            "/static/recipe_shell_tabler.css",
            Path("app/web/static/recipe_shell_tabler.css"),
            [shell_template],
        ),
        (
            "/static/app.js",
            Path("app/web/static/app.js"),
            [version_template, new_recipe_template, legacy_template],
        ),
        (
            "/static/recipe_editor_image.js",
            Path("app/web/static/recipe_editor_image.js"),
            [version_template, new_recipe_template],
        ),
        (
            "/static/recipe_editor_tabler.css",
            Path("app/web/static/recipe_editor_tabler.css"),
            [version_template, new_recipe_template],
        ),
        (
            "/static/recipe_version_read_tabler.css",
            Path("app/web/static/recipe_version_read_tabler.css"),
            [version_template],
        ),
        (
            "/static/recipe_version_read.js",
            Path("app/web/static/recipe_version_read.js"),
            [version_template],
        ),
        (
            "/static/recipe_history_tabler.css",
            Path("app/web/static/recipe_history_tabler.css"),
            [history_template],
        ),
        (
            "/static/recipe_history.js",
            Path("app/web/static/recipe_history.js"),
            [history_template],
        ),
        (
            "/static/recipe_catalog_tabler.css",
            Path("app/web/static/recipe_catalog_tabler.css"),
            [catalogue_template],
        ),
        (
            "/static/recipe_catalog.js",
            Path("app/web/static/recipe_catalog.js"),
            [catalogue_template],
        ),
    ]

    for public_path, source_path, templates in assets:
        canonical_bytes = source_path.read_bytes().replace(b"\r\n", b"\n")
        fingerprint = hashlib.sha256(canonical_bytes).hexdigest()[:12]
        for template in templates:
            assert f'{public_path}?v={fingerprint}' in template, (
                f"{public_path} changed without updating its cache key to {fingerprint}"
            )


def test_live_nutrition_updates_when_ingredient_mass_changes(page: Page) -> None:
    _load(page, 390, scripts=True)
    kcal = page.locator('[data-live-metric="kcal"] [data-live-metric-value]')
    status = page.locator("[data-live-preview-status]")

    expect(kcal).to_have_text("28")
    page.locator('#ingredient-1-mass').fill("200")
    expect(kcal).to_have_text("56")
    expect(status).to_have_text("430 g cooked recipe · Estimate updated")
    row = page.locator("[data-ingredient-row]").first
    # Rounded whole numbers and tiny values use the same compact format.
    page.locator('#ingredient-1-mass').fill("100.01")
    expect(row.locator('[data-nutrition-protein]')).to_have_text("23")
    expect(row.locator('[data-nutrition-carbs]')).to_have_text("0")
    page.locator('#ingredient-1-mass').fill("0.1")
    expect(row.locator('[data-nutrition-fat]')).to_have_text("0")



def test_one_shared_selector_updates_only_active_row_and_restores_focus(page: Page) -> None:
    _load(page, 390, scripts=True)
    rows = page.locator("[data-ingredient-row]")
    expect(page.locator("[data-food-selector-offcanvas]")).to_have_count(1)

    first_trigger = rows.first.locator("[data-food-choice]")
    first_trigger.click()
    expect(page.locator("[data-food-selector-offcanvas]")).to_have_class(
        re.compile(r"\bshow\b")
    )
    page.locator("[data-food-search]").fill("olive")
    page.locator('[data-food-results] [role="option"]').click()
    expect(rows.first.locator('input[name="food_item_ids"]')).to_have_value("oil")
    expect(rows.nth(1).locator('input[name="food_item_ids"]')).to_have_value("")
    expect(rows.first.locator('input[name="masses_g"]')).to_be_focused()
    expect(rows.first.locator("[data-selected-food-name]")).to_have_text("olive oil")

    delete = rows.first.get_by_role("button", name="Delete ingredient")
    expect(delete).to_be_visible()
    assert delete.bounding_box()["width"] >= 44
    assert delete.bounding_box()["height"] >= 44


def test_add_ingredient_is_discarded_when_shared_selector_closes_empty(page: Page) -> None:
    _load(page, 390, scripts=True)
    rows = page.locator("[data-ingredient-row]")
    form = page.locator("[data-draft-form]")
    add = page.locator("[data-add-ingredient]")

    expect(rows).to_have_count(2)
    add.click()
    expect(rows).to_have_count(3)
    expect(rows.nth(2)).to_be_hidden()
    expect(form).not_to_have_attribute("data-draft-dirty", "")

    page.get_by_role("button", name="Close food selector").click()
    expect(rows).to_have_count(2)
    expect(add).to_be_focused()
    expect(form).not_to_have_attribute("data-draft-dirty", "")

    add.click()
    page.locator("[data-food-search]").fill("olive")
    page.locator('[data-food-results] [role="option"]').click()
    expect(rows).to_have_count(3)
    expect(rows.nth(2)).to_be_visible()
    expect(rows.nth(2).locator('input[name="food_item_ids"]')).to_have_value("oil")
    expect(form).to_have_attribute("data-draft-dirty", "")


def test_fatsecret_review_is_compact_and_commits_provisional_row(page: Page) -> None:
    page.route(
        "**/api/foods/fatsecret/autocomplete?*",
        lambda route: route.fulfill(
            json={"suggestions": ["porridge oats"], "region": "US"}
        ),
    )
    page.route(
        "**/api/foods/fatsecret/search?*",
        lambda route: route.fulfill(
            json={
                "expression": "porridge oats",
                "region": "US",
                "candidates": [
                    {
                        "name": "Acme Porridge Oats",
                        "food_name": "Porridge Oats",
                        "brand_name": "Acme",
                        "food_type": "Brand",
                        "subcategories": ["Breakfast"],
                        "serving_description": "40 g serving",
                        "serving_amount_g": 40,
                        "region": "US",
                        "kcal_per_100g": 380,
                        "protein_per_100g": 13,
                        "fat_per_100g": 7,
                        "carbs_per_100g": 68,
                        "fiber_per_100g": 10,
                        "sugar_per_100g": None,
                        "saturated_fat_per_100g": None,
                        "sodium_mg_per_100g": 5,
                        "candidate_token": "signed-token",
                    }
                ],
            }
        ),
    )
    _load(page, 390, scripts=True)
    rows = page.locator("[data-ingredient-row]")

    page.locator("[data-add-ingredient]").click()
    page.locator("[data-food-search]").fill("porr")
    page.get_by_role("button", name="porridge oats").click()

    dialog = page.locator("[data-fatsecret-food-dialog]")
    candidate = page.locator(".fatsecret-candidate-card")
    expect(dialog).to_be_visible()
    expect(candidate).to_contain_text("Acme Porridge Oats")
    expect(candidate.locator(".fatsecret-candidate-metrics > div")).to_have_count(4)
    dialog_box = dialog.bounding_box()
    assert dialog_box["width"] <= 390
    assert dialog_box["height"] <= 844
    metric_tops = candidate.locator(".fatsecret-candidate-metrics > div").evaluate_all(
        "items => items.map(item => item.getBoundingClientRect().top)"
    )
    assert max(metric_tops) - min(metric_tops) <= 1
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )

    page.set_viewport_size({"width": 390, "height": 520})
    page.evaluate("document.body.classList.add('is-keyboard-open')")
    assert dialog.bounding_box()["height"] <= 520

    page.get_by_role("button", name="Add to recipe").click()
    expect(dialog).not_to_be_visible()
    expect(rows).to_have_count(3)
    expect(rows.nth(2)).to_be_visible()
    expect(rows.nth(2).locator("[data-ingredient-source]")).to_have_value("fatsecret")
    expect(rows.nth(2).locator("[data-fatsecret-candidate-token]")).to_have_value(
        "signed-token"
    )


@pytest.mark.parametrize("value, expected", [(0.01, "0"), (2.01, "2"), (2.06, "2.1")])
def test_server_ingredient_nutrition_trims_rounded_zero_decimals(value, expected):
    env = Environment(loader=FileSystemLoader("app/web/templates"))
    template = env.get_template("_ingredient_row_tabler.html")
    rendered = template.module.nutrition_value(
        SimpleNamespace(protein_per_100g=value), "protein_per_100g", 100
    )
    assert rendered.strip() == expected

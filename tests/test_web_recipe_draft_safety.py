# ruff: noqa: E501

import html
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect, sync_playwright


@pytest.fixture
def page() -> Page:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        browser_page = browser.new_page(viewport={"width": 375, "height": 720})
        yield browser_page
        browser.close()


def _load_assets(page: Page) -> None:
    for asset in (
        "app/web/static/vendor/tabler/1.4.0/tabler.min.css",
        "app/web/static/recipe_shell_tabler.css",
        "app/web/static/recipe_editor_tabler.css",
    ):
        page.add_style_tag(path=str(Path(asset).resolve()))
    page.add_script_tag(path=str(Path("app/web/static/app.js").resolve()))
    page.evaluate("document.dispatchEvent(new Event('DOMContentLoaded'))")


def _draft_markup() -> str:
    return """
      <div class="recipe-shell recipe-editor">
      <div class="recipe-editor-page" data-recipe-editor-page data-editor-mode="edit">
      <span data-editor-save-status data-state="clean">No unsaved changes</span>
      <nav class="version-nav"><a href="/leave" data-draft-leave>Leave draft</a></nav>
      <form method="post" class="version-edit-form" data-draft-form novalidate>
      <section data-draft-live-metrics>
        <p data-live-preview-status aria-live="polite"></p>
        <div data-live-metric="kcal" data-macro-scale="500"><strong data-live-metric-value>0</strong></div>
        <div data-live-metric="protein" data-macro-scale="50"><strong data-live-metric-value>0</strong></div>
        <div data-live-metric="fat" data-macro-scale="50"><strong data-live-metric-value>0</strong></div>
        <div data-live-metric="carbs" data-macro-scale="50"><strong data-live-metric-value>0</strong></div>
      </section>
        <div class="form-error-summary" data-form-error-summary role="alert" tabindex="-1" hidden>
          <h2>Check the highlighted fields</h2><ul data-form-error-list></ul>
        </div>
        <p data-draft-change-status></p>
        <label>Final weight, g <input id="final-weight-g" name="final_weight_g" type="number" min="0.1"></label>
        <div data-ingredient-editor>
          <h3 id="ingredients-heading">Ingredients</h3>
          <span data-row-status></span>
          <table><tbody data-ingredient-body><tr data-ingredient-row>
            <td><select name="food_item_ids"><option value="">Choose food</option><option value="chicken" data-kcal-per-100g="120" data-protein-per-100g="23" data-fat-per-100g="2.6" data-carbs-per-100g="0" data-fiber-per-100g="0">Chicken</option></select><input type="hidden" name="raw_texts" value="chicken"></td>
            <td><input name="masses_g" type="number" min="0.1"></td>
            <td data-nutrition-kcal></td><td data-nutrition-protein></td><td data-nutrition-carbs></td><td data-nutrition-fat></td>
            <td><button type="button" data-remove-ingredient>Remove</button></td>
          </tr></tbody></table>
          <template data-row-template><tr data-template-row><td><select name="food_item_ids"><option value="">Choose food</option></select><input name="raw_texts" value=""></td><td><input name="masses_g"></td><td data-nutrition-kcal></td><td data-nutrition-protein></td><td data-nutrition-carbs></td><td data-nutrition-fat></td><td><button type="button" data-remove-ingredient>Remove</button></td></tr></template>
          <button type="button" data-add-ingredient>Add</button>
        </div>
        <div style="height: 720px"></div>
        <div class="recipe-editor-actionbar" data-draft-actions><div class="btn-list">
          <button type="submit" name="save_action" value="save_draft">Save draft</button>
          <button type="button" data-confirm-draft aria-controls="confirm">Update current version</button>
        </div></div>
        <dialog id="confirm" data-confirm-draft-dialog><div class="confirm-draft-dialog-content"><h2>Update current version?</h2><dl data-confirmation-summary></dl><button type="button" data-confirm-draft-cancel>Keep editing</button><button type="submit" name="save_action" value="update_current" data-confirm-draft-submit>Update v1</button></div></dialog>
      </form>
      </div>
      </div>
    """


def test_mobile_draft_validation_focuses_visible_errors(page: Page) -> None:
    page.set_viewport_size({"width": 320, "height": 720})
    page.set_content(_draft_markup())
    _load_assets(page)

    page.get_by_role("button", name="Save draft").click()

    summary = page.locator("[data-form-error-summary]")
    expect(summary).to_be_visible()
    expect(summary).to_contain_text("final cooked weight greater than 0 g")
    expect(summary).to_contain_text("Add at least one ingredient")
    final_weight = page.locator("#final-weight-g")
    expect(final_weight).to_have_attribute("aria-invalid", "true")
    footer = page.locator("[data-draft-actions]")
    assert final_weight.bounding_box()["y"] + final_weight.bounding_box()["height"] <= footer.bounding_box()["y"]


def test_confirmation_review_estimates_current_ingredients_and_can_cancel_or_submit(page: Page) -> None:
    page.set_content(_draft_markup())
    _load_assets(page)
    page.locator("#final-weight-g").fill("200")
    page.locator('select[name="food_item_ids"]').select_option("chicken")
    page.locator('input[name="masses_g"]').fill("150")

    trigger = page.get_by_role("button", name="Update current version")
    trigger.click()
    dialog = page.locator("[data-confirm-draft-dialog]")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Ingredients")
    expect(dialog).to_contain_text("180 kcal")
    dialog.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()

    page.evaluate("document.querySelector('form').addEventListener('submit', event => { event.preventDefault(); window.confirmedAction = event.submitter?.value; });")
    trigger.click()
    dialog.get_by_role("button", name="Update v1").click()
    assert page.evaluate("window.confirmedAction") == "update_current"


def test_live_preview_recalculates_all_macros_and_handles_incomplete_values(page: Page) -> None:
    page.set_content(_draft_markup())
    _load_assets(page)

    page.locator("#final-weight-g").fill("200")
    page.locator('select[name="food_item_ids"]').select_option("chicken")
    page.locator('input[name="masses_g"]').fill("150")
    page.wait_for_timeout(140)

    expect(page.locator('[data-live-metric="kcal"] [data-live-metric-value]')).to_have_text("90")
    expect(page.locator('[data-live-metric="protein"] [data-live-metric-value]')).to_have_text("17.3")
    expect(page.locator('[data-live-metric="fat"] [data-live-metric-value]')).to_have_text("2.0")
    expect(page.locator('[data-live-metric="carbs"] [data-live-metric-value]')).to_have_text("0.0")
    expect(page.locator("[data-live-preview-status]")).to_contain_text("200 g cooked recipe · Estimate updated")

    page.locator('input[name="masses_g"]').fill("100")
    page.wait_for_timeout(140)
    expect(page.locator('[data-live-metric="kcal"] [data-live-metric-value]')).to_have_text("60")

    page.locator("#final-weight-g").fill("")
    page.wait_for_timeout(140)
    expect(page.locator('[data-live-metric="kcal"] [data-live-metric-value]')).to_have_text("—")
    expect(page.locator("[data-live-preview-status]")).to_contain_text("Enter cooked weight")


def test_dirty_draft_announces_unsaved_state_and_warns_before_leaving(page: Page) -> None:
    page.set_content(_draft_markup())
    _load_assets(page)
    expect(page.locator("[data-draft-change-status]")).to_have_text(
        "No unsaved changes"
    )
    expect(page.locator("[data-editor-save-status]")).to_have_text(
        "No unsaved changes"
    )
    page.locator("#final-weight-g").fill("200")
    expect(page.locator("[data-draft-change-status]")).to_have_text("Unsaved changes")
    expect(page.locator("[data-editor-save-status]")).to_have_text("Unsaved changes")
    expect(page.locator("[data-editor-save-status]")).to_have_attribute(
        "data-state", "dirty"
    )

    dialogs = []
    page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.dismiss()))
    page.locator("[data-draft-leave]").click(no_wait_after=True)
    page.wait_for_timeout(100)
    assert len(dialogs) == 1
    assert "unsaved changes" in dialogs[0].lower()


def _rich_instructions_markup(source: str = "") -> str:
    return f"""
      <div class="recipe-shell recipe-editor">
        <div data-rich-instructions>
          <p id="instructions-help">Write clear steps, timings, and temperatures.</p>
          <div class="rich-instructions-composer" data-rich-instructions-composer>
            <div class="rich-instructions-toolbar" data-rich-instructions-toolbar hidden>
              <div class="btn-group">
                <button type="button" data-format-command="bold" aria-label="Bold" aria-pressed="false">Bold</button>
                <button type="button" data-format-command="italic" aria-label="Italic" aria-pressed="false">Italic</button>
                <button type="button" data-format-command="insertUnorderedList" aria-label="Bulleted list" aria-pressed="false">Bulleted</button>
                <button type="button" data-format-command="insertOrderedList" aria-label="Numbered list" aria-pressed="false">Numbered</button>
                <button type="button" data-format-block="h2" aria-label="Heading 2" aria-pressed="false">H2</button>
                <button type="button" data-format-block="h3" aria-label="Heading 3" aria-pressed="false">H3</button>
              </div>
            </div>
            <div class="rich-instructions-editor form-control" data-rich-instructions-editor role="textbox" aria-multiline="true" aria-describedby="instructions-help" data-placeholder="Write clear steps, timings, and temperatures." contenteditable="true" hidden></div>
          </div>
          <textarea class="form-control rich-instructions-source" name="cooking_instructions" data-rich-instructions-source aria-describedby="instructions-help">{html.escape(source)}</textarea>
          <p data-rich-instructions-status aria-live="polite"></p>
        </div>
      </div>
    """


def _replace_instruction_blocks_and_select(page: Page, blocks: str) -> None:
    page.locator("[data-rich-instructions-editor]").evaluate(
        """
        (editor, blocks) => {
          editor.innerHTML = blocks;
          editor.dispatchEvent(new Event('input', { bubbles: true }));
          editor.focus();
          const range = document.createRange();
          const firstBlock = editor.firstChild;
          const lastBlock = editor.lastChild;
          range.setStart(firstBlock, 0);
          range.setEnd(lastBlock, lastBlock.childNodes.length);
          const selection = window.getSelection();
          selection.removeAllRanges();
          selection.addRange(range);
        }
        """,
        blocks,
    )


def test_rich_instructions_round_trip_empty_state_and_plain_text_paste(
    page: Page,
) -> None:
    source_value = (
        "## Prepare\nMix **well** and _rest_.\n- One\n- Two\n1. First\n2. Second"
    )
    page.set_viewport_size({"width": 800, "height": 720})
    page.set_content(_rich_instructions_markup(source_value))
    _load_assets(page)

    editor = page.locator("[data-rich-instructions-editor]")
    source = page.locator("[data-rich-instructions-source]")
    expect(editor).to_be_visible()
    expect(source).to_be_hidden()
    editor.dispatch_event("input")
    expect(source).to_have_value(source_value)

    editor.fill("")
    expect(source).to_have_value("")
    expect(editor).to_have_attribute("data-empty", "true")
    expect(editor).to_have_attribute(
        "data-placeholder", "Write clear steps, timings, and temperatures."
    )

    editor.evaluate(
        """
        element => {
          element.focus();
          const clipboardData = new DataTransfer();
          clipboardData.setData('text/plain', 'Use <strong>plain</strong> & rest.');
          clipboardData.setData('text/html', '<strong>Rich paste</strong>');
          element.dispatchEvent(new ClipboardEvent('paste', {
            bubbles: true,
            cancelable: true,
            clipboardData,
          }));
        }
        """
    )
    expect(source).to_have_value("## Use <strong>plain</strong> & rest.")
    expect(editor.locator("strong")).to_have_count(0)
    expect(editor).to_have_attribute("data-empty", "false")


def test_rich_instructions_toolbar_formats_text_lists_and_headings(
    page: Page,
) -> None:
    page.set_viewport_size({"width": 800, "height": 720})
    page.set_content(_rich_instructions_markup())
    _load_assets(page)
    source = page.locator("[data-rich-instructions-source]")

    _replace_instruction_blocks_and_select(page, "<p>Mix gently</p>")
    bold = page.get_by_role("button", name="Bold")
    bold.click()
    expect(source).to_have_value("**Mix gently**")
    expect(bold).to_have_attribute("aria-pressed", "true")

    _replace_instruction_blocks_and_select(page, "<p>Rest briefly</p>")
    page.get_by_role("button", name="Italic").click()
    expect(source).to_have_value("_Rest briefly_")

    _replace_instruction_blocks_and_select(page, "<p>First step</p><p>Second step</p>")
    page.get_by_role("button", name="Bulleted list").click()
    expect(source).to_have_value("- First step\n- Second step")

    _replace_instruction_blocks_and_select(page, "<p>First step</p><p>Second step</p>")
    page.get_by_role("button", name="Numbered list").click()
    expect(source).to_have_value("1. First step\n2. Second step")

    _replace_instruction_blocks_and_select(page, "<p>Prepare</p>")
    heading_two = page.get_by_role("button", name="Heading 2")
    heading_two.click()
    expect(source).to_have_value("## Prepare")
    expect(heading_two).to_have_attribute("aria-pressed", "true")

    _replace_instruction_blocks_and_select(page, "<p>Serve</p>")
    heading_three = page.get_by_role("button", name="Heading 3")
    heading_three.click()
    expect(source).to_have_value("### Serve")
    expect(heading_three).to_have_attribute("aria-pressed", "true")


def test_recipe_totals_dialog_opens_closes_and_restores_trigger_focus(page: Page) -> None:
    page.set_content(
        """
        <button type="button" data-recipe-totals-open aria-controls="recipe-totals">Recipe totals</button>
        <dialog id="recipe-totals" data-recipe-totals-dialog>
          <div class="recipe-totals-dialog-content">
            <button type="button" data-recipe-totals-close>Close</button>
            <dl class="recipe-totals-list"><div><dt>Total kcal</dt><dd>180</dd></div></dl>
          </div>
        </dialog>
        """
    )
    _load_assets(page)
    trigger = page.get_by_role("button", name="Recipe totals")
    dialog = page.locator("[data-recipe-totals-dialog]")

    trigger.click()
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Total kcal")
    dialog.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()

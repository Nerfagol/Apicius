from pathlib import Path
from urllib.parse import parse_qs

import pytest
from httpx import ASGITransport, AsyncClient
from playwright.sync_api import expect
from test_deployment_security import production_settings
from test_web_recipe_editor_real_route import (
    _fatsecret_food,
    _run_async,
)
from test_web_recipe_editor_real_route import (
    browser as browser,
)
from test_web_recipe_editor_real_route import (
    editor_site as editor_site,
)
from test_web_recipe_editor_real_route import (
    open_authenticated_page as open_authenticated_page,
)

from app.main import create_app
from app.models.telegram import TelegramRecipeSession, TelegramRecipeSessionState
from app.web import frontend


@pytest.mark.parametrize("frontend_engine", ["jinja", "react"])
async def test_html_policy_disallows_inline_script_execution(frontend_engine, monkeypatch):
    monkeypatch.setattr(frontend, "REACT_INDEX", Path("frontend/index.html"))
    app = create_app(
        settings=production_settings(frontend_engine=frontend_engine),
        session_factory=object(),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://recipes.example.test"
    ) as client:
        response = await client.get("/login")

    assert response.is_success
    directives = {
        directive.split()[0]: directive.split()[1:]
        for directive in response.headers["Content-Security-Policy"].split(";")
        if directive.strip()
    }
    assert directives["script-src"] == ["'self'"]
    assert directives["script-src-attr"] == ["'none'"]
    assert directives["object-src"] == ["'none'"]


def test_legacy_resolver_search_and_review_work_with_inline_scripts_disabled(
    editor_site, open_authenticated_page
):
    async def seed_unresolved_recipe():
        async with editor_site.session_factory() as session:
            unresolved = TelegramRecipeSession(
                telegram_user_id=100,
                chat_id=100,
                state=TelegramRecipeSessionState.UNRESOLVED,
                parsed_json={
                    "type": "recipe_input_parse",
                    "language": "en",
                    "recipe_title": "Synthetic resolver recipe",
                    "ingredients": [
                        {
                            "raw_name": "CSP test yoghurt",
                            "mass_g": "100",
                            "unit_detected": "g",
                            "confidence": 1,
                        }
                    ],
                    "final_weight_g": "100",
                    "warnings": [],
                },
                resolved_food_item_ids={},
                pending_data={
                    "pending_ingredient_index": 0,
                    "pending_raw_name": "CSP test yoghurt",
                },
            )
            session.add(unresolved)
            await session.commit()
            return unresolved.id

    session_id = _run_async(seed_unresolved_recipe())
    route = f"/telegram/sessions/{session_id}/ingredients/0/resolve"
    editor_site.fatsecret_client.search_results["CSP test yoghurt"] = [
        _fatsecret_food("Synthetic reviewed yoghurt"),
    ]
    page = open_authenticated_page(route)
    assert page.locator("script:not([src])").count() == 0
    page.get_by_role("button", name="Search", exact=True).click()
    expect(page.get_by_text("Review a result before using it.")).to_be_visible()
    expect(page.get_by_text("Synthetic reviewed yoghurt", exact=False)).to_be_visible()

    with page.expect_response(
        lambda response: response.url.endswith(route) and response.request.method == "POST"
    ) as submitted:
        page.get_by_role("button", name="Create local food and use").click()

    assert submitted.value.status == 303
    fields = parse_qs(submitted.value.request.post_data)
    assert fields["choice"] == ["fatsecret"]
    assert fields["csrf_token"][0]
    assert fields["fatsecret_candidate_token"][0]

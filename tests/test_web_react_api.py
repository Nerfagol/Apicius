import uuid
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings

PAGE = {"Accept": "application/vnd.kbju.page+json"}


@pytest.fixture
async def browser():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(_env_file=None, secret_key="test-secret", gemini_api_key="TOP-SECRET")
    auth = AuthService(AuthSettings(secret_key="test-secret", admin_ids=set(), allowed_ids={42}))
    async with factory() as session:
        user = User(telegram_user_id=42, display_name="Admin", role=UserRole.ADMIN, is_active=True)
        session.add(user)
        await session.flush()
        token = await auth.create_web_session(session, user_id=user.id)
        session.add(
            FoodItem(
                id=uuid.uuid4(),
                canonical_name="Apple",
                state=FoodState.RAW,
                source=FoodSource.MANUAL,
                kcal_per_100g=Decimal("52.1234"),
                protein_per_100g=0,
                fat_per_100g=0,
                carbs_per_100g=14,
            )
        )
        await session.commit()
    app = create_app(settings, factory)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
        headers=PAGE,
        cookies={"kbju_session": token},
    ) as client:
        yield client, app, factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_page_document_keeps_numbers_exact_and_never_serializes_credentials(browser):
    client, _, _ = browser
    response = await client.get("/foods")
    assert response.headers["content-type"].startswith("application/json")
    document = response.json()
    assert document["schema_version"] == 1
    assert document["page"] == "foods"
    assert document["data"]["foods"][0]["kcal_per_100g"] == "52.1234"
    assert document["user"]["role"] == "admin"
    assert document["csrf_token"]
    assert response.headers["cache-control"] == "private, no-store"
    assert "Accept" in response.headers["vary"]
    integrations = await client.get("/admin/integrations")
    assert integrations.status_code == 200
    assert "TOP-SECRET" not in integrations.text
    assert "secret_key" not in integrations.text
    assert "gemini_api_key" not in integrations.json()["data"]["settings"]


@pytest.mark.asyncio
async def test_expired_session_and_validation_are_structured(browser):
    client, _, _ = browser
    client.cookies.clear()
    expired = await client.get("/recipes?view=archived")
    assert expired.status_code == 401
    assert expired.json()["redirect"] == "/login?next=%2Frecipes%3Fview%3Darchived"
    invalid = await client.post("/login", data={"code": "wrong", "next": "//evil.test"})
    assert invalid.status_code == 400
    assert invalid.json()["page"] == "login"
    assert invalid.json()["data"]["next_path"] == "/"


@pytest.mark.asyncio
async def test_success_redirect_preserves_session_cookie(browser, monkeypatch):
    client, _, _ = browser
    response = await client.post("/logout")
    assert response.status_code == 200
    assert response.json() == {"redirect": "/login"}
    assert "kbju_session=" in response.headers["set-cookie"]


@pytest.mark.asyncio
async def test_react_engine_requires_build_while_json_still_works(browser, monkeypatch):
    client, app, _ = browser
    app.state.settings.frontend_engine = "react"
    monkeypatch.setattr(
        "app.web.frontend.REACT_INDEX", __import__("pathlib").Path("/tmp/missing-kbju-index")
    )
    response = await client.get("/foods", headers={"Accept": "text/html"})
    assert response.status_code == 503
    assert "build" in response.text.lower()
    assert (await client.get("/foods")).json()["page"] == "foods"


@pytest.mark.asyncio
async def test_recipe_round_trip_and_invalid_form_preserve_data(browser):
    client, _, _ = browser
    food = (await client.get("/foods")).json()["data"]["foods"][0]
    payload = {
        "title": "Apple dish",
        "final_weight_g": "80",
        "food_item_ids": food["id"],
        "raw_texts": "Apple",
        "masses_g": "100",
        "category": "Sides",
        "cooking_instructions": "<p>Slice apples.</p>",
        "planning_labels": "Dinner",
    }
    saved = await client.post("/recipes", data=payload)
    assert saved.status_code == 200
    path = saved.json()["redirect"]
    detail = (await client.get(path)).json()
    version = detail["data"]["version"]
    assert version["title"] == "Apple dish"
    assert version["family"]["planning_label_names"] == ["Dinner"]
    assert version["ingredients"][0]["mass_g"] == "100.00"
    assert "versions" not in version["family"]
    food_detail = await client.get("/foods/" + food["id"])
    assert food_detail.status_code == 200
    assert food_detail.json()["data"]["recipe_links"][0][0]["id"] == version["id"]
    payload["final_weight_g"] = "0"
    invalid = await client.post("/recipes", data=payload)
    assert invalid.status_code == 400
    document = invalid.json()
    assert document["page"] == "recipe_new"
    assert document["data"]["draft_form"]["title"] == "Apple dish"
    assert document["data"]["draft_form"]["errors"]["final_weight_g"]
    assert document["data"]["draft_form"]["ingredients"][0]["raw_text"] == "Apple"


@pytest.mark.asyncio
async def test_authorization_and_csrf_remain_authoritative(browser):
    client, app, factory = browser
    app.state.settings.app_env = "production"
    denied = await client.post("/foods", data={"canonical_name": "CSRF check"})
    assert denied.status_code == 403
    assert denied.json()["detail"] == "Invalid CSRF token"
    from sqlalchemy import select

    async with factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user.role = UserRole.READONLY
        await session.commit()
    assert (await client.get("/admin/integrations")).status_code == 403
    assert (await client.get("/recipes/new")).status_code == 403
    assert (await client.get("/recipes")).json()["user"]["role"] == "readonly"


def test_explicit_serializer_ignores_unloaded_relationships_and_provider_payloads():
    from app.models.integrations import FatSecretExport
    from app.models.recipes import RecipeFamily, RecipeVersion
    from app.web.frontend import serialize

    family = RecipeFamily(id=uuid.uuid4(), title="No loaded relations")
    assert "versions" not in serialize(family)
    version = RecipeVersion(id=uuid.uuid4(), family=family, ingredients=[])
    family.versions = [version]
    assert "versions" not in serialize(version)["family"]
    audit = FatSecretExport(
        request_payload={"auth_token": "SECRET"}, response_payload={"token": "SECRET"}
    )
    assert "SECRET" not in str(serialize(audit))


@pytest.mark.asyncio
async def test_malformed_accept_quality_is_ignored_and_shell_never_bypasses_roles(browser):
    client, app, _ = browser
    response = await client.get(
        "/login", headers={"Accept": "application/vnd.kbju.page+json;q=oops"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    app.state.settings.frontend_engine = "react"
    client.cookies.clear()
    denied = await client.get("/foods", headers={"Accept": "text/html"})
    assert denied.status_code == 303


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("kcal_per_100g", "oops"),
        ("kcal_per_100g", "NaN"),
        ("kcal_per_100g", "-1"),
        ("state", "made-up"),
        ("source", "made-up"),
    ],
)
async def test_negotiated_food_forms_reject_invalid_nutrition_and_enums(browser, field, value):
    client, _, _ = browser
    payload = {
        "canonical_name": "New food",
        "state": "raw",
        "source": "manual",
        "kcal_per_100g": "10",
        "protein_per_100g": "1",
        "fat_per_100g": "0",
        "carbs_per_100g": "2",
    }
    payload[field] = value
    response = await client.post("/foods", data=payload)
    assert response.status_code == 400
    assert isinstance(response.json()["detail"], str)


@pytest.mark.asyncio
async def test_review_evidence_excludes_unregistered_payload_keys(browser):
    from app.models.food_reviews import FoodReviewRun, FoodReviewRunStatus

    client, _, factory = browser
    async with factory() as session:
        run = FoodReviewRun(
            period_key="2026-10",
            status=FoodReviewRunStatus.COMPLETED,
            deterministic_payload={
                "candidate_groups": [
                    {
                        "candidate_kind": "nutrition_inconsistency",
                        "provider_payload": "RAW-PRIVATE",
                        "evidence": {"warnings": ["Check nutrition"], "token": "RAW-PRIVATE"},
                        "foods": [
                            {
                                "id": "food",
                                "name": "Apple",
                                "archived": False,
                                "provider_response": "RAW-PRIVATE",
                                "nutrition_per_100g": {"kcal": "52", "token": "RAW-PRIVATE"},
                            }
                        ],
                    }
                ]
            },
        )
        session.add(run)
        await session.commit()
        path = "/admin/food-reviews/" + str(run.id)
    response = await client.get(path)
    assert response.status_code == 200
    assert "RAW-PRIVATE" not in response.text
    assert response.json()["data"]["candidate_groups"][0]["foods"][0]["name"] == "Apple"


def test_lookup_capability_respects_operator_disable_with_credentials_present():
    from app.web.frontend import capabilities

    settings = Settings(
        _env_file=None,
        fatsecret_client_id="configured-client",
        fatsecret_client_secret="configured-secret",
        enable_fatsecret_autocomplete=False,
    )
    assert capabilities(settings)["fatsecret_lookup"] is False
    settings.enable_fatsecret_autocomplete = True
    assert capabilities(settings)["fatsecret_lookup"] is True


def test_export_diary_link_is_derived_from_food_id_without_provider_payload():
    from app.models.integrations import FatSecretExport
    from app.services.fatsecret_exporter import fatsecret_diary_url
    from app.web.frontend import serialize

    audit = FatSecretExport(
        fatsecret_food_id="12345", response_payload={"diary_url": "https://untrusted.test/secret"}
    )
    result = serialize(audit)
    assert result["diary_url"] == fatsecret_diary_url("12345")
    assert "untrusted" not in str(result)

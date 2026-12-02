from decimal import Decimal

import pytest
from sqlalchemy import select

from app.config import Settings
from app.models.foods import FoodAlias, FoodItem, FoodSource, FoodState
from app.models.integrations import LabelPhoto, LabelPhotoStatus
from app.models.recipes import RecipeFamily, RecipeVersion, RecipeVersionStatus
from app.models.telegram import TelegramRecipeSession, TelegramRecipeSessionState
from app.models.users import User, UserRole
from app.schemas.llm import ParsedRecipeIngredient, RecipeParseResult
from app.services.external_foods import ExternalFoodCandidate, ExternalFoodSearchBatch
from app.services.fatsecret_food_import import FatSecretFoodImportService
from app.services.food_revisions import FoodNutritionRevisionInput, FoodRevisionService
from app.services.telegram_recipe_workflow import (
    TelegramRecipeWorkflow,
    TelegramRecipeWorkflowStatus,
)


async def _add_food(
    async_session,
    name: str,
    aliases: list[str] | None = None,
    ambiguous=False,
    *,
    kcal: str = "100",
    protein: str = "10",
    fat: str = "2",
    carbs: str = "5",
):
    food = FoodItem(
        canonical_name=name,
        state=FoodState.RAW,
        kcal_per_100g=Decimal(kcal),
        protein_per_100g=Decimal(protein),
        fat_per_100g=Decimal(fat),
        carbs_per_100g=Decimal(carbs),
        fiber_per_100g=Decimal("0"),
        source=FoodSource.SEED,
        confidence=Decimal("0.900"),
        is_ambiguous=ambiguous,
    )
    async_session.add(food)
    await async_session.flush()
    for alias in aliases or []:
        async_session.add(FoodAlias(food_item_id=food.id, alias=alias, language="en"))
    await async_session.flush()
    return food


def _settings() -> Settings:
    return Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        allowed_telegram_user_ids_raw="100",
        admin_telegram_user_ids_raw="100",
        app_base_url="http://testserver",
        gemini_api_key=None,
        enable_fatsecret_autocomplete=False,
        enable_open_food_facts_search=False,
        enable_usda_search=False,
    )


class FakeExternalFoodSearch:
    def __init__(self, candidates: list[ExternalFoodCandidate]) -> None:
        self.candidates = candidates
        self.queries: list[str] = []

    async def search(self, query: str) -> list[ExternalFoodCandidate]:
        self.queries.append(query)
        return self.candidates


class SequentialExternalFoodSearch:
    def __init__(self, batches: dict[int, ExternalFoodSearchBatch]) -> None:
        self.batches = batches
        self.calls: list[tuple[str, int]] = []

    async def search_next(self, query: str, *, start_provider_index: int):
        self.calls.append((query, start_provider_index))
        return self.batches.get(
            start_provider_index,
            ExternalFoodSearchBatch(candidates=[], next_provider_index=start_provider_index),
        )


class FakeTotalMarkerParser:
    async def parse(self, text: str) -> RecipeParseResult:
        return RecipeParseResult(
            recipe_title="Chicken",
            final_weight_g=None,
            ingredients=[
                ParsedRecipeIngredient(
                    raw_name="chicken breast",
                    mass_g=Decimal("500"),
                    unit_detected="implicit_g",
                ),
                ParsedRecipeIngredient(
                    raw_name="Итого.",
                    mass_g=Decimal("430"),
                    unit_detected="implicit_g",
                ),
            ],
        )

    async def rank_food_matches(self, raw_name, candidates):
        return []


class CategorizedRecipeParser:
    async def parse(self, text: str) -> RecipeParseResult:
        return RecipeParseResult(
            recipe_title="Chicken",
            recipe_category="Meat dishes",
            final_weight_g=Decimal("430"),
            ingredients=[
                ParsedRecipeIngredient(
                    raw_name="chicken breast",
                    mass_g=Decimal("500"),
                    unit_detected="g",
                )
            ],
        )

    async def rank_food_matches(self, raw_name, candidates):
        return []


class RussianIngredientParser:
    def __init__(
        self,
        translated_query: str | None = "lean beef",
        *,
        raw_name: str = "нежирная говядина",
    ) -> None:
        self.translated_query = translated_query
        self.raw_name = raw_name
        self.translation_calls: list[str] = []

    async def parse(self, text: str) -> RecipeParseResult:
        return RecipeParseResult(
            recipe_title="Говядина",
            final_weight_g=Decimal("900"),
            ingredients=[
                ParsedRecipeIngredient(
                    raw_name=self.raw_name,
                    mass_g=Decimal("1000"),
                    unit_detected="грамм",
                )
            ],
        )

    async def rank_food_matches(self, raw_name, candidates):
        return []

    async def external_food_search_query(self, query: str) -> str | None:
        self.translation_calls.append(query)
        return self.translated_query


def _external_candidate(name: str = "Rare Protein Bar") -> ExternalFoodCandidate:
    return ExternalFoodCandidate(
        source=FoodSource.OPEN_FOOD_FACTS,
        source_reference="openfoodfacts:1234567890123",
        canonical_name=name,
        brand_or_category="Test Brand / Bars",
        state=FoodState.PACKAGED,
        kcal_per_100g=Decimal("400"),
        protein_per_100g=Decimal("30"),
        fat_per_100g=Decimal("10"),
        carbs_per_100g=Decimal("45"),
        fiber_per_100g=Decimal("8"),
        sugar_per_100g=Decimal("12"),
        saturated_fat_per_100g=Decimal("3"),
        salt_per_100g=Decimal("0.5"),
        sodium_mg_per_100g=None,
        confidence=Decimal("0.850"),
    )


def _tesco_beef_candidate() -> ExternalFoodCandidate:
    return ExternalFoodCandidate(
        source=FoodSource.OPEN_FOOD_FACTS,
        source_reference="openfoodfacts:5059512736056",
        canonical_name="Tesco BRITISH LEAN DICED BEEF",
        brand_or_category="Tesco / Beef",
        state=FoodState.PACKAGED,
        kcal_per_100g=Decimal("126"),
        protein_per_100g=Decimal("20.7"),
        fat_per_100g=Decimal("4.8"),
        carbs_per_100g=Decimal("0"),
        fiber_per_100g=None,
        sugar_per_100g=None,
        saturated_fat_per_100g=None,
        salt_per_100g=None,
        sodium_mg_per_100g=None,
        confidence=Decimal("0.850"),
    )


@pytest.mark.asyncio
async def test_allowed_telegram_text_creates_calculated_draft(async_session):
    await _add_food(async_session, "chicken breast")
    await _add_food(async_session, "olive oil")
    workflow = TelegramRecipeWorkflow(_settings())

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchicken breast 500\nolive oil 20\nfinal 430",
    )

    assert result.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert result.version is not None
    assert result.version.status == RecipeVersionStatus.DRAFT
    assert result.version.final_weight_g == Decimal("430")
    assert result.version.kcal_per_100g > 0
    assert len(result.version.ingredients) == 2
    stored = (
        await async_session.execute(
            select(TelegramRecipeSession).where(TelegramRecipeSession.id == result.session.id)
        )
    ).scalar_one()
    assert stored.state == TelegramRecipeSessionState.DRAFT_READY


@pytest.mark.asyncio
async def test_gemini_recipe_category_is_saved_on_new_recipe_family(async_session):
    await _add_food(async_session, "chicken breast")
    workflow = TelegramRecipeWorkflow(_settings(), parser=CategorizedRecipeParser())

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="ignored by fake parser",
    )

    assert result.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    family = await async_session.get(RecipeFamily, result.version.recipe_family_id)
    assert family is not None
    assert family.category == "Meat dishes"


@pytest.mark.asyncio
async def test_total_marker_from_parser_is_not_resolved_as_food(async_session):
    await _add_food(async_session, "chicken breast")
    workflow = TelegramRecipeWorkflow(_settings(), parser=FakeTotalMarkerParser())

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="ignored by fake parser",
    )

    assert result.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert result.version is not None
    assert result.version.final_weight_g == Decimal("430")
    assert [ingredient.raw_text for ingredient in result.version.ingredients] == [
        "chicken breast"
    ]


@pytest.mark.asyncio
async def test_existing_unresolved_total_marker_session_can_resume(async_session):
    await _add_food(async_session, "chicken breast")
    workflow = TelegramRecipeWorkflow(_settings())
    user = User(
        telegram_user_id=100,
        username="member",
        display_name="Member",
        role=UserRole.MEMBER,
        is_active=True,
    )
    parsed = await FakeTotalMarkerParser().parse("ignored")
    recipe_session = TelegramRecipeSession(
        telegram_user_id=100,
        chat_id=500,
        state=TelegramRecipeSessionState.UNRESOLVED,
        raw_text="title: Chicken\nchicken breast 500\nИтого. 430",
        parsed_json=parsed.model_dump(mode="json"),
        resolved_food_item_ids={},
    )
    async_session.add_all([user, recipe_session])
    await async_session.flush()

    result = await workflow.resume_session(
        async_session,
        recipe_session.id,
        telegram_user_id=100,
    )

    assert result.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert result.version is not None
    assert result.version.final_weight_g == Decimal("430")
    assert recipe_session.state == TelegramRecipeSessionState.DRAFT_READY


@pytest.mark.asyncio
async def test_recipe_text_missing_title_or_final_weight_prompts(async_session):
    await _add_food(async_session, "chicken breast")
    workflow = TelegramRecipeWorkflow(_settings())

    missing_title = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="chicken breast 500\nfinal 430",
    )
    missing_final = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchicken breast 500",
    )

    assert missing_title.status == TelegramRecipeWorkflowStatus.NEEDS_TITLE
    assert missing_final.status == TelegramRecipeWorkflowStatus.NEEDS_FINAL_WEIGHT


@pytest.mark.asyncio
async def test_recipe_text_without_ingredients_is_terminal_error(async_session):
    workflow = TelegramRecipeWorkflow(_settings())

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="test",
    )

    assert result.status == TelegramRecipeWorkflowStatus.ERROR
    assert result.session.state == TelegramRecipeSessionState.ERROR
    assert "ingredient" in (result.message or "").lower()


@pytest.mark.asyncio
async def test_legacy_empty_recipe_session_final_weight_does_not_crash(async_session):
    workflow = TelegramRecipeWorkflow(_settings())
    user = User(
        telegram_user_id=100,
        username="member",
        display_name="Member",
        role=UserRole.MEMBER,
        is_active=True,
    )
    parsed = RecipeParseResult(
        recipe_title="test",
        final_weight_g=None,
        ingredients=[],
    )
    recipe_session = TelegramRecipeSession(
        telegram_user_id=100,
        chat_id=500,
        state=TelegramRecipeSessionState.NEEDS_FINAL_WEIGHT,
        raw_text="test",
        parsed_json=parsed.model_dump(mode="json"),
        resolved_food_item_ids={},
    )
    async_session.add_all([user, recipe_session])
    await async_session.flush()

    result = await workflow.set_final_weight(
        async_session,
        recipe_session.id,
        telegram_user_id=100,
        text="100",
    )

    assert result.status == TelegramRecipeWorkflowStatus.ERROR
    assert recipe_session.state == TelegramRecipeSessionState.ERROR
    assert "ingredient" in (result.message or "").lower()


@pytest.mark.asyncio
async def test_ambiguous_and_unresolved_ingredients_block_confirmation(async_session):
    await _add_food(async_session, "olive oil", aliases=["oil"], ambiguous=True)
    await _add_food(async_session, "butter 82%", aliases=["oil"], ambiguous=True)
    workflow = TelegramRecipeWorkflow(_settings())

    ambiguous = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Oil\n oil 20\n final 20",
    )
    assert ambiguous.status == TelegramRecipeWorkflowStatus.NEEDS_CLARIFICATION
    assert ambiguous.clarification is not None
    assert {candidate.canonical_name for candidate in ambiguous.clarification.candidates} == {
        "olive oil",
        "butter 82%",
    }
    selected = await workflow.choose_candidate(
        async_session,
        ambiguous.session.id,
        telegram_user_id=100,
        ingredient_index=0,
        candidate_index=0,
    )
    assert selected.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert len((await async_session.execute(select(FoodAlias))).scalars().all()) == 2
    assert "synonym_skipped:oil" in selected.session.parsed_json["warnings"]

    unresolved = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Sauce\nrare sauce 20\nfinal 20",
    )
    assert unresolved.status == TelegramRecipeWorkflowStatus.UNRESOLVED
    assert unresolved.unresolved_ingredients == ["rare sauce"]


@pytest.mark.asyncio
async def test_typo_ingredient_returns_suggested_match(async_session):
    await _add_food(async_session, "chicken breast raw")
    workflow = TelegramRecipeWorkflow(_settings())

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchiken brest 500\nfinal 430",
    )

    assert result.status == TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH
    assert result.clarification is not None
    assert result.clarification.raw_name == "chiken brest"
    assert [candidate.canonical_name for candidate in result.clarification.candidates] == [
        "chicken breast raw"
    ]
    assert result.session.pending_data is not None
    assert result.session.pending_data["match_mode"] == "local_candidates"
    assert result.session.pending_data["shown_local_candidate_ids"] == [
        result.clarification.candidates[0].food_item_id
    ]


@pytest.mark.asyncio
async def test_no_local_match_triggers_automatic_external_review(async_session):
    external_search = FakeExternalFoodSearch([_tesco_beef_candidate()])
    workflow = TelegramRecipeWorkflow(_settings(), external_food_search=external_search)

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Beef\nLean Diced Beef 500\nfinal 430",
    )

    assert result.status == TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW
    assert external_search.queries == ["Lean Diced Beef"]
    assert result.session.pending_data is not None
    assert result.session.pending_data["match_mode"] == "external_review"
    assert result.session.pending_data["external_candidates"][0]["source_reference"] == (
        "openfoodfacts:5059512736056"
    )


@pytest.mark.asyncio
async def test_more_options_pages_stored_local_candidate_ids(async_session):
    for name in (
        "chikn breast",
        "chikn thigh",
        "chikn drumstick",
        "chikn wing",
        "chikn liver",
        "chikn hearts",
    ):
        await _add_food(async_session, name)
    workflow = TelegramRecipeWorkflow(_settings())

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchikn 500\nfinal 430",
    )
    candidate_ids = list(result.session.pending_data["local_candidate_ids"])
    more = await workflow.show_more_food_matches(
        async_session,
        result.session.id,
        telegram_user_id=100,
    )

    assert result.status == TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH
    assert result.clarification is not None
    assert len(result.clarification.candidates) == 3
    assert more.status == TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH
    assert more.clarification is not None
    assert [candidate.food_item_id for candidate in more.clarification.candidates] == [
        *candidate_ids[3:6]
    ]

    previous = await workflow.show_food_match_page(
        async_session,
        result.session.id,
        telegram_user_id=100,
        page=0,
    )

    assert previous.clarification is not None
    assert [candidate.food_item_id for candidate in previous.clarification.candidates] == [
        *candidate_ids[:3]
    ]

    await workflow.show_food_match_page(
        async_session,
        result.session.id,
        telegram_user_id=100,
        page=1,
    )
    selected = await workflow.choose_candidate(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
        candidate_index=0,
    )

    assert selected.session.resolved_food_item_ids["0"] == candidate_ids[3]


@pytest.mark.asyncio
async def test_retry_name_preserves_original_recipe_text(async_session):
    await _add_food(async_session, "chicken breast raw")
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchiken brest 500\nfinal 430",
    )

    waiting = await workflow.start_retry_food_name(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
    )
    retried = await workflow.search_retry_food_name(
        async_session,
        result.session.id,
        telegram_user_id=100,
        query="chicken breast",
    )
    final = await workflow.choose_suggested_candidate(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
        candidate_index=0,
    )

    assert waiting.status == TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH
    assert waiting.message == "Send another name to search for this ingredient."
    assert retried.status == TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH
    assert final.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert final.version is not None
    assert final.version.ingredients[0].raw_text == "chiken brest"
    alias = (await async_session.execute(select(FoodAlias))).scalar_one()
    assert alias.alias == "chiken brest"


async def test_resume_matching_reuses_ranked_page_without_provider_calls(async_session):
    for suffix in ("breast", "thigh", "wing", "liver", "hearts", "drumstick"):
        await _add_food(async_session, f"chikn {suffix}")
    workflow = TelegramRecipeWorkflow(_settings())
    rankings = []

    async def rank(raw_name, candidates):
        rankings.append(raw_name)
        return []

    workflow.parser.rank_food_matches = rank
    result = await workflow.handle_recipe_text(
        async_session, telegram_user_id=100, chat_id=500, username="member",
        display_name="Member", text="title: Chicken\nchikn 500\nfinal 430",
    )
    page = await workflow.show_food_match_page(
        async_session, result.session.id, telegram_user_id=100, page=1,
    )
    expected_ids = [candidate.food_item_id for candidate in page.clarification.candidates]
    for _ in range(3):
        resumed = await workflow.resume_session(
            async_session, result.session.id, telegram_user_id=100,
        )
        assert [c.food_item_id for c in resumed.clarification.candidates] == expected_ids
        assert resumed.session.pending_data["local_candidate_page"] == 1
    assert rankings == ["chikn"]


async def test_resume_external_review_does_not_repeat_search(async_session):
    search = FakeExternalFoodSearch([_tesco_beef_candidate()])
    workflow = TelegramRecipeWorkflow(_settings(), external_food_search=search)
    result = await workflow.handle_recipe_text(
        async_session, telegram_user_id=100, chat_id=500, username="member",
        display_name="Member", text="title: Beef\nLean Diced Beef 500\nfinal 430",
    )
    original = dict(result.session.pending_data)
    resumed = await workflow.resume_session(
        async_session, result.session.id, telegram_user_id=100,
    )
    assert resumed.status == TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW
    assert resumed.session.pending_data == original
    assert search.queries == ["Lean Diced Beef"]


async def test_paging_rejects_stale_food_without_changing_snapshot(async_session):
    for suffix in ("breast", "thigh", "wing", "liver", "hearts", "drumstick"):
        await _add_food(async_session, f"chikn {suffix}")
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session, telegram_user_id=100, chat_id=500, username="member",
        display_name="Member", text="title: Chicken\nchikn 500\nfinal 430",
    )
    from uuid import UUID

    pending = dict(result.session.pending_data)
    removed = await async_session.get(FoodItem, UUID(pending["local_candidate_ids"][-1]))
    removed.is_archived = True
    await async_session.flush()
    with pytest.raises(ValueError, match="refresh"):
        await workflow.show_food_match_page(
            async_session, result.session.id, telegram_user_id=100, page=1,
        )
    assert result.session.pending_data == pending


@pytest.mark.parametrize("method", ["choose_suggested_candidate", "choose_candidate"])
async def test_archived_shown_candidate_is_not_replaced_by_next_index(async_session, method):
    for suffix in ("breast", "thigh", "wing"):
        await _add_food(async_session, f"chikn {suffix}")
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session, telegram_user_id=100, chat_id=500, username="member",
        display_name="Member", text="title: Chicken\nchikn 500\nfinal 430",
    )
    from uuid import UUID

    removed = await async_session.get(
        FoodItem, UUID(result.session.pending_data["shown_local_candidate_ids"][0])
    )
    removed.is_archived = True
    await async_session.flush()
    with pytest.raises(ValueError, match="no longer available"):
        await getattr(workflow, method)(
            async_session, result.session.id, telegram_user_id=100,
            ingredient_index=0, candidate_index=0,
        )
    assert not result.session.resolved_food_item_ids


@pytest.mark.asyncio
async def test_suggested_match_skips_broad_synonym_and_warns_in_draft(async_session):
    await _add_food(async_session, "generic seasoning")
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nseasoning 20\nfinal 20",
    )

    final = await workflow.choose_suggested_candidate(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
        candidate_index=0,
    )

    assert final.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert final.version is not None
    aliases = (await async_session.execute(select(FoodAlias))).scalars().all()
    assert aliases == []
    assert "synonym_skipped:seasoning" in final.session.parsed_json["warnings"]


@pytest.mark.asyncio
async def test_suggested_match_can_save_alias_for_future_exact_resolution(async_session):
    await _add_food(async_session, "chicken breast raw")
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchiken brest 500\nfinal 430",
    )

    final = await workflow.choose_suggested_candidate(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
        candidate_index=0,
    )

    assert final.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    alias = (await async_session.execute(select(FoodAlias))).scalar_one()
    assert alias.alias == "chiken brest"


@pytest.mark.asyncio
async def test_legacy_pending_synonym_session_can_still_resume(async_session):
    food = await _add_food(async_session, "chicken breast raw")
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nlegacy brest 500\nfinal 430",
    )
    result.session.resolved_food_item_ids = {"0": str(food.id)}
    result.session.state = TelegramRecipeSessionState.NEEDS_ALIAS_DECISION
    result.session.pending_data = {
        "pending_ingredient_index": 0,
        "pending_raw_name": "legacy brest",
        "pending_food_item_id": str(food.id),
    }
    await async_session.flush()

    final = await workflow.answer_alias_decision(
        async_session,
        result.session.id,
        telegram_user_id=100,
        save_alias=True,
    )

    assert final.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    alias = (await async_session.execute(select(FoodAlias))).scalar_one()
    assert alias.alias == "legacy brest"


@pytest.mark.asyncio
async def test_label_photo_acceptance_creates_food_and_resumes_recipe(async_session):
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Bar\nrare protein bar 50\nfinal 50",
    )

    waiting = await workflow.start_label_upload(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
    )
    reviewed = await workflow.record_label_extraction(
        async_session,
        result.session.id,
        telegram_user_id=100,
        telegram_file_id="file-1",
        local_path="data/uploads/file-1.jpg",
        extracted_json={
            "food_name": "Rare Protein Bar",
            "basis": "per_100g",
            "kcal_per_100g": "400",
            "protein_per_100g": "30",
            "fat_per_100g": "10",
            "carbs_per_100g": "45",
            "confidence": "0.95",
            "needs_review": False,
        },
    )
    final = await workflow.accept_label_food(
        async_session,
        result.session.id,
        telegram_user_id=100,
    )

    assert waiting.status == TelegramRecipeWorkflowStatus.NEEDS_LABEL_PHOTO
    assert reviewed.status == TelegramRecipeWorkflowStatus.NEEDS_LABEL_REVIEW
    assert final.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    food = (await async_session.execute(select(FoodItem))).scalar_one()
    assert food.source == FoodSource.LABEL_PHOTO
    assert food.canonical_name == "Rare Protein Bar"
    label = (await async_session.execute(select(LabelPhoto))).scalar_one()
    assert label.status == LabelPhotoStatus.ACCEPTED
    assert label.linked_food_item_id == food.id


@pytest.mark.asyncio
async def test_label_review_cannot_be_accepted_twice(async_session):
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Bar\nrare protein bar 50\nfinal 50",
    )
    await workflow.start_label_upload(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
    )
    await workflow.record_label_extraction(
        async_session,
        result.session.id,
        telegram_user_id=100,
        telegram_file_id="file-duplicate",
        local_path="data/uploads/file-duplicate.jpg",
        extracted_json={
            "food_name": "Rare Protein Bar",
            "basis": "per_100g",
            "kcal_per_100g": "400",
            "protein_per_100g": "30",
            "fat_per_100g": "10",
            "carbs_per_100g": "45",
            "confidence": "0.95",
            "needs_review": False,
        },
    )
    await workflow.accept_label_food(
        async_session,
        result.session.id,
        telegram_user_id=100,
    )

    with pytest.raises(ValueError, match="already been handled"):
        await workflow.accept_label_food(
            async_session,
            result.session.id,
            telegram_user_id=100,
        )

    assert len((await async_session.execute(select(FoodItem))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_external_candidate_import_creates_local_food_and_resumes_recipe(async_session):
    external_search = FakeExternalFoodSearch([_external_candidate()])
    workflow = TelegramRecipeWorkflow(_settings(), external_food_search=external_search)
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Bar\nrare protein bar 50\nfinal 50",
    )

    assert (await async_session.execute(select(FoodItem))).scalars().all() == []

    final = await workflow.accept_external_food(
        async_session,
        result.session.id,
        telegram_user_id=100,
    )

    assert result.status == TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW
    assert external_search.queries == ["rare protein bar"]
    assert final.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    food = (await async_session.execute(select(FoodItem))).scalar_one()
    assert food.source == FoodSource.OPEN_FOOD_FACTS
    assert food.source_reference == "openfoodfacts:1234567890123"
    assert food.state == FoodState.PACKAGED
    assert food.confidence == Decimal("0.850")
    assert final.version is not None
    assert final.version.ingredients[0].raw_text == "rare protein bar"
    aliases = (await async_session.execute(select(FoodAlias))).scalars().all()
    assert aliases == []  # Canonical-name duplicates are intentionally not saved.


@pytest.mark.asyncio
async def test_russian_ingredient_uses_english_query_for_external_providers(async_session):
    parser = RussianIngredientParser()
    external_search = FakeExternalFoodSearch([_external_candidate("Lean beef")])
    workflow = TelegramRecipeWorkflow(
        _settings(), parser=parser, external_food_search=external_search
    )

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="Загрузили нежирной говядины 1000 грамм. Готовый вес 900 грамм.",
    )

    assert result.status == TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW
    assert parser.translation_calls == ["нежирная говядина"]
    assert external_search.queries == ["lean beef"]
    assert result.session.raw_text == (
        "Загрузили нежирной говядины 1000 грамм. Готовый вес 900 грамм."
    )
    assert result.session.pending_data["pending_raw_name"] == "нежирная говядина"
    assert result.session.pending_data["search_query"] == "нежирная говядина"
    assert result.session.pending_data["external_search_query"] == "lean beef"

    draft = await workflow.accept_external_food(
        async_session, result.session.id, telegram_user_id=100
    )
    assert draft.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert draft.version is not None
    assert draft.version.ingredients[0].raw_text == "нежирная говядина"
    alias = (await async_session.execute(select(FoodAlias))).scalar_one()
    assert alias.alias == "нежирная говядина"

    confirmed = await workflow.confirm_session(
        async_session, result.session.id, telegram_user_id=100
    )
    assert confirmed.status == TelegramRecipeWorkflowStatus.CONFIRMED


@pytest.mark.asyncio
async def test_russian_external_search_stops_if_translation_is_unavailable(async_session):
    parser = RussianIngredientParser(translated_query=None)
    external_search = FakeExternalFoodSearch([_external_candidate("Random food")])
    workflow = TelegramRecipeWorkflow(
        _settings(), parser=parser, external_food_search=external_search
    )

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="Russian narrative recipe",
    )

    assert result.status == TelegramRecipeWorkflowStatus.UNRESOLVED
    assert result.unresolved_ingredients == ["нежирная говядина"]
    assert "Try another name in English" in (result.message or "")
    assert external_search.queries == []


@pytest.mark.asyncio
async def test_nominative_russian_name_is_used_for_local_matching(async_session):
    await _add_food(async_session, "нежирная говядина")
    parser = RussianIngredientParser()
    workflow = TelegramRecipeWorkflow(_settings(), parser=parser)
    source = "Загрузили нежирной говядины 1000 грамм. Готовый вес 900 грамм."

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text=source,
    )

    assert result.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert result.version is not None
    assert result.version.ingredients[0].raw_text == "нежирная говядина"
    assert result.session.raw_text == source
    assert parser.translation_calls == []


@pytest.mark.asyncio
async def test_legacy_inflected_russian_name_still_reaches_external_search(async_session):
    parser = RussianIngredientParser(raw_name="нежирной говядины")
    external_search = FakeExternalFoodSearch([_external_candidate("Lean beef")])
    workflow = TelegramRecipeWorkflow(
        _settings(), parser=parser, external_food_search=external_search
    )

    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="Legacy recipe session",
    )

    assert result.status == TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW
    assert parser.translation_calls == ["нежирной говядины"]
    assert external_search.queries == ["lean beef"]


@pytest.mark.asyncio
async def test_external_review_advances_from_fatsecret_to_off_then_returns_to_recovery(
    async_session,
):
    fatsecret = _external_candidate("FatSecret option")
    fatsecret = ExternalFoodCandidate.model_validate(
        {
            **fatsecret.model_dump(),
            "source": FoodSource.FATSECRET.value,
            "source_reference": "fatsecret:1:1",
        }
    )
    off = _external_candidate("Open Food Facts option")
    search = SequentialExternalFoodSearch(
        {
            0: ExternalFoodSearchBatch(candidates=[fatsecret], next_provider_index=1),
            1: ExternalFoodSearchBatch(candidates=[off], next_provider_index=2),
            2: ExternalFoodSearchBatch(candidates=[], next_provider_index=3),
        }
    )
    workflow = TelegramRecipeWorkflow(_settings(), external_food_search=search)

    first = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Bar\nrare protein bar 50\nfinal 50",
    )
    second = await workflow.next_external_food_candidate(
        async_session, first.session.id, telegram_user_id=100
    )
    assert first.status == TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW
    assert second.status == TelegramRecipeWorkflowStatus.NEEDS_EXTERNAL_FOOD_REVIEW
    assert second.session.pending_data["external_candidates"][0]["source"] == (
        FoodSource.OPEN_FOOD_FACTS.value
    )

    exhausted = await workflow.next_external_food_candidate(
        async_session, first.session.id, telegram_user_id=100
    )

    assert exhausted.status == TelegramRecipeWorkflowStatus.UNRESOLVED
    assert exhausted.unresolved_ingredients == ["rare protein bar"]
    assert search.calls == [
        ("rare protein bar", 0),
        ("rare protein bar", 1),
        ("rare protein bar", 2),
    ]


@pytest.mark.asyncio
async def test_fatsecret_acceptance_preserves_ids_and_reuses_the_reviewed_food(async_session):
    class OfflineGemini:
        async def classify_food(self, **kwargs):
            raise RuntimeError("offline")

    settings = _settings()
    import_service = FatSecretFoodImportService(settings, gemini=OfflineGemini())
    mapped = import_service.map_food(
        {
            "food_id": "fs-123",
            "food_name": "Protein oats",
            "brand_name": "Acme",
            "food_type": "Brand",
            "servings": {
                "serving": [
                    {
                        "serving_id": "serving-40",
                        "metric_serving_amount": "40",
                        "metric_serving_unit": "g",
                        "serving_description": "1 bowl (40 g)",
                        "calories": "152",
                        "protein": "5.2",
                        "fat": "2.8",
                        "carbohydrate": "27.2",
                    }
                ]
            },
        }
    )
    candidate = ExternalFoodCandidate(
        source=FoodSource.FATSECRET,
        source_reference="fatsecret:fs-123:serving-40",
        canonical_name=mapped.canonical_name,
        brand_or_category="Acme",
        state=FoodState.PACKAGED,
        kcal_per_100g=mapped.kcal_per_100g,
        protein_per_100g=mapped.protein_per_100g,
        fat_per_100g=mapped.fat_per_100g,
        carbs_per_100g=mapped.carbs_per_100g,
        fiber_per_100g=None,
        sugar_per_100g=None,
        saturated_fat_per_100g=None,
        salt_per_100g=None,
        sodium_mg_per_100g=None,
        confidence=Decimal("0.8"),
        serving_description=mapped.serving_description,
        provider_data={"candidate_token": import_service.sign(mapped)},
    )
    workflow = TelegramRecipeWorkflow(
        settings,
        external_food_search=FakeExternalFoodSearch([candidate]),
        fatsecret_food_import_service=import_service,
    )
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Oats\nrare protein oats 50\nfinal 50",
    )

    assert (await async_session.execute(select(FoodItem))).scalars().all() == []
    final = await workflow.accept_external_food(
        async_session, result.session.id, telegram_user_id=100
    )
    food = (await async_session.execute(select(FoodItem))).scalar_one()
    reused = await import_service.resolve_food(async_session, mapped, created_by=None)

    assert final.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert food.source == FoodSource.FATSECRET
    assert food.fatsecret_food_id == "fs-123"
    assert food.fatsecret_serving_id == "serving-40"
    assert reused.id == food.id
    assert len((await async_session.execute(select(FoodItem))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_external_search_without_candidates_returns_to_unresolved_options(async_session):
    external_search = FakeExternalFoodSearch([])
    workflow = TelegramRecipeWorkflow(_settings(), external_food_search=external_search)
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Bar\nrare protein bar 50\nfinal 50",
    )

    assert result.status == TelegramRecipeWorkflowStatus.UNRESOLVED
    assert result.unresolved_ingredients == ["rare protein bar"]
    assert result.message == "No external food candidates found."
    assert external_search.queries == ["rare protein bar"]


@pytest.mark.asyncio
async def test_manual_nutrition_creates_local_food_and_resumes_recipe(async_session):
    external_search = FakeExternalFoodSearch([])
    workflow = TelegramRecipeWorkflow(_settings(), external_food_search=external_search)
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Beef\nLean Diced Beef 500\nfinal 430",
    )

    prompt = await workflow.start_manual_nutrition(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
    )
    review = await workflow.record_manual_nutrition(
        async_session,
        result.session.id,
        telegram_user_id=100,
        text="Tesco Lean Diced Beef | 126/20.7/4.8/0",
    )
    final = await workflow.accept_manual_nutrition(
        async_session,
        result.session.id,
        telegram_user_id=100,
    )

    assert result.status == TelegramRecipeWorkflowStatus.UNRESOLVED
    assert prompt.status == TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION
    assert prompt.message == (
        "Send values per 100 g as kcal / protein / fat / carbs.\n"
        "Example: 350 / 12 / 8 / 55"
    )
    assert review.status == TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION_REVIEW
    food = (await async_session.execute(select(FoodItem))).scalar_one()
    assert food.canonical_name == "Tesco Lean Diced Beef"
    assert food.source == FoodSource.MANUAL
    assert food.state == FoodState.PACKAGED
    assert food.confidence == Decimal("0.700")
    assert food.kcal_per_100g == Decimal("126")
    assert food.fat_per_100g == Decimal("4.8")
    assert food.carbs_per_100g == Decimal("0")
    assert food.protein_per_100g == Decimal("20.7")
    assert final.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert final.version is not None
    assert final.version.ingredients[0].raw_text == "Lean Diced Beef"
    alias = (await async_session.execute(select(FoodAlias))).scalar_one()
    assert alias.alias == "Lean Diced Beef"


@pytest.mark.asyncio
async def test_review_edit_replaces_resolved_ingredient_and_recalculates(async_session):
    old_food = await _add_food(
        async_session,
        "generic seasoning",
        aliases=["seasoning"],
        kcal="100",
        protein="1",
        fat="1",
        carbs="10",
    )
    new_food = await _add_food(
        async_session,
        "Prymat chicken seasoning",
        kcal="174",
        protein="6.3",
        fat="5.2",
        carbs="19",
    )
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Seasoning test\nseasoning 10\nfinal 100",
    )
    assert result.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert result.version is not None
    initial_food_item_id = result.version.ingredients[0].food_item_id

    edit = await workflow.start_review_ingredient_edit(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
    )
    await workflow.start_retry_food_name(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
    )
    retry = await workflow.search_retry_food_name(
        async_session,
        result.session.id,
        telegram_user_id=100,
        query="Prymat chicken seasoning",
    )
    final = await workflow.choose_suggested_candidate(
        async_session,
        result.session.id,
        telegram_user_id=100,
        ingredient_index=0,
        candidate_index=0,
    )

    assert initial_food_item_id == old_food.id
    assert edit.status == TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH
    assert retry.status == TelegramRecipeWorkflowStatus.NEEDS_FOOD_MATCH
    assert final.status == TelegramRecipeWorkflowStatus.DRAFT_READY
    assert final.version is not None
    assert final.version.ingredients[0].food_item_id == new_food.id
    assert final.version.ingredients[0].kcal_contribution == Decimal("17.4000")
    assert final.version.total_kcal == Decimal("17.4000")
    aliases = (await async_session.execute(select(FoodAlias))).scalars().all()
    assert [alias.alias for alias in aliases] == ["seasoning"]


@pytest.mark.asyncio
async def test_non_allowlisted_user_cannot_start_manual_nutrition(async_session):
    external_search = FakeExternalFoodSearch([])
    workflow = TelegramRecipeWorkflow(_settings(), external_food_search=external_search)
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Beef\nLean Diced Beef 500\nfinal 430",
    )

    with pytest.raises(PermissionError):
        await workflow.start_manual_nutrition(
            async_session,
            result.session.id,
            telegram_user_id=999,
            ingredient_index=0,
        )


@pytest.mark.asyncio
async def test_confirm_session_confirms_draft(async_session):
    await _add_food(async_session, "chicken breast")
    workflow = TelegramRecipeWorkflow(_settings())
    result = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchicken breast 500\nfinal 430",
    )

    confirmed = await workflow.confirm_session(
        async_session, result.session.id, telegram_user_id=100
    )

    assert confirmed.version is not None
    assert confirmed.version.status == RecipeVersionStatus.CONFIRMED
    assert confirmed.session.state == TelegramRecipeSessionState.CONFIRMED


@pytest.mark.asyncio
async def test_version_editor_creates_and_confirms_parent_linked_next_version(
    async_session,
):
    chicken = await _add_food(async_session, "chicken breast")
    oil = await _add_food(async_session, "olive oil")
    workflow = TelegramRecipeWorkflow(_settings())
    original = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text=(
            "title: Chicken\n"
            "chicken breast 500 g\n"
            "olive oil 20 g\n"
            "final 430 g\n"
            "instructions: Bake."
        ),
    )
    confirmed_original = await workflow.confirm_session(
        async_session, original.session.id, telegram_user_id=100
    )
    assert confirmed_original.version is not None

    editor = await workflow.start_version_edit(
        async_session,
        confirmed_original.version.id,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
    )
    assert editor.status == TelegramRecipeWorkflowStatus.VERSION_EDITOR
    assert editor.version is not None
    assert editor.version.version_number == 2
    assert editor.version.parent_version_id == confirmed_original.version.id

    await workflow.begin_editor_action(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        mode="mass",
        ingredient_index=0,
    )
    rejected_mass = await workflow.set_editor_ingredient_mass(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="-5 g",
    )
    assert rejected_mass.version is not None
    assert rejected_mass.version.ingredients[0].mass_g == Decimal("500")
    changed_mass = await workflow.set_editor_ingredient_mass(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="450 g",
    )
    assert changed_mass.version is not None
    assert changed_mass.version.ingredients[0].mass_g == Decimal("450")

    await workflow.begin_editor_action(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        mode="weight",
    )
    changed_weight = await workflow.set_editor_final_weight(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="400 g",
    )
    assert changed_weight.version is not None
    assert changed_weight.version.final_weight_g == Decimal("400")

    await workflow.begin_editor_action(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        mode="instructions",
    )
    changed_instructions = await workflow.set_editor_instructions(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="Roast until browned.",
    )
    assert changed_instructions.version is not None
    assert changed_instructions.version.comment == "Roast until browned."

    confirmed_next = await workflow.confirm_session(
        async_session, editor.session.id, telegram_user_id=100
    )
    assert confirmed_next.version is not None
    assert confirmed_next.version.status == RecipeVersionStatus.CONFIRMED
    assert confirmed_next.version.parent_version_id == confirmed_original.version.id
    assert [item.food_item_id for item in confirmed_next.version.ingredients] == [
        chicken.id,
        oil.id,
    ]

    versions = (
        await async_session.execute(
            select(RecipeVersion)
            .where(
                RecipeVersion.recipe_family_id
                == confirmed_original.version.recipe_family_id
            )
            .order_by(RecipeVersion.version_number)
        )
    ).scalars().all()
    assert [item.version_number for item in versions] == [1, 2]
    assert versions[0].final_weight_g == Decimal("430")
    assert versions[0].comment == "Bake."


@pytest.mark.asyncio
async def test_version_editor_reports_upgraded_food_revisions(async_session):
    chicken = await _add_food(async_session, "chicken breast", kcal="120")
    workflow = TelegramRecipeWorkflow(_settings())
    original = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchicken breast 100 g\nfinal 100 g",
    )
    confirmed = await workflow.confirm_session(
        async_session, original.session.id, telegram_user_id=100
    )
    assert confirmed.version is not None
    original_kcal = confirmed.version.kcal_per_100g
    revised = await FoodRevisionService().create_revision(
        async_session,
        source_food_item_id=chicken.id,
        nutrition=FoodNutritionRevisionInput(
            kcal_per_100g=Decimal("240"),
            protein_per_100g=Decimal("30"),
            fat_per_100g=Decimal("8"),
            carbs_per_100g=Decimal("1"),
            source=FoodSource.MANUAL,
        ),
        actor_id=None,
    )

    editor = await workflow.start_version_edit(
        async_session,
        confirmed.version.id,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
    )
    await async_session.refresh(confirmed.version, attribute_names=["ingredients"])

    assert editor.message == (
        "Updated 1 ingredient to its latest nutrition revision: chicken breast."
    )
    assert editor.version is not None
    assert editor.version.ingredients[0].food_item_id == revised.id
    assert editor.version.kcal_per_100g == Decimal("240")
    assert confirmed.version.ingredients[0].food_item_id == chicken.id
    assert confirmed.version.kcal_per_100g == original_kcal == Decimal("120")


@pytest.mark.asyncio
async def test_version_editor_add_delete_fresh_parse_and_discard(async_session):
    await _add_food(async_session, "chicken breast")
    await _add_food(async_session, "olive oil")
    salt = await _add_food(async_session, "salt")
    workflow = TelegramRecipeWorkflow(_settings())
    original = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchicken breast 500 g\nolive oil 20 g\nfinal 430 g",
    )
    confirmed = await workflow.confirm_session(
        async_session, original.session.id, telegram_user_id=100
    )
    assert confirmed.version is not None
    editor = await workflow.start_version_edit(
        async_session,
        confirmed.version.id,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
    )

    await workflow.begin_editor_action(
        async_session, editor.session.id, telegram_user_id=100, mode="add"
    )
    missing_mass = await workflow.add_editor_ingredient(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="Томатная эссенция",
    )
    assert missing_mass.status == TelegramRecipeWorkflowStatus.NEEDS_EDITOR_ADD
    assert missing_mass.message == (
        "Include the ingredient mass in grams, for example "
        "Томатная эссенция 345 г."
    )
    assert "Gemini" not in missing_mass.message

    added = await workflow.add_editor_ingredient(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="salt 5 g",
    )
    assert added.status == TelegramRecipeWorkflowStatus.VERSION_EDITOR
    assert added.version is not None
    assert [item.food_item_id for item in added.version.ingredients][-1] == salt.id

    await workflow.begin_editor_action(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        mode="delete",
        ingredient_index=1,
    )
    deleted = await workflow.delete_editor_ingredient(
        async_session, editor.session.id, telegram_user_id=100
    )
    assert deleted.version is not None
    assert [item.resolved_name for item in deleted.version.ingredients] == [
        "chicken breast",
        "salt",
    ]

    await workflow.begin_editor_action(
        async_session, editor.session.id, telegram_user_id=100, mode="add"
    )
    unresolved = await workflow.add_editor_ingredient(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="mystery ingredient 3 g",
    )
    assert unresolved.status == TelegramRecipeWorkflowStatus.UNRESOLVED
    restored = await workflow.return_to_editor(
        async_session, editor.session.id, telegram_user_id=100
    )
    assert restored.version is not None
    assert [item.resolved_name for item in restored.version.ingredients] == [
        "chicken breast",
        "salt",
    ]

    await workflow.begin_editor_action(
        async_session, editor.session.id, telegram_user_id=100, mode="fresh"
    )
    parse_error = await workflow.replace_editor_from_text(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="this is not a gram recipe",
    )
    assert parse_error.status == TelegramRecipeWorkflowStatus.NEEDS_FRESH_DESCRIPTION
    assert parse_error.version is not None
    assert [item.resolved_name for item in parse_error.version.ingredients] == [
        "chicken breast",
        "salt",
    ]
    replaced = await workflow.replace_editor_from_text(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text=(
            "title: Different title\n"
            "salt 10 g\n"
            "final 10 g\n"
            "instructions: Stir."
        ),
    )
    assert replaced.version is not None
    assert replaced.version.title == "Chicken"
    assert [item.resolved_name for item in replaced.version.ingredients] == ["salt"]
    assert replaced.version.final_weight_g == Decimal("10")
    assert replaced.version.comment == "Stir."

    await workflow.begin_editor_action(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        mode="delete",
        ingredient_index=0,
    )
    with pytest.raises(ValueError, match="at least one ingredient"):
        await workflow.delete_editor_ingredient(
            async_session, editor.session.id, telegram_user_id=100
        )

    cancelled = await workflow.abandon_version_edit(
        async_session, editor.session.id, telegram_user_id=100
    )
    assert cancelled.state == TelegramRecipeSessionState.CANCELLED
    remaining = (
        await async_session.execute(
            select(RecipeVersion).where(
                RecipeVersion.recipe_family_id == confirmed.version.recipe_family_id
            )
        )
    ).scalars().all()
    assert [item.version_number for item in remaining] == [1]


@pytest.mark.asyncio
async def test_version_editor_add_numeric_name_via_label_preserves_mass(async_session):
    await _add_food(async_session, "chicken breast")
    workflow = TelegramRecipeWorkflow(_settings())
    original = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchicken breast 500 g\nfinal 430 g",
    )
    confirmed = await workflow.confirm_session(
        async_session, original.session.id, telegram_user_id=100
    )
    assert confirmed.version is not None
    editor = await workflow.start_version_edit(
        async_session,
        confirmed.version.id,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
    )
    await workflow.begin_editor_action(
        async_session, editor.session.id, telegram_user_id=100, mode="add"
    )

    missing_mass = await workflow.add_editor_ingredient(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="Vitamin B12",
    )

    assert missing_mass.status == TelegramRecipeWorkflowStatus.NEEDS_EDITOR_ADD
    assert missing_mass.message == (
        "Include the ingredient mass in grams, for example "
        "Томатная эссенция 345 г."
    )
    parsed_without_mass = RecipeParseResult.model_validate(
        missing_mass.session.parsed_json
    )
    assert [item.raw_name for item in parsed_without_mass.ingredients] == [
        "chicken breast"
    ]

    unresolved = await workflow.add_editor_ingredient(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="Vitamin B12 5 g",
    )
    assert unresolved.status == TelegramRecipeWorkflowStatus.UNRESOLVED
    parsed_with_mass = RecipeParseResult.model_validate(unresolved.session.parsed_json)
    assert parsed_with_mass.ingredients[-1].raw_name == "Vitamin B12"
    assert parsed_with_mass.ingredients[-1].mass_g == Decimal("5")

    waiting = await workflow.start_label_upload(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        ingredient_index=1,
    )
    reviewed = await workflow.record_label_extraction(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        telegram_file_id="file-vitamin-b12",
        local_path="data/uploads/file-vitamin-b12.jpg",
        extracted_json={
            "food_name": "Vitamin B12",
            "basis": "per_100g",
            "kcal_per_100g": "400",
            "protein_per_100g": "30",
            "fat_per_100g": "10",
            "carbs_per_100g": "45",
            "confidence": "0.95",
            "needs_review": False,
        },
    )
    final = await workflow.accept_label_food(
        async_session,
        editor.session.id,
        telegram_user_id=100,
    )

    assert waiting.status == TelegramRecipeWorkflowStatus.NEEDS_LABEL_PHOTO
    assert reviewed.status == TelegramRecipeWorkflowStatus.NEEDS_LABEL_REVIEW
    assert final.status == TelegramRecipeWorkflowStatus.VERSION_EDITOR
    assert final.version is not None
    assert final.version.ingredients[-1].raw_text == "Vitamin B12"
    assert final.version.ingredients[-1].mass_g == Decimal("5")
    created_food = (
        await async_session.execute(
            select(FoodItem).where(FoodItem.canonical_name == "Vitamin B12")
        )
    ).scalar_one()
    assert created_food.source == FoodSource.LABEL_PHOTO


@pytest.mark.asyncio
async def test_version_editor_manual_nutrition_revision_rebinds_draft_only(
    async_session,
):
    chicken = await _add_food(
        async_session,
        "chicken breast",
        aliases=["chicken"],
        kcal="100",
        protein="20",
        fat="2",
        carbs="1",
    )
    workflow = TelegramRecipeWorkflow(_settings())
    original = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text=(
            "title: Chicken\n"
            "chicken breast 100 g\n"
            "chicken breast 50 g\n"
            "final 150 g"
        ),
    )
    confirmed = await workflow.confirm_session(
        async_session, original.session.id, telegram_user_id=100
    )
    source_version_id = confirmed.version.id
    source_kcal = confirmed.version.kcal_per_100g
    editor = await workflow.start_version_edit(
        async_session,
        source_version_id,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
    )

    choosing = await workflow.start_editor_nutrition_revision(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        ingredient_index=0,
    )
    choosing_mode = choosing.session.pending_data["editor_mode"]
    waiting = await workflow.start_editor_nutrition_manual(
        async_session, editor.session.id, telegram_user_id=100
    )
    reviewed = await workflow.record_manual_nutrition(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="210 / 31 / 7 / 3",
    )
    revised = await workflow.accept_manual_nutrition(
        async_session, editor.session.id, telegram_user_id=100
    )

    assert choosing_mode == "nutrition"
    assert waiting.status == TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION
    assert reviewed.status == TelegramRecipeWorkflowStatus.NEEDS_MANUAL_NUTRITION_REVIEW
    assert revised.status == TelegramRecipeWorkflowStatus.VERSION_EDITOR
    assert revised.session.pending_data["editor_mode"] == "ingredient"
    assert revised.version.kcal_per_100g == Decimal("210")
    foods = (await async_session.execute(select(FoodItem))).scalars().all()
    new_food = next(food for food in foods if food.id != chicken.id)
    await async_session.refresh(chicken)
    assert chicken.kcal_per_100g == Decimal("100")
    assert chicken.is_archived is True
    assert chicken.superseded_by_food_item_id == new_food.id
    assert new_food.canonical_name == chicken.canonical_name
    assert new_food.source == FoodSource.MANUAL
    assert {item.food_item_id for item in revised.version.ingredients} == {new_food.id}
    source_version = await async_session.get(RecipeVersion, source_version_id)
    await async_session.refresh(source_version, attribute_names=["ingredients"])
    assert source_version.kcal_per_100g == source_kcal == Decimal("100")
    assert {item.food_item_id for item in source_version.ingredients} == {chicken.id}


@pytest.mark.asyncio
async def test_version_editor_label_nutrition_revision_preserves_optional_values(
    async_session,
):
    food = await _add_food(async_session, "seasoning", kcal="300")
    food.fiber_per_100g = Decimal("8")
    food.sugar_per_100g = Decimal("11")
    await async_session.flush()
    workflow = TelegramRecipeWorkflow(_settings())
    original = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Fries\nseasoning 50 g\nfinal 50 g",
    )
    confirmed = await workflow.confirm_session(
        async_session, original.session.id, telegram_user_id=100
    )
    editor = await workflow.start_version_edit(
        async_session,
        confirmed.version.id,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
    )
    await workflow.start_editor_nutrition_revision(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        ingredient_index=0,
    )
    await workflow.start_editor_nutrition_label(
        async_session, editor.session.id, telegram_user_id=100
    )
    await workflow.record_label_extraction(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        telegram_file_id="file-seasoning-revision",
        local_path="data/uploads/file-seasoning-revision.jpg",
        extracted_json={
            "food_name": "A different label name",
            "kcal_per_100g": "250",
            "protein_per_100g": "7",
            "fat_per_100g": "3",
            "carbs_per_100g": "50",
            "sugar_per_100g": "9",
            "confidence": "0.95",
            "needs_review": False,
        },
    )
    revised = await workflow.accept_label_food(
        async_session, editor.session.id, telegram_user_id=100
    )

    new_food = await async_session.get(
        FoodItem, revised.version.ingredients[0].food_item_id
    )
    assert new_food.canonical_name == "seasoning"
    assert new_food.source == FoodSource.LABEL_PHOTO
    assert new_food.fiber_per_100g == Decimal("8")
    assert new_food.sugar_per_100g == Decimal("9")
    label = (await async_session.execute(select(LabelPhoto))).scalar_one()
    assert label.status == LabelPhotoStatus.ACCEPTED
    assert label.linked_food_item_id == new_food.id
    await async_session.refresh(food)
    assert food.kcal_per_100g == Decimal("300")
    assert food.sugar_per_100g == Decimal("11")
    with pytest.raises(ValueError, match="already been handled"):
        await workflow.accept_label_food(
            async_session, editor.session.id, telegram_user_id=100
        )
    assert len((await async_session.execute(select(FoodItem))).scalars().all()) == 2


@pytest.mark.asyncio
async def test_version_editor_nutrition_revision_can_return_to_ingredient(async_session):
    await _add_food(async_session, "chicken breast")
    workflow = TelegramRecipeWorkflow(_settings())
    original = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text="title: Chicken\nchicken breast 100 g\nfinal 100 g",
    )
    confirmed = await workflow.confirm_session(
        async_session, original.session.id, telegram_user_id=100
    )
    editor = await workflow.start_version_edit(
        async_session,
        confirmed.version.id,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
    )
    await workflow.start_editor_nutrition_revision(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        ingredient_index=0,
    )
    returned = await workflow.cancel_editor_nutrition_revision(
        async_session, editor.session.id, telegram_user_id=100
    )

    assert returned.session.pending_data == {
        "editor_mode": "ingredient",
        "editor_page": 0,
        "editor_ingredient_index": 0,
    }
    assert len((await async_session.execute(select(FoodItem))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_readonly_user_cannot_start_version_editor(async_session):
    await _add_food(async_session, "chicken breast")
    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        allowed_telegram_user_ids_raw="100,101",
        admin_telegram_user_ids_raw="100",
        app_base_url="http://testserver",
        gemini_api_key=None,
        enable_fatsecret_autocomplete=False,
        enable_open_food_facts_search=False,
        enable_usda_search=False,
    )
    workflow = TelegramRecipeWorkflow(settings)
    original = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="admin",
        display_name="Admin",
        text="title: Chicken\nchicken breast 500 g\nfinal 430 g",
    )
    confirmed = await workflow.confirm_session(
        async_session, original.session.id, telegram_user_id=100
    )
    assert confirmed.version is not None
    async_session.add(
        User(
            telegram_user_id=101,
            username="reader",
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
    )
    await async_session.flush()

    with pytest.raises(PermissionError, match="Readonly"):
        await workflow.start_version_edit(
            async_session,
            confirmed.version.id,
            telegram_user_id=101,
            chat_id=501,
            username="reader",
            display_name="Reader",
        )


@pytest.mark.asyncio
async def test_version_editor_page_tracks_add_mass_and_delete(async_session):
    names = ["apple", "banana", "carrot", "dates", "eggs", "flour"]
    for name in names:
        await _add_food(async_session, name)
    workflow = TelegramRecipeWorkflow(_settings())
    original = await workflow.handle_recipe_text(
        async_session,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
        text=(
            "title: Mix\n"
            "apple 10 g\n"
            "banana 10 g\n"
            "carrot 10 g\n"
            "dates 10 g\n"
            "eggs 10 g\n"
            "final 50 g"
        ),
    )
    confirmed = await workflow.confirm_session(
        async_session, original.session.id, telegram_user_id=100
    )
    assert confirmed.version is not None
    editor = await workflow.start_version_edit(
        async_session,
        confirmed.version.id,
        telegram_user_id=100,
        chat_id=500,
        username="member",
        display_name="Member",
    )

    await workflow.begin_editor_action(
        async_session, editor.session.id, telegram_user_id=100, mode="add"
    )
    added = await workflow.add_editor_ingredient(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="flour 10 g",
    )
    assert added.version is not None
    assert len(added.version.ingredients) == 6
    assert added.session.pending_data["editor_page"] == 1

    await workflow.begin_editor_action(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        mode="mass",
        ingredient_index=5,
    )
    changed = await workflow.set_editor_ingredient_mass(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        text="12 g",
    )
    assert changed.session.pending_data["editor_page"] == 1

    await workflow.begin_editor_action(
        async_session,
        editor.session.id,
        telegram_user_id=100,
        mode="delete",
        ingredient_index=5,
    )
    deleted = await workflow.delete_editor_ingredient(
        async_session, editor.session.id, telegram_user_id=100
    )
    assert deleted.version is not None
    assert len(deleted.version.ingredients) == 5
    assert deleted.session.pending_data["editor_page"] == 0

    with pytest.raises(ValueError, match="Unknown recipe editor page"):
        await workflow.begin_editor_action(
            async_session,
            editor.session.id,
            telegram_user_id=100,
            mode="menu",
            page=1,
        )

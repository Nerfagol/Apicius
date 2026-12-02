from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.integrations.gemini.client import GeminiRecipeParserError
from app.models.food_reviews import (
    FoodMergeAudit,
    FoodReviewProposal,
    FoodReviewProposalKind,
    FoodReviewProposalStatus,
    FoodReviewRun,
    FoodReviewRunStatus,
)
from app.models.foods import FoodAlias, FoodItem, FoodSource, FoodState
from app.models.integrations import LabelPhoto, LabelPhotoStatus
from app.models.recipes import (
    RecipeFamily,
    RecipeIngredient,
    RecipeVersion,
    RecipeVersionStatus,
)
from app.models.telegram import (
    TelegramOutbox,
    TelegramOutboxEventType,
    TelegramRecipeSession,
    TelegramRecipeSessionState,
)
from app.models.users import User, UserRole
from app.schemas.food_review import (
    GeminiFoodReviewDiscussionResult,
    GeminiFoodReviewProposal,
    GeminiFoodReviewResult,
)
from app.services.food_integrity import FoodIntegrityService
from app.services.food_resolver import (
    FoodCandidate,
    FoodResolutionStatus,
    FoodResolver,
)
from app.services.food_review import FoodReviewService
from app.services.telegram_recipe_workflow import TelegramRecipeWorkflow


def food(name: str, *, kcal: str = "100") -> FoodItem:
    return FoodItem(
        canonical_name=name,
        state=FoodState.RAW,
        kcal_per_100g=Decimal(kcal),
        protein_per_100g=Decimal("10"),
        fat_per_100g=Decimal("5"),
        carbs_per_100g=Decimal("4"),
        fiber_per_100g=Decimal("1"),
        source=FoodSource.MANUAL,
        confidence=Decimal("1"),
    )


@pytest.mark.asyncio
async def test_alias_defaults_are_specific_and_archived_foods_are_hidden(async_session):
    first = food("Greek yogurt")
    second = food("Plain yogurt")
    async_session.add_all([first, second])
    await async_session.flush()
    async_session.add_all(
        [
            FoodAlias(
                food_item_id=first.id,
                alias="yogurt",
                is_default=True,
            ),
            FoodAlias(food_item_id=first.id, alias="strained yogurt"),
            FoodAlias(food_item_id=second.id, alias="strained yogurt", is_ambiguous=True),
        ]
    )
    await async_session.flush()

    resolver = FoodResolver(
        [
            FoodCandidate(
                food_item_id=str(first.id),
                canonical_name=first.canonical_name,
                aliases=["yogurt", "strained yogurt"],
                default_aliases=["yogurt"],
            ),
            FoodCandidate(
                food_item_id=str(second.id),
                canonical_name=second.canonical_name,
                aliases=["strained yogurt"],
                ambiguous_aliases=["strained yogurt"],
            ),
        ]
    )
    assert resolver.resolve("yogurt").food_item_id == str(first.id)
    assert resolver.resolve("strained yogurt").status == FoodResolutionStatus.NEEDS_CLARIFICATION

    await FoodIntegrityService().archive(async_session, first.id, actor_id=uuid.uuid4())
    candidates = await TelegramRecipeWorkflow(Settings())._food_candidates(async_session)
    assert [candidate.food_item_id for candidate in candidates] == [str(second.id)]


@pytest.mark.asyncio
async def test_merge_repoints_live_references_and_preserves_historical_values(async_session):
    actor = User(
        telegram_user_id=42,
        display_name="Admin",
        role=UserRole.ADMIN,
        is_active=True,
    )
    target = food("Chicken breast", kcal="120")
    source = food("Chicken fillet", kcal="130")
    source.aliases.append(FoodAlias(alias="chicken", is_default=True))
    async_session.add_all([actor, target, source])
    await async_session.flush()
    family = RecipeFamily(title="Dinner", created_by=actor.id)
    version = RecipeVersion(
        family=family,
        version_number=1,
        title="Dinner",
        final_weight_g=Decimal("100"),
        total_kcal=Decimal("130"),
        total_protein_g=Decimal("10"),
        total_fat_g=Decimal("5"),
        total_carbs_g=Decimal("4"),
        total_fiber_g=Decimal("1"),
        kcal_per_100g=Decimal("130"),
        protein_per_100g=Decimal("10"),
        fat_per_100g=Decimal("5"),
        carbs_per_100g=Decimal("4"),
        fiber_per_100g=Decimal("1"),
        status=RecipeVersionStatus.CONFIRMED,
        created_by=actor.id,
    )
    ingredient = RecipeIngredient(
        recipe_version=version,
        food_item_id=source.id,
        raw_text="chicken fillet",
        resolved_name="Chicken fillet",
        mass_g=Decimal("100"),
        kcal_contribution=Decimal("130"),
        protein_contribution_g=Decimal("10"),
        fat_contribution_g=Decimal("5"),
        carbs_contribution_g=Decimal("4"),
        fiber_contribution_g=Decimal("1"),
        sort_order=0,
    )
    photo = LabelPhoto(
        linked_food_item_id=source.id,
        status=LabelPhotoStatus.ACCEPTED,
    )
    telegram = TelegramRecipeSession(
        telegram_user_id=42,
        chat_id=42,
        state=TelegramRecipeSessionState.DRAFT_READY,
        resolved_food_item_ids={"0": str(source.id)},
        pending_data={"candidate": {"food_item_id": str(source.id)}},
    )
    async_session.add_all([family, version, ingredient, photo, telegram])
    await async_session.flush()

    await FoodIntegrityService().merge(
        async_session,
        source_ids=[source.id],
        target_id=target.id,
        actor_id=actor.id,
    )
    await async_session.flush()

    assert await async_session.get(FoodItem, source.id) is None
    assert ingredient.food_item_id == target.id
    assert photo.linked_food_item_id == target.id
    assert telegram.resolved_food_item_ids == {"0": str(target.id)}
    assert telegram.pending_data["candidate"]["food_item_id"] == str(target.id)
    assert version.total_kcal == Decimal("130")
    assert ingredient.kcal_contribution == Decimal("130")
    assert ingredient.resolved_name == "Chicken fillet"
    audit = (await async_session.execute(select(FoodMergeAudit))).scalar_one()
    assert audit.source_snapshot["canonical_name"] == "Chicken fillet"
    assert audit.target_food_id == target.id
    stored_target = (
        await async_session.execute(
            select(FoodItem)
            .where(FoodItem.id == target.id)
            .options(selectinload(FoodItem.aliases))
        )
    ).scalar_one()
    assert {alias.normalized_alias for alias in stored_target.aliases} == {
        "chicken",
        "chicken fillet",
    }


@pytest.mark.asyncio
async def test_permanent_delete_requires_archive_and_no_references(async_session):
    item = food("Unused")
    async_session.add(item)
    await async_session.flush()
    service = FoodIntegrityService()
    with pytest.raises(ValueError, match="Archive"):
        await service.delete_unused(async_session, item.id)
    await service.archive(async_session, item.id, actor_id=uuid.uuid4())
    await service.delete_unused(async_session, item.id)
    assert await async_session.get(FoodItem, item.id) is None


class FakeReviewer:
    def __init__(self) -> None:
        self.payload = None

    async def review_food_candidates(self, candidates, *, model=None):
        self.payload = candidates
        ids = [entry["id"] for entry in candidates[0]["foods"]]
        return GeminiFoodReviewResult(
            proposals=[
                GeminiFoodReviewProposal(
                    kind="exact_duplicate_merge",
                    source_food_ids=ids[1:],
                    suggested_target_id=ids[0],
                    confidence=0.99,
                    reasoning="Names and nutrition match.",
                    evidence={"normalized_collision": True},
                    warnings=[],
                )
            ]
        )

    async def discuss_food_review(self, **kwargs):  # pragma: no cover - protocol stub
        raise AssertionError("not used")


@pytest.mark.asyncio
async def test_monthly_review_is_bounded_private_and_notifies_admin(async_session):
    admin = User(
        telegram_user_id=42,
        display_name="Admin",
        role=UserRole.ADMIN,
        is_active=True,
    )
    left = food("Oats")
    right = food(" oats ")
    left.notes = "private household note"
    async_session.add_all([admin, left, right])
    await async_session.flush()
    fake = FakeReviewer()
    service = FoodReviewService(
        Settings(admin_telegram_user_ids_raw="42", gemini_model_food_review="review-model"),
        gemini=fake,
    )
    run = await service.run_period(async_session, "2026-07")
    await async_session.flush()

    assert run.status == FoodReviewRunStatus.COMPLETED
    assert run.model == "review-model"
    serialized = json.dumps(fake.payload)
    assert "private household note" not in serialized
    assert "notes" not in serialized
    proposal = (await async_session.execute(select(FoodReviewProposal))).scalar_one()
    assert proposal.status == FoodReviewProposalStatus.PENDING
    assert proposal.kind == FoodReviewProposalKind.EXACT_DUPLICATE_MERGE
    outbox = (await async_session.execute(select(TelegramOutbox))).scalar_one()
    assert outbox.event_type == TelegramOutboxEventType.FOOD_REVIEW_READY

    same_run = await service.run_period(async_session, "2026-07")
    assert same_run.id == run.id
    assert await async_session.scalar(select(func.count(FoodReviewRun.id))) == 1


@pytest.mark.asyncio
async def test_standalone_unused_food_is_not_a_review_candidate(async_session):
    item = food("Unique standalone quinoa")
    async_session.add(item)
    await async_session.flush()

    candidates = await FoodReviewService(Settings()).build_candidates(async_session)

    assert candidates == []


class InvalidReviewer(FakeReviewer):
    async def review_food_candidates(self, candidates, *, model=None):
        return GeminiFoodReviewResult(
            proposals=[
                GeminiFoodReviewProposal(
                    kind="archive_candidate",
                    source_food_ids=[str(uuid.uuid4())],
                    confidence=0.5,
                    reasoning="Invented food.",
                )
            ]
        )


@pytest.mark.asyncio
async def test_invalid_gemini_ids_fail_review_without_mutation(async_session):
    item = food("Unused candidate")
    duplicate = food(" unused candidate ")
    async_session.add_all([item, duplicate])
    await async_session.flush()
    run = await FoodReviewService(Settings(), gemini=InvalidReviewer()).run_period(
        async_session, "2026-08"
    )
    assert run.status == FoodReviewRunStatus.FAILED
    assert "unknown food ID" in run.error_message
    assert not item.is_archived
    assert not duplicate.is_archived
    assert await async_session.scalar(select(func.count(FoodReviewProposal.id))) == 0


class CountingReviewer(FakeReviewer):
    def __init__(self):
        super().__init__()
        self.batch_sizes = []

    async def review_food_candidates(self, candidates, *, model=None):
        self.batch_sizes.append(len(candidates))
        return GeminiFoodReviewResult(proposals=[])


@pytest.mark.asyncio
async def test_gemini_candidates_are_sent_in_bounded_batches(async_session):
    reviewer = CountingReviewer()
    service = FoodReviewService(Settings(), gemini=reviewer)
    groups = [
        {
            "candidate_kind": "metadata_review",
            "evidence": {"position": index},
            "foods": [{"id": str(uuid.uuid4()), "name": f"Food {index}"}],
        }
        for index in range(41)
    ]

    async def candidates(_session):
        return groups

    service.build_candidates = candidates
    run = await service.run_period(async_session, "2026-11")
    assert run.status == FoodReviewRunStatus.COMPLETED
    assert reviewer.batch_sizes == [20, 20, 1]


class LaterBatchFailureReviewer(FakeReviewer):
    def __init__(self):
        super().__init__()
        self.calls = 0

    async def review_food_candidates(self, candidates, *, model=None):
        self.calls += 1
        if self.calls == 2:
            raise GeminiRecipeParserError("Malformed second batch")
        food_id = candidates[0]["foods"][0]["id"]
        return GeminiFoodReviewResult(
            proposals=[
                GeminiFoodReviewProposal(
                    kind="archive_candidate",
                    source_food_ids=[food_id],
                    confidence=0.5,
                    reasoning="Unused candidate.",
                )
            ]
        )


@pytest.mark.asyncio
async def test_failed_later_batch_does_not_persist_partial_proposals(async_session):
    reviewer = LaterBatchFailureReviewer()
    service = FoodReviewService(Settings(), gemini=reviewer)
    groups = [
        {
            "candidate_kind": "semantic_similarity",
            "evidence": {"position": index},
            "foods": [
                {"id": str(uuid.uuid4()), "name": f"Food {index} A"},
                {"id": str(uuid.uuid4()), "name": f"Food {index} B"},
            ],
        }
        for index in range(21)
    ]

    async def candidates(_session):
        return groups

    service.build_candidates = candidates
    run = await service.run_period(async_session, "2026-12")

    assert run.status == FoodReviewRunStatus.FAILED
    assert await async_session.scalar(select(func.count(FoodReviewProposal.id))) == 0


class CrossGroupReviewer(FakeReviewer):
    async def review_food_candidates(self, candidates, *, model=None):
        first_id = candidates[0]["foods"][0]["id"]
        second_id = candidates[1]["foods"][0]["id"]
        return GeminiFoodReviewResult(
            proposals=[
                GeminiFoodReviewProposal(
                    kind="semantic_duplicate_merge",
                    source_food_ids=[second_id],
                    suggested_target_id=first_id,
                    confidence=0.5,
                    reasoning="Incorrectly combined groups.",
                ),
                GeminiFoodReviewProposal(
                    kind="archive_candidate",
                    source_food_ids=[first_id],
                    confidence=0.6,
                    reasoning="Unused candidate.",
                ),
            ]
        )


@pytest.mark.asyncio
async def test_cross_group_proposal_is_ignored_without_losing_valid_items(async_session):
    service = FoodReviewService(Settings(), gemini=CrossGroupReviewer())
    groups = [
        {
            "candidate_kind": "semantic_similarity",
            "foods": [
                {"id": str(uuid.uuid4()), "name": f"Food {index} A"},
                {"id": str(uuid.uuid4()), "name": f"Food {index} B"},
            ],
        }
        for index in range(2)
    ]

    async def candidates(_session):
        return groups

    service.build_candidates = candidates
    run = await service.run_period(async_session, "2027-01")

    assert run.status == FoodReviewRunStatus.COMPLETED
    assert run.proposal_count == 1
    assert run.deterministic_payload["review_warnings"]


@pytest.mark.asyncio
async def test_archive_proposal_requires_duplicate_or_similarity_evidence(async_session):
    class ArchiveReviewer(FakeReviewer):
        async def review_food_candidates(self, candidates, *, model=None):
            return GeminiFoodReviewResult(
                proposals=[
                    GeminiFoodReviewProposal(
                        kind="archive_candidate",
                        source_food_ids=[candidates[0]["foods"][0]["id"]],
                        confidence=0.6,
                        reasoning="Archive candidate.",
                    )
                ]
            )

    service = FoodReviewService(Settings(), gemini=ArchiveReviewer())
    food_ids = [str(uuid.uuid4()), str(uuid.uuid4())]

    async def candidates(_session):
        return [
            {
                "candidate_kind": "nutrition_inconsistency",
                "foods": [
                    {"id": food_ids[0], "name": "Food A"},
                    {"id": food_ids[1], "name": "Food B"},
                ],
            }
        ]

    service.build_candidates = candidates
    run = await service.run_period(async_session, "2027-02")

    assert run.status == FoodReviewRunStatus.FAILED
    assert "duplicate or similarity evidence" in run.error_message


class DiscussionReviewer(FakeReviewer):
    async def discuss_food_review(self, **kwargs):
        assert kwargs["question"] == "Why merge these?"
        assert len(kwargs["food_details"]) == 2
        return GeminiFoodReviewDiscussionResult(
            answer="Their normalized names and nutrition are close.",
            revised_reasoning="Names and nutrition are close; verify the brand.",
            revised_confidence=0.75,
        )


@pytest.mark.asyncio
async def test_discussion_is_proposal_scoped_expires_and_never_executes(async_session):
    left = food("Rice")
    right = food("White rice")
    run = FoodReviewRun(
        period_key="2026-10",
        status=FoodReviewRunStatus.COMPLETED,
    )
    async_session.add_all([left, right, run])
    await async_session.flush()
    proposal = FoodReviewProposal(
        run_id=run.id,
        kind=FoodReviewProposalKind.SEMANTIC_DUPLICATE_MERGE,
        status=FoodReviewProposalStatus.PENDING,
        source_food_ids=[str(right.id)],
        suggested_target_id=left.id,
        confidence=0.7,
        reasoning="Likely duplicate",
        evidence={},
        warnings=[],
    )
    async_session.add(proposal)
    await async_session.flush()
    service = FoodReviewService(Settings(), gemini=DiscussionReviewer())
    conversation = await service.start_discussion(async_session, proposal.id, 42)
    answer = await service.discuss(
        async_session,
        telegram_user_id=42,
        question="Why merge these?",
    )
    assert answer == "Their normalized names and nutrition are close."
    assert proposal.revision == 2
    assert proposal.status == FoodReviewProposalStatus.PENDING
    assert await async_session.get(FoodItem, right.id) is not None

    conversation.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await async_session.flush()
    expired = await service.discuss(
        async_session,
        telegram_user_id=42,
        question="Still there?",
    )
    assert "expired" in expired
    assert not conversation.is_active


@pytest.mark.asyncio
async def test_proposal_requires_current_revision_and_admin_confirmation_service(async_session):
    admin = User(display_name="Admin", role=UserRole.ADMIN, is_active=True)
    target = food("Milk")
    source = food("Whole milk")
    run = FoodReviewRun(
        period_key="2026-09",
        status=FoodReviewRunStatus.COMPLETED,
    )
    async_session.add_all([admin, target, source, run])
    await async_session.flush()
    proposal = FoodReviewProposal(
        run_id=run.id,
        kind=FoodReviewProposalKind.SEMANTIC_DUPLICATE_MERGE,
        status=FoodReviewProposalStatus.PENDING,
        revision=2,
        source_food_ids=[str(source.id)],
        suggested_target_id=target.id,
        confidence=0.8,
        reasoning="Likely same food",
        evidence={},
        warnings=[],
    )
    async_session.add(proposal)
    await async_session.flush()

    with pytest.raises(ValueError, match="no longer current"):
        await FoodReviewService(Settings()).execute_proposal(
            async_session, proposal.id, expected_revision=1, actor=admin
        )
    await FoodReviewService(Settings()).execute_proposal(
        async_session, proposal.id, expected_revision=2, actor=admin
    )
    assert proposal.status == FoodReviewProposalStatus.SUCCEEDED
    assert await async_session.get(FoodItem, source.id) is None


@pytest.mark.asyncio
async def test_monthly_scheduler_honors_local_boundary_and_is_restart_idempotent(
    monkeypatch,
):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app import maintenance
    from app.db import Base

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        app_timezone="Europe/London",
        food_review_day=1,
        food_review_hour=9,
        gemini_api_key=None,
    )
    monkeypatch.setattr(maintenance, "get_settings", lambda: settings)
    monkeypatch.setattr(maintenance, "AsyncSessionFactory", session_factory)

    before = datetime(2026, 7, 1, 8, 59, tzinfo=ZoneInfo("Europe/London"))
    due = datetime(2026, 7, 1, 9, 0, tzinfo=ZoneInfo("Europe/London"))
    assert not await maintenance.run_food_review_if_due(now=before)
    assert await maintenance.run_food_review_if_due(now=due)
    assert await maintenance.run_food_review_if_due(now=due)
    async with session_factory() as session:
        assert await session.scalar(select(func.count(FoodReviewRun.id))) == 1
        run = (await session.execute(select(FoodReviewRun))).scalar_one()
        assert run.status == FoodReviewRunStatus.COMPLETED
        assert run.deterministic_payload == {"candidate_groups": []}
    await engine.dispose()

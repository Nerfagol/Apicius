from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from difflib import SequenceMatcher

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.integrations.gemini.client import GeminiRecipeParser, GeminiRecipeParserError
from app.models.food_reviews import (
    FoodReviewConversation,
    FoodReviewMessage,
    FoodReviewMessageRole,
    FoodReviewProposal,
    FoodReviewProposalKind,
    FoodReviewProposalStatus,
    FoodReviewRun,
    FoodReviewRunStatus,
    FoodReviewStatusEvent,
)
from app.models.foods import FoodItem
from app.models.telegram import TelegramOutboxEventType
from app.models.users import User, UserRole
from app.services.food_integrity import FoodIntegrityService
from app.services.food_resolver import normalize_food_name
from app.services.telegram_outbox import enqueue_telegram_event

EXECUTABLE_KINDS = {
    FoodReviewProposalKind.EXACT_DUPLICATE_MERGE,
    FoodReviewProposalKind.SEMANTIC_DUPLICATE_MERGE,
    FoodReviewProposalKind.ARCHIVE_CANDIDATE,
}
GEMINI_CANDIDATE_BATCH_SIZE = 20
DUPLICATE_CANDIDATE_KINDS = {
    "exact_name_or_alias_collision",
    "semantic_similarity",
}


class UnrelatedCandidateGroupsError(ValueError):
    """Gemini joined known food IDs that were not offered as one candidate cluster."""


def _decimal(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


class FoodReviewService:
    """Deterministic candidate generation plus human-controlled Gemini advice."""

    def __init__(self, settings: Settings, *, gemini: GeminiRecipeParser | None = None) -> None:
        self.settings = settings
        self.integrity = FoodIntegrityService()
        self.gemini = gemini or GeminiRecipeParser(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model_text,
            vision_model=settings.gemini_model_vision,
        )

    async def build_candidates(self, session: AsyncSession) -> list[dict]:
        foods = (
            await session.execute(
                select(FoodItem)
                .options(selectinload(FoodItem.aliases))
                .order_by(FoodItem.canonical_name, FoodItem.id)
            )
        ).scalars().all()
        by_id = {food.id: food for food in foods}
        groups: list[dict] = []
        seen: set[tuple[str, tuple[str, ...]]] = set()

        def add(kind: str, food_ids: list[uuid.UUID], evidence: dict) -> None:
            unique_ids = list(dict.fromkeys(food_ids))
            key = kind, tuple(sorted(str(food_id) for food_id in unique_ids))
            if not unique_ids or key in seen:
                return
            seen.add(key)
            groups.append(
                {
                    "candidate_kind": kind,
                    "evidence": evidence,
                    "foods": [
                        self._safe_food_payload(by_id[food_id])
                        for food_id in unique_ids
                    ],
                }
            )

        collisions: dict[str, set[uuid.UUID]] = {}
        for food in foods:
            names = {normalize_food_name(food.canonical_name)} | {
                alias.normalized_alias or normalize_food_name(alias.alias)
                for alias in food.aliases
            }
            for normalized in names - {""}:
                collisions.setdefault(normalized, set()).add(food.id)
        for normalized, food_ids in collisions.items():
            if len(food_ids) > 1:
                add(
                    "exact_name_or_alias_collision",
                    sorted(food_ids, key=str),
                    {"normalized_name": normalized},
                )

        active = [food for food in foods if not food.is_archived]
        for index, left in enumerate(active):
            left_name = normalize_food_name(left.canonical_name)
            for right in active[index + 1 :]:
                right_name = normalize_food_name(right.canonical_name)
                similarity = SequenceMatcher(a=left_name, b=right_name).ratio()
                if similarity < 0.82:
                    continue
                nutrition_distance = self._nutrition_distance(left, right)
                if nutrition_distance <= 0.30 or similarity >= 0.92:
                    add(
                        "semantic_similarity",
                        [left.id, right.id],
                        {
                            "name_similarity": round(similarity, 3),
                            "nutrition_distance": round(nutrition_distance, 3),
                            "same_state": left.state == right.state,
                            "same_category": left.category == right.category,
                        },
                    )

        for food in active:
            nutrition_warnings = self._nutrition_warnings(food)
            if nutrition_warnings:
                add(
                    "nutrition_inconsistency",
                    [food.id],
                    {"warnings": nutrition_warnings},
                )
            alias_flags = [
                alias.alias
                for alias in food.aliases
                if alias.is_default and alias.is_ambiguous
            ]
            if alias_flags:
                add(
                    "alias_default_conflict",
                    [food.id],
                    {"ambiguous_defaults": alias_flags},
                )
        return groups

    async def run_period(
        self,
        session: AsyncSession,
        period_key: str,
        *,
        retry_failed: bool = False,
    ) -> FoodReviewRun:
        await self._lock_period(session, period_key)
        run = (
            await session.execute(
                select(FoodReviewRun)
                .where(FoodReviewRun.period_key == period_key)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if run is not None and not (
            retry_failed and run.status == FoodReviewRunStatus.FAILED
        ):
            return run
        if run is None:
            run = FoodReviewRun(
                period_key=period_key,
                status=FoodReviewRunStatus.SCHEDULED,
            )
            session.add(run)
            await session.flush()
            self._event(session, "run", run.id, None, FoodReviewRunStatus.SCHEDULED.value)
        else:
            await session.execute(
                delete(FoodReviewProposal).where(FoodReviewProposal.run_id == run.id)
            )
        previous_status = run.status.value
        run.status = FoodReviewRunStatus.RUNNING
        self._event(
            session,
            "run",
            run.id,
            previous_status,
            FoodReviewRunStatus.RUNNING.value,
        )
        run.model = self.settings.gemini_model_food_review or self.settings.gemini_model_text
        run.started_at = datetime.now(UTC)
        run.completed_at = None
        run.error_message = None
        candidates = await self.build_candidates(session)
        run.deterministic_payload = {"candidate_groups": candidates}
        run.candidate_count = len(candidates)
        run.proposal_count = 0
        await session.flush()

        try:
            result_items = []
            ignored_cross_group_proposals = 0
            for offset in range(0, len(candidates), GEMINI_CANDIDATE_BATCH_SIZE):
                batch = candidates[offset : offset + GEMINI_CANDIDATE_BATCH_SIZE]
                result = await self.gemini.review_food_candidates(
                    batch,
                    model=run.model,
                )
                for result_item in result.proposals:
                    proposal_data = result_item.model_dump()
                    try:
                        self._validate_candidate_scope(proposal_data, batch)
                    except UnrelatedCandidateGroupsError:
                        ignored_cross_group_proposals += 1
                        continue
                    result_items.append(result_item)

            if ignored_cross_group_proposals:
                run.deterministic_payload = {
                    **(run.deterministic_payload or {}),
                    "review_warnings": [
                        f"Ignored {ignored_cross_group_proposals} Gemini proposal(s) "
                        "that combined unrelated candidate groups."
                    ],
                }

            # Persist only after every Gemini batch validates. A later malformed
            # batch must not leave earlier, partial recommendations behind.
            proposals = []
            for result_item in result_items:
                proposal_data = result_item.model_dump()
                proposal = FoodReviewProposal(
                    run_id=run.id,
                    kind=FoodReviewProposalKind(result_item.kind),
                    status=FoodReviewProposalStatus.PENDING,
                    source_food_ids=result_item.source_food_ids,
                    suggested_target_id=(
                        uuid.UUID(result_item.suggested_target_id)
                        if result_item.suggested_target_id
                        else None
                    ),
                    confidence=result_item.confidence,
                    reasoning=result_item.reasoning,
                    evidence=result_item.evidence,
                    warnings=result_item.warnings,
                    ai_payload=proposal_data,
                )
                session.add(proposal)
                proposals.append(proposal)
            run.proposal_count = len(proposals)
            await session.flush()
            for proposal in proposals:
                self._event(
                    session,
                    "proposal",
                    proposal.id,
                    None,
                    FoodReviewProposalStatus.PENDING.value,
                )
            run.status = FoodReviewRunStatus.COMPLETED
            self._event(
                session,
                "run",
                run.id,
                FoodReviewRunStatus.RUNNING.value,
                FoodReviewRunStatus.COMPLETED.value,
            )
            run.completed_at = datetime.now(UTC)
            await session.flush()
            await self._queue_admin_notifications(session, run)
        except (GeminiRecipeParserError, ValueError, TypeError) as exc:
            run.status = FoodReviewRunStatus.FAILED
            self._event(
                session,
                "run",
                run.id,
                FoodReviewRunStatus.RUNNING.value,
                FoodReviewRunStatus.FAILED.value,
                message=str(exc)[:2000],
            )
            run.error_message = str(exc)[:2000]
            run.completed_at = datetime.now(UTC)
            await session.flush()
        return run

    @staticmethod
    async def _lock_period(session: AsyncSession, period_key: str) -> None:
        """Serialize scheduled and manual creation of the same monthly run."""
        if session.bind is None or session.bind.dialect.name != "postgresql":
            return
        try:
            period_number = int(period_key.replace("-", ""))
        except ValueError as exc:
            raise ValueError("Food review period must use YYYY-MM") from exc
        await session.execute(
            text("select pg_advisory_xact_lock(:namespace, :period)"),
            {"namespace": 420_719, "period": period_number},
        )

    async def execute_proposal(
        self,
        session: AsyncSession,
        proposal_id: uuid.UUID,
        *,
        expected_revision: int,
        actor: User,
    ) -> FoodReviewProposal:
        if actor.role != UserRole.ADMIN or not actor.is_active:
            raise PermissionError("Only an active administrator can approve reviews")
        proposal = (
            await session.execute(
                select(FoodReviewProposal)
                .where(FoodReviewProposal.id == proposal_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if proposal is None:
            raise LookupError("Review proposal was not found")
        if (
            proposal.revision != expected_revision
            or proposal.status != FoodReviewProposalStatus.PENDING
        ):
            raise ValueError("This review action is no longer current")
        if proposal.kind not in EXECUTABLE_KINDS:
            raise ValueError("This proposal requires manual food editing")
        proposal.status = FoodReviewProposalStatus.APPROVED
        self._event(
            session,
            "proposal",
            proposal.id,
            FoodReviewProposalStatus.PENDING.value,
            FoodReviewProposalStatus.APPROVED.value,
            actor_id=actor.id,
        )
        await session.flush()
        proposal.status = FoodReviewProposalStatus.EXECUTING
        self._event(
            session,
            "proposal",
            proposal.id,
            FoodReviewProposalStatus.APPROVED.value,
            FoodReviewProposalStatus.EXECUTING.value,
            actor_id=actor.id,
        )
        await session.flush()
        try:
            source_ids = [uuid.UUID(value) for value in proposal.source_food_ids]
            if proposal.kind in {
                FoodReviewProposalKind.EXACT_DUPLICATE_MERGE,
                FoodReviewProposalKind.SEMANTIC_DUPLICATE_MERGE,
            }:
                if proposal.suggested_target_id is None:
                    raise ValueError("A merge target is required")
                source_ids = [
                    food_id for food_id in source_ids if food_id != proposal.suggested_target_id
                ]
                await self.integrity.merge(
                    session,
                    source_ids=source_ids,
                    target_id=proposal.suggested_target_id,
                    actor_id=actor.id,
                    review_proposal_id=proposal.id,
                )
            else:
                if len(source_ids) != 1:
                    raise ValueError("Archive proposals must contain exactly one food")
                await self.integrity.archive(session, source_ids[0], actor_id=actor.id)
        except Exception as exc:
            proposal.status = FoodReviewProposalStatus.FAILED
            proposal.error_message = str(exc)[:2000]
            self._event(
                session,
                "proposal",
                proposal.id,
                FoodReviewProposalStatus.EXECUTING.value,
                FoodReviewProposalStatus.FAILED.value,
                actor_id=actor.id,
                message=str(exc)[:2000],
            )
            raise
        proposal.status = FoodReviewProposalStatus.SUCCEEDED
        self._event(
            session,
            "proposal",
            proposal.id,
            FoodReviewProposalStatus.EXECUTING.value,
            FoodReviewProposalStatus.SUCCEEDED.value,
            actor_id=actor.id,
        )
        proposal.reviewed_by = actor.id
        proposal.reviewed_at = datetime.now(UTC)
        proposal.executed_at = datetime.now(UTC)
        proposal.error_message = None
        await session.flush()
        return proposal

    async def reject_proposal(
        self,
        session: AsyncSession,
        proposal_id: uuid.UUID,
        *,
        expected_revision: int,
        actor: User,
    ) -> FoodReviewProposal:
        if actor.role != UserRole.ADMIN or not actor.is_active:
            raise PermissionError("Only an active administrator can reject reviews")
        proposal = await session.get(FoodReviewProposal, proposal_id, with_for_update=True)
        if proposal is None:
            raise LookupError("Review proposal was not found")
        if (
            proposal.revision != expected_revision
            or proposal.status != FoodReviewProposalStatus.PENDING
        ):
            raise ValueError("This review action is no longer current")
        proposal.status = FoodReviewProposalStatus.REJECTED
        self._event(
            session,
            "proposal",
            proposal.id,
            FoodReviewProposalStatus.PENDING.value,
            FoodReviewProposalStatus.REJECTED.value,
            actor_id=actor.id,
        )
        proposal.reviewed_by = actor.id
        proposal.reviewed_at = datetime.now(UTC)
        await session.flush()
        return proposal

    async def start_discussion(
        self,
        session: AsyncSession,
        proposal_id: uuid.UUID,
        telegram_user_id: int,
    ) -> FoodReviewConversation:
        await session.execute(
            select(FoodReviewConversation)
            .where(
                FoodReviewConversation.telegram_user_id == telegram_user_id,
                FoodReviewConversation.is_active.is_(True),
            )
            .with_for_update()
        )
        conversations = (
            await session.execute(
                select(FoodReviewConversation).where(
                    FoodReviewConversation.telegram_user_id == telegram_user_id,
                    FoodReviewConversation.is_active.is_(True),
                )
            )
        ).scalars().all()
        for conversation in conversations:
            conversation.is_active = False
        conversation = FoodReviewConversation(
            proposal_id=proposal_id,
            telegram_user_id=telegram_user_id,
            is_active=True,
            expires_at=datetime.now(UTC)
            + timedelta(minutes=self.settings.food_review_discussion_ttl_minutes),
        )
        session.add(conversation)
        await session.flush()
        return conversation

    async def discuss(
        self,
        session: AsyncSession,
        *,
        telegram_user_id: int,
        question: str,
    ) -> str | None:
        now = datetime.now(UTC)
        conversation = (
            await session.execute(
                select(FoodReviewConversation)
                .where(
                    FoodReviewConversation.telegram_user_id == telegram_user_id,
                    FoodReviewConversation.is_active.is_(True),
                )
                .order_by(FoodReviewConversation.created_at.desc())
                .limit(1)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if conversation is None:
            return None
        if conversation.expires_at <= now:
            conversation.is_active = False
            await session.flush()
            return "Food review discussion expired. Use /food_review to reopen it."
        proposal = await session.get(FoodReviewProposal, conversation.proposal_id)
        if proposal is None:
            conversation.is_active = False
            return "This food review proposal no longer exists."
        food_ids = {uuid.UUID(value) for value in proposal.source_food_ids}
        if proposal.suggested_target_id:
            food_ids.add(proposal.suggested_target_id)
        foods = (
            await session.execute(
                select(FoodItem)
                .where(FoodItem.id.in_(food_ids))
                .options(selectinload(FoodItem.aliases))
            )
        ).scalars().all()
        messages = (
            await session.execute(
                select(FoodReviewMessage)
                .where(FoodReviewMessage.conversation_id == conversation.id)
                .order_by(FoodReviewMessage.created_at)
            )
        ).scalars().all()
        session.add(
            FoodReviewMessage(
                conversation_id=conversation.id,
                role=FoodReviewMessageRole.USER,
                content=question[:4000],
            )
        )
        result = await self.gemini.discuss_food_review(
            proposal={
                "kind": proposal.kind.value,
                "source_food_ids": proposal.source_food_ids,
                "suggested_target_id": (
                    str(proposal.suggested_target_id) if proposal.suggested_target_id else None
                ),
                "confidence": proposal.confidence,
                "reasoning": proposal.reasoning,
                "evidence": proposal.evidence,
                "warnings": proposal.warnings,
            },
            food_details=[self._safe_food_payload(food) for food in foods],
            history=[{"role": item.role.value, "content": item.content} for item in messages],
            question=question,
            model=self.settings.gemini_model_food_review or self.settings.gemini_model_text,
        )
        session.add(
            FoodReviewMessage(
                conversation_id=conversation.id,
                role=FoodReviewMessageRole.ASSISTANT,
                content=result.answer,
            )
        )
        revised = False
        if result.revised_reasoning is not None:
            proposal.reasoning = result.revised_reasoning
            revised = True
        if result.revised_confidence is not None:
            proposal.confidence = result.revised_confidence
            revised = True
        if revised:
            proposal.revision += 1
        await session.flush()
        return result.answer

    async def close_discussion(self, session: AsyncSession, telegram_user_id: int) -> bool:
        conversations = (
            await session.execute(
                select(FoodReviewConversation).where(
                    FoodReviewConversation.telegram_user_id == telegram_user_id,
                    FoodReviewConversation.is_active.is_(True),
                )
            )
        ).scalars().all()
        for conversation in conversations:
            conversation.is_active = False
        await session.flush()
        return bool(conversations)

    async def _queue_admin_notifications(
        self, session: AsyncSession, run: FoodReviewRun
    ) -> None:
        if not self.settings.admin_telegram_user_ids:
            return
        admins = (
            await session.execute(
                select(User).where(
                    User.role == UserRole.ADMIN,
                    User.is_active.is_(True),
                    User.telegram_user_id.in_(self.settings.admin_telegram_user_ids),
                )
            )
        ).scalars().all()
        for admin in admins:
            await enqueue_telegram_event(
                session,
                event_type=TelegramOutboxEventType.FOOD_REVIEW_READY,
                dedupe_key=f"food-review:{run.id}:admin:{admin.id}",
                payload={
                    "run_id": str(run.id),
                    "user_id": str(admin.id),
                    "telegram_user_id": admin.telegram_user_id,
                },
            )

    @staticmethod
    def _validate_candidate_scope(proposal: dict, candidates: list[dict]) -> None:
        referenced = set(proposal["source_food_ids"])
        if proposal.get("suggested_target_id"):
            referenced.add(proposal["suggested_target_id"])
        if not referenced:
            raise ValueError("Food review proposal contains no food IDs")
        candidate_sets = [
            {str(food["id"]) for food in group["foods"]} for group in candidates
        ]
        supplied_ids = set().union(*candidate_sets) if candidate_sets else set()
        if not referenced <= supplied_ids:
            raise ValueError("Gemini food review referenced an unknown food ID")
        matching_groups = [
            group
            for group, candidate_ids in zip(candidates, candidate_sets, strict=True)
            if referenced <= candidate_ids
        ]
        if not matching_groups:
            raise UnrelatedCandidateGroupsError(
                "Gemini combined foods from unrelated candidate groups"
            )
        kind = proposal["kind"]
        target_id = proposal.get("suggested_target_id")
        source_ids = set(proposal["source_food_ids"])
        if kind in {"exact_duplicate_merge", "semantic_duplicate_merge"}:
            if not target_id or not (source_ids - {target_id}):
                raise ValueError("Gemini merge proposal requires a target and duplicate source")
        elif kind == "archive_candidate" and (
            len(source_ids) != 1 or target_id is not None
        ):
            raise ValueError("Gemini archive proposal must identify one food and no target")
        elif kind == "archive_candidate" and not any(
            group["candidate_kind"] in DUPLICATE_CANDIDATE_KINDS
            and len(group["foods"]) > 1
            for group in matching_groups
        ):
            raise ValueError(
                "Gemini archive proposal requires duplicate or similarity evidence"
            )

    @staticmethod
    def _safe_food_payload(food: FoodItem) -> dict:
        return {
            "id": str(food.id),
            "name": food.canonical_name,
            "aliases": [
                {
                    "name": alias.alias,
                    "normalized": alias.normalized_alias,
                    "default": alias.is_default,
                    "ambiguous": alias.is_ambiguous,
                }
                for alias in food.aliases
            ],
            "category": food.category,
            "state": food.state.value,
            "source_type": food.source.value,
            "nutrition_per_100g": {
                "kcal": _decimal(food.kcal_per_100g),
                "protein": _decimal(food.protein_per_100g),
                "fat": _decimal(food.fat_per_100g),
                "carbs": _decimal(food.carbs_per_100g),
                "fiber": _decimal(food.fiber_per_100g),
                "sugar": _decimal(food.sugar_per_100g),
                "saturated_fat": _decimal(food.saturated_fat_per_100g),
                "salt": _decimal(food.salt_per_100g),
                "sodium_mg": _decimal(food.sodium_mg_per_100g),
            },
            "archived": food.is_archived,
        }

    @staticmethod
    def _nutrition_distance(left: FoodItem, right: FoodItem) -> float:
        pairs = [
            (left.kcal_per_100g, right.kcal_per_100g),
            (left.protein_per_100g, right.protein_per_100g),
            (left.fat_per_100g, right.fat_per_100g),
            (left.carbs_per_100g, right.carbs_per_100g),
        ]
        distances = []
        for left_value, right_value in pairs:
            maximum = max(abs(float(left_value)), abs(float(right_value)), 1.0)
            distances.append(abs(float(left_value) - float(right_value)) / maximum)
        return sum(distances) / len(distances)

    @staticmethod
    def _nutrition_warnings(food: FoodItem) -> list[str]:
        warnings = []
        protein = float(food.protein_per_100g)
        fat = float(food.fat_per_100g)
        carbs = float(food.carbs_per_100g)
        kcal = float(food.kcal_per_100g)
        if protein + fat + carbs > 105:
            warnings.append("macronutrients exceed 105 g per 100 g")
        if any(value > 100 for value in (protein, fat, carbs)):
            warnings.append("an individual macronutrient exceeds 100 g per 100 g")
        estimated_kcal = protein * 4 + carbs * 4 + fat * 9
        if max(kcal, estimated_kcal, 1) and abs(kcal - estimated_kcal) / max(
            kcal, estimated_kcal, 1
        ) > 0.35:
            warnings.append("energy differs materially from the macronutrient estimate")
        optional_values = {
            "fiber": food.fiber_per_100g,
            "sugar": food.sugar_per_100g,
            "saturated fat": food.saturated_fat_per_100g,
            "salt": food.salt_per_100g,
            "sodium": food.sodium_mg_per_100g,
        }
        for label, value in optional_values.items():
            if value is not None and value < 0:
                warnings.append(f"{label} is negative")
        if food.sugar_per_100g is not None and float(food.sugar_per_100g) > carbs:
            warnings.append("sugar exceeds total carbohydrate")
        if (
            food.saturated_fat_per_100g is not None
            and float(food.saturated_fat_per_100g) > fat
        ):
            warnings.append("saturated fat exceeds total fat")
        if food.salt_per_100g is not None and food.sodium_mg_per_100g is not None:
            sodium_from_salt = float(food.salt_per_100g) * 400
            stated_sodium = float(food.sodium_mg_per_100g)
            if abs(sodium_from_salt - stated_sodium) / max(
                sodium_from_salt, stated_sodium, 1
            ) > 0.35:
                warnings.append("salt and sodium values are materially inconsistent")
        return warnings

    @staticmethod
    def _event(
        session: AsyncSession,
        entity_type: str,
        entity_id: uuid.UUID,
        previous_status: str | None,
        new_status: str,
        *,
        actor_id: uuid.UUID | None = None,
        message: str | None = None,
    ) -> None:
        session.add(
            FoodReviewStatusEvent(
                entity_type=entity_type,
                entity_id=entity_id,
                previous_status=previous_status,
                new_status=new_status,
                actor_id=actor_id,
                message=message,
            )
        )

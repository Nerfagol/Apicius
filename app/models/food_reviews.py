from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.types import enum_column


class FoodReviewRunStatus(StrEnum):
    SCHEDULED = "scheduled"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SUPERSEDED = "superseded"


class FoodReviewProposalKind(StrEnum):
    EXACT_DUPLICATE_MERGE = "exact_duplicate_merge"
    SEMANTIC_DUPLICATE_MERGE = "semantic_duplicate_merge"
    ARCHIVE_CANDIDATE = "archive_candidate"
    ALIAS_CONFLICT = "alias_conflict"
    METADATA_REVIEW = "metadata_review"
    NUTRITION_REVIEW = "nutrition_review"
    NO_ACTION = "no_action"


class FoodReviewProposalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class FoodReviewMessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class FoodMergeAudit(Base):
    __tablename__ = "food_merge_audits"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_food_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, index=True
    )
    target_food_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("food_items.id", ondelete="SET NULL"), index=True
    )
    source_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    performed_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    review_proposal_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FoodReviewRun(Base):
    __tablename__ = "food_review_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    period_key: Mapped[str] = mapped_column(String(7), nullable=False, unique=True, index=True)
    status: Mapped[FoodReviewRunStatus] = mapped_column(
        enum_column(FoodReviewRunStatus), nullable=False
    )
    model: Mapped[str | None] = mapped_column(String)
    candidate_count: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    proposal_count: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    deterministic_payload: Mapped[dict | None] = mapped_column(JSON)
    error_message: Mapped[str | None] = mapped_column(String)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class FoodReviewProposal(Base):
    __tablename__ = "food_review_proposals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("food_review_runs.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[FoodReviewProposalKind] = mapped_column(
        enum_column(FoodReviewProposalKind), nullable=False
    )
    status: Mapped[FoodReviewProposalStatus] = mapped_column(
        enum_column(FoodReviewProposalStatus), nullable=False
    )
    revision: Mapped[int] = mapped_column(nullable=False, default=1, server_default="1")
    source_food_ids: Mapped[list] = mapped_column(JSON, nullable=False)
    suggested_target_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("food_items.id", ondelete="SET NULL"), index=True
    )
    confidence: Mapped[float] = mapped_column(nullable=False, default=0)
    reasoning: Mapped[str] = mapped_column(String, nullable=False)
    evidence: Mapped[dict] = mapped_column(JSON, nullable=False)
    warnings: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    ai_payload: Mapped[dict | None] = mapped_column(JSON)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class FoodReviewConversation(Base):
    __tablename__ = "food_review_conversations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    proposal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("food_review_proposals.id", ondelete="CASCADE"), index=True
    )
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class FoodReviewMessage(Base):
    __tablename__ = "food_review_messages"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("food_review_conversations.id", ondelete="CASCADE"),
        index=True,
    )
    role: Mapped[FoodReviewMessageRole] = mapped_column(
        enum_column(FoodReviewMessageRole), nullable=False
    )
    content: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FoodReviewStatusEvent(Base):
    __tablename__ = "food_review_status_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    previous_status: Mapped[str | None] = mapped_column(String(32))
    new_status: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    message: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

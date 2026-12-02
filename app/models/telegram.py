from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Index, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.types import enum_column


class TelegramRecipeSessionState(StrEnum):
    NEEDS_TITLE = "needs_title"
    NEEDS_FINAL_WEIGHT = "needs_final_weight"
    NEEDS_CLARIFICATION = "needs_clarification"
    NEEDS_FOOD_MATCH = "needs_food_match"
    NEEDS_ALIAS_DECISION = "needs_alias_decision"
    NEEDS_LABEL_PHOTO = "needs_label_photo"
    NEEDS_LABEL_REVIEW = "needs_label_review"
    UNRESOLVED = "unresolved"
    DRAFT_READY = "draft_ready"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    ERROR = "error"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"


class TelegramRecipeSession(Base):
    __tablename__ = "telegram_recipe_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    state: Mapped[TelegramRecipeSessionState] = mapped_column(
        enum_column(TelegramRecipeSessionState), nullable=False
    )
    raw_text: Mapped[str | None] = mapped_column(String)
    parsed_json: Mapped[dict | None] = mapped_column(JSON)
    resolved_food_item_ids: Mapped[dict | None] = mapped_column(JSON)
    pending_data: Mapped[dict | None] = mapped_column(JSON)
    draft_recipe_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("recipe_versions.id", ondelete="SET NULL")
    )
    cancellation_reason: Mapped[str | None] = mapped_column(String)
    error_message: Mapped[str | None] = mapped_column(String)
    active_message_id: Mapped[int | None] = mapped_column(BigInteger)
    message_revision: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


_TERMINAL_STATE_SQL = "state NOT IN ('confirmed', 'cancelled', 'error', 'superseded', 'expired')"
Index(
    "uq_telegram_recipe_sessions_active_user",
    TelegramRecipeSession.telegram_user_id,
    unique=True,
    postgresql_where=text(_TERMINAL_STATE_SQL),
    sqlite_where=text(_TERMINAL_STATE_SQL),
)


class TelegramJobStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class TelegramOutboxEventType(StrEnum):
    SESSION_MESSAGE_SYNC = "session_message_sync"
    CHANNEL_VERSION_PUBLISH = "channel_version_publish"
    FOOD_REVIEW_READY = "food_review_ready"


class TelegramUpdateInbox(Base):
    __tablename__ = "telegram_update_inbox"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    update_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True, index=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[TelegramJobStatus] = mapped_column(
        enum_column(TelegramJobStatus), nullable=False, default=TelegramJobStatus.PENDING
    )
    attempts: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class TelegramOutbox(Base):
    __tablename__ = "telegram_outbox"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_type: Mapped[TelegramOutboxEventType] = mapped_column(
        enum_column(TelegramOutboxEventType), nullable=False
    )
    dedupe_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[TelegramJobStatus] = mapped_column(
        enum_column(TelegramJobStatus), nullable=False, default=TelegramJobStatus.PENDING
    )
    attempts: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

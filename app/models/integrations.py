from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.types import enum_column


class LabelPhotoStatus(StrEnum):
    UPLOADED = "uploaded"
    EXTRACTED = "extracted"
    NEEDS_REVIEW = "needs_review"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class FatSecretExportStatus(StrEnum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


class FatSecretDiaryEntryStatus(StrEnum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"


class LabelPhoto(Base):
    __tablename__ = "label_photos"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id")
    )
    telegram_file_id: Mapped[str | None] = mapped_column(String)
    local_path: Mapped[str | None] = mapped_column(String)
    extracted_json: Mapped[dict | None] = mapped_column(JSON)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    linked_food_item_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("food_items.id")
    )
    status: Mapped[LabelPhotoStatus] = mapped_column(enum_column(LabelPhotoStatus), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FatSecretExport(Base):
    __tablename__ = "fatsecret_exports"
    __table_args__ = (
        UniqueConstraint(
            "recipe_version_id",
            "content_revision",
            name="uq_fatsecret_recipe_version_revision",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    recipe_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("recipe_versions.id", ondelete="CASCADE"), nullable=False
    )
    content_revision: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id")
    )
    status: Mapped[FatSecretExportStatus] = mapped_column(
        enum_column(FatSecretExportStatus), nullable=False
    )
    fatsecret_food_id: Mapped[str | None] = mapped_column(String)
    request_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    response_payload: Mapped[dict | None] = mapped_column(JSON)
    error_message: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class FatSecretUserFoodExport(Base):
    __tablename__ = "fatsecret_user_food_exports"
    __table_args__ = (
        UniqueConstraint(
            "recipe_version_id",
            "telegram_user_id",
            "content_revision",
            name="uq_fatsecret_user_food_recipe_user_revision",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    recipe_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("recipe_versions.id", ondelete="CASCADE"), nullable=False
    )
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    content_revision: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    status: Mapped[FatSecretExportStatus] = mapped_column(
        enum_column(FatSecretExportStatus), nullable=False
    )
    fatsecret_food_id: Mapped[str | None] = mapped_column(String)
    serving_id: Mapped[str | None] = mapped_column(String)
    food_name: Mapped[str | None] = mapped_column(String)
    request_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    response_payload: Mapped[dict | None] = mapped_column(JSON)
    error_message: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class FatSecretDiaryEntry(Base):
    __tablename__ = "fatsecret_diary_entries"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    recipe_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("recipe_versions.id", ondelete="CASCADE"), nullable=False
    )
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    fatsecret_food_id: Mapped[str | None] = mapped_column(String)
    serving_id: Mapped[str | None] = mapped_column(String)
    fatsecret_food_entry_id: Mapped[str | None] = mapped_column(String)
    meal: Mapped[str] = mapped_column(String, nullable=False)
    date_int: Mapped[int] = mapped_column(nullable=False)
    amount_g: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    status: Mapped[FatSecretDiaryEntryStatus] = mapped_column(
        enum_column(FatSecretDiaryEntryStatus), nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class TelegramChannelPost(Base):
    __tablename__ = "telegram_channel_posts"
    __table_args__ = (
        UniqueConstraint("recipe_version_id", "channel_id", name="uq_telegram_post_recipe_channel"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    recipe_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("recipe_versions.id", ondelete="CASCADE"), nullable=False
    )
    channel_id: Mapped[str] = mapped_column(String, nullable=False)
    message_id: Mapped[str] = mapped_column(String, nullable=False)
    synced_content_revision: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default="0"
    )
    posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    payload: Mapped[dict | None] = mapped_column(JSON)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

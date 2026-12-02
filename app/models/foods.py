from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.types import enum_column

DEFAULT_FOOD_CATEGORY = "Other"
DEFAULT_FOOD_EMOJI = "🍽️"

def _normalized_alias_default(context) -> str:
    value = context.get_current_parameters().get("alias") or ""
    return " ".join(value.casefold().strip().split())


FOOD_CATEGORY_OPTIONS = [
    "Meat & Poultry",
    "Fish & Seafood",
    "Vegetables",
    "Fruit",
    "Grains & Starches",
    "Dairy & Eggs",
    "Fats & Oils",
    "Nuts & Seeds",
    "Snacks & Sweets",
    "Prepared Simple Foods",
    "Seasonings & Condiments",
    DEFAULT_FOOD_CATEGORY,
]


class FoodState(StrEnum):
    RAW = "raw"
    COOKED = "cooked"
    PACKAGED = "packaged"
    GENERIC = "generic"
    CUSTOM = "custom"
    UNKNOWN = "unknown"


class FoodSource(StrEnum):
    MANUAL = "manual"
    LABEL_PHOTO = "label_photo"
    OPEN_FOOD_FACTS = "open_food_facts"
    USDA = "usda"
    FATSECRET = "fatsecret"
    SEED = "seed"
    USER_CUSTOM = "user_custom"


class FoodItem(Base):
    __tablename__ = "food_items"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    canonical_name: Mapped[str] = mapped_column(String, nullable=False, index=True)
    language: Mapped[str | None] = mapped_column(String)
    category: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_FOOD_CATEGORY,
        server_default=DEFAULT_FOOD_CATEGORY,
        index=True,
    )
    emoji: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_FOOD_EMOJI,
        server_default=DEFAULT_FOOD_EMOJI,
    )
    state: Mapped[FoodState] = mapped_column(enum_column(FoodState), nullable=False)
    kcal_per_100g: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)
    protein_per_100g: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)
    fat_per_100g: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)
    carbs_per_100g: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)
    fiber_per_100g: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    sugar_per_100g: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    saturated_fat_per_100g: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    salt_per_100g: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    sodium_mg_per_100g: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    source: Mapped[FoodSource] = mapped_column(enum_column(FoodSource), nullable=False)
    source_reference: Mapped[str | None] = mapped_column(String)
    fatsecret_food_id: Mapped[str | None] = mapped_column(String)
    fatsecret_serving_id: Mapped[str | None] = mapped_column(String)
    confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3), nullable=False, default=Decimal("1.000")
    )
    is_ambiguous: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_archived: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", index=True
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    notes: Mapped[str | None] = mapped_column(String)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    superseded_by_food_item_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("food_items.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
        index=True,
    )

    aliases: Mapped[list[FoodAlias]] = relationship(
        back_populates="food_item", cascade="all, delete-orphan"
    )


class FoodAlias(Base):
    __tablename__ = "food_aliases"
    __table_args__ = (
        UniqueConstraint("food_item_id", "alias", name="uq_food_alias_item_alias"),
        Index("idx_food_aliases_alias", "alias"),
        Index(
            "uq_food_alias_default_normalized",
            "normalized_alias",
            unique=True,
            postgresql_where=text("is_default = true"),
            sqlite_where=text("is_default = 1"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    food_item_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("food_items.id", ondelete="CASCADE"), nullable=False
    )
    alias: Mapped[str] = mapped_column(String, nullable=False)
    normalized_alias: Mapped[str] = mapped_column(
        String, nullable=False, index=True, default=_normalized_alias_default
    )
    language: Mapped[str | None] = mapped_column(String)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_ambiguous: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    food_item: Mapped[FoodItem] = relationship(back_populates="aliases")

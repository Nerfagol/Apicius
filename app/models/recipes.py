from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Table,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.types import enum_column

if TYPE_CHECKING:
    from app.models.foods import FoodItem


DEFAULT_RECIPE_CATEGORY = "Other"

RECIPE_CATEGORY_OPTIONS = [
    "Meat dishes",
    "Fish & seafood dishes",
    "Soups",
    "Salads",
    "Sides",
    "Pasta & grains",
    "Baking",
    "Sweets & desserts",
    "Snacks",
    "Sauces & condiments",
    "Drinks",
    DEFAULT_RECIPE_CATEGORY,
]

RECIPE_PLANNING_LABEL_OPTIONS = [
    "Breakfast",
    "Lunch",
    "Dinner",
    "Snack",
    "Quick",
    "Batch cook",
    "Freezer-friendly",
]

recipe_family_tags = Table(
    "recipe_family_tags",
    Base.metadata,
    Column(
        "recipe_family_id",
        Uuid(as_uuid=True),
        ForeignKey("recipe_families.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "recipe_tag_id",
        Uuid(as_uuid=True),
        ForeignKey("recipe_tags.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class RecipeVersionStatus(StrEnum):
    DRAFT = "draft"
    NEEDS_CLARIFICATION = "needs_clarification"
    CONFIRMED = "confirmed"
    POSTED = "posted"
    FATSECRET_CREATED = "fatsecret_created"
    ARCHIVED = "archived"


class RecipeCoverSource(StrEnum):
    UPLOAD = "upload"
    GEMINI = "gemini"


class RecipeFamily(Base):
    __tablename__ = "recipe_families"
    __table_args__ = (
        CheckConstraint(
            "cover_image_source IS NULL OR cover_image_source IN ('upload', 'gemini')",
            name="ck_recipe_families_cover_image_source",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String, nullable=False)
    category: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default=DEFAULT_RECIPE_CATEGORY,
        server_default=DEFAULT_RECIPE_CATEGORY,
        index=True,
    )
    description: Mapped[str | None] = mapped_column(String)
    cover_image_path: Mapped[str | None] = mapped_column(String(255))
    cover_image_source: Mapped[str | None] = mapped_column(String(16))
    cover_image_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id"))
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    versions: Mapped[list[RecipeVersion]] = relationship(
        back_populates="family",
        cascade="all, delete-orphan",
        order_by="RecipeVersion.version_number",
    )
    tags: Mapped[list[RecipeTag]] = relationship(
        secondary=recipe_family_tags,
        back_populates="families",
        order_by="RecipeTag.normalized_name",
    )
    planning_labels: Mapped[list[RecipeFamilyPlanningLabel]] = relationship(
        back_populates="family",
        cascade="all, delete-orphan",
    )

    @property
    def tag_names(self) -> list[str]:
        return [tag.name for tag in self.tags]

    @property
    def planning_label_names(self) -> list[str]:
        selected = {item.label for item in self.planning_labels}
        return [label for label in RECIPE_PLANNING_LABEL_OPTIONS if label in selected]


class RecipeTag(Base):
    __tablename__ = "recipe_tags"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(32), nullable=False)
    normalized_name: Mapped[str] = mapped_column(
        String(32), nullable=False, unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    families: Mapped[list[RecipeFamily]] = relationship(
        secondary=recipe_family_tags,
        back_populates="tags",
    )


class RecipeFamilyPlanningLabel(Base):
    __tablename__ = "recipe_family_planning_labels"
    __table_args__ = (
        UniqueConstraint(
            "recipe_family_id",
            "label",
            name="uq_recipe_family_planning_label",
        ),
    )

    recipe_family_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("recipe_families.id", ondelete="CASCADE"),
        primary_key=True,
    )
    label: Mapped[str] = mapped_column(String(32), primary_key=True)

    family: Mapped[RecipeFamily] = relationship(back_populates="planning_labels")


class RecipeVersion(Base):
    __tablename__ = "recipe_versions"
    __table_args__ = (
        UniqueConstraint("recipe_family_id", "version_number", name="uq_recipe_family_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    recipe_family_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("recipe_families.id", ondelete="CASCADE"), nullable=False
    )
    version_number: Mapped[int] = mapped_column(nullable=False)
    content_revision: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    parent_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("recipe_versions.id")
    )
    title: Mapped[str] = mapped_column(String, nullable=False)
    final_weight_g: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    comment: Mapped[str | None] = mapped_column(String)
    total_kcal: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    total_protein_g: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    total_fat_g: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    total_carbs_g: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    total_fiber_g: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    kcal_per_100g: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    protein_per_100g: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    fat_per_100g: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    carbs_per_100g: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    fiber_per_100g: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    status: Mapped[RecipeVersionStatus] = mapped_column(
        enum_column(RecipeVersionStatus), nullable=False
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    family: Mapped[RecipeFamily] = relationship(back_populates="versions")
    ingredients: Mapped[list[RecipeIngredient]] = relationship(
        back_populates="recipe_version",
        cascade="all, delete-orphan",
        order_by="RecipeIngredient.sort_order",
    )


class RecipeIngredient(Base):
    __tablename__ = "recipe_ingredients"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    recipe_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("recipe_versions.id", ondelete="CASCADE"), nullable=False
    )
    food_item_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("food_items.id")
    )
    raw_text: Mapped[str] = mapped_column(String, nullable=False)
    resolved_name: Mapped[str | None] = mapped_column(String)
    mass_g: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    kcal_contribution: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    protein_contribution_g: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    fat_contribution_g: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    carbs_contribution_g: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    fiber_contribution_g: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    include_in_calculation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    needs_clarification: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    clarification_reason: Mapped[str | None] = mapped_column(String)
    sort_order: Mapped[int] = mapped_column(nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    recipe_version: Mapped[RecipeVersion] = relationship(back_populates="ingredients")
    food_item: Mapped[FoodItem | None] = relationship("FoodItem")

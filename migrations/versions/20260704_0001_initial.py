from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260704_0001"
down_revision = None
branch_labels = None
depends_on = None


def role_enum() -> sa.Enum:
    return sa.Enum("admin", "member", "readonly", name="userrole", native_enum=False)


def food_state_enum() -> sa.Enum:
    return sa.Enum(
        "raw",
        "cooked",
        "packaged",
        "generic",
        "custom",
        "unknown",
        name="foodstate",
        native_enum=False,
    )


def food_source_enum() -> sa.Enum:
    return sa.Enum(
        "manual",
        "label_photo",
        "fatsecret",
        "seed",
        "user_custom",
        name="foodsource",
        native_enum=False,
    )


def recipe_status_enum() -> sa.Enum:
    return sa.Enum(
        "draft",
        "needs_clarification",
        "confirmed",
        "posted",
        "fatsecret_created",
        "archived",
        name="recipeversionstatus",
        native_enum=False,
    )


def label_status_enum() -> sa.Enum:
    return sa.Enum(
        "uploaded",
        "extracted",
        "needs_review",
        "accepted",
        "rejected",
        name="labelphotostatus",
        native_enum=False,
    )


def export_status_enum() -> sa.Enum:
    return sa.Enum(
        "pending", "success", "failed", "skipped", name="fatsecretexportstatus", native_enum=False
    )


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("telegram_user_id", sa.BigInteger(), unique=True),
        sa.Column("username", sa.String()),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("role", role_enum(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "web_login_codes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("username", sa.String()),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("code_hash", sa.String(length=128), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_web_login_codes_telegram_user_id", "web_login_codes", ["telegram_user_id"])
    op.create_index("ix_web_login_codes_code_hash", "web_login_codes", ["code_hash"])

    op.create_table(
        "food_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("canonical_name", sa.String(), nullable=False),
        sa.Column("language", sa.String()),
        sa.Column("state", food_state_enum(), nullable=False),
        sa.Column("kcal_per_100g", sa.Numeric(10, 4), nullable=False),
        sa.Column("protein_per_100g", sa.Numeric(10, 4), nullable=False),
        sa.Column("fat_per_100g", sa.Numeric(10, 4), nullable=False),
        sa.Column("carbs_per_100g", sa.Numeric(10, 4), nullable=False),
        sa.Column("fiber_per_100g", sa.Numeric(10, 4)),
        sa.Column("sugar_per_100g", sa.Numeric(10, 4)),
        sa.Column("saturated_fat_per_100g", sa.Numeric(10, 4)),
        sa.Column("salt_per_100g", sa.Numeric(10, 4)),
        sa.Column("sodium_mg_per_100g", sa.Numeric(10, 4)),
        sa.Column("source", food_source_enum(), nullable=False),
        sa.Column("source_reference", sa.String()),
        sa.Column("fatsecret_food_id", sa.String()),
        sa.Column("fatsecret_serving_id", sa.String()),
        sa.Column("confidence", sa.Numeric(4, 3), nullable=False),
        sa.Column("is_ambiguous", sa.Boolean(), nullable=False),
        sa.Column("notes", sa.String()),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_food_items_canonical_name", "food_items", ["canonical_name"])

    op.create_table(
        "food_aliases",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "food_item_id",
            sa.Uuid(),
            sa.ForeignKey("food_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("alias", sa.String(), nullable=False),
        sa.Column("language", sa.String()),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("food_item_id", "alias", name="uq_food_alias_item_alias"),
    )
    op.create_index("idx_food_aliases_alias", "food_aliases", ["alias"])

    op.create_table(
        "recipe_families",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.String()),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("is_archived", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "recipe_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "recipe_family_id",
            sa.Uuid(),
            sa.ForeignKey("recipe_families.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("parent_version_id", sa.Uuid(), sa.ForeignKey("recipe_versions.id")),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("final_weight_g", sa.Numeric(10, 2), nullable=False),
        sa.Column("comment", sa.String()),
        sa.Column("total_kcal", sa.Numeric(12, 4), nullable=False),
        sa.Column("total_protein_g", sa.Numeric(12, 4), nullable=False),
        sa.Column("total_fat_g", sa.Numeric(12, 4), nullable=False),
        sa.Column("total_carbs_g", sa.Numeric(12, 4), nullable=False),
        sa.Column("total_fiber_g", sa.Numeric(12, 4)),
        sa.Column("kcal_per_100g", sa.Numeric(12, 4), nullable=False),
        sa.Column("protein_per_100g", sa.Numeric(12, 4), nullable=False),
        sa.Column("fat_per_100g", sa.Numeric(12, 4), nullable=False),
        sa.Column("carbs_per_100g", sa.Numeric(12, 4), nullable=False),
        sa.Column("fiber_per_100g", sa.Numeric(12, 4)),
        sa.Column("status", recipe_status_enum(), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("recipe_family_id", "version_number", name="uq_recipe_family_version"),
    )

    op.create_table(
        "recipe_ingredients",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "recipe_version_id",
            sa.Uuid(),
            sa.ForeignKey("recipe_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("food_item_id", sa.Uuid(), sa.ForeignKey("food_items.id")),
        sa.Column("raw_text", sa.String(), nullable=False),
        sa.Column("resolved_name", sa.String()),
        sa.Column("mass_g", sa.Numeric(10, 2), nullable=False),
        sa.Column("kcal_contribution", sa.Numeric(12, 4)),
        sa.Column("protein_contribution_g", sa.Numeric(12, 4)),
        sa.Column("fat_contribution_g", sa.Numeric(12, 4)),
        sa.Column("carbs_contribution_g", sa.Numeric(12, 4)),
        sa.Column("fiber_contribution_g", sa.Numeric(12, 4)),
        sa.Column("include_in_calculation", sa.Boolean(), nullable=False),
        sa.Column("needs_clarification", sa.Boolean(), nullable=False),
        sa.Column("clarification_reason", sa.String()),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "label_photos",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("uploaded_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("telegram_file_id", sa.String()),
        sa.Column("local_path", sa.String()),
        sa.Column("extracted_json", sa.JSON()),
        sa.Column("confidence", sa.Numeric(4, 3)),
        sa.Column("linked_food_item_id", sa.Uuid(), sa.ForeignKey("food_items.id")),
        sa.Column("status", label_status_enum(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "fatsecret_exports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "recipe_version_id",
            sa.Uuid(),
            sa.ForeignKey("recipe_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("requested_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("status", export_status_enum(), nullable=False),
        sa.Column("fatsecret_food_id", sa.String()),
        sa.Column("request_payload", sa.JSON(), nullable=False),
        sa.Column("response_payload", sa.JSON()),
        sa.Column("error_message", sa.String()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("recipe_version_id", name="uq_fatsecret_recipe_version"),
    )

    op.create_table(
        "telegram_channel_posts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "recipe_version_id",
            sa.Uuid(),
            sa.ForeignKey("recipe_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("channel_id", sa.String(), nullable=False),
        sa.Column("message_id", sa.String(), nullable=False),
        sa.Column(
            "posted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("payload", sa.JSON()),
        sa.UniqueConstraint(
            "recipe_version_id", "channel_id", name="uq_telegram_post_recipe_channel"
        ),
    )

    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("app_settings")
    op.drop_table("telegram_channel_posts")
    op.drop_table("fatsecret_exports")
    op.drop_table("label_photos")
    op.drop_table("recipe_ingredients")
    op.drop_table("recipe_versions")
    op.drop_table("recipe_families")
    op.drop_index("idx_food_aliases_alias", table_name="food_aliases")
    op.drop_table("food_aliases")
    op.drop_index("ix_food_items_canonical_name", table_name="food_items")
    op.drop_table("food_items")
    op.drop_index("ix_web_login_codes_code_hash", table_name="web_login_codes")
    op.drop_index("ix_web_login_codes_telegram_user_id", table_name="web_login_codes")
    op.drop_table("web_login_codes")
    op.drop_table("users")

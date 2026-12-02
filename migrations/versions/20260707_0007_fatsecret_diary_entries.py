from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260707_0007"
down_revision = "20260705_0006"
branch_labels = None
depends_on = None


def export_status_enum() -> sa.Enum:
    return sa.Enum(
        "pending", "success", "failed", "skipped", name="fatsecretexportstatus", native_enum=False
    )


def diary_status_enum() -> sa.Enum:
    return sa.Enum(
        "pending",
        "success",
        "failed",
        name="fatsecretdiaryentrystatus",
        native_enum=False,
    )


def upgrade() -> None:
    op.create_table(
        "fatsecret_user_food_exports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "recipe_version_id",
            sa.Uuid(),
            sa.ForeignKey("recipe_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("status", export_status_enum(), nullable=False),
        sa.Column("fatsecret_food_id", sa.String()),
        sa.Column("serving_id", sa.String()),
        sa.Column("food_name", sa.String()),
        sa.Column("request_payload", sa.JSON(), nullable=False),
        sa.Column("response_payload", sa.JSON()),
        sa.Column("error_message", sa.String()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "recipe_version_id",
            "telegram_user_id",
            name="uq_fatsecret_user_food_recipe_user",
        ),
    )
    op.create_index(
        "ix_fatsecret_user_food_exports_telegram_user_id",
        "fatsecret_user_food_exports",
        ["telegram_user_id"],
    )

    op.create_table(
        "fatsecret_diary_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "recipe_version_id",
            sa.Uuid(),
            sa.ForeignKey("recipe_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("fatsecret_food_id", sa.String()),
        sa.Column("serving_id", sa.String()),
        sa.Column("fatsecret_food_entry_id", sa.String()),
        sa.Column("meal", sa.String(), nullable=False),
        sa.Column("date_int", sa.Integer(), nullable=False),
        sa.Column("amount_g", sa.Numeric(10, 2), nullable=False),
        sa.Column("status", diary_status_enum(), nullable=False),
        sa.Column("error_message", sa.String()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_fatsecret_diary_entries_telegram_user_id",
        "fatsecret_diary_entries",
        ["telegram_user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_fatsecret_diary_entries_telegram_user_id",
        table_name="fatsecret_diary_entries",
    )
    op.drop_table("fatsecret_diary_entries")
    op.drop_index(
        "ix_fatsecret_user_food_exports_telegram_user_id",
        table_name="fatsecret_user_food_exports",
    )
    op.drop_table("fatsecret_user_food_exports")

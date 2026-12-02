from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260704_0002"
down_revision = "20260704_0001"
branch_labels = None
depends_on = None


def session_state_enum() -> sa.Enum:
    return sa.Enum(
        "needs_title",
        "needs_final_weight",
        "needs_clarification",
        "unresolved",
        "draft_ready",
        "confirmed",
        "cancelled",
        "error",
        name="telegramrecipesessionstate",
        native_enum=False,
    )


def upgrade() -> None:
    op.create_table(
        "telegram_recipe_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("state", session_state_enum(), nullable=False),
        sa.Column("raw_text", sa.String()),
        sa.Column("parsed_json", sa.JSON()),
        sa.Column("resolved_food_item_ids", sa.JSON()),
        sa.Column(
            "draft_recipe_version_id",
            sa.Uuid(),
            sa.ForeignKey("recipe_versions.id", ondelete="SET NULL"),
        ),
        sa.Column("cancellation_reason", sa.String()),
        sa.Column("error_message", sa.String()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_telegram_recipe_sessions_telegram_user_id",
        "telegram_recipe_sessions",
        ["telegram_user_id"],
    )
    op.create_index("ix_telegram_recipe_sessions_chat_id", "telegram_recipe_sessions", ["chat_id"])


def downgrade() -> None:
    op.drop_index("ix_telegram_recipe_sessions_chat_id", table_name="telegram_recipe_sessions")
    op.drop_index(
        "ix_telegram_recipe_sessions_telegram_user_id", table_name="telegram_recipe_sessions"
    )
    op.drop_table("telegram_recipe_sessions")

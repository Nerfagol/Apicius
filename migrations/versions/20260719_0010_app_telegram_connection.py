from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260719_0010"
down_revision = "20260712_0009"
branch_labels = None
depends_on = None


def _job_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("locked_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String()),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ]


def upgrade() -> None:
    op.add_column("web_login_codes", sa.Column("link_token_hash", sa.String(length=128)))
    op.add_column("web_login_codes", sa.Column("return_path", sa.String(length=2048)))
    op.create_index(
        "ix_web_login_codes_link_token_hash",
        "web_login_codes",
        ["link_token_hash"],
        unique=True,
    )

    op.create_table(
        "web_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("user_agent", sa.String(length=512)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_web_sessions_user_id", "web_sessions", ["user_id"])
    op.create_index("ix_web_sessions_token_hash", "web_sessions", ["token_hash"], unique=True)

    op.add_column("telegram_recipe_sessions", sa.Column("active_message_id", sa.BigInteger()))
    op.add_column(
        "telegram_recipe_sessions",
        sa.Column("message_revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.execute(
        sa.text(
            """
            UPDATE telegram_recipe_sessions
            SET state = 'superseded'
            WHERE id IN (
                SELECT id FROM (
                    SELECT id, row_number() OVER (
                        PARTITION BY telegram_user_id ORDER BY updated_at DESC, created_at DESC
                    ) AS position
                    FROM telegram_recipe_sessions
                    WHERE state NOT IN ('confirmed', 'cancelled', 'error')
                ) ranked WHERE position > 1
            )
            """
        )
    )
    op.create_index(
        "uq_telegram_recipe_sessions_active_user",
        "telegram_recipe_sessions",
        ["telegram_user_id"],
        unique=True,
        postgresql_where=sa.text(
            "state NOT IN ('confirmed', 'cancelled', 'error', 'superseded', 'expired')"
        ),
    )

    op.create_table(
        "telegram_update_inbox",
        *_job_columns(),
        sa.Column("update_id", sa.BigInteger(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    op.create_index(
        "ix_telegram_update_inbox_update_id",
        "telegram_update_inbox",
        ["update_id"],
        unique=True,
    )

    op.create_table(
        "telegram_outbox",
        *_job_columns(),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("dedupe_key", sa.String(length=255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    op.create_index("ix_telegram_outbox_dedupe_key", "telegram_outbox", ["dedupe_key"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_telegram_outbox_dedupe_key", table_name="telegram_outbox")
    op.drop_table("telegram_outbox")
    op.drop_index("ix_telegram_update_inbox_update_id", table_name="telegram_update_inbox")
    op.drop_table("telegram_update_inbox")
    op.drop_index("uq_telegram_recipe_sessions_active_user", table_name="telegram_recipe_sessions")
    op.execute(
        sa.text(
            "UPDATE telegram_recipe_sessions SET state = 'cancelled' "
            "WHERE state IN ('superseded', 'expired')"
        )
    )
    op.drop_column("telegram_recipe_sessions", "message_revision")
    op.drop_column("telegram_recipe_sessions", "active_message_id")
    op.drop_index("ix_web_sessions_token_hash", table_name="web_sessions")
    op.drop_index("ix_web_sessions_user_id", table_name="web_sessions")
    op.drop_table("web_sessions")
    op.drop_index("ix_web_login_codes_link_token_hash", table_name="web_login_codes")
    op.drop_column("web_login_codes", "return_path")
    op.drop_column("web_login_codes", "link_token_hash")

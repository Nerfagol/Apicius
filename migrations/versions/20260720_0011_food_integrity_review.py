from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260720_0011"
down_revision = "20260719_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "food_items",
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("food_items", sa.Column("archived_at", sa.DateTime(timezone=True)))
    op.add_column(
        "food_items",
        sa.Column("archived_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.create_index("ix_food_items_is_archived", "food_items", ["is_archived"])

    op.add_column("food_aliases", sa.Column("normalized_alias", sa.String()))
    op.add_column(
        "food_aliases",
        sa.Column("is_ambiguous", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute(
        sa.text(
            "UPDATE food_aliases SET normalized_alias = "
            "lower(regexp_replace(trim(alias), '\\s+', ' ', 'g'))"
        )
    )
    op.execute(
        sa.text(
            "UPDATE food_aliases SET is_default = false WHERE id IN ("
            "SELECT id FROM (SELECT id, row_number() OVER ("
            "PARTITION BY normalized_alias ORDER BY created_at, id) AS position "
            "FROM food_aliases WHERE is_default = true) ranked WHERE position > 1)"
        )
    )
    op.alter_column("food_aliases", "normalized_alias", nullable=False)
    op.create_index("ix_food_aliases_normalized_alias", "food_aliases", ["normalized_alias"])
    op.create_index(
        "uq_food_alias_default_normalized",
        "food_aliases",
        ["normalized_alias"],
        unique=True,
        postgresql_where=sa.text("is_default = true"),
    )

    op.create_table(
        "food_merge_audits",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_food_id", sa.Uuid(), nullable=False),
        sa.Column(
            "target_food_id", sa.Uuid(), sa.ForeignKey("food_items.id", ondelete="SET NULL")
        ),
        sa.Column("source_snapshot", sa.JSON(), nullable=False),
        sa.Column("performed_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("review_proposal_id", sa.Uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_food_merge_audits_source_food_id", "food_merge_audits", ["source_food_id"])
    op.create_index("ix_food_merge_audits_target_food_id", "food_merge_audits", ["target_food_id"])
    op.create_index(
        "ix_food_merge_audits_review_proposal_id",
        "food_merge_audits",
        ["review_proposal_id"],
    )

    op.create_table(
        "food_review_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("period_key", sa.String(length=7), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String()),
        sa.Column("candidate_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("proposal_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deterministic_payload", sa.JSON()),
        sa.Column("error_message", sa.String()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_food_review_runs_period_key", "food_review_runs", ["period_key"], unique=True
    )

    op.create_table(
        "food_review_proposals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "run_id",
            sa.Uuid(),
            sa.ForeignKey("food_review_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("source_food_ids", sa.JSON(), nullable=False),
        sa.Column(
            "suggested_target_id",
            sa.Uuid(),
            sa.ForeignKey("food_items.id", ondelete="SET NULL"),
        ),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
        sa.Column("reasoning", sa.String(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("ai_payload", sa.JSON()),
        sa.Column("reviewed_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("executed_at", sa.DateTime(timezone=True)),
        sa.Column("error_message", sa.String()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_food_review_proposals_run_id", "food_review_proposals", ["run_id"])
    op.create_index(
        "ix_food_review_proposals_suggested_target_id",
        "food_review_proposals",
        ["suggested_target_id"],
    )

    op.create_table(
        "food_review_conversations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "proposal_id",
            sa.Uuid(),
            sa.ForeignKey("food_review_proposals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_food_review_conversations_proposal_id",
        "food_review_conversations",
        ["proposal_id"],
    )
    op.create_index(
        "ix_food_review_conversations_telegram_user_id",
        "food_review_conversations",
        ["telegram_user_id"],
    )

    op.create_table(
        "food_review_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("food_review_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_food_review_messages_conversation_id",
        "food_review_messages",
        ["conversation_id"],
    )

    op.create_table(
        "food_review_status_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("entity_type", sa.String(length=16), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("previous_status", sa.String(length=32)),
        sa.Column("new_status", sa.String(length=32), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("message", sa.String()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_food_review_status_events_entity_id",
        "food_review_status_events",
        ["entity_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_food_review_status_events_entity_id", table_name="food_review_status_events"
    )
    op.drop_table("food_review_status_events")
    op.drop_index("ix_food_review_messages_conversation_id", table_name="food_review_messages")
    op.drop_table("food_review_messages")
    op.drop_index(
        "ix_food_review_conversations_telegram_user_id",
        table_name="food_review_conversations",
    )
    op.drop_index(
        "ix_food_review_conversations_proposal_id",
        table_name="food_review_conversations",
    )
    op.drop_table("food_review_conversations")
    op.drop_index(
        "ix_food_review_proposals_suggested_target_id", table_name="food_review_proposals"
    )
    op.drop_index("ix_food_review_proposals_run_id", table_name="food_review_proposals")
    op.drop_table("food_review_proposals")
    op.drop_index("ix_food_review_runs_period_key", table_name="food_review_runs")
    op.drop_table("food_review_runs")
    op.drop_index("ix_food_merge_audits_review_proposal_id", table_name="food_merge_audits")
    op.drop_index("ix_food_merge_audits_target_food_id", table_name="food_merge_audits")
    op.drop_index("ix_food_merge_audits_source_food_id", table_name="food_merge_audits")
    op.drop_table("food_merge_audits")
    op.drop_index("uq_food_alias_default_normalized", table_name="food_aliases")
    op.drop_index("ix_food_aliases_normalized_alias", table_name="food_aliases")
    op.drop_column("food_aliases", "is_ambiguous")
    op.drop_column("food_aliases", "normalized_alias")
    op.drop_index("ix_food_items_is_archived", table_name="food_items")
    op.drop_column("food_items", "archived_by")
    op.drop_column("food_items", "archived_at")
    op.drop_column("food_items", "is_archived")

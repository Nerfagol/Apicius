from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260725_0013"
down_revision = "20260725_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "recipe_tags",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=32), nullable=False),
        sa.Column("normalized_name", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_recipe_tags_normalized_name",
        "recipe_tags",
        ["normalized_name"],
        unique=True,
    )
    op.create_table(
        "recipe_family_tags",
        sa.Column("recipe_family_id", sa.Uuid(), nullable=False),
        sa.Column("recipe_tag_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["recipe_family_id"],
            ["recipe_families.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["recipe_tag_id"],
            ["recipe_tags.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("recipe_family_id", "recipe_tag_id"),
    )
    op.create_index(
        "ix_recipe_family_tags_tag_id",
        "recipe_family_tags",
        ["recipe_tag_id"],
    )
    op.create_table(
        "recipe_family_planning_labels",
        sa.Column("recipe_family_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["recipe_family_id"],
            ["recipe_families.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("recipe_family_id", "label"),
        sa.UniqueConstraint(
            "recipe_family_id",
            "label",
            name="uq_recipe_family_planning_label",
        ),
    )
    op.create_index(
        "ix_recipe_family_planning_labels_label",
        "recipe_family_planning_labels",
        ["label"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_recipe_family_planning_labels_label",
        table_name="recipe_family_planning_labels",
    )
    op.drop_table("recipe_family_planning_labels")
    op.drop_index("ix_recipe_family_tags_tag_id", table_name="recipe_family_tags")
    op.drop_table("recipe_family_tags")
    op.drop_index("ix_recipe_tags_normalized_name", table_name="recipe_tags")
    op.drop_table("recipe_tags")

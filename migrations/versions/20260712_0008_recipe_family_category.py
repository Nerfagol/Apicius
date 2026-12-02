from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260712_0008"
down_revision = "20260707_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "recipe_families",
        sa.Column("category", sa.String(), nullable=False, server_default="Other"),
    )
    op.create_index("ix_recipe_families_category", "recipe_families", ["category"])


def downgrade() -> None:
    op.drop_index("ix_recipe_families_category", table_name="recipe_families")
    op.drop_column("recipe_families", "category")

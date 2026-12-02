from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260705_0006"
down_revision = "20260705_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "food_items",
        sa.Column("category", sa.String(), nullable=False, server_default="Other"),
    )
    op.add_column(
        "food_items",
        sa.Column("emoji", sa.String(), nullable=False, server_default="🍽️"),
    )
    op.create_index("ix_food_items_category", "food_items", ["category"])


def downgrade() -> None:
    op.drop_index("ix_food_items_category", table_name="food_items")
    op.drop_column("food_items", "emoji")
    op.drop_column("food_items", "category")

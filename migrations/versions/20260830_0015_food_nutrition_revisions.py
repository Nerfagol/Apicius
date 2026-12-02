from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260830_0015"
down_revision = "20260803_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "food_items",
        sa.Column("superseded_by_food_item_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_food_items_superseded_by_food_item_id_food_items",
        "food_items",
        "food_items",
        ["superseded_by_food_item_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_food_items_superseded_by_food_item_id",
        "food_items",
        ["superseded_by_food_item_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_food_items_superseded_by_food_item_id", table_name="food_items")
    op.drop_constraint(
        "fk_food_items_superseded_by_food_item_id_food_items",
        "food_items",
        type_="foreignkey",
    )
    op.drop_column("food_items", "superseded_by_food_item_id")

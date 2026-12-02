from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260705_0005"
down_revision = "20260704_0004"
branch_labels = None
depends_on = None


OLD_FOOD_SOURCES = ("manual", "label_photo", "fatsecret", "seed", "user_custom")
NEW_FOOD_SOURCES = (
    "manual",
    "label_photo",
    "open_food_facts",
    "usda",
    "fatsecret",
    "seed",
    "user_custom",
)


def food_source_enum(values: tuple[str, ...]) -> sa.Enum:
    return sa.Enum(*values, name="foodsource", native_enum=False)


def upgrade() -> None:
    with op.batch_alter_table("food_items") as batch_op:
        batch_op.alter_column(
            "source",
            existing_type=food_source_enum(OLD_FOOD_SOURCES),
            type_=food_source_enum(NEW_FOOD_SOURCES),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("food_items") as batch_op:
        batch_op.alter_column(
            "source",
            existing_type=food_source_enum(NEW_FOOD_SOURCES),
            type_=food_source_enum(OLD_FOOD_SOURCES),
            existing_nullable=False,
        )

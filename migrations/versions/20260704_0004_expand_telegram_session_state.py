from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260704_0004"
down_revision = "20260704_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("telegram_recipe_sessions") as batch_op:
        batch_op.alter_column(
            "state",
            existing_type=sa.String(length=19),
            type_=sa.String(length=32),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("telegram_recipe_sessions") as batch_op:
        batch_op.alter_column(
            "state",
            existing_type=sa.String(length=32),
            type_=sa.String(length=20),
            existing_nullable=False,
        )

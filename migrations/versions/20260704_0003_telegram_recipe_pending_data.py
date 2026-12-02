from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260704_0003"
down_revision = "20260704_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("telegram_recipe_sessions", sa.Column("pending_data", sa.JSON()))


def downgrade() -> None:
    op.drop_column("telegram_recipe_sessions", "pending_data")

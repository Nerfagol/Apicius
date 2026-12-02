from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260803_0014"
down_revision = "20260725_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "recipe_families",
        sa.Column("cover_image_path", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "recipe_families",
        sa.Column("cover_image_source", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "recipe_families",
        sa.Column("cover_image_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_recipe_families_cover_image_source",
        "recipe_families",
        "cover_image_source IS NULL OR cover_image_source IN ('upload', 'gemini')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_recipe_families_cover_image_source",
        "recipe_families",
        type_="check",
    )
    op.drop_column("recipe_families", "cover_image_updated_at")
    op.drop_column("recipe_families", "cover_image_source")
    op.drop_column("recipe_families", "cover_image_path")

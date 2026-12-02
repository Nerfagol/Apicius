from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260712_0009"
down_revision = "20260712_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "recipe_versions",
        sa.Column("content_revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "telegram_channel_posts",
        sa.Column("synced_content_revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "fatsecret_exports",
        sa.Column("content_revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.drop_constraint("uq_fatsecret_recipe_version", "fatsecret_exports", type_="unique")
    op.create_unique_constraint(
        "uq_fatsecret_recipe_version_revision",
        "fatsecret_exports",
        ["recipe_version_id", "content_revision"],
    )
    op.add_column(
        "fatsecret_user_food_exports",
        sa.Column("content_revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.drop_constraint(
        "uq_fatsecret_user_food_recipe_user",
        "fatsecret_user_food_exports",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_fatsecret_user_food_recipe_user_revision",
        "fatsecret_user_food_exports",
        ["recipe_version_id", "telegram_user_id", "content_revision"],
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM fatsecret_user_food_exports WHERE content_revision <> 0"))
    op.execute(sa.text("DELETE FROM fatsecret_exports WHERE content_revision <> 0"))
    op.drop_constraint(
        "uq_fatsecret_user_food_recipe_user_revision",
        "fatsecret_user_food_exports",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_fatsecret_user_food_recipe_user",
        "fatsecret_user_food_exports",
        ["recipe_version_id", "telegram_user_id"],
    )
    op.drop_column("fatsecret_user_food_exports", "content_revision")
    op.drop_constraint(
        "uq_fatsecret_recipe_version_revision", "fatsecret_exports", type_="unique"
    )
    op.create_unique_constraint(
        "uq_fatsecret_recipe_version", "fatsecret_exports", ["recipe_version_id"]
    )
    op.drop_column("fatsecret_exports", "content_revision")
    op.drop_column("telegram_channel_posts", "synced_content_revision")
    op.drop_column("recipe_versions", "content_revision")

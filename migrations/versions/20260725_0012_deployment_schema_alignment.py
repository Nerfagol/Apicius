from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260725_0012"
down_revision = "20260720_0011"
branch_labels = None
depends_on = None

ENUM_COLUMN_LENGTHS = (
    ("fatsecret_diary_entries", "status", 7),
    ("fatsecret_exports", "status", 7),
    ("fatsecret_user_food_exports", "status", 7),
    ("food_items", "state", 8),
    ("food_items", "source", 15),
    ("label_photos", "status", 12),
    ("recipe_versions", "status", 19),
    ("users", "role", 8),
)


def upgrade() -> None:
    for table_name, column_name, existing_length in ENUM_COLUMN_LENGTHS:
        op.alter_column(
            table_name,
            column_name,
            existing_type=sa.String(length=existing_length),
            type_=sa.String(length=32),
            existing_nullable=False,
        )

    op.drop_constraint(
        "web_login_codes_code_hash_key",
        "web_login_codes",
        type_="unique",
    )
    op.drop_index("ix_web_login_codes_code_hash", table_name="web_login_codes")
    op.create_index(
        "ix_web_login_codes_code_hash",
        "web_login_codes",
        ["code_hash"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_web_login_codes_code_hash", table_name="web_login_codes")
    op.create_unique_constraint(
        "web_login_codes_code_hash_key",
        "web_login_codes",
        ["code_hash"],
    )
    op.create_index(
        "ix_web_login_codes_code_hash",
        "web_login_codes",
        ["code_hash"],
        unique=False,
    )

    for table_name, column_name, previous_length in reversed(ENUM_COLUMN_LENGTHS):
        op.alter_column(
            table_name,
            column_name,
            existing_type=sa.String(length=32),
            type_=sa.String(length=previous_length),
            existing_nullable=False,
        )

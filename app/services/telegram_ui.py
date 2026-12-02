from __future__ import annotations

import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aiogram.types import InlineKeyboardButton

DEFAULT_FOOD_EMOJI = "🍽️"

EMOJI_CONFIRM = "✅"
EMOJI_EDIT = "✏️"
EMOJI_SEARCH = "🔎"
EMOJI_EXTERNAL = "🌍"
EMOJI_PHOTO = "📷"
EMOJI_WEB = "🌐"
EMOJI_POST = "📣"
EMOJI_ALIAS = "🏷️"
EMOJI_NEXT = "➡️"
EMOJI_SKIP = "⏭️"
EMOJI_CANCEL = "❌"


def button_label(label: str, emoji: str) -> str:
    return f"{emoji} {label}"


def build_fatsecret_meal_rows(
    version_id: uuid.UUID,
) -> list[list[InlineKeyboardButton]]:
    """Build the shared direct-to-diary actions used on confirmed recipe cards."""
    from aiogram.types import InlineKeyboardButton
    return [
        [
            InlineKeyboardButton(
                text=button_label("Breakfast", "\U0001f373"),
                callback_data=f"fs:a:{version_id}:b",
            ),
            InlineKeyboardButton(
                text=button_label("Lunch", "\U0001f957"),
                callback_data=f"fs:a:{version_id}:l",
            ),
            InlineKeyboardButton(
                text=button_label("Dinner", DEFAULT_FOOD_EMOJI),
                callback_data=f"fs:a:{version_id}:d",
            ),
        ],
    ]


def food_button_label(label: str, emoji: str | None = None) -> str:
    return button_label(label, emoji or DEFAULT_FOOD_EMOJI)


TELEGRAM_BUTTON_TEXT_LIMIT = 64


def food_choice_button_label(
    name: str,
    *,
    emoji: str | None,
    kcal_per_100g: Decimal | None,
    protein_per_100g: Decimal | None,
) -> str:
    if kcal_per_100g is None or protein_per_100g is None:
        return food_button_label(name, emoji)[:TELEGRAM_BUTTON_TEXT_LIMIT]

    kcal = int(kcal_per_100g.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    protein = protein_per_100g.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    suffix = f" · {kcal} kcal · P {protein} g"
    emoji_prefix = f"{emoji or DEFAULT_FOOD_EMOJI} "
    name_budget = TELEGRAM_BUTTON_TEXT_LIMIT - len(emoji_prefix) - len(suffix)
    if name_budget < 1:
        name_budget = 1
    compact_name = name
    if len(compact_name) > name_budget:
        compact_name = f"{compact_name[: max(1, name_budget - 1)].rstrip()}…"
    return f"{emoji_prefix}{compact_name}{suffix}"

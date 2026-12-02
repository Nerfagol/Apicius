from __future__ import annotations

import math
from collections.abc import Callable
from decimal import Decimal

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.telegram_recipe_workflow import (
    VERSION_EDITOR_PAGE_SIZE,
    TelegramRecipeWorkflowResult,
    TelegramRecipeWorkflowStatus,
)
from app.services.telegram_ui import (
    EMOJI_CANCEL,
    EMOJI_CONFIRM,
    EMOJI_EDIT,
    EMOJI_WEB,
    button_label,
)
from app.services.telegram_workspace import (
    format_recipe_workspace,
    html_text,
    workspace_prompt,
)


def editor_page_count(ingredient_count: int) -> int:
    return max(1, math.ceil(ingredient_count / VERSION_EDITOR_PAGE_SIZE))


def editor_page(result: TelegramRecipeWorkflowResult) -> int:
    version = result.version
    ingredient_count = len(version.ingredients) if version is not None else 0
    page_count = editor_page_count(ingredient_count)
    requested = int((result.session.pending_data or {}).get("editor_page", 0))
    return min(max(requested, 0), page_count - 1)


def format_version_editor_text(result: TelegramRecipeWorkflowResult) -> str:
    version = result.version
    assert version is not None
    pending = result.session.pending_data or {}
    mode = pending.get("editor_mode", "menu")
    selected_index = pending.get("editor_ingredient_index")
    source_label = (
        f"Editing from v{result.source_version_number}"
        if result.source_version_number is not None
        else "Editing from a saved version"
    )

    if mode == "review":
        return (
            f"<b>Review {html_text(version.title)} · New v"
            f"{version.version_number}</b>\n{source_label}\n\n"
            f"{format_recipe_workspace(version, confirmed=False, detailed=True)}"
        )
    if mode in {"ingredient", "mass", "delete", "nutrition"} and selected_index is not None:
        ingredient = version.ingredients[int(selected_index)]
        name = ingredient.resolved_name or ingredient.raw_text
        mass = _decimal(ingredient.mass_g)
        if mode == "ingredient":
            body = f"{name} is currently {mass} g. Choose what to change."
            food = ingredient.food_item
            if food is not None:
                body += (
                    "\n\nNutrition per 100 g · "
                    f"{_decimal(food.kcal_per_100g)} kcal · "
                    f"P {_decimal(food.protein_per_100g)} g · "
                    f"F {_decimal(food.fat_per_100g)} g · "
                    f"C {_decimal(food.carbs_per_100g)} g"
                )
        elif mode == "nutrition":
            body = (
                f"Choose how to create a new nutrition revision for {name}. "
                "The current food remains attached to older recipe versions."
            )
        elif mode == "delete":
            body = (
                f"Delete {name} ({mass} g) from draft v{version.version_number}?"
            )
        else:
            body = (
                f"{name} is currently {mass} g. Send the new positive "
                "weight in grams, for example 450 g."
            )
        if result.message:
            body = f"{result.message}\n\n{body}"
        return workspace_prompt(
            f"{version.title} · Ingredient {int(selected_index) + 1}",
            body,
        )
    if mode == "add":
        return workspace_prompt(
            f"{version.title} · Add ingredient",
            (f"{result.message}\n\n" if result.message else "")
            + (
                "Send <name> <mass> in grams.\n"
                "Example: Томатная эссенция 345 г.\n\n"
                "If the food is new, choose Upload nutrition label in the next step."
            ),
        )
    if mode == "weight":
        return workspace_prompt(
            f"{version.title} · Final weight",
            (f"{result.message}\n\n" if result.message else "")
            + "Send the positive final cooked weight in grams, for example 430 g.",
        )
    if mode == "instructions":
        return workspace_prompt(
            f"{version.title} · Instructions",
            "Send the new cooking instructions, or clear them below.",
        )
    if mode == "fresh":
        return workspace_prompt(
            f"{version.title} · Fresh description",
            (f"{result.message}\n\n" if result.message else "")
            + (
                "Send a complete recipe description. It will replace this "
                "draft's ingredients, final weight, and instructions."
            ),
        )
    if mode == "discard":
        return workspace_prompt(
            f"{version.title} · Discard draft",
            (
                f"Discard unconfirmed v{version.version_number}? "
                "The saved source version will not change."
            ),
        )

    page = editor_page(result)
    start = page * VERSION_EDITOR_PAGE_SIZE
    end = min(start + VERSION_EDITOR_PAGE_SIZE, len(version.ingredients))
    range_label = (
        f"Ingredients {start + 1}–{end} of {len(version.ingredients)}"
        if version.ingredients
        else "No ingredients"
    )
    return "\n".join(
        [
            f"<b>{html_text(version.title)} · Draft v{version.version_number}</b>",
            source_label,
            (
                "<b>Per 100 g</b> · "
                f"{version.kcal_per_100g.quantize(Decimal('1'))} kcal · "
                f"P {version.protein_per_100g.quantize(Decimal('0.1'))} g · "
                f"F {version.fat_per_100g.quantize(Decimal('0.1'))} g · "
                f"C {version.carbs_per_100g.quantize(Decimal('0.1'))} g"
            ),
            f"Final cooked weight · {_decimal(version.final_weight_g)} g",
            "",
            f"<b>{range_label}</b>",
            "Tap a name for details, grams to edit, or the bin to delete.",
        ]
    )


def build_version_editor_keyboard(
    result: TelegramRecipeWorkflowResult,
    *,
    web_url: Callable[[str], str],
) -> InlineKeyboardMarkup:
    version = result.version
    assert version is not None
    session_id = result.session.id
    pending = result.session.pending_data or {}
    mode = pending.get("editor_mode", "menu")
    ingredient_index = pending.get("editor_ingredient_index")
    page = editor_page(result)
    rows: list[list[InlineKeyboardButton]] = []

    if mode == "menu":
        start = page * VERSION_EDITOR_PAGE_SIZE
        end = min(start + VERSION_EDITOR_PAGE_SIZE, len(version.ingredients))
        for index in range(start, end):
            ingredient = version.ingredients[index]
            name = ingredient.resolved_name or ingredient.raw_text
            row = [
                InlineKeyboardButton(
                    text=f"{index + 1}. {_shorten(name, 27)}",
                    callback_data=f"recipe:ve:i:{session_id}:{index}",
                ),
                InlineKeyboardButton(
                    text=f"{_decimal(ingredient.mass_g)} g",
                    callback_data=f"recipe:ve:m:{session_id}:{index}",
                ),
            ]
            if len(version.ingredients) > 1:
                row.append(
                    InlineKeyboardButton(
                        text="🗑",
                        callback_data=f"recipe:ve:del:{session_id}:{index}",
                    )
                )
            rows.append(row)

        page_count = editor_page_count(len(version.ingredients))
        if page_count > 1:
            page_row: list[InlineKeyboardButton] = []
            if page > 0:
                page_row.append(
                    InlineKeyboardButton(
                        text="‹ Previous",
                        callback_data=f"recipe:ve:p:{session_id}:{page - 1}",
                    )
                )
            page_row.append(
                InlineKeyboardButton(
                    text=f"{page + 1}/{page_count}",
                    callback_data=f"recipe:ve:p:{session_id}:{page}",
                )
            )
            if page + 1 < page_count:
                page_row.append(
                    InlineKeyboardButton(
                        text="Next ›",
                        callback_data=f"recipe:ve:p:{session_id}:{page + 1}",
                    )
                )
            rows.append(page_row)

        rows.extend(
            [
                [
                    InlineKeyboardButton(
                        text=button_label("Add ingredient", EMOJI_EDIT),
                        callback_data=f"recipe:ve:add:{session_id}",
                    ),
                    InlineKeyboardButton(
                        text="Final weight",
                        callback_data=f"recipe:ve:w:{session_id}",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text="Instructions",
                        callback_data=f"recipe:ve:ins:{session_id}",
                    ),
                    InlineKeyboardButton(
                        text="Use fresh description",
                        callback_data=f"recipe:ve:fresh:{session_id}",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text=button_label("Review and confirm", EMOJI_CONFIRM),
                        callback_data=f"recipe:ve:review:{session_id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=button_label("Discard draft", EMOJI_CANCEL),
                        callback_data=f"recipe:ve:discard:{session_id}",
                    )
                ],
            ]
        )
    elif mode == "ingredient":
        assert ingredient_index is not None
        ingredient_actions = [
            InlineKeyboardButton(
                text="Change grams",
                callback_data=f"recipe:ve:m:{session_id}:{ingredient_index}",
            ),
            InlineKeyboardButton(
                text="Change nutrition",
                callback_data=f"recipe:ve:nut:{session_id}:{ingredient_index}",
            ),
        ]
        if len(version.ingredients) > 1:
            ingredient_actions.append(
                InlineKeyboardButton(
                    text="Delete ingredient",
                    callback_data=f"recipe:ve:del:{session_id}:{ingredient_index}",
                )
            )
        rows = [
            ingredient_actions,
            [
                InlineKeyboardButton(
                    text="Back",
                    callback_data=f"recipe:ve:menu:{session_id}",
                )
            ],
        ]
    elif mode == "nutrition":
        assert ingredient_index is not None
        rows = [
            [
                InlineKeyboardButton(
                    text="Enter values manually",
                    callback_data=f"recipe:nut:manual:{session_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Upload new label",
                    callback_data=f"recipe:nut:label:{session_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Back",
                    callback_data=f"recipe:nut:cancel:{session_id}",
                )
            ],
        ]
    elif mode == "delete":
        rows = [
            [
                InlineKeyboardButton(
                    text="Delete ingredient",
                    callback_data=f"recipe:ve:delok:{session_id}",
                ),
                InlineKeyboardButton(
                    text="Keep ingredient",
                    callback_data=f"recipe:ve:menu:{session_id}",
                ),
            ]
        ]
    elif mode == "discard":
        rows = [
            [
                InlineKeyboardButton(
                    text="Discard draft",
                    callback_data=f"recipe:ve:drop:{session_id}",
                ),
                InlineKeyboardButton(
                    text="Keep editing",
                    callback_data=f"recipe:ve:menu:{session_id}",
                ),
            ]
        ]
    elif mode == "review":
        rows = [
            [
                InlineKeyboardButton(
                    text=button_label("Confirm new version", EMOJI_CONFIRM),
                    callback_data=f"recipe:confirm:{session_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Back to editor",
                    callback_data=f"recipe:ve:menu:{session_id}",
                )
            ],
        ]
    elif mode == "instructions":
        rows = [
            [
                InlineKeyboardButton(
                    text="Clear instructions",
                    callback_data=f"recipe:ve:clear:{session_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Back",
                    callback_data=f"recipe:ve:menu:{session_id}",
                )
            ],
        ]
    else:
        rows = [
            [
                InlineKeyboardButton(
                    text="Back to editor",
                    callback_data=f"recipe:ve:back:{session_id}",
                )
            ]
        ]

    rows.append(
        [
            InlineKeyboardButton(
                text=button_label("Edit draft in Web", EMOJI_WEB),
                url=web_url(f"/versions/{version.id}?edit=1"),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def editor_statuses() -> set[TelegramRecipeWorkflowStatus]:
    return {
        TelegramRecipeWorkflowStatus.VERSION_EDITOR,
        TelegramRecipeWorkflowStatus.NEEDS_EDITOR_MASS,
        TelegramRecipeWorkflowStatus.NEEDS_EDITOR_ADD,
        TelegramRecipeWorkflowStatus.NEEDS_EDITOR_INSTRUCTIONS,
        TelegramRecipeWorkflowStatus.NEEDS_FRESH_DESCRIPTION,
    }


def _shorten(value: str, limit: int) -> str:
    return value if len(value) <= limit else f"{value[: limit - 1].rstrip()}…"


def _decimal(value: Decimal) -> str:
    return format(value.normalize(), "f")

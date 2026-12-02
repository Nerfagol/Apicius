from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal
from html import escape

from sqlalchemy import inspect as sqlalchemy_inspect

from app.models.recipes import RecipeVersion
from app.services.instructions_formatting import instruction_source_to_telegram_text
from app.services.telegram_ui import DEFAULT_FOOD_EMOJI

RISKY_GENERIC_INGREDIENT_TERMS = frozenset(
    {
        "cheese",
        "fish",
        "flour",
        "milk",
        "meat",
        "oil",
        "seasoning",
        "spice",
        "spices",
        "sauce",
        "powder",
        "масло",
        "масла",
        "маслом",
        "масле",
        "молоко",
        "молока",
        "мясо",
        "мяса",
        "мука",
        "муки",
        "приправа",
        "приправы",
        "приправу",
        "специи",
        "соус",
        "соуса",
        "сыр",
        "сыра",
        "рыба",
        "рыбы",
    }
)
TELEGRAM_MESSAGE_LIMIT = 4096


def _kcal(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _macro(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def _compact(value: Decimal) -> str:
    if value == value.to_integral_value():
        return str(value.quantize(Decimal("1")))
    return format(value.normalize(), "f")


def _ingredient_kcal_per_100g(mass_g: Decimal, kcal_contribution: Decimal | None) -> int | None:
    if kcal_contribution is None or mass_g <= 0:
        return None
    return _kcal(kcal_contribution / mass_g * Decimal("100"))


def _ingredient_emoji(ingredient) -> str:
    state = sqlalchemy_inspect(ingredient)
    if "food_item" in state.unloaded:
        return DEFAULT_FOOD_EMOJI
    food_item = getattr(ingredient, "food_item", None)
    return getattr(food_item, "emoji", None) or DEFAULT_FOOD_EMOJI


def is_risky_generic_ingredient(value: str) -> bool:
    tokens = set(re.findall(r"\w+", value.casefold(), flags=re.UNICODE))
    return bool(tokens & RISKY_GENERIC_INGREDIENT_TERMS)


def external_version_label(version: RecipeVersion) -> str:
    label = f"v{version.version_number}"
    content_revision = version.content_revision or 0
    if content_revision > 0:
        label = f"{label}.{content_revision}"
    return label


def format_recipe_channel_message(
    version: RecipeVersion,
    *,
    tags: Iterable[str] = (),
    planning_labels: Iterable[str] = (),
    has_photo: bool = False,
) -> dict[str, str]:
    """Channel-only recipe card using Telegram's native rich layout."""
    parts = [
        f"<h2>🍽️ {escape(version.title)}</h2>",
        f"<p>⚖️ Cooked weight: {_compact(version.final_weight_g)} g · "
        f"{external_version_label(version)}</p>",
    ]
    if has_photo:
        parts.append('<img src="tg://photo?id=recipe_cover"/>')
    label_names = list(planning_labels)
    tag_names = list(tags)
    if label_names:
        parts.append(f"<p>🗓 Planning: {escape(', '.join(label_names))}</p>")
    if tag_names:
        parts.append(f"<p>🏷 Tags: {escape(', '.join(tag_names))}</p>")
    rows = [
        ("🔥 Energy", f"{_kcal(version.kcal_per_100g)} kcal"),
        ("💪 Protein", f"{_macro(version.protein_per_100g)} g"),
        ("🫒 Fat", f"{_macro(version.fat_per_100g)} g"),
        ("🍞 Carbs", f"{_macro(version.carbs_per_100g)} g"),
    ]
    if version.fiber_per_100g is not None:
        rows.append(("🌾 Fibre", f"{_macro(version.fiber_per_100g)} g"))
    parts.append("<table bordered compact><tr><th>Nutrition</th><th>Per 100 g</th></tr>")
    parts.extend(f'<tr><td>{name}</td><td align="right">{value}</td></tr>' for name, value in rows)
    parts.append("</table>")
    return {"html": "\n".join(parts)}


def format_recipe_version_message(
    version: RecipeVersion,
    *,
    tags: Iterable[str] = (),
    planning_labels: Iterable[str] = (),
) -> str:
    tag_names = list(tags)
    label_names = list(planning_labels)
    lines = [
        f"🍽️ {version.title} {external_version_label(version)}",
    ]
    if label_names:
        lines.append(f"🗓 Planning: {', '.join(label_names)}")
    if tag_names:
        lines.append(f"🏷 Tags: {', '.join(tag_names)}")
    lines.extend(
        [
            "",
            f"⚖️ Final cooked weight: {_compact(version.final_weight_g)} g",
            "",
            "📊 Per 100 g",
            f"🔥 {_kcal(version.kcal_per_100g)} kcal",
            f"💪 Protein: {_macro(version.protein_per_100g)} g",
            f"🫒 Fat: {_macro(version.fat_per_100g)} g",
            f"🍞 Carbs: {_macro(version.carbs_per_100g)} g",
        ]
    )
    if version.fiber_per_100g is not None:
        lines.append(f"🌾 Fiber: {_macro(version.fiber_per_100g)} g")
    lines.extend(["", "🧾 Ingredients"])
    for ingredient in version.ingredients:
        resolved = ingredient.resolved_name or ingredient.raw_text
        lines.append(f"{_ingredient_emoji(ingredient)} {resolved}: {_compact(ingredient.mass_g)} g")
    instructions = instruction_source_to_telegram_text(version.comment)
    if instructions:
        lines.extend(["", "🍳 Cooking instructions:", instructions])
    message = "\n".join(lines)
    if len(message) > TELEGRAM_MESSAGE_LIMIT:
        message = f"{message[: TELEGRAM_MESSAGE_LIMIT - 1].rstrip()}…"
    return message


def format_recipe_preview(version: RecipeVersion) -> str:
    lines = [
        "Review recipe before confirming",
        "",
        f"{version.title} v{version.version_number}",
        f"Final cooked weight: {_compact(version.final_weight_g)} g",
        "",
        "Ingredient review:",
    ]
    has_risky_ingredient = False
    for index, ingredient in enumerate(version.ingredients, start=1):
        resolved = ingredient.resolved_name or ingredient.raw_text
        risky_marker = ""
        if is_risky_generic_ingredient(ingredient.raw_text):
            has_risky_ingredient = True
            risky_marker = " [needs check]"
        line = (
            f"{index}. {ingredient.raw_text} -> {resolved}: "
            f"{_compact(ingredient.mass_g)} g"
        )
        ingredient_kcal_per_100g = _ingredient_kcal_per_100g(
            ingredient.mass_g, ingredient.kcal_contribution
        )
        details: list[str] = []
        if ingredient_kcal_per_100g is not None:
            details.append(f"{ingredient_kcal_per_100g} kcal/100g")
        if ingredient.kcal_contribution is not None:
            details.append(f"{_kcal(ingredient.kcal_contribution)} kcal")
        if details:
            line = f"{line}, {', '.join(details)}"
        lines.append(f"{line}{risky_marker}")

    if has_risky_ingredient:
        lines.extend(
            [
                "",
                "Items marked needs check matched a generic ingredient name.",
            ]
        )
    lines.extend(
        [
            "",
            f"Total recipe: {_kcal(version.total_kcal)} kcal",
            f"Final per 100 g: {_kcal(version.kcal_per_100g)} kcal",
            f"Protein: {_macro(version.protein_per_100g)} g",
            f"Fat: {_macro(version.fat_per_100g)} g",
            f"Carbs: {_macro(version.carbs_per_100g)} g",
        ]
    )
    if version.fiber_per_100g is not None:
        lines.append(f"Fiber: {_macro(version.fiber_per_100g)} g")
    instructions = instruction_source_to_telegram_text(version.comment)
    if instructions:
        lines.extend(["", "Cooking instructions:", instructions])
    lines.extend(["", "Use Edit ingredient if any match or calories look wrong."])
    return "\n".join(lines)

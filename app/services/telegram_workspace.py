from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from html import escape

from aiogram.types import InlineKeyboardMarkup

from app.models.recipes import RecipeVersion
from app.schemas.llm import NutritionLabelExtractResult
from app.services.external_foods import ExternalFoodCandidate
from app.services.instructions_formatting import instruction_source_to_telegram_text
from app.services.manual_nutrition import ManualNutritionInput
from app.services.telegram_external_food_messages import SOURCE_LABELS

TELEGRAM_MESSAGE_LIMIT = 4096
WORKSPACE_MESSAGE_LIMIT = 4000
SUMMARY_INGREDIENT_LIMIT = 6


@dataclass(frozen=True)
class TelegramWorkspacePresentation:
    text: str
    reply_markup: InlineKeyboardMarkup | None = None
    parse_mode: str = "HTML"


def html_text(value: object | None) -> str:
    return escape("" if value is None else str(value), quote=False)


def workspace_prompt(
    title: str,
    body: str,
    *,
    ingredient_index: int | None = None,
    ingredient_total: int | None = None,
) -> str:
    header = f"<b>{html_text(title)}</b>"
    if ingredient_index is not None and ingredient_total:
        header = (
            f"{header} · Ingredient {ingredient_index + 1}/{ingredient_total}"
        )
    return _fit_lines([header, html_text(body)])


def loading_workspace_text(action: str) -> str:
    return workspace_prompt("Recipe", f"⏳ {action}")


def cancelled_workspace_text() -> str:
    return "<b>Recipe cancelled</b>\nNo changes were confirmed."


def format_recipe_workspace(
    version: RecipeVersion,
    *,
    confirmed: bool,
    detailed: bool,
    skipped_synonyms: list[str] | None = None,
) -> str:
    state = "Confirmed" if confirmed else "Draft"
    icon = "✅" if confirmed else "📝"
    ingredients = list(version.ingredients)
    lines = [
        f"<b>{icon} {html_text(version.title)} · {state}</b>",
        (
            f"{len(ingredients)} ingredients · "
            f"{_compact(version.final_weight_g)} g cooked"
        ),
        (
            "<b>Per 100 g</b> · "
            f"{_kcal(version.kcal_per_100g)} kcal · "
            f"P {_macro(version.protein_per_100g)} g · "
            f"F {_macro(version.fat_per_100g)} g · "
            f"C {_macro(version.carbs_per_100g)} g"
        ),
        f"Total · {_kcal(version.total_kcal)} kcal",
        "",
        "<b>Ingredients</b>",
    ]

    shown = ingredients if detailed else ingredients[:SUMMARY_INGREDIENT_LIMIT]
    for index, ingredient in enumerate(shown, start=1):
        raw = ingredient.raw_text
        resolved = ingredient.resolved_name or raw
        mapping = html_text(raw)
        if _normalized(raw) != _normalized(resolved):
            mapping = f"{mapping} → {html_text(resolved)}"
        line = f"{index}. {mapping} · {_compact(ingredient.mass_g)} g"
        if detailed and ingredient.kcal_contribution is not None:
            line += f" · {_kcal(ingredient.kcal_contribution)} kcal"
        lines.append(line)

    hidden_count = len(ingredients) - len(shown)
    if hidden_count > 0:
        lines.append(f"…and {hidden_count} more · use Review details")

    skipped = _deduplicate(skipped_synonyms or [])
    if skipped:
        lines.extend(
            [
                "",
                "⚠️ Synonym not saved for broad name: "
                + ", ".join(html_text(value) for value in skipped),
            ]
        )

    instructions = instruction_source_to_telegram_text(version.comment)
    if detailed and instructions:
        lines.extend(["", "<b>Cooking instructions</b>"])
        lines.extend(html_text(line[:700]) for line in instructions.splitlines())
    elif instructions:
        instruction_lines = len([line for line in instructions.splitlines() if line.strip()])
        lines.append(
            f"🍳 Instructions captured · {max(1, instruction_lines)} "
            f"line{'s' if instruction_lines != 1 else ''}"
        )

    if not detailed:
        lines.append("Review details before confirming if any match looks uncertain.")
    return _fit_lines(lines)


def format_external_food_workspace(
    candidate: ExternalFoodCandidate,
    *,
    index: int,
    total: int,
    original_query: str | None = None,
    external_query: str | None = None,
) -> str:
    source = SOURCE_LABELS.get(candidate.source, candidate.source.value)
    lines = [
        f"<b>🌍 External food · {index + 1}/{total}</b>",
        f"<b>{html_text(candidate.canonical_name)}</b>",
        f"Source · {html_text(source)}",
    ]
    if original_query and external_query and _normalized(original_query) != _normalized(
        external_query
    ):
        lines.append(
            f"Search · {html_text(original_query)} → {html_text(external_query)}"
        )
    if candidate.brand_or_category:
        lines.append(f"Brand/category · {html_text(candidate.brand_or_category)}")
    if candidate.serving_description:
        lines.append(f"Serving · {html_text(candidate.serving_description)}")
    lines.extend(_nutrition_lines(candidate))
    lines.append(f"Confidence · {_confidence(candidate.confidence)}")
    lines.append(f"Reference · {html_text(candidate.source_reference)}")
    return _fit_lines(lines)


def format_label_workspace(
    extraction: NutritionLabelExtractResult,
    *,
    fallback_name: str,
    validation_message: str | None = None,
) -> str:
    name = extraction.food_name or fallback_name
    lines = [
        "<b>📷 Nutrition label review</b>",
        f"<b>{html_text(name)}</b> · {html_text(extraction.basis)}",
    ]
    if extraction.serving_size_g is not None:
        lines.append(f"Serving · {_number(extraction.serving_size_g)} g")
    lines.extend(
        [*_nutrition_lines(extraction), f"Confidence · {_confidence(extraction.confidence)}"]
    )
    if extraction.source_note:
        lines.append(f"Source · {html_text(extraction.source_note)}")
    if extraction.warnings:
        lines.append(
            "⚠️ " + "; ".join(html_text(warning) for warning in extraction.warnings)
        )
    if validation_message:
        lines.append(f"⚠️ {html_text(validation_message)}")
    return _fit_lines(lines)


def format_manual_nutrition_workspace(manual: ManualNutritionInput) -> str:
    return _fit_lines(
        [
            "<b>✏️ Manual nutrition review</b>",
            f"<b>{html_text(manual.name)}</b>",
            *_nutrition_lines(manual),
        ]
    )


def format_nutrition_revision_workspace(
    current: ManualNutritionInput,
    proposed: ManualNutritionInput,
) -> str:
    def summary(label: str, value: ManualNutritionInput) -> str:
        return (
            f"{label} · {_number(value.kcal_per_100g)} kcal · "
            f"P {_number(value.protein_per_100g)} g · "
            f"F {_number(value.fat_per_100g)} g · "
            f"C {_number(value.carbs_per_100g)} g"
        )

    return _fit_lines(
        [
            "<b>✏️ Nutrition revision review</b>",
            f"<b>{html_text(proposed.name or current.name)}</b>",
            summary("Current", current),
            summary("Proposed", proposed),
        ]
    )


def format_label_nutrition_revision_workspace(
    current: dict[str, str | None],
    proposed: NutritionLabelExtractResult,
) -> str:
    current_core = ManualNutritionInput.model_validate(current)
    proposed_core = ManualNutritionInput(
        name=current_core.name,
        kcal_per_100g=proposed.kcal_per_100g,
        protein_per_100g=proposed.protein_per_100g,
        fat_per_100g=proposed.fat_per_100g,
        carbs_per_100g=proposed.carbs_per_100g,
    )
    lines = format_nutrition_revision_workspace(
        current_core, proposed_core
    ).splitlines()
    for label, field, unit in (
        ("Fiber", "fiber_per_100g", "g"),
        ("Sugar", "sugar_per_100g", "g"),
        ("Saturated fat", "saturated_fat_per_100g", "g"),
        ("Salt", "salt_per_100g", "g"),
        ("Sodium", "sodium_mg_per_100g", "mg"),
    ):
        proposed_value = getattr(proposed, field)
        if proposed_value is None:
            continue
        current_raw = current.get(field)
        current_text = (
            _number(Decimal(current_raw)) if current_raw is not None else "not recorded"
        )
        lines.append(
            f"{label} · Current {current_text} {unit} → "
            f"Proposed {_number(proposed_value)} {unit}"
        )
    return _fit_lines(lines)


def skipped_synonyms_from_warnings(warnings: list[str]) -> list[str]:
    prefix = "synonym_skipped:"
    return [warning[len(prefix) :] for warning in warnings if warning.startswith(prefix)]


def fit_workspace_html(text: str) -> str:
    """Keep workspace HTML below Telegram's limit without splitting formatted lines."""
    if len(text) <= WORKSPACE_MESSAGE_LIMIT:
        return text
    return _fit_lines(text.splitlines())


def _nutrition_lines(value) -> list[str]:
    core = [
        f"{_number(value.kcal_per_100g)} kcal",
        f"P {_number(value.protein_per_100g)} g",
        f"F {_number(value.fat_per_100g)} g",
        f"C {_number(value.carbs_per_100g)} g",
    ]
    lines = ["<b>Per 100 g</b> · " + " · ".join(core)]
    secondary: list[str] = []
    for label, field in (
        ("Fiber", "fiber_per_100g"),
        ("Sugar", "sugar_per_100g"),
        ("Sat fat", "saturated_fat_per_100g"),
    ):
        nutrient = getattr(value, field, None)
        if nutrient is not None:
            secondary.append(f"{label} {_number(nutrient)} g")
    if secondary:
        lines.append(" · ".join(secondary))
    minerals: list[str] = []
    salt = getattr(value, "salt_per_100g", None)
    sodium = getattr(value, "sodium_mg_per_100g", None)
    if salt is not None:
        minerals.append(f"Salt {_number(salt)} g")
    if sodium is not None:
        minerals.append(f"Sodium {_number(sodium)} mg")
    if minerals:
        lines.append(" · ".join(minerals))
    return lines


def _fit_lines(lines: list[str], limit: int = WORKSPACE_MESSAGE_LIMIT) -> str:
    kept: list[str] = []
    suffix = "… Open in Web for remaining details."
    for line in lines:
        candidate = "\n".join([*kept, line])
        if len(candidate) + len(suffix) + 2 > limit:
            kept.extend(["", suffix])
            break
        kept.append(line)
    return "\n".join(kept).rstrip()


def _number(value: Decimal | None) -> str:
    if value is None:
        return "—"
    return format(value.normalize(), "f")


def _kcal(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _macro(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def _compact(value: Decimal) -> str:
    if value == value.to_integral_value():
        return str(value.quantize(Decimal("1")))
    return format(value.normalize(), "f")


def _confidence(value: Decimal) -> str:
    return f"{(value * Decimal('100')).quantize(Decimal('1'))}%"


def _normalized(value: str) -> str:
    return " ".join(value.casefold().split())


def _deduplicate(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = _normalized(value)
        if normalized and normalized not in seen:
            result.append(value)
            seen.add(normalized)
    return result

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from app.services.unit_guardrails import ALLOWED_GRAM_UNITS, ambiguous_implicit_mass_prefix

TITLE_PREFIXES = ("title:", "name:", "recipe:", "название:", "рецепт:")
COMMENT_PREFIXES = (
    "comment:",
    "instructions:",
    "cooking instructions:",
    "приготовление:",
    "инструкции:",
)
INGREDIENT_SECTION_HEADERS = {
    "ingredients",
    "ingredient list",
    "ингредиенты",
    "состав",
}
INSTRUCTION_SECTION_HEADERS = {
    "instructions",
    "cooking instructions",
    "method",
    "directions",
    "preparation",
    "приготовление",
    "инструкции",
    "способ приготовления",
    "как приготовить",
}
GRAM_UNIT_PATTERN = r"(?:grams?|gr|g|грамм(?:а|ов|ы)?|гр|г)"
EXPLICIT_GRAM_QUANTITY_RE = re.compile(
    rf"(?:"
    rf"(?<![\w.,])\d+(?:[.,]\d+)?\s*{GRAM_UNIT_PATTERN}(?!\w)"
    rf"|(?<!\w){GRAM_UNIT_PATTERN}\s*\d+(?:[.,]\d+)?(?![\w.,])"
    rf")",
    re.IGNORECASE,
)
COOKING_CUE_RE = re.compile(
    r"(?:"
    r"готов|жар|поджар|туш|вар|запек|смеш|добав|взвес|получил|"
    r"cook|fry|sear|simmer|boil|bake|roast|mix|add|weigh|yield|"
    r"градус|°\s*[cf]?|\b(?:час|часа|часов|минут|minutes?|hours?)\b"
    r")",
    re.IGNORECASE,
)
FINAL_WEIGHT_CUE_RE = re.compile(
    r"(?:final(?:\s+weight)?|yield|итог|выход|готов(?:ый|ого)\s+вес|"
    r"готов(?:ая|ой)\s+масса(?:\s+блюда)?|масса\s+(?:готового\s+)?блюда|"
    r"взвесил|взвесили|получил|получили|получилось)",
    re.IGNORECASE,
)
FINAL_PREFIXES = (
    "final",
    "final weight",
    "yield",
    "total",
    "itogo",
    "output",
    "итого",
    "итог",
    "всего",
    "выход",
    "готовый вес",
    "итоговый вес",
    "конечный вес",
    "вес готового блюда",
    "готовая масса блюда",
    "масса готового блюда",
    "масса блюда",
)


def is_final_weight_marker(name: str) -> bool:
    normalized = _normalize_marker_text(name)
    return any(
        normalized == prefix or normalized.startswith(f"{prefix} ")
        for prefix in FINAL_PREFIXES
    )


def _normalize_marker_text(value: str) -> str:
    normalized = value.casefold().replace("ё", "е")
    normalized = normalized.strip(" \t\r\n-–—:.")
    return " ".join(normalized.split())


STRUCTURED_WEIGHT_RE = re.compile(
    r"(?P<name>[^\d\n]+?)\s+(?P<mass>\d+(?:[.,]\d+)?)\s*(?P<unit>[^\W\d_]+)?",
    re.UNICODE,
)


def structured_gram_units(source_text: str, ingredients: object) -> list[str] | None:
    """Prove units from a complete simple list; never repair amounts or AI names."""
    if not isinstance(ingredients, list) or not ingredients:
        return None
    source_masses: list[Decimal] = []
    units: list[str] = []
    has_final = False
    for raw_line in source_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.casefold().startswith(TITLE_PREFIXES):
            continue
        if line.casefold().rstrip(":") in INGREDIENT_SECTION_HEADERS:
            continue
        match = STRUCTURED_WEIGHT_RE.fullmatch(line)
        if match is None:
            return None
        name = match["name"].strip()
        unit = (match["unit"] or "").casefold()
        if unit and unit not in ALLOWED_GRAM_UNITS:
            return None
        if ambiguous_implicit_mass_prefix(name):
            return None
        mass = Decimal(match["mass"].replace(",", "."))
        if mass <= 0:
            return None
        # Exact markers only: 'final rice' must not hide an unconsumed ingredient.
        if _normalize_marker_text(name) in FINAL_PREFIXES:
            if has_final:
                return None
            has_final = True
            continue
        if COOKING_CUE_RE.search(name) or len(name) > 120:
            return None
        if not any(character.isalpha() for character in name):
            return None
        source_masses.append(mass)
        units.append(unit or "implicit_g")
    if not source_masses or len(source_masses) != len(ingredients):
        return None
    try:
        response_masses = [Decimal(str(item["mass_g"])) for item in ingredients]
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None
    if any(not mass.is_finite() for mass in response_masses):
        return None
    return units if source_masses == response_masses else None

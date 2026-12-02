from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

DISALLOWED_UNITS = {
    "ml",
    "мл",
    "l",
    "литр",
    "teaspoon",
    "teaspoons",
    "tsp",
    "tablespoon",
    "tablespoons",
    "tbsp",
    "spoon",
    "spoons",
    "ложка",
    "стакан",
    "cup",
    "cups",
    "egg",
    "eggs",
    "piece",
    "pieces",
    "pcs",
    "штука",
    "штуки",
    "шт",
    "slice",
    "slices",
    "ломтик",
    "pinch",
    "щепотка",
    "handful",
    "горсть",
}
ALLOWED_GRAM_UNITS = {
    "g",
    "г",
    "gram",
    "grams",
    "грамм",
    "грамма",
    "граммов",
    "граммы",
    "гр",
}
NUMBER_RE = re.compile(r"(?P<mass>\d+(?:[.,]\d+)?)\s*(?P<unit>[\wа-яА-Я]+)?", re.IGNORECASE)

_UNIT_WORDS = "|".join(sorted(map(re.escape, DISALLOWED_UNITS), key=len, reverse=True))
# Eggs can be the food's name, so only bracketed egg/eggs is a unit marker here.
_TRAILING_UNIT_WORDS = "|".join(sorted(
    map(re.escape, DISALLOWED_UNITS - {"egg", "eggs"}), key=len, reverse=True
))
IMPLICIT_UNIT_PREFIX_RE = re.compile(
    rf"[([]\s*(?:{_UNIT_WORDS})\s*[)\]]|(?:^|\s)(?:{_TRAILING_UNIT_WORDS})\s*[:.]?\s*$",
    re.IGNORECASE,
)
UNCERTAIN_MASS_PREFIX_RE = re.compile(
    r"[~≈≃≅≤≥<>±]|[-+−–—]\s*$|"
    r"\b(?:about|approx(?:imately)?|around|roughly|up\s+to|at\s+least|at\s+most|"
    r"примерно|около|приблизительно|до)\b",
    re.IGNORECASE,
)


def ambiguous_implicit_mass_prefix(prefix: str) -> bool:
    return bool(IMPLICIT_UNIT_PREFIX_RE.search(prefix) or UNCERTAIN_MASS_PREFIX_RE.search(prefix))


@dataclass(frozen=True)
class UnitCheckResult:
    is_allowed: bool
    action: str
    mass_g: Decimal | None
    unit_detected: str | None
    message: str | None = None


class UnitGuardrail:
    ask_for_grams_message = "Для расчёта нужны граммы. Сколько это весит в граммах?"

    def check_line(self, line: str) -> UnitCheckResult:
        matches = list(NUMBER_RE.finditer(line))
        if not matches:
            return UnitCheckResult(
                is_allowed=False,
                action="ask_for_grams",
                mass_g=None,
                unit_detected=None,
                message=self.ask_for_grams_message,
            )

        match = matches[-1]
        unit = (match.group("unit") or "").lower()
        mass = Decimal(match.group("mass").replace(",", "."))

        if not unit and ambiguous_implicit_mass_prefix(line[:match.start()]):
            return UnitCheckResult(
                is_allowed=False, action="ask_for_grams", mass_g=None, unit_detected=None,
                message=self.ask_for_grams_message,
            )

        if unit in DISALLOWED_UNITS:
            return UnitCheckResult(
                is_allowed=False,
                action="ask_for_grams",
                mass_g=None,
                unit_detected=unit,
                message=self.ask_for_grams_message,
            )
        if unit in ALLOWED_GRAM_UNITS:
            return UnitCheckResult(
                is_allowed=True, action="accept", mass_g=mass, unit_detected=unit
            )
        if not unit:
            return UnitCheckResult(
                is_allowed=True, action="accept", mass_g=mass, unit_detected="implicit_g"
            )

        return UnitCheckResult(
            is_allowed=False,
            action="ask_for_grams",
            mass_g=None,
            unit_detected=unit,
            message=self.ask_for_grams_message,
        )

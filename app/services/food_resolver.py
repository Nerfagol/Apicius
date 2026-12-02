from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum


class FoodResolutionStatus(StrEnum):
    RESOLVED = "resolved"
    NEEDS_CLARIFICATION = "needs_clarification"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class FoodCandidate:
    food_item_id: str
    canonical_name: str
    aliases: list[str] = field(default_factory=list)
    is_ambiguous: bool = False
    is_default_for_alias: bool = False
    default_aliases: list[str] = field(default_factory=list)
    ambiguous_aliases: list[str] = field(default_factory=list)
    emoji: str | None = None
    kcal_per_100g: Decimal | None = None
    protein_per_100g: Decimal | None = None


@dataclass(frozen=True)
class FoodResolution:
    status: FoodResolutionStatus
    food_item_id: str | None = None
    candidates: list[FoodCandidate] = field(default_factory=list)


def normalize_food_name(value: str) -> str:
    return " ".join(value.casefold().strip().split())


class FoodResolver:
    def __init__(self, candidates: list[FoodCandidate]) -> None:
        self.candidates = candidates

    def resolve(self, raw_name: str) -> FoodResolution:
        normalized = normalize_food_name(raw_name)
        matches = [
            candidate
            for candidate in self.candidates
            if normalized == normalize_food_name(candidate.canonical_name)
            or normalized in {normalize_food_name(alias) for alias in candidate.aliases}
        ]

        defaults = [
            candidate
            for candidate in matches
            if normalized
            in {normalize_food_name(alias) for alias in candidate.default_aliases}
            or (
                candidate.is_default_for_alias
                and normalized
                in {normalize_food_name(alias) for alias in candidate.aliases}
            )
        ]
        if len(defaults) == 1:
            return FoodResolution(
                status=FoodResolutionStatus.RESOLVED, food_item_id=defaults[0].food_item_id
            )

        relevant_ambiguity = False
        if len(matches) == 1:
            candidate = matches[0]
            canonical_match = normalized == normalize_food_name(candidate.canonical_name)
            alias_ambiguous = normalized in {
                normalize_food_name(alias) for alias in candidate.ambiguous_aliases
            }
            relevant_ambiguity = (canonical_match and candidate.is_ambiguous) or alias_ambiguous
        if len(matches) == 1 and not relevant_ambiguity:
            return FoodResolution(
                status=FoodResolutionStatus.RESOLVED, food_item_id=matches[0].food_item_id
            )
        if matches:
            return FoodResolution(
                status=FoodResolutionStatus.NEEDS_CLARIFICATION, candidates=matches
            )
        return FoodResolution(status=FoodResolutionStatus.UNRESOLVED)

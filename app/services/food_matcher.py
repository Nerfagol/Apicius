from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import StrEnum

from app.observability import timed
from app.services.food_resolver import (
    FoodCandidate,
    FoodResolutionStatus,
    FoodResolver,
    normalize_food_name,
)


class FoodMatchStatus(StrEnum):
    RESOLVED = "resolved"
    NEEDS_CLARIFICATION = "needs_clarification"
    SUGGESTED = "suggested"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class FoodMatchResult:
    status: FoodMatchStatus
    food_item_id: str | None = None
    candidates: list[FoodCandidate] = field(default_factory=list)
    suggestions: list[FoodCandidate] = field(default_factory=list)


class FoodMatcher:
    def __init__(self, candidates: list[FoodCandidate], *, suggestion_limit: int = 5) -> None:
        self.candidates = candidates
        self.suggestion_limit = suggestion_limit

    @timed("food.local_match")
    def match(self, raw_name: str) -> FoodMatchResult:
        resolution = FoodResolver(self.candidates).resolve(raw_name)
        if resolution.status == FoodResolutionStatus.RESOLVED:
            return FoodMatchResult(
                status=FoodMatchStatus.RESOLVED,
                food_item_id=resolution.food_item_id,
            )
        if resolution.status == FoodResolutionStatus.NEEDS_CLARIFICATION:
            return FoodMatchResult(
                status=FoodMatchStatus.NEEDS_CLARIFICATION,
                candidates=resolution.candidates,
            )

        suggestions = self.suggest(raw_name)
        if suggestions:
            return FoodMatchResult(status=FoodMatchStatus.SUGGESTED, suggestions=suggestions)
        return FoodMatchResult(status=FoodMatchStatus.UNRESOLVED)

    @timed("food.local_suggest")
    def suggest(self, raw_name: str) -> list[FoodCandidate]:
        normalized = normalize_food_name(raw_name)
        scored: list[tuple[float, FoodCandidate]] = []
        for candidate in self.candidates:
            names = [candidate.canonical_name, *candidate.aliases]
            best = max(_similarity(normalized, normalize_food_name(name)) for name in names)
            if best >= 0.48:
                scored.append((best, candidate))
        scored.sort(key=lambda item: (item[0], item[1].canonical_name), reverse=True)
        return [candidate for _, candidate in scored[: self.suggestion_limit]]


def _similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0
    left_tokens = set(left.split())
    right_tokens = set(right.split())
    overlap = len(left_tokens & right_tokens) / max(len(left_tokens | right_tokens), 1)
    sequence = SequenceMatcher(a=left, b=right).ratio()
    return max(overlap, sequence)

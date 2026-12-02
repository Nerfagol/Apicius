from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

FoodReviewKind = Literal[
    "exact_duplicate_merge",
    "semantic_duplicate_merge",
    "archive_candidate",
    "alias_conflict",
    "metadata_review",
    "nutrition_review",
    "no_action",
]


class GeminiFoodReviewProposal(BaseModel):
    kind: FoodReviewKind
    source_food_ids: list[str] = Field(default_factory=list)
    suggested_target_id: str | None = None
    confidence: float = Field(ge=0, le=1)
    reasoning: str = Field(min_length=1)
    evidence: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class GeminiFoodReviewResult(BaseModel):
    type: Literal["food_bank_review"] = "food_bank_review"
    proposals: list[GeminiFoodReviewProposal] = Field(default_factory=list)


class GeminiFoodReviewDiscussionResult(BaseModel):
    type: Literal["food_review_discussion"] = "food_review_discussion"
    answer: str = Field(min_length=1)
    revised_reasoning: str | None = None
    revised_confidence: float | None = Field(default=None, ge=0, le=1)

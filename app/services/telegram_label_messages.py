from __future__ import annotations

from dataclasses import dataclass

from app.schemas.llm import NutritionLabelExtractResult
from app.services.label_ocr_service import LabelOcrService

CREATE_FOOD_LABEL = "Create food"
RETAKE_LABEL_PHOTO_LABEL = "Retake close-up photo"
ADD_IN_WEB_LABEL = "Add in Web"


@dataclass(frozen=True)
class LabelReviewPresentation:
    text: str
    action_labels: tuple[str, ...]


def label_photo_upload_prompt(raw_name: str | None = None) -> str:
    target = f" for '{raw_name}'" if raw_name else ""
    return (
        f"Please upload a close-up nutrition label photo{target}.\n"
        "Please fill the frame with the nutrition table or per-100g text, avoid glare, "
        "keep the package flat, and make sure the text is sharp."
    )


def build_label_review(
    extraction: NutritionLabelExtractResult, *, fallback_name: str
) -> LabelReviewPresentation:
    can_create_food = True
    validation_message: str | None = None
    try:
        LabelOcrService.validate_required_nutrients(extraction)
    except ValueError as exc:
        can_create_food = False
        validation_message = str(exc)

    lines = [
        "Review extracted nutrition label values:",
        f"Food: {extraction.food_name or fallback_name}",
        f"Basis: {extraction.basis}",
        f"kcal/100g: {extraction.kcal_per_100g}",
        f"protein/100g: {extraction.protein_per_100g}",
        f"fat/100g: {extraction.fat_per_100g}",
        f"carbs/100g: {extraction.carbs_per_100g}",
    ]
    if extraction.fiber_per_100g is not None:
        lines.append(f"fiber/100g: {extraction.fiber_per_100g}")
    if extraction.sugar_per_100g is not None:
        lines.append(f"sugar/100g: {extraction.sugar_per_100g}")
    if extraction.saturated_fat_per_100g is not None:
        lines.append(f"saturated fat/100g: {extraction.saturated_fat_per_100g}")
    if extraction.salt_per_100g is not None:
        lines.append(f"salt/100g: {extraction.salt_per_100g}")
    if extraction.sodium_mg_per_100g is not None:
        lines.append(f"sodium mg/100g: {extraction.sodium_mg_per_100g}")
    lines.append(f"confidence: {extraction.confidence}")
    if extraction.source_note:
        lines.append(f"Source: {extraction.source_note}")
    if extraction.warnings:
        lines.append("Warnings: " + "; ".join(extraction.warnings))
    if validation_message:
        lines.append(validation_message)
        lines.append("Please retake a closer photo or add the food in the web UI.")
    elif LabelOcrService.needs_review(extraction):
        lines.append("Please verify these numbers before creating the food.")

    action_labels = (
        (CREATE_FOOD_LABEL, RETAKE_LABEL_PHOTO_LABEL, ADD_IN_WEB_LABEL)
        if can_create_food
        else (RETAKE_LABEL_PHOTO_LABEL, ADD_IN_WEB_LABEL)
    )
    return LabelReviewPresentation(text="\n".join(lines), action_labels=action_labels)

from decimal import Decimal

from app.schemas.llm import NutritionLabelExtractResult
from app.services.telegram_label_messages import (
    ADD_IN_WEB_LABEL,
    CREATE_FOOD_LABEL,
    RETAKE_LABEL_PHOTO_LABEL,
    build_label_review,
    label_photo_upload_prompt,
)


def test_label_photo_upload_prompt_requests_close_up_photo():
    prompt = label_photo_upload_prompt("crispy chicken seasoning")

    assert "crispy chicken seasoning" in prompt
    assert "close-up" in prompt
    assert "fill the frame" in prompt
    assert "avoid glare" in prompt
    assert "flat" in prompt
    assert "sharp" in prompt


def test_incomplete_label_review_blocks_create_food_and_prompts_retake():
    extraction = NutritionLabelExtractResult(
        food_name="Crispy chicken seasoning",
        basis="per_100g",
        kcal_per_100g=Decimal("174"),
        protein_per_100g=None,
        fat_per_100g=Decimal("5.2"),
        carbs_per_100g=Decimal("19"),
        confidence=Decimal("0.70"),
        needs_review=True,
        warnings=["Protein value was unreadable."],
    )

    review = build_label_review(extraction, fallback_name="seasoning")

    assert CREATE_FOOD_LABEL not in review.action_labels
    assert RETAKE_LABEL_PHOTO_LABEL in review.action_labels
    assert ADD_IN_WEB_LABEL in review.action_labels
    assert "missing required values" in review.text
    assert "protein_per_100g" in review.text


def test_uncertain_complete_label_review_allows_create_with_retake_option():
    extraction = NutritionLabelExtractResult(
        food_name="Crispy chicken seasoning",
        basis="per_100g",
        kcal_per_100g=Decimal("174"),
        protein_per_100g=Decimal("6.3"),
        fat_per_100g=Decimal("5.2"),
        carbs_per_100g=Decimal("19"),
        salt_per_100g=Decimal("51.1"),
        confidence=Decimal("0.82"),
        needs_review=True,
        warnings=["Glare was visible; verify numbers before creating food."],
        source_note="Used the multilingual per-100g block, not the per-serving panel.",
    )

    review = build_label_review(extraction, fallback_name="seasoning")

    assert CREATE_FOOD_LABEL in review.action_labels
    assert RETAKE_LABEL_PHOTO_LABEL in review.action_labels
    assert ADD_IN_WEB_LABEL in review.action_labels
    assert "Used the multilingual per-100g block" in review.text
    assert "Glare was visible" in review.text

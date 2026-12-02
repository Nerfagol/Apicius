import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.integrations.gemini.client import GeminiRecipeParser, GeminiRecipeParserError


class FakeInteraction:
    output_text = json.dumps(
        {
            "type": "recipe_input_parse",
            "language": "en",
            "ingredients": [
                {
                    "raw_name": "chicken breast",
                    "mass_g": 500,
                    "unit_detected": "implicit_g",
                    "confidence": 0.95,
                }
            ],
            "final_weight_g": 430,
            "recipe_title": "Chicken",
            "recipe_category": "Meat dishes",
            "comment": "Cooked in pan.",
            "warnings": [],
        }
    )


class FencedInteraction:
    output_text = """```json
{
  "ingredients": [
    {
      "name": "chicken breast",
      "mass_g": 500,
      "unit_detected": "implicit_g"
    }
  ],
  "final_weight_g": 430
}
```"""


class MissingIngredientUnitsInteraction:
    output_text = json.dumps(
        {
            "type": "recipe_input_parse",
            "language": "ru",
            "ingredients": [
                {"raw_name": "фарш индейки", "mass_g": 600, "confidence": 1},
                {"raw_name": "рис", "mass_g": 200, "confidence": 1},
                {"raw_name": "морковь", "mass_g": 120, "confidence": 1},
                {"raw_name": "луковица", "mass_g": 100, "confidence": 1},
                {"raw_name": "томатная паста", "mass_g": 40, "confidence": 1},
                {"raw_name": "масло", "mass_g": 10, "confidence": 1},
            ],
            "final_weight_g": 1250,
            "comment": "Приготовить и потушить.",
            "warnings": [],
        }
    )


class MatchInteraction:
    output_text = json.dumps(
        {
            "type": "food_match_suggestions",
            "suggestions": [
                {"food_item_id": "known-2", "score": 0.91, "reason": "closest name"},
                {"food_item_id": "unknown-9", "score": 0.99, "reason": "invalid"},
            ],
        }
    )


class TranslationInteraction:
    output_text = json.dumps({"search_query": "lean beef"})


class LooseTranslationInteraction:
    output_text = json.dumps({"food_search_term": "lean beef"})


class LabelInteraction:
    output_text = """```json
{
  "type": "nutrition_label_extract",
  "food_name": "Protein bar",
  "basis": "per_100g",
  "kcal_per_100g": 402,
  "protein_per_100g": 31,
  "fat_per_100g": 11,
  "carbs_per_100g": 42,
  "fiber_per_100g": 8,
  "confidence": 0.94,
  "needs_review": false,
  "warnings": [],
  "source_note": "Used the visible per-100g nutrition block."
}
```"""


class LooseLabelInteraction:
    output_text = """```json
{
  "food_name": "Prymat Chicken Golden Crispy Seasoning",
  "basis": "per 100g",
  "serving_size_g": null,
  "kcal_per_100g": 174,
  "protein_per_100g": 6.3,
  "fat_per_100g": 5.2,
  "carbs_per_100g": 19,
  "fiber_per_100g": null,
  "sugar_per_100g": 6.4,
  "saturated_fat_per_100g": 0.7,
  "salt_per_100g": 51.1,
  "sodium_mg_per_100g": 20073,
  "confidence": "high",
  "needs_review": false,
  "warnings": [],
  "source_note": "Sodium content calculated from salt content."
}
```"""


class FakeInteractions:
    def __init__(self, interaction=None) -> None:
        self.calls = []
        self.interaction = interaction or FakeInteraction()

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.interaction


class FakeModels:
    def __init__(self, interaction=None) -> None:
        self.calls = []
        self.interaction = interaction or FakeInteraction()

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return type("FakeResponse", (), {"text": self.interaction.output_text})()


class FakeClient:
    def __init__(self, interaction=None) -> None:
        self.interactions = FakeInteractions(interaction)
        self.models = FakeModels(interaction)
        self.aio = SimpleNamespace(
            interactions=SimpleNamespace(create=self.async_create), aclose=self.aclose
        )

    async def async_create(self, **kwargs):
        return self.interactions.create(**kwargs)

    async def aclose(self):
        pass

    def close(self):
        pass


@pytest.mark.asyncio
async def test_gemini_provider_maps_structured_json_to_parse_result():
    fake_client = FakeClient()
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: fake_client,
    )

    parsed = await parser.parse_recipe_text("chicken breast 500\nfinal 430")

    assert parsed.recipe_title == "Chicken"
    assert parsed.final_weight_g == Decimal("430")
    assert parsed.ingredients[0].raw_name == "chicken breast"
    call = fake_client.interactions.calls[0]
    assert call["model"] == "gemini-test"
    assert call["response_format"]["mime_type"] == "application/json"
    assert call["response_format"]["schema"]["properties"]["ingredients"]["type"] == "array"


@pytest.mark.asyncio
async def test_gemini_provider_restores_omitted_units_for_explicit_gram_recipe():
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: FakeClient(MissingIngredientUnitsInteraction()),
    )
    source = (
        "Взял 600 г фарша индейки, 200 г риса, одну морковь на 120 г и луковицу "
        "примерно на 100 г. Ещё добавил 40 г томатной пасты и 10 г масла. "
        "В итоге получилось 1250 г готового блюда."
    )

    parsed = await parser.parse_recipe_text(source)

    assert [ingredient.unit_detected for ingredient in parsed.ingredients] == ["g"] * 6
    assert [ingredient.raw_name for ingredient in parsed.ingredients] == [
        "фарш индейки",
        "рис",
        "морковь",
        "луковица",
        "томатная паста",
        "масло",
    ]


@pytest.mark.asyncio
async def test_gemini_provider_does_not_infer_missing_units_from_mixed_unit_source():
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: FakeClient(MissingIngredientUnitsInteraction()),
    )

    with pytest.raises(GeminiRecipeParserError, match="unit_detected"):
        await parser.parse_recipe_text(
            "Фарш индейки 600 г, рис 200 мл, морковь 120 г, лук 100 г, "
            "томатная паста 40 г, масло 10 г. Итоговый вес 1250 г."
        )


@pytest.mark.asyncio
async def test_gemini_provider_restores_units_when_grams_precede_amounts():
    interaction = type(
        "OneMissingUnitInteraction",
        (),
        {
            "output_text": json.dumps(
                {
                    "ingredients": [{"raw_name": "приправа", "mass_g": 80}],
                    "final_weight_g": 80,
                }
            )
        },
    )()
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: FakeClient(interaction),
    )

    parsed = await parser.parse_recipe_text("Добавили приправу грамм 80. Итог 80 грамм.")

    assert parsed.ingredients[0].unit_detected == "g"


@pytest.mark.asyncio
async def test_gemini_provider_includes_correction_hint_on_recipe_retry():
    fake_client = FakeClient()
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: fake_client,
    )

    await parser.parse_recipe_text(
        "говядина 100 г, получилось 80",
        correction_hint="The ingredient name contained the whole sentence.",
    )

    prompt = fake_client.interactions.calls[0]["input"]
    assert "A previous parse was rejected" in prompt
    assert "whole sentence" in prompt


@pytest.mark.asyncio
async def test_gemini_provider_translates_food_query_for_us_search():
    fake_client = FakeClient(TranslationInteraction())
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: fake_client,
    )

    translated = await parser.translate_food_search_query("нежирной говядины")

    assert translated == "lean beef"
    call = fake_client.interactions.calls[0]
    assert "US food-database search" in call["input"]
    assert "нежирной говядины" in call["input"]
    assert "older saved sessions may still contain grammatical inflection" in call["input"]
    assert call["response_format"]["schema"]["required"] == ["search_query"]


@pytest.mark.asyncio
async def test_gemini_provider_accepts_safe_translation_field_variant():
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: FakeClient(LooseTranslationInteraction()),
    )

    assert await parser.translate_food_search_query("говядина") == "lean beef"


@pytest.mark.asyncio
async def test_gemini_provider_accepts_fenced_json_and_name_alias():
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: FakeClient(FencedInteraction()),
    )

    parsed = await parser.parse_recipe_text("chicken breast 500\nfinal 430")

    assert parsed.ingredients[0].raw_name == "chicken breast"
    assert parsed.ingredients[0].confidence == Decimal("1")
    assert parsed.final_weight_g == Decimal("430")


@pytest.mark.asyncio
async def test_gemini_provider_requires_api_key():
    parser = GeminiRecipeParser(api_key=None, model="gemini-test")

    with pytest.raises(GeminiRecipeParserError, match="GEMINI_API_KEY"):
        await parser.parse_recipe_text("chicken breast 500\nfinal 430")


@pytest.mark.asyncio
async def test_gemini_food_review_uses_bounded_schema_and_selected_model():
    interaction = type(
        "ReviewInteraction",
        (),
        {
            "output_text": """{
                "type": "food_bank_review",
                "proposals": [{
                    "kind": "archive_candidate",
                    "source_food_ids": ["known-1"],
                    "suggested_target_id": null,
                    "confidence": 0.7,
                    "reasoning": "Unused candidate",
                    "evidence": {"usage": 0},
                    "warnings": []
                }]
            }"""
        },
    )()
    fake_client = FakeClient(interaction)
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="text-model",
        client_factory=lambda _api_key: fake_client,
    )
    result = await parser.review_food_candidates(
        [{"candidate_kind": "unused", "foods": [{"id": "known-1", "name": "Oats"}]}],
        model="review-model",
    )
    assert result.proposals[0].source_food_ids == ["known-1"]
    call = fake_client.models.calls[0]
    assert call["model"] == "review-model"
    assert "exact_duplicate_merge" in call["config"]["response_json_schema"][
        "properties"
    ]["proposals"]["items"]["properties"]["kind"]["enum"]


@pytest.mark.asyncio
async def test_gemini_food_review_accepts_top_level_proposal_list():
    interaction = type(
        "ReviewInteraction",
        (),
        {
            "output_text": """[{
                "kind": "archive_candidate",
                "source_food_ids": ["known-1"],
                "suggested_target_id": null,
                "confidence": 0.7,
                "reasoning": "Unused candidate",
                "evidence": {"usage": 0},
                "warnings": []
            }]"""
        },
    )()
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="review-model",
        client_factory=lambda _api_key: FakeClient(interaction),
    )

    result = await parser.review_food_candidates(
        [{"candidate_kind": "unused", "foods": [{"id": "known-1"}]}]
    )

    assert result.type == "food_bank_review"
    assert result.proposals[0].source_food_ids == ["known-1"]


@pytest.mark.asyncio
async def test_gemini_food_review_rejects_invented_ids():
    interaction = type(
        "ReviewInteraction",
        (),
        {
            "output_text": """{
                "proposals": [{
                    "kind": "archive_candidate",
                    "source_food_ids": ["invented"],
                    "confidence": 0.7,
                    "reasoning": "No",
                    "evidence": {},
                    "warnings": []
                }]
            }"""
        },
    )()
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="text-model",
        client_factory=lambda _api_key: FakeClient(interaction),
    )
    with pytest.raises(GeminiRecipeParserError, match="unknown food ID"):
        await parser.review_food_candidates(
            [{"candidate_kind": "unused", "foods": [{"id": "known-1"}]}]
        )


@pytest.mark.asyncio
async def test_gemini_provider_ranks_food_matches_from_local_candidates_only():
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: FakeClient(MatchInteraction()),
    )

    result = await parser.rank_food_matches(
        "chiken breast",
        [
            {"food_item_id": "known-1", "canonical_name": "chicken thigh"},
            {"food_item_id": "known-2", "canonical_name": "chicken breast"},
        ],
    )

    assert [suggestion.food_item_id for suggestion in result.suggestions] == ["known-2"]


@pytest.mark.asyncio
async def test_gemini_provider_extracts_nutrition_label_from_image():
    fake_client = FakeClient(LabelInteraction())
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: fake_client,
    )

    result = await parser.extract_nutrition_label(b"fake-image", mime_type="image/jpeg")

    assert result.food_name == "Protein bar"
    assert result.kcal_per_100g == Decimal("402")
    assert result.protein_per_100g == Decimal("31")
    assert result.source_note == "Used the visible per-100g nutrition block."
    call = fake_client.interactions.calls[0]
    assert call["input"][0]["type"] == "text"
    assert call["input"][1]["type"] == "image"
    assert call["input"][1]["mime_type"] == "image/jpeg"


@pytest.mark.asyncio
async def test_gemini_provider_uses_vision_model_for_label_extraction():
    fake_client = FakeClient(LabelInteraction())
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-text",
        vision_model="gemini-vision",
        client_factory=lambda _api_key: fake_client,
    )

    await parser.extract_nutrition_label(b"fake-image", mime_type="image/jpeg")

    call = fake_client.interactions.calls[0]
    assert call["model"] == "gemini-vision"


def test_nutrition_label_prompt_prioritizes_multilingual_per_100g_blocks():
    from app.integrations.gemini.client import NUTRITION_LABEL_PROMPT

    assert "Nutrition Facts" in NUTRITION_LABEL_PROMPT
    assert "per-serving" in NUTRITION_LABEL_PROMPT
    assert "Nutritional value per 100g" in NUTRITION_LABEL_PROMPT
    assert "Warto" in NUTRITION_LABEL_PROMPT
    assert "Valor nutricional por 100g" in NUTRITION_LABEL_PROMPT
    assert "best-effort OCR" in NUTRITION_LABEL_PROMPT
    assert "do not set a nutrient to null when the number is reasonably legible" in (
        NUTRITION_LABEL_PROMPT
    )
    assert "Do not calculate sodium from salt" in NUTRITION_LABEL_PROMPT


def test_recipe_parse_prompt_mentions_russian_total_markers():
    from app.integrations.gemini.client import RECIPE_PARSE_PROMPT

    assert "Итого" in RECIPE_PARSE_PROMPT
    assert "вес готового блюда" in RECIPE_PARSE_PROMPT
    assert "Separate the ingredient list from the cooking method" in RECIPE_PARSE_PROMPT
    assert "Preserve cooking instructions in their original order and line breaks" in (
        RECIPE_PARSE_PROMPT
    )
    assert "temperatures, cooking times" in RECIPE_PARSE_PROMPT
    assert "грамм 80" in RECIPE_PARSE_PROMPT
    assert "получилось 1343" in RECIPE_PARSE_PROMPT
    assert "nominative dictionary form" in RECIPE_PARSE_PROMPT
    assert "нежирная говядина" in RECIPE_PARSE_PROMPT
    assert "plural-only food names such as 'сливки'" in RECIPE_PARSE_PROMPT
    assert "Preserve brand and product names, percentages" in RECIPE_PARSE_PROMPT
    assert "Classify the finished dish, not its individual ingredients" in (
        RECIPE_PARSE_PROMPT
    )
    assert "Meat dishes" in RECIPE_PARSE_PROMPT


def test_recipe_parse_schema_defines_raw_name_as_canonical_nominative_name():
    from app.integrations.gemini.client import RECIPE_PARSE_SCHEMA

    description = RECIPE_PARSE_SCHEMA["properties"]["ingredients"]["items"][
        "properties"
    ]["raw_name"]["description"]

    assert "Canonical ingredient name" in description
    assert "nominative dictionary form" in description


def test_recipe_parse_schema_restricts_recipe_category_to_catalog_options():
    from app.integrations.gemini.client import RECIPE_PARSE_SCHEMA
    from app.models.recipes import RECIPE_CATEGORY_OPTIONS

    category_schema = RECIPE_PARSE_SCHEMA["properties"]["recipe_category"]

    assert category_schema["enum"] == RECIPE_CATEGORY_OPTIONS
    assert "recipe_category" in RECIPE_PARSE_SCHEMA["required"]


@pytest.mark.asyncio
async def test_gemini_provider_normalizes_loose_label_response_values():
    parser = GeminiRecipeParser(
        api_key="test-key",
        model="gemini-test",
        client_factory=lambda _api_key: FakeClient(LooseLabelInteraction()),
    )

    result = await parser.extract_nutrition_label(b"fake-image", mime_type="image/jpeg")

    assert result.basis == "per_100g"
    assert result.confidence == Decimal("0.85")
    assert result.kcal_per_100g == Decimal("174")
    assert result.protein_per_100g == Decimal("6.3")
    assert result.sodium_mg_per_100g is None
    assert any("Ignoring calculated sodium" in warning for warning in result.warnings)

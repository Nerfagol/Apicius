from decimal import Decimal

import pytest

from app.config import Settings
from app.integrations.gemini.client import GeminiRecipeParserError
from app.schemas.llm import ParsedRecipeIngredient, RecipeParseResult
from app.services.recipe_text_parser import (
    FREEFORM_FORMAT_MESSAGE,
    UNRELIABLE_NARRATIVE_MESSAGE,
    FallbackRecipeTextParser,
    RecipeParseError,
    RecipeTextParser,
    normalize_recipe_category,
)

CHICKEN_NARRATIVE = (
    "Куриная грудка 500 г, кабачок 200 г, перец 150 г, лук 100 г, сливки 200 г "
    "и масло 10 г. Курицу и овощи нарезал, немного обжарил, потом добавил сливки, "
    "соль, перец и чеснок. Тушил под крышкой примерно 15 минут. "
    "Готовая масса блюда — 950 г."
)


def test_fallback_parser_extracts_title_comment_ingredients_and_final_weight():
    parsed = FallbackRecipeTextParser().parse(
        """
        title: Chicken with oil
        chicken breast 500
        olive oil 20 g
        final 430
        comment: Pan fried until cooked.
        """
    )

    assert parsed.recipe_title == "Chicken with oil"
    assert parsed.comment == "Pan fried until cooked."
    assert parsed.final_weight_g == Decimal("430")
    assert [(item.raw_name, item.mass_g, item.unit_detected) for item in parsed.ingredients] == [
        ("chicken breast", Decimal("500"), "implicit_g"),
        ("olive oil", Decimal("20"), "g"),
    ]


def test_recipe_category_normalization_uses_only_controlled_values():
    assert normalize_recipe_category(" meat DISHES ") == "Meat dishes"
    assert normalize_recipe_category("main course") == "Other"
    assert normalize_recipe_category(None) == "Other"


def test_fallback_parser_treats_cyrillic_itogo_as_final_weight():
    parsed = FallbackRecipeTextParser().parse(
        """
        title: Chicken
        chicken breast 500
        Итого. 430
        """
    )

    assert parsed.final_weight_g == Decimal("430")
    assert [item.raw_name for item in parsed.ingredients] == ["chicken breast"]


@pytest.mark.parametrize(
    "ingredient_line",
    ["milk 100 ml", "flour 2 cups", "egg 2 pieces", "oil 2 spoons"],
)
def test_fallback_parser_rejects_non_gram_units(ingredient_line):
    with pytest.raises(RecipeParseError, match="grams"):
        FallbackRecipeTextParser().parse(f"{ingredient_line}\nfinal 100")


def test_fallback_parser_requires_at_least_one_ingredient():
    with pytest.raises(RecipeParseError, match="ingredient"):
        FallbackRecipeTextParser().parse("final 430")


def test_fallback_parser_separates_english_instructions_and_ignores_step_units():
    parsed = FallbackRecipeTextParser().parse(
        """Title: Roast chicken
Ingredients:
chicken 500 g
oil 20 g
Final weight: 430 g
Instructions:
1. Heat the oven to 180 C.

2. Cook for 35 minutes and add 2 spoons of water if needed.
"""
    )

    assert [item.raw_name for item in parsed.ingredients] == ["chicken", "oil"]
    assert parsed.final_weight_g == Decimal("430")
    assert parsed.comment == (
        "1. Heat the oven to 180 C.\n\n"
        "2. Cook for 35 minutes and add 2 spoons of water if needed."
    )


def test_fallback_parser_supports_russian_sections_and_final_weight_after_method():
    parsed = FallbackRecipeTextParser().parse(
        """Название: Курица
Ингредиенты:
курица 500 г
масло 20 г
Приготовление:
Запекать 30 минут при 180 C.
Итоговый вес: 430 г
"""
    )

    assert parsed.recipe_title == "Курица"
    assert [item.raw_name for item in parsed.ingredients] == ["курица", "масло"]
    assert parsed.final_weight_g == Decimal("430")
    assert parsed.comment == "Запекать 30 минут при 180 C."


def test_fallback_parser_gives_structured_example_for_unsupported_freeform_recipe():
    with pytest.raises(RecipeParseError, match="could not separate") as exc_info:
        FallbackRecipeTextParser().parse(
            "Cook chicken with oil until golden, then rest before serving."
        )

    assert str(exc_info.value) == FREEFORM_FORMAT_MESSAGE


@pytest.mark.asyncio
async def test_gemini_parsing_preserves_instructions_and_validates_ingredient_units():
    class FakeGemini:
        def __init__(self, unit: str) -> None:
            self.unit = unit

        async def parse_recipe_text(self, text: str) -> RecipeParseResult:
            return RecipeParseResult(
                language="mixed",
                recipe_title="Soup",
                recipe_category="Soups",
                ingredients=[
                    ParsedRecipeIngredient(
                        raw_name="stock",
                        mass_g=Decimal("500"),
                        unit_detected=self.unit,
                    )
                ],
                final_weight_g=Decimal("450"),
                comment="Heat to 90 C.\nSimmer for 20 minutes.",
            )

    settings = Settings(gemini_api_key="test-key")
    parsed = await RecipeTextParser(settings, gemini_parser=FakeGemini("g")).parse(
        "natural recipe"
    )

    assert parsed.comment == "Heat to 90 C.\nSimmer for 20 minutes."
    assert parsed.recipe_category == "Soups"

    with pytest.raises(RecipeParseError, match="Only grams"):
        await RecipeTextParser(settings, gemini_parser=FakeGemini("ml")).parse(
            "natural recipe"
        )


@pytest.mark.asyncio
async def test_gemini_invalid_recipe_category_falls_back_to_other():
    class FakeGemini:
        async def parse_recipe_text(self, text: str) -> RecipeParseResult:
            return RecipeParseResult(
                recipe_title="Chicken",
                recipe_category="Main course",
                ingredients=[
                    ParsedRecipeIngredient(
                        raw_name="chicken",
                        mass_g=Decimal("500"),
                        unit_detected="g",
                    )
                ],
                final_weight_g=Decimal("450"),
            )

    parsed = await RecipeTextParser(
        Settings(gemini_api_key="test-key"), gemini_parser=FakeGemini()
    ).parse("chicken 500 g\nfinal weight 450 g")

    assert parsed.recipe_category == "Other"


@pytest.mark.asyncio
async def test_gemini_retries_malformed_russian_narrative_before_food_matching():
    source = (
        "Загрузили нежирной говядины 1172 грамма немного поджарили в мультиварке "
        "при 120 градусах, добавили приправу грамм 80 и масла 6 грамм. "
        "Тушили 3 часа, потом взвесили и получилось 1343"
    )

    class RetryGemini:
        def __init__(self) -> None:
            self.calls: list[str | None] = []

        async def parse_recipe_text(
            self, text: str, *, correction_hint: str | None = None
        ) -> RecipeParseResult:
            self.calls.append(correction_hint)
            if correction_hint is None:
                return RecipeParseResult(
                    language="ru",
                    recipe_title="говядина в мультиварке",
                    ingredients=[
                        ParsedRecipeIngredient(
                            raw_name=source.rsplit(" ", 1)[0],
                            mass_g=Decimal("1343"),
                            unit_detected="implicit_g",
                        )
                    ],
                    final_weight_g=Decimal("1343"),
                )
            return RecipeParseResult(
                language="ru",
                recipe_title="говядина в мультиварке",
                ingredients=[
                    ParsedRecipeIngredient(
                        raw_name="нежирная говядина",
                        mass_g=Decimal("1172"),
                        unit_detected="грамма",
                    ),
                    ParsedRecipeIngredient(
                        raw_name="приправа",
                        mass_g=Decimal("80"),
                        unit_detected="грамм",
                    ),
                    ParsedRecipeIngredient(
                        raw_name="масло",
                        mass_g=Decimal("6"),
                        unit_detected="грамм",
                    ),
                ],
                final_weight_g=Decimal("1343"),
                comment=(
                    "Немного поджарить в мультиварке при 120 градусах.\n"
                    "Тушить 3 часа, затем взвесить."
                ),
            )

    gemini = RetryGemini()
    parsed = await RecipeTextParser(
        Settings(gemini_api_key="test-key"), gemini_parser=gemini
    ).parse(source)

    assert [item.raw_name for item in parsed.ingredients] == [
        "нежирная говядина",
        "приправа",
        "масло",
    ]
    assert [item.mass_g for item in parsed.ingredients] == [
        Decimal("1172"),
        Decimal("80"),
        Decimal("6"),
    ]
    assert parsed.final_weight_g == Decimal("1343")
    assert parsed.comment
    assert len(gemini.calls) == 2
    assert "gram quantities" in (gemini.calls[1] or "")


@pytest.mark.asyncio
async def test_gemini_stops_unreliable_narrative_instead_of_searching_whole_sentence():
    source = "говядина 1172 грамма, добавить масло 6 грамм, получилось 1000"

    class AlwaysMalformedGemini:
        async def parse_recipe_text(
            self, text: str, *, correction_hint: str | None = None
        ) -> RecipeParseResult:
            return RecipeParseResult(
                language="ru",
                ingredients=[
                    ParsedRecipeIngredient(
                        raw_name=text,
                        mass_g=Decimal("1000"),
                        unit_detected="implicit_g",
                    )
                ],
                final_weight_g=Decimal("1000"),
            )

    with pytest.raises(RecipeParseError) as exc_info:
        await RecipeTextParser(
            Settings(gemini_api_key="test-key"),
            gemini_parser=AlwaysMalformedGemini(),
        ).parse(source)

    assert str(exc_info.value) == UNRELIABLE_NARRATIVE_MESSAGE


@pytest.mark.asyncio
async def test_invalid_gemini_response_retries_comma_separated_russian_recipe():
    class RetryGemini:
        def __init__(self) -> None:
            self.hints: list[str | None] = []

        async def parse_recipe_text(
            self, text: str, *, correction_hint: str | None = None
        ) -> RecipeParseResult:
            self.hints.append(correction_hint)
            if correction_hint is None:
                raise GeminiRecipeParserError("invalid schema")
            return RecipeParseResult(
                language="ru",
                recipe_title="Курица с овощами",
                ingredients=[
                    ParsedRecipeIngredient(
                        raw_name=name,
                        mass_g=mass,
                        unit_detected="г",
                    )
                    for name, mass in (
                        ("Куриная грудка", Decimal("500")),
                        ("кабачок", Decimal("200")),
                        ("перец", Decimal("150")),
                        ("лук", Decimal("100")),
                        ("сливки", Decimal("200")),
                        ("масло", Decimal("10")),
                    )
                ],
                final_weight_g=Decimal("950"),
                comment=(
                    "Курицу и овощи нарезал, немного обжарил, потом добавил сливки, "
                    "соль, перец и чеснок.\n"
                    "Тушил под крышкой примерно 15 минут."
                ),
            )

    gemini = RetryGemini()
    parsed = await RecipeTextParser(
        Settings(gemini_api_key="test-key"), gemini_parser=gemini
    ).parse(CHICKEN_NARRATIVE)

    assert [ingredient.raw_name for ingredient in parsed.ingredients] == [
        "Куриная грудка",
        "кабачок",
        "перец",
        "лук",
        "сливки",
        "масло",
    ]
    assert parsed.final_weight_g == Decimal("950")
    assert "соль, перец и чеснок" in (parsed.comment or "")
    assert len(gemini.hints) == 2
    assert "invalid" in (gemini.hints[1] or "").casefold()


@pytest.mark.asyncio
async def test_invalid_gemini_never_falls_back_to_whole_narrative_as_food():
    class InvalidGemini:
        async def parse_recipe_text(
            self, text: str, *, correction_hint: str | None = None
        ) -> RecipeParseResult:
            raise GeminiRecipeParserError("invalid schema")

    with pytest.raises(RecipeParseError) as exc_info:
        await RecipeTextParser(
            Settings(gemini_api_key="test-key"), gemini_parser=InvalidGemini()
        ).parse(CHICKEN_NARRATIVE)

    assert str(exc_info.value) == UNRELIABLE_NARRATIVE_MESSAGE


@pytest.mark.asyncio
async def test_narrative_without_gemini_requests_structured_input_instead_of_guessing():
    with pytest.raises(RecipeParseError) as exc_info:
        await RecipeTextParser(Settings(gemini_api_key=None)).parse(CHICKEN_NARRATIVE)

    assert str(exc_info.value) == FREEFORM_FORMAT_MESSAGE


@pytest.mark.asyncio
async def test_external_food_query_translates_cyrillic_but_leaves_english_unchanged():
    class TranslationGemini:
        def __init__(self) -> None:
            self.queries: list[str] = []

        async def translate_food_search_query(self, query: str) -> str:
            self.queries.append(query)
            return "lean beef"

    gemini = TranslationGemini()
    parser = RecipeTextParser(
        Settings(gemini_api_key="test-key"), gemini_parser=gemini
    )

    assert await parser.external_food_search_query("нежирной говядины") == "lean beef"
    assert await parser.external_food_search_query("chicken breast") == "chicken breast"
    assert gemini.queries == ["нежирной говядины"]


@pytest.mark.asyncio
async def test_external_food_query_does_not_send_cyrillic_when_translation_is_unavailable():
    parser = RecipeTextParser(Settings(gemini_api_key=None))

    assert await parser.external_food_search_query("говядина") is None


def test_recipe_text_parser_configures_label_ocr_with_vision_model(monkeypatch):
    constructed = {}

    class FakeGeminiRecipeParser:
        def __init__(self, *, api_key, model, vision_model, **timeouts):
            constructed["api_key"] = api_key
            constructed["model"] = model
            constructed["vision_model"] = vision_model

    monkeypatch.setattr(
        "app.services.recipe_text_parser.GeminiRecipeParser",
        FakeGeminiRecipeParser,
    )

    RecipeTextParser(
        Settings(
            gemini_api_key="test-key",
            gemini_model_text="gemini-text",
            gemini_model_vision="gemini-vision",
        )
    )

    assert constructed == {
        "api_key": "test-key",
        "model": "gemini-text",
        "vision_model": "gemini-vision",
    }

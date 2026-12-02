import json
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.integrations.gemini.client import GeminiRecipeParser, GeminiRecipeParserError
from app.services.recipe_text_parser import RecipeTextParser

SOURCE = "куриной грудки 500\nрис 100 г\nмасло 10\nИтого 480"
RESPONSE = {
    "ingredients": [
        {"raw_name": "куриная грудка", "mass_g": 500},
        {"raw_name": "рис", "mass_g": 100, "unit_detected": None},
        {"raw_name": "масло", "mass_g": 10},
    ],
    "final_weight_g": 480,
    "recipe_title": "Курица с рисом",
    "recipe_category": "Meat dishes",
    "comment": ["Обжарить курицу.", "Добавить рис.\nДовести до готовности."],
}


class ResponseClient:
    def __init__(self, payload):
        self.payload = payload
        self.requests = []
        self.aio = SimpleNamespace(interactions=SimpleNamespace(create=self.create),
                                   aclose=self.aclose)

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        return SimpleNamespace(output_text=json.dumps(self.payload))

    async def aclose(self):
        pass

    def close(self):
        pass


def provider(payload):
    client = ResponseClient(payload)
    parser = GeminiRecipeParser(api_key="test", model="test-model", client_factory=lambda _: client)
    return parser, client


async def test_safe_recovery_retains_ai_enrichment_without_correction():
    gemini, client = provider(RESPONSE)
    parser = RecipeTextParser(Settings(_env_file=None, gemini_api_key="test"), gemini)

    result = await parser.parse(SOURCE)

    assert result.recipe_category == "Meat dishes"
    assert result.recipe_title == "Курица с рисом"
    assert [i.raw_name for i in result.ingredients] == ["куриная грудка", "рис", "масло"]
    assert [i.mass_g for i in result.ingredients] == [Decimal("500"), Decimal("100"), Decimal("10")]
    assert [i.unit_detected for i in result.ingredients] == ["implicit_g", "г", "implicit_g"]
    assert result.final_weight_g == Decimal("480")
    assert result.comment == "Обжарить курицу.\nДобавить рис.\nДовести до готовности."
    assert len(client.requests) == 1


@pytest.mark.parametrize("source", [
    "chicken 500\nrice 100 ml\noil 10\nfinal 480",
    "chicken 500\nrice 100 cups\noil 10\nfinal 480",
    "chicken 500\nrice 100 unknown\noil 10\nfinal 480",
    "chicken 500\nrice 100 or 200\noil 10\nfinal 480",
    "chicken 500 then fry\nrice 100\noil 10\nfinal 480",
    "Add chicken 500\nrice 100\noil 10\nfinal 480",
    "chicken -500\nrice 100\noil 10\nfinal 480",
    "chicken 500\nrice 100\noil 0\nfinal 480",
    "chicken 500\nrice 100\noil 10\nunsupported text",
    "chicken 500\nrice 100\noil 10\nfinal 480\nfinal 500",
])
async def test_recovery_never_guesses_units_for_ambiguous_source(source):
    parser, _ = provider(RESPONSE)
    with pytest.raises(GeminiRecipeParserError):
        await parser.parse_recipe_text(source)


@pytest.mark.parametrize("masses", [[500, 101, 10], [100, 500, 10], [500, 100]])
async def test_recovery_requires_exact_ordered_masses_and_count(masses):
    payload = deepcopy(RESPONSE)
    payload["ingredients"] = [{"raw_name": "food", "mass_g": mass} for mass in masses]
    parser, _ = provider(payload)
    with pytest.raises(GeminiRecipeParserError):
        await parser.parse_recipe_text(SOURCE)


@pytest.mark.parametrize("comment", [[], ["one", "", "two"], None, "one\ntwo"])
async def test_comment_normalization_is_lossless(comment):
    payload = deepcopy(RESPONSE)
    for item in payload["ingredients"]:
        item["unit_detected"] = "g"
    payload["comment"] = comment
    parser, _ = provider(payload)
    result = await parser.parse_recipe_text(SOURCE)
    expected = "\n".join(comment) if isinstance(comment, list) else comment
    assert result.comment == expected


@pytest.mark.parametrize("comment", [["one", {"step": "two"}], {"step": "one"}, 123])
async def test_comment_recovery_rejects_non_text_content(comment):
    payload = deepcopy(RESPONSE)
    for item in payload["ingredients"]:
        item["unit_detected"] = "g"
    payload["comment"] = comment
    parser, _ = provider(payload)
    with pytest.raises(GeminiRecipeParserError):
        await parser.parse_recipe_text(SOURCE)


async def test_recovery_does_not_overwrite_provider_detected_non_gram_units():
    payload = deepcopy(RESPONSE)
    payload["ingredients"][1]["unit_detected"] = "ml"
    gemini, client = provider(payload)
    parser = RecipeTextParser(Settings(_env_file=None, gemini_api_key="test"), gemini)
    with pytest.raises(ValueError, match="Only grams"):
        await parser.parse(SOURCE)
    assert len(client.requests) == 1


@pytest.mark.parametrize("line", [
    "milk (ml) 100", "milk [ml] 100", "milk ml 100", "milk (cups) 100",
    "rice ≤ 100", "rice ~ 100", "rice ≈ 100", "rice >= 100", "rice ± 100",
    "about rice 100", "рис примерно 100", "rice -100",
])
@pytest.mark.parametrize("final_unit", ["", " g"])
async def test_ambiguous_prefix_cannot_be_repaired_or_silently_fall_back(line, final_unit):
    payload = {
        "ingredients": [{"raw_name": "food", "mass_g": 100},
                        {"raw_name": "oil", "mass_g": 10}],
        "recipe_category": "Meat dishes",
    }
    gemini, _ = provider(payload)
    parser = RecipeTextParser(Settings(_env_file=None, gemini_api_key="test"), gemini)
    with pytest.raises(ValueError):
        await parser.parse(f"{line}\noil 10 g\nfinal 110{final_unit}")


async def test_food_nouns_are_not_confused_with_implicit_unit_prefixes():
    payload = {"ingredients": [{"raw_name": "quail eggs", "mass_g": 100}],
               "recipe_category": "Other"}
    gemini, client = provider(payload)
    parser = RecipeTextParser(Settings(_env_file=None, gemini_api_key="test"), gemini)
    result = await parser.parse("quail eggs 100\nfinal 90")
    assert result.ingredients[0].unit_detected == "implicit_g"
    assert len(client.requests) == 1

import asyncio

import pytest

from app.config import Settings
from app.integrations.gemini.client import GeminiRecipeParserError
from app.services.recipe_text_parser import RecipeParseError, RecipeTextParser


class SlowParser:
    def __init__(self):
        self.calls = 0
        self.cancelled = False

    async def parse_recipe_text(self, text, **kwargs):
        self.calls += 1
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


async def test_recipe_timeout_uses_safe_fallback_without_second_ai_attempt():
    provider = SlowParser()
    parser = RecipeTextParser(
        Settings(_env_file=None, gemini_api_key="test", gemini_recipe_timeout_seconds=0.02),
        gemini_parser=provider,
    )
    result = await asyncio.wait_for(
        parser.parse("title: Rice\nrice 100 g\nfinal 100 g"), timeout=0.5
    )
    assert result.ingredients[0].raw_name == "rice"
    assert result.final_weight_g == 100
    assert provider.calls == 1 and provider.cancelled


async def test_recipe_timeout_does_not_guess_from_narrative():
    provider = SlowParser()
    parser = RecipeTextParser(
        Settings(_env_file=None, gemini_api_key="test", gemini_recipe_timeout_seconds=0.02),
        gemini_parser=provider,
    )
    with pytest.raises(RecipeParseError):
        await asyncio.wait_for(
            parser.parse("I fried some rice with two eggs and then weighed the whole dish"),
            timeout=0.5,
        )
    assert provider.calls == 1 and provider.cancelled


async def test_format_correction_shares_original_deadline():
    class CorrectionParser(SlowParser):
        async def parse_recipe_text(self, text, **kwargs):
            if self.calls == 0:
                self.calls += 1
                await asyncio.sleep(0.04)
                raise GeminiRecipeParserError("Invalid JSON")
            return await super().parse_recipe_text(text, **kwargs)

    provider = CorrectionParser()
    parser = RecipeTextParser(
        Settings(_env_file=None, gemini_api_key="test", gemini_recipe_timeout_seconds=0.06),
        gemini_parser=provider,
    )
    # A restarted deadline would outlive this overall limit.
    async with asyncio.timeout(0.09):
        result = await parser.parse("rice 100 g\nfinal 100 g")
    assert result.ingredients[0].raw_name == "rice"
    assert provider.calls == 2 and provider.cancelled


async def test_invalid_responses_never_trigger_third_attempt():
    class InvalidParser:
        calls = 0

        async def parse_recipe_text(self, text, **kwargs):
            self.calls += 1
            raise GeminiRecipeParserError("Invalid JSON")

    provider = InvalidParser()
    parser = RecipeTextParser(Settings(_env_file=None, gemini_api_key="test"), provider)
    result = await parser.parse("rice 100 g\nfinal 100 g")
    assert result.ingredients[0].raw_name == "rice" and provider.calls == 2

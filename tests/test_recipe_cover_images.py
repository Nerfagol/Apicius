from __future__ import annotations

import base64
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image

from app.config import Settings
from app.integrations.gemini.image_generator import (
    GeminiRecipeImageGenerator,
    GeminiRecipeImageGeneratorError,
    GeneratedRecipeImage,
    RecipeImageIngredient,
    build_recipe_image_prompt,
)
from app.models.recipes import (
    RecipeCoverSource,
    RecipeFamily,
    RecipeIngredient,
    RecipeVersion,
)
from app.services.recipe_cover_images import (
    RecipeCoverImageError,
    RecipeCoverImageService,
)


def _png_bytes(size: tuple[int, int] = (48, 32)) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, (197, 93, 42)).save(output, format="PNG")
    return output.getvalue()


def test_recipe_image_prompt_prioritizes_faithful_finished_dish():
    prompt = build_recipe_image_prompt(
        title="Layered <pie>",
        category="Main dishes",
        ingredients=[
            RecipeImageIngredient("potatoes", Decimal("500.00")),
            RecipeImageIngredient("minced beef", Decimal("275.50")),
            RecipeImageIngredient("сыр", Decimal("40")),
        ],
        cooking_instructions=(
            "Brown the beef. Layer it under mashed potatoes. "
            "Top with сыр and bake until golden."
        ),
    )

    assert "Faithful representation" in prompt
    assert "completed dish ready to eat" in prompt
    assert "Do not add visible ingredients" in prompt
    assert "central crop-safe area" in prompt
    assert "Title: Layered &lt;pie&gt;" in prompt
    assert "- potatoes: 500 g" in prompt
    assert "- minced beef: 275.5 g" in prompt
    assert "- сыр: 40 g" in prompt
    assert "Top with сыр and bake until golden." in prompt
    assert prompt.count("<recipe_data>") == 1
    assert prompt.count("</recipe_data>") == 1


def test_recipe_image_prompt_uses_empty_input_fallbacks():
    prompt = build_recipe_image_prompt(
        title="Soup",
        category="Soups",
        ingredients=[],
        cooking_instructions=None,
    )

    assert "Ingredients:\nnot specified" in prompt
    assert "Cooking instructions:\nnot specified" in prompt


def test_recipe_image_prompt_bounds_ingredients_on_complete_lines():
    ingredients = [
        RecipeImageIngredient(f"ingredient-{index}-" + "x" * 90, Decimal(index + 1))
        for index in range(35)
    ]
    prompt = build_recipe_image_prompt(
        title="Large recipe",
        category="Other",
        ingredients=ingredients,
        cooking_instructions="Mix.",
    )
    section = prompt.split("Ingredients:\n", 1)[1].split(
        "\n\nCooking instructions:", 1
    )[0]

    assert len(section) <= 2_000
    assert len(section.splitlines()) <= 31
    assert section.endswith("[additional ingredients omitted]")
    assert "ingredient-34" not in section


def test_recipe_image_prompt_preserves_instruction_beginning_and_end():
    instructions = "BEGIN " + "middle " * 700 + " FINAL PLATING"
    prompt = build_recipe_image_prompt(
        title="Long recipe",
        category="Other",
        ingredients=[],
        cooking_instructions=instructions,
    )
    section = prompt.split("Cooking instructions:\n", 1)[1].split(
        "\n</recipe_data>", 1
    )[0]

    assert len(section) <= 4_000
    assert section.startswith("BEGIN")
    assert "[middle instructions omitted]" in section
    assert section.endswith("FINAL PLATING")


@pytest.mark.asyncio
async def test_uploaded_recipe_cover_is_normalized_to_bounded_webp(tmp_path):
    settings = Settings(_env_file=None, upload_dir=str(tmp_path))
    service = RecipeCoverImageService(settings)
    family = RecipeFamily(id=uuid4(), title="Roast tomato soup")

    replacement = await service.replace_with_upload(
        family,
        image_bytes=_png_bytes((1600, 900)),
        declared_mime_type="image/png",
    )

    assert replacement.previous_path is None
    assert family.cover_image_source == RecipeCoverSource.UPLOAD.value
    assert family.cover_image_path == replacement.current_path
    assert family.cover_image_path.startswith(f"recipe-covers/{family.id}/")
    assert family.cover_image_path.endswith(".webp")
    stored_path = service.resolve_path(family.cover_image_path)
    assert stored_path.is_file()
    with Image.open(stored_path) as stored:
        assert stored.format == "WEBP"
        assert stored.size == (1200, 675)


@pytest.mark.asyncio
async def test_recipe_cover_rejects_invalid_or_oversized_uploads(tmp_path):
    settings = Settings(_env_file=None, upload_dir=str(tmp_path))
    service = RecipeCoverImageService(settings)
    family = RecipeFamily(id=uuid4(), title="Soup")

    with pytest.raises(RecipeCoverImageError, match="JPEG, PNG, or WebP"):
        await service.replace_with_upload(
            family,
            image_bytes=b"not an image",
            declared_mime_type="text/plain",
        )

    with pytest.raises(RecipeCoverImageError, match="10 MB"):
        await service.replace_with_upload(
            family,
            image_bytes=b"x" * (10 * 1024 * 1024 + 1),
            declared_mime_type="image/png",
        )


@pytest.mark.asyncio
async def test_generated_cover_uses_latest_recipe_details(tmp_path):
    calls: list[dict] = []

    class RecordingGenerator:
        async def generate(self, **kwargs):
            calls.append(kwargs)
            return GeneratedRecipeImage(image_bytes=_png_bytes(), mime_type="image/png")

    service = RecipeCoverImageService(
        Settings(_env_file=None, upload_dir=str(tmp_path)),
        generator=RecordingGenerator(),
    )
    family = RecipeFamily(id=uuid4(), title="Family fallback", category="Main dishes")
    latest = RecipeVersion(
        title="Пастуший пирог",
        comment="## Method\n1. Brown **beef**.\n2. Top with mash and bake.",
    )
    latest.ingredients = [
        RecipeIngredient(
            raw_text="potatoes",
            resolved_name="Potato",
            mass_g=Decimal("500.00"),
            sort_order=0,
            include_in_calculation=True,
        ),
        RecipeIngredient(
            raw_text="special <sauce>",
            resolved_name=None,
            mass_g=Decimal("75.50"),
            sort_order=1,
            include_in_calculation=False,
        ),
    ]

    await service.replace_with_generated(family, latest)

    assert calls == [
        {
            "title": "Пастуший пирог",
            "category": "Main dishes",
            "ingredients": [
                RecipeImageIngredient("Potato", Decimal("500.00")),
                RecipeImageIngredient("special <sauce>", Decimal("75.50")),
            ],
            "cooking_instructions": "Method\n1. Brown beef.\n2. Top with mash and bake.",
        }
    ]


@pytest.mark.asyncio
async def test_gemini_recipe_cover_generation_returns_first_image_without_review():
    image_bytes = _png_bytes()
    interaction = SimpleNamespace(
        steps=[
            SimpleNamespace(
                type="model_output",
                content=[
                    SimpleNamespace(type="text", text="done"),
                    SimpleNamespace(
                        type="image",
                        data=base64.b64encode(image_bytes).decode("ascii"),
                        mime_type="image/png",
                    ),
                ],
            )
        ]
    )
    calls: list[dict] = []

    class Interactions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return interaction

    client = SimpleNamespace(interactions=Interactions())
    generator = GeminiRecipeImageGenerator(
        api_key="test-key",
        model="gemini-image-test",
        client_factory=lambda _key: client,
    )

    generated = await generator.generate(
        title="Roast tomato soup",
        category="Soups",
        ingredients=[
            RecipeImageIngredient("tomatoes", Decimal("600")),
            RecipeImageIngredient("basil", Decimal("10")),
            RecipeImageIngredient("cream", Decimal("100")),
        ],
        cooking_instructions="Roast tomatoes, blend, then stir in cream.",
    )

    assert generated.image_bytes == image_bytes
    assert generated.mime_type == "image/png"
    assert calls[0]["model"] == "gemini-image-test"
    assert calls[0]["response_format"] == {
        "type": "image",
        "aspect_ratio": "16:9",
    }
    assert "Roast tomato soup" in calls[0]["input"]
    assert "Faithful representation" in calls[0]["input"]
    assert "Do not add visible ingredients" in calls[0]["input"]
    assert "Roast tomatoes, blend, then stir in cream." in calls[0]["input"]


@pytest.mark.asyncio
async def test_gemini_recipe_cover_requires_configuration_and_image_output():
    unconfigured = GeminiRecipeImageGenerator(api_key=None, model="gemini-image-test")
    with pytest.raises(GeminiRecipeImageGeneratorError, match="not configured"):
        await unconfigured.generate(
            title="Soup",
            category="Soups",
            ingredients=[],
            cooking_instructions=None,
        )

    interaction = SimpleNamespace(steps=[])
    client = SimpleNamespace(
        interactions=SimpleNamespace(create=lambda **_kwargs: interaction)
    )
    empty = GeminiRecipeImageGenerator(
        api_key="test-key",
        model="gemini-image-test",
        client_factory=lambda _key: client,
    )
    with pytest.raises(GeminiRecipeImageGeneratorError, match="did not return an image"):
        await empty.generate(
            title="Soup",
            category="Soups",
            ingredients=[],
            cooking_instructions=None,
        )


@pytest.mark.asyncio
async def test_replacing_cover_keeps_old_path_until_commit_cleanup(tmp_path):
    settings = Settings(_env_file=None, upload_dir=str(tmp_path))
    service = RecipeCoverImageService(settings)
    family = RecipeFamily(id=uuid4(), title="Soup")
    first = await service.replace_with_upload(
        family,
        image_bytes=_png_bytes(),
        declared_mime_type="image/png",
    )
    second = await service.replace_with_upload(
        family,
        image_bytes=_png_bytes((64, 64)),
        declared_mime_type="image/png",
    )

    assert second.previous_path == first.current_path
    assert service.resolve_path(first.current_path).exists()
    assert service.resolve_path(second.current_path).exists()
    await service.discard(first.current_path)
    assert not service.resolve_path(first.current_path).exists()


@pytest.mark.asyncio
async def test_pending_recipe_cover_is_private_and_applied_only_explicitly(tmp_path, monkeypatch):
    import app.services.recipe_cover_images as cover_module

    service = RecipeCoverImageService(Settings(_env_file=None, upload_dir=str(tmp_path)))
    owner = uuid4()
    family = RecipeFamily(id=uuid4(), title="Soup")
    pending = await service.prepare_upload(
        owner, image_bytes=_png_bytes(), declared_mime_type="image/png"
    )
    assert family.cover_image_path is None
    data, source = await service.pending_image(pending, owner)
    assert source == RecipeCoverSource.UPLOAD
    assert Image.open(BytesIO(data)).size == (1200, 675)
    for token, user in ((pending, uuid4()), (pending + "bad", owner)):
        with pytest.raises(RecipeCoverImageError):
            await service.pending_image(token, user)
    replacement = await service.apply_pending(family, pending, owner)
    assert family.cover_image_source == "upload"
    assert service.resolve_path(replacement.current_path).is_file()
    # Retain pending until the database commit succeeds.
    assert (await service.pending_image(pending, owner))[0]
    monkeypatch.setattr(cover_module, "PENDING_COVER_MAX_AGE", -1)
    with pytest.raises(RecipeCoverImageError, match="expired"):
        await service.pending_image(pending, owner)
    monkeypatch.setattr(cover_module, "PENDING_COVER_MAX_AGE", 7200)
    await service.discard_pending(pending, owner)
    with pytest.raises(RecipeCoverImageError):
        await service.pending_image(pending, owner)


@pytest.mark.asyncio
async def test_pending_generation_accepts_name_only_and_bounds_drafts(tmp_path):
    calls = []

    class Generator:
        async def generate(self, **kwargs):
            calls.append(kwargs)
            return GeneratedRecipeImage(image_bytes=_png_bytes(), mime_type="image/png")

    service = RecipeCoverImageService(
        Settings(_env_file=None, upload_dir=str(tmp_path)), generator=Generator()
    )
    owner = uuid4()
    with pytest.raises(RecipeCoverImageError, match="name"):
        await service.prepare_generated(
            owner, title="  ", category="Soups", ingredients=[], cooking_instructions=None
        )
    assert not calls
    token = await service.prepare_generated(
        owner, title=" Soup ", category="Soups", ingredients=[], cooking_instructions=None
    )
    assert calls[0]["title"] == "Soup" and calls[0]["ingredients"] == []
    assert (await service.pending_image(token, owner))[1] == RecipeCoverSource.GEMINI
    for _ in range(4):
        await service.prepare_upload(
            owner, image_bytes=_png_bytes(), declared_mime_type="image/png"
        )
    assert len(list((tmp_path / "recipe-cover-drafts" / str(owner)).glob("*.webp"))) == 5
    with pytest.raises(RecipeCoverImageError, match="five pending"):
        await service.prepare_upload(
            owner, image_bytes=_png_bytes(), declared_mime_type="image/png"
        )
    # Preparing replacements must never evict the image already selected in a form.
    assert (await service.pending_image(token, owner))[1] == RecipeCoverSource.GEMINI
    await service.discard_pending(token, owner)
    await service.prepare_upload(owner, image_bytes=_png_bytes(), declared_mime_type="image/png")
    with pytest.raises(RecipeCoverImageError):
        await service.prepare_upload(
            owner, image_bytes=b"not a photo", declared_mime_type="image/png"
        )

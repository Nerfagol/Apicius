from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.recipes import DEFAULT_RECIPE_CATEGORY


class RecipeCoverIngredient(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=200)
    mass_g: Decimal = Field(
        gt=0, le=1_000_000, allow_inf_nan=False, max_digits=10, decimal_places=3
    )

    @field_validator("mass_g")
    @classmethod
    def bounded_decimal_exponent(cls, value: Decimal) -> Decimal:
        # Explicitly bound exponent: decimal_places alone can overflow on extreme exponents.
        if value.as_tuple().exponent < -3:
            raise ValueError("Ingredient grams support at most three decimal places")
        return value


class RecipeCoverGenerateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    category: str = Field(default=DEFAULT_RECIPE_CATEGORY, max_length=100)
    ingredients: list[RecipeCoverIngredient] = Field(default_factory=list, max_length=100)
    cooking_instructions: str | None = Field(default=None, max_length=20_000)


class RecipeCoverSelectionRequest(BaseModel):
    token: str = Field(min_length=1, max_length=1000)

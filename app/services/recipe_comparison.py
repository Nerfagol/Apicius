from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.models.recipes import RecipeIngredient, RecipeVersion


@dataclass(frozen=True)
class RecipeMetricComparison:
    label: str
    unit: str
    left: Decimal | None
    right: Decimal | None
    delta: Decimal | None
    precision: int


@dataclass(frozen=True)
class RecipeIngredientComparison:
    name: str
    left_mass_g: Decimal
    right_mass_g: Decimal
    delta_g: Decimal

    @property
    def change(self) -> str:
        if self.left_mass_g == 0:
            return "added"
        if self.right_mass_g == 0:
            return "removed"
        if self.delta_g > 0:
            return "increased"
        if self.delta_g < 0:
            return "decreased"
        return "unchanged"


@dataclass(frozen=True)
class RecipeVersionComparison:
    left: RecipeVersion
    right: RecipeVersion
    metrics: tuple[RecipeMetricComparison, ...]
    ingredients: tuple[RecipeIngredientComparison, ...]


class RecipeComparisonService:
    def compare(
        self, left: RecipeVersion, right: RecipeVersion
    ) -> RecipeVersionComparison:
        if left.recipe_family_id != right.recipe_family_id:
            raise ValueError("Recipe versions must belong to the same family")
        if left.id == right.id:
            raise ValueError("Choose two different recipe versions")

        metric_specs = (
            ("Final weight", "g", left.final_weight_g, right.final_weight_g, 1),
            ("Calories", "kcal/100 g", left.kcal_per_100g, right.kcal_per_100g, 0),
            ("Protein", "g/100 g", left.protein_per_100g, right.protein_per_100g, 1),
            ("Fat", "g/100 g", left.fat_per_100g, right.fat_per_100g, 1),
            ("Carbs", "g/100 g", left.carbs_per_100g, right.carbs_per_100g, 1),
            ("Fiber", "g/100 g", left.fiber_per_100g, right.fiber_per_100g, 1),
        )
        metrics = tuple(
            RecipeMetricComparison(
                label=label,
                unit=unit,
                left=left_value,
                right=right_value,
                delta=(right_value - left_value)
                if left_value is not None and right_value is not None
                else None,
                precision=precision,
            )
            for label, unit, left_value, right_value, precision in metric_specs
        )

        left_ingredients = self._aggregate_ingredients(left.ingredients)
        right_ingredients = self._aggregate_ingredients(right.ingredients)
        ingredient_rows = []
        for key in left_ingredients.keys() | right_ingredients.keys():
            left_name, left_mass = left_ingredients.get(key, ("", Decimal("0")))
            right_name, right_mass = right_ingredients.get(key, ("", Decimal("0")))
            ingredient_rows.append(
                RecipeIngredientComparison(
                    name=right_name or left_name,
                    left_mass_g=left_mass,
                    right_mass_g=right_mass,
                    delta_g=right_mass - left_mass,
                )
            )

        change_order = {"added": 0, "removed": 1, "increased": 2, "decreased": 3, "unchanged": 4}
        ingredient_rows.sort(key=lambda row: (change_order[row.change], row.name.casefold()))
        return RecipeVersionComparison(
            left=left,
            right=right,
            metrics=metrics,
            ingredients=tuple(ingredient_rows),
        )

    @staticmethod
    def _aggregate_ingredients(
        ingredients: list[RecipeIngredient],
    ) -> dict[tuple[str, str], tuple[str, Decimal]]:
        aggregated: dict[tuple[str, str], tuple[str, Decimal]] = {}
        for ingredient in ingredients:
            name = (ingredient.resolved_name or ingredient.raw_text).strip() or "Unnamed ingredient"
            key = (
                ("food", str(ingredient.food_item_id))
                if ingredient.food_item_id is not None
                else ("name", " ".join(name.casefold().split()))
            )
            current_name, current_mass = aggregated.get(key, (name, Decimal("0")))
            aggregated[key] = (current_name, current_mass + ingredient.mass_g)
        return aggregated

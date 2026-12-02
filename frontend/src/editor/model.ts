import type { Food } from "../types";
export type EditorFood = Food & {
  name?: string;
  candidate_token?: string;
  region?: string;
  serving_description?: string;
  is_archived?: boolean;
};
export type Row = {
  id: string;
  food: EditorFood | null;
  mass: string;
  raw?: string;
};
export type EditorState = {
  title: string;
  category: string;
  weight: string;
  instructions: string;
  planning: string[];
  cover: string;
  rows: Row[];
};
export const nutrientKeys = [
  "kcal_per_100g",
  "protein_per_100g",
  "fat_per_100g",
  "carbs_per_100g",
] as const;
export const nutrientLabels = ["kcal", "Protein", "Fat", "Carbs"];
export const foodName = (food: EditorFood) =>
  food.canonical_name || food.name || "Unnamed product";
export function ingredientNutrition(
  food: EditorFood | null,
  mass: string,
): number[] | null {
  const grams = Number(mass);
  return food && Number.isFinite(grams) && grams > 0
    ? nutrientKeys.map((key) => (Number(food[key] || 0) * grams) / 100)
    : null;
}
export function isAvailableLocalFood(food: EditorFood): boolean {
  return Boolean(
    food.id &&
    !food.candidate_token &&
    !food.fatsecret_candidate &&
    !food.is_candidate &&
    !food.is_archived &&
    food.is_active !== false &&
    !food.superseded_by_food_item_id,
  );
}
export function filterFoods(
  foods: EditorFood[],
  query: string,
  category: string,
  recent: string[],
): EditorFood[] {
  const needle = query.trim().toLocaleLowerCase();
  return foods
    .filter(
      (food) =>
        (!category || category === food.category) &&
        (!needle ||
          [
            foodName(food),
            ...(food.aliases || []).map((alias: any) =>
              typeof alias === "string" ? alias : alias.alias,
            ),
          ].some((name) => String(name).toLocaleLowerCase().includes(needle))),
    )
    .sort((a, b) =>
      needle
        ? foodName(a).localeCompare(foodName(b))
        : Number(recent.includes(b.id)) - Number(recent.includes(a.id)) ||
          foodName(a).localeCompare(foodName(b)),
    );
}
export function validateRecipe(
  state: Pick<EditorState, "title" | "weight" | "rows">,
) {
  const errors: Record<string, string> = {};
  if (!state.title.trim()) errors.title = "Enter a recipe name.";
  if (!Number.isFinite(Number(state.weight)) || Number(state.weight) <= 0)
    errors.final_weight_g = "Enter a final cooked weight greater than 0 g.";
  if (!state.rows.length) errors.ingredients = "Add at least one ingredient.";
  state.rows.forEach((row, i) => {
    if (!row.food) errors[`ingredient_${i + 1}_food`] = "Choose a product.";
    if (!Number.isFinite(Number(row.mass)) || Number(row.mass) <= 0)
      errors[`ingredient_${i + 1}_mass`] =
        "Enter an ingredient amount greater than 0 g.";
  });
  return errors;
}
export function recipeForm(
  state: EditorState,
  action: string,
  csrf: string | null,
) {
  const body = new FormData();
  Object.entries({
    title: state.title,
    category: state.category,
    final_weight_g: state.weight,
    cooking_instructions: state.instructions,
    cover_token: state.cover,
    save_action: action,
    csrf_token: csrf || "",
  }).forEach(([key, value]) => body.set(key, value));
  state.planning.forEach((value) => body.append("planning_labels", value));
  state.rows.forEach((row) => {
    body.append(
      "food_item_ids",
      row.food?.candidate_token ? "" : row.food?.id || "",
    );
    body.append("raw_texts", row.raw ?? (row.food ? foodName(row.food) : ""));
    body.append("masses_g", row.mass);
    body.append(
      "ingredient_sources",
      row.food?.candidate_token ? "fatsecret" : "local",
    );
    body.append("fatsecret_candidate_tokens", row.food?.candidate_token || "");
  });
  return body;
}

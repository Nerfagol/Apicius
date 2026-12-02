import { foodName, isAvailableLocalFood, type EditorFood } from "./model";
export const productKeys = [
  "name",
  "kcal_per_100g",
  "protein_per_100g",
  "fat_per_100g",
  "carbs_per_100g",
  "fiber_per_100g",
] as const;
export function validateProduct(
  values: Record<string, string>,
): Record<string, string> {
  const errors: Record<string, string> = {};
  const name = (values.name || "").trim().replace(/\s+/g, " ");
  if (!name) errors.name = "Enter a product name.";
  else if (Array.from(name).length > 200)
    errors.name = "Use 200 characters or fewer.";
  for (const key of productKeys.slice(1)) {
    const value = (values[key] || "").trim();
    if (!value) {
      if (key !== "fiber_per_100g")
        errors[key] = "Enter a value per 100 g. Zero is allowed.";
    } else if (!Number.isFinite(Number(value)) || Number(value) < 0)
      errors[key] = "Enter a number that is 0 or greater.";
    else if (key !== "kcal_per_100g" && Number(value) > 100)
      errors[key] = "Cannot exceed 100 g per 100 g.";
  }
  return errors;
}
const normalized = (value: string) =>
  value
    .normalize("NFKC")
    .toLocaleLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim()
    .replace(/\s+/g, " ");
export function similarFoods(foods: EditorFood[], name: string): EditorFood[] {
  const query = normalized(name);
  if (query.length < 2) return [];
  const terms = query.split(" ");
  const seen = new Set<string>();
  return foods
    .flatMap((food) => {
      if (!isAvailableLocalFood(food) || seen.has(food.id)) return [];
      seen.add(food.id);
      const names = [
        foodName(food),
        ...(food.aliases || []).map((alias: any) =>
          typeof alias === "string" ? alias : alias.alias || "",
        ),
      ].map(normalized);
      const score = names.some((n) => n === query)
        ? 0
        : names.some((n) => n.startsWith(query))
          ? 1
          : names.some((n) => terms.every((term) => n.includes(term)))
            ? 2
            : 3;
      return score < 3 ? [{ food, score }] : [];
    })
    .sort(
      (a, b) =>
        a.score - b.score || foodName(a.food).localeCompare(foodName(b.food)),
    )
    .slice(0, 3)
    .map((result) => result.food);
}

/** Display precision only: never use formatted values for edits or calculations. */
const calories = new Intl.NumberFormat("en-GB", {
  useGrouping: false,
  minimumFractionDigits: 0,
  maximumFractionDigits: 0,
});
const grams = new Intl.NumberFormat("en-GB", {
  useGrouping: false,
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
export function formatFoodNutrient(value: unknown, nutrient: string): string {
  if (value == null || (typeof value === "string" && value.trim() === ""))
    return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  return (nutrient === "kcal_per_100g" ? calories : grams).format(number);
}

import { expect, test } from "vitest";
import { validateProduct, similarFoods } from "./product-input";
const valid = {
  name: "Milk",
  kcal_per_100g: "0",
  protein_per_100g: "0",
  fat_per_100g: "0",
  carbs_per_100g: "0",
  fiber_per_100g: "",
};
test("zero values and omitted fibre are valid while missing and out-of-range fields are specific", () => {
  expect(validateProduct(valid)).toEqual({});
  expect(
    validateProduct({
      ...valid,
      name: "  ",
      protein_per_100g: "101",
      fat_per_100g: "-1",
      carbs_per_100g: "",
    }),
  ).toMatchObject({
    name: expect.any(String),
    protein_per_100g: expect.stringContaining("100"),
    fat_per_100g: expect.any(String),
    carbs_per_100g: expect.any(String),
  });
  expect(
    validateProduct({ ...valid, fiber_per_100g: "Infinity" }),
  ).toHaveProperty("fiber_per_100g");
});
test("similar products match names or bilingual aliases, exclude unavailable/candidate foods, and stay bounded", () => {
  const food = {
    id: "milk",
    canonical_name: "Milk",
    aliases: [{ alias: "молоко" }],
  } as any;
  const foods = [
    food,
    { ...food, id: "archive", is_archived: true },
    { ...food, id: "old", superseded_by_food_item_id: "milk" },
    { ...food, id: "", candidate_token: "external" },
    { ...food, id: "oat", canonical_name: "Oat milk" },
  ];
  expect(similarFoods(foods, " МОЛОКО ").map((f) => f.id)).toEqual([
    "milk",
    "oat",
  ]);
  expect(similarFoods(foods, "Milk")[0].id).toBe("milk");
  expect(similarFoods(foods, "m")).toEqual([]);
  expect(
    similarFoods(
      Array.from({ length: 10 }, (_, i) => ({ ...food, id: String(i) })),
      "milk",
    ),
  ).toHaveLength(3);
});

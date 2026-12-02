import { describe, it, expect } from "vitest";
import {
  ingredientNutrition,
  filterFoods,
  validateRecipe,
  recipeForm,
} from "./model";
const food: any = {
  id: "rice",
  canonical_name: "Rice",
  aliases: [{ alias: "рис" }],
  category: "Grains",
  kcal_per_100g: "350",
  protein_per_100g: "7",
  fat_per_100g: "1",
  carbs_per_100g: "80",
};
describe("recipe editor domain", () => {
  it("preserves submitted ingredient aliases and empty raw text on untouched rows", () => {
    const state = {
      title: "Rice bowl",
      category: "Other",
      weight: "100",
      instructions: "",
      planning: [],
      cover: "",
      rows: [
        { id: "alias", food, mass: "25", raw: "рис длиннозерный" },
        { id: "empty", food, mass: "10", raw: "" },
        { id: "new", food, mass: "5" },
      ],
    };
    expect(
      recipeForm(state, "update_current", "csrf").getAll("raw_texts"),
    ).toEqual(["рис длиннозерный", "", "Rice"]);
  });

  it("calculates ingredient nutrition for entered grams and ignores invalid masses", () => {
    expect(ingredientNutrition(food, "25")).toEqual([87.5, 1.75, 0.25, 20]);
    expect(ingredientNutrition(food, "-1")).toBeNull();
  });
  it("searches aliases and keeps category and recent filters deterministic", () => {
    expect(filterFoods([food], "РИС", "Grains", [])).toEqual([food]);
    expect(filterFoods([food], "", "Other", [])).toEqual([]);
  });
  it("requires positive grams and complete ingredient selection", () => {
    const errors = validateRecipe({
      title: "",
      weight: "0",
      rows: [{ id: "r", food: null, mass: "-5" }],
    });
    expect(Object.keys(errors)).toEqual([
      "title",
      "final_weight_g",
      "ingredient_1_food",
      "ingredient_1_mass",
    ]);
  });
  it("preserves signed review tokens without creating external foods before saving", () => {
    const data = recipeForm(
      {
        title: "Soup",
        category: "Other",
        weight: "100",
        instructions: "**Boil**",
        planning: [],
        cover: "cover",
        rows: [
          {
            id: "r",
            food: {
              ...food,
              id: "",
              name: "External",
              candidate_token: "signed",
            },
            mass: "25",
          },
        ],
      },
      "save_new",
      "csrf",
    );
    expect(data.get("fatsecret_candidate_tokens")).toBe("signed");
    expect(data.get("ingredient_sources")).toBe("fatsecret");
    expect(data.get("save_action")).toBe("save_new");
    expect(data.get("cover_token")).toBe("cover");
  });
});

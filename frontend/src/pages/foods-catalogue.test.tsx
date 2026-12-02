import { afterEach, beforeEach, expect, test } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import Foods from "./foods";
import type { PageDocument } from "../types";

const oats = {
  id: "oats",
  canonical_name: "Oats",
  emoji: "🌾",
  category: "Grains",
  state: "raw",
  source: "manual",
  kcal_per_100g: "380.6000",
  protein_per_100g: "13.4567",
  fat_per_100g: "7.0000",
  carbs_per_100g: "68.0400",
  fiber_per_100g: "2.4567",
  aliases: [
    { id: "en", alias: "Porridge oats" },
    { id: "ru", alias: "Овсяные хлопья" },
  ],
};
const milk = {
  ...oats,
  id: "milk",
  canonical_name: "Milk",
  category: "Dairy",
  state: "liquid",
  source: "label",
  aliases: [],
  fiber_per_100g: null,
};
function page(
  foods: Record<string, any>[] = [oats, milk],
  role: "member" | "readonly" = "member",
): PageDocument {
  return {
    schema_version: 1,
    page: "foods",
    user: { id: "catalogue-test", display_name: "Alex", role },
    csrf_token: null,
    capabilities: {},
    data: {
      foods,
      categories: ["Grains", "Dairy"],
      catalog_view: "active",
      usage_map: { oats: { recipe_versions: 3 } },
    },
  };
}
beforeEach(() => {
  window.history.replaceState({}, "", "/foods");
  sessionStorage.clear();
});
afterEach(cleanup);

test.each(["pOrRiDgE", "оВсЯнЫе", "OATS"])(
  "finds a canonical food once through a case-insensitive synonym: %s",
  (query) => {
    render(<Foods document={page()} />);
    fireEvent.change(screen.getByRole("searchbox"), {
      target: { value: query },
    });
    expect(screen.getAllByRole("link", { name: /Oats/ })).toHaveLength(1);
    expect(
      screen.queryByRole("link", { name: /Milk/ }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("1 foods");
  },
);

test("category, source and state remain searchable and category filters combine with synonyms", () => {
  render(<Foods document={page()} />);
  for (const query of ["DAIRY", "lAbEl", "LIQUID"]) {
    fireEvent.change(screen.getByRole("searchbox"), {
      target: { value: query },
    });
    expect(screen.getByRole("link", { name: /Milk/ })).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /Oats/ }),
    ).not.toBeInTheDocument();
  }
  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: "хлопья" },
  });
  fireEvent.change(screen.getByLabelText("Category"), {
    target: { value: "Dairy" },
  });
  expect(screen.getByText(/No matching foods/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  expect(screen.getAllByRole("link", { name: /Oats|Milk/ })).toHaveLength(2);
});

test("sortable nutrition columns compare raw values before rounding and reverse direction", () => {
  render(
    <Foods
      document={page([
        { ...oats, canonical_name: "A higher", kcal_per_100g: "380.64" },
        { ...milk, canonical_name: "Z lower", kcal_per_100g: "380.61" },
      ])}
    />,
  );
  const kcalSort = screen.getByRole("button", { name: "Sort by kcal" });
  fireEvent.click(kcalSort);
  expect(
    screen
      .getAllByRole("link", { name: /higher|lower/ })
      .map((a) => a.textContent),
  ).toEqual([
    expect.stringContaining("Z lower"),
    expect.stringContaining("A higher"),
  ]);
  expect(kcalSort).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(kcalSort);
  expect(
    screen.getAllByRole("link", { name: /higher|lower/ })[0],
  ).toHaveTextContent("A higher");
});

test("compact rows keep all nutrient precision and food context while readonly cannot create", () => {
  render(
    <Foods document={page([{ ...oats, is_archived: true }], "readonly")} />,
  );
  const row = screen.getByRole("article", { name: "Oats" });
  for (const value of ["381", "13.5", "7.0", "68.0", "2.5"])
    expect(
      within(row).getByText(value, { selector: "dd" }),
    ).toBeInTheDocument();
  for (const label of [
    "kcal",
    "Protein (g)",
    "Fat (g)",
    "Carbs (g)",
    "Fibre (g)",
  ])
    expect(
      within(row).getByText(label, { selector: "dt" }),
    ).toBeInTheDocument();
  expect(row).toHaveTextContent("Grains · raw · manual · 3 recipes");
  expect(row).toHaveTextContent("archived");
  expect(
    screen.queryByRole("button", { name: "Add food" }),
  ).not.toBeInTheDocument();
});

test("unknown URL sort values safely fall back to names", () => {
  window.history.replaceState(
    {},
    "",
    "/foods?sort=unexpected&direction=invalid",
  );
  render(<Foods document={page()} />);
  expect(screen.getByLabelText("Sort by")).toHaveValue("name");
  expect(
    screen.getAllByRole("link", { name: /Oats|Milk/ })[0],
  ).toHaveTextContent("Milk");
});

test("optional fibre stays last when sorting ascending or descending", () => {
  render(<Foods document={page()} />);
  fireEvent.change(screen.getByLabelText("Sort by"), {
    target: { value: "fibre" },
  });
  expect(
    screen.getAllByRole("link", { name: /Oats|Milk/ })[0],
  ).toHaveTextContent("Oats");
  fireEvent.click(
    screen.getByRole("button", { name: "Reverse sort direction" }),
  );
  expect(
    screen.getAllByRole("link", { name: /Oats|Milk/ })[0],
  ).toHaveTextContent("Oats");
});

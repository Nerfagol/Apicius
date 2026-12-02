import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import Recipes from "./recipes";
import type { PageDocument, Role } from "../types";

function recipe(role: Role = "readonly"): PageDocument {
  return {
    schema_version: 1,
    page: "version_detail",
    user: { id: "cook", display_name: "Cook", role },
    csrf_token: null,
    capabilities: { telegram: true, fatsecret_export: true },
    data: {
      version: {
        id: "v1",
        recipe_family_id: "f1",
        title: "Суп / Household soup",
        version_number: 1,
        status: "confirmed",
        final_weight_g: "500",
        comment: '<img src=x onerror="alert(1)">UNSAFE RAW SOURCE',
        ingredients: [
          {
            id: "i1",
            raw_text: "Raw carrot",
            resolved_name: "Морковь / Carrot",
            mass_g: "125.5",
          },
          { id: "i2", raw_text: "Вода / Water", mass_g: "300" },
        ],
      },
      instruction_display_html:
        "<ol><li>Нарезать <strong>морковь</strong>.</li><li>Simmer &lt;img src=x onerror=alert(1)&gt;.</li></ol>",
    },
  };
}
afterEach(() => window.history.replaceState(null, "", "/"));
test("readonly normal read view links to the saved version's cooking view", () => {
  window.history.replaceState(null, "", "/versions/v1");
  render(<Recipes document={recipe()} />);
  expect(screen.getByRole("link", { name: "Cooking view" })).toHaveAttribute(
    "href",
    "/versions/v1?cook=1",
  );
  expect(
    screen.getByRole("heading", { name: "Share and export" }),
  ).toBeVisible();
});
test.each(["readonly", "member", "admin"] as const)(
  "%s cooking view shows grams and safe instructions without workflow controls",
  (role) => {
    window.history.replaceState(null, "", "/versions/v1?cook=1");
    const { container, unmount } = render(<Recipes document={recipe(role)} />);
    expect(
      screen.getByRole("heading", { level: 1, name: "Суп / Household soup" }),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: /Back to recipe/ }),
    ).toHaveAttribute("href", "/versions/v1");
    const ingredients = screen.getByRole("region", { name: "Ingredients" });
    expect(within(ingredients).getByText("Морковь / Carrot")).toBeVisible();
    expect(within(ingredients).getByText("125.5 g")).toBeVisible();
    expect(within(ingredients).getByText("300 g")).toBeVisible();
    expect(container.querySelector("ol strong")).toHaveTextContent("морковь");
    expect(container.querySelector("img, script, form")).toBeNull();
    expect(screen.queryByText(/UNSAFE RAW SOURCE/)).not.toBeInTheDocument();
    expect(
      screen.queryByText(
        /Share and export|Edit recipe|Recalculate|Confirm recipe|FatSecret/,
      ),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(window.document.body).toHaveClass("react-cooking-view");
    unmount();
    expect(window.document.body).not.toHaveClass("react-cooking-view");
  },
);
test("cooking view safely handles missing instructions and ingredients", () => {
  window.history.replaceState(null, "", "/versions/v1?cook=1");
  const doc = recipe();
  delete doc.data.instruction_display_html;
  doc.data.version.ingredients = [];
  render(<Recipes document={doc} />);
  expect(screen.getByText("No cooking instructions saved.")).toBeVisible();
  expect(screen.getByText("No ingredients saved.")).toBeVisible();
  expect(screen.queryByText(/UNSAFE RAW SOURCE/)).not.toBeInTheDocument();
});

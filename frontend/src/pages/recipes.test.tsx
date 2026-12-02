import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { setDocument } from "../api";
import Recipes from "./recipes";
import type { PageDocument, Role } from "../types";
const family = {
  id: "f1",
  title: "Household soup",
  category: "Soups",
  is_archived: false,
  tag_names: [],
  planning_label_names: [],
  versions: [
    {
      id: "v1",
      title: "Original soup",
      version_number: 1,
      status: "needs_clarification",
      final_weight_g: "500",
      kcal_per_100g: "100",
      protein_per_100g: "5",
      fat_per_100g: "2",
      carbs_per_100g: "12",
    },
  ],
};
const document: PageDocument = {
  schema_version: 1,
  page: "recipes",
  data: {
    families: [family],
    recipe_categories: ["Soups"],
    recipe_planning_labels: [],
  },
  user: { id: "reader", display_name: "Reader", role: "readonly" },
  csrf_token: null,
  capabilities: {},
};

function renderCatalogue(role: Role, versions = family.versions) {
  const catalogue: PageDocument = {
    ...document,
    user: { ...document.user!, role },
    csrf_token: "catalogue-csrf",
    data: { ...document.data, families: [{ ...family, versions }] },
  };
  setDocument(catalogue);
  render(<Recipes document={catalogue} />);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

test("readonly catalogue shows exact status and all five metrics without mutation controls", () => {
  render(<Recipes document={document} />);
  expect(screen.getByText("needs clarification")).toBeVisible();
  for (const label of ["Weight", "kcal", "Protein", "Fat", "Carbs"])
    expect(screen.getByText(label)).toBeVisible();
  expect(
    screen.queryByRole("button", { name: /delete/i }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Manage Household soup" }),
  ).not.toBeInTheDocument();
});

test.each(["member", "admin"] as const)(
  "%s can review the copy name and cancel without posting",
  async (role) => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    renderCatalogue(role);
    const manage = screen.getByRole("button", {
      name: "Manage Household soup",
    });
    await userEvent.click(manage);
    await userEvent.click(screen.getByRole("button", { name: "Copy Recipe" }));

    const dialog = screen.getByRole("dialog", { name: "Copy Recipe" });
    expect(within(dialog).getByText(/Copy of Household soup/)).toBeVisible();
    expect(fetchMock).not.toHaveBeenCalled();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Cancel" }),
    );

    expect(dialog).not.toBeInTheDocument();
    await waitFor(() => expect(manage).toHaveFocus());
    expect(fetchMock).not.toHaveBeenCalled();
  },
);

test("copy confirmation posts the family with CSRF and prevents a repeat while pending", async () => {
  const fetchMock = vi.fn<typeof fetch>(() => new Promise(() => {}));
  vi.stubGlobal("fetch", fetchMock);
  renderCatalogue("member");
  await userEvent.click(
    screen.getByRole("button", { name: "Manage Household soup" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Copy Recipe" }));

  const dialog = screen.getByRole("dialog", { name: "Copy Recipe" });
  const confirm = within(dialog).getByRole("button", { name: "Confirm" });
  await userEvent.click(confirm);
  expect(confirm).toBeDisabled();
  await userEvent.keyboard("{Escape}");
  expect(dialog).toBeVisible();
  await userEvent.click(confirm);

  expect(fetchMock).toHaveBeenCalledTimes(1);
  const [url, options] = fetchMock.mock.calls[0];
  expect(url).toBe("/recipes/f1/copy");
  expect(options?.method).toBe("POST");
  expect(new Headers(options?.headers).get("X-CSRF-Token")).toBe(
    "catalogue-csrf",
  );
  expect((options?.body as FormData).get("csrf_token")).toBe("catalogue-csrf");
});

test("families with no saved version have no copy action", async () => {
  renderCatalogue("member", []);
  await userEvent.click(
    screen.getByRole("button", { name: "Manage Household soup" }),
  );

  expect(screen.getByRole("dialog", { name: "Household soup" })).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Copy Recipe" }),
  ).not.toBeInTheDocument();
});

test("history preserves each saved title and exposes per-version actions only to members", () => {
  render(
    <Recipes
      document={{
        ...document,
        page: "recipe_detail",
        data: { family },
        user: { ...document.user!, role: "member" },
      }}
    />,
  );
  expect(screen.getByRole("link", { name: "Original soup" })).toHaveAttribute(
    "href",
    "/versions/v1",
  );
  expect(
    screen.getByRole("button", { name: /delete version 1/i }),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Delete recipe" }),
  ).not.toBeInTheDocument();
});
test("read view retains saved export errors and ingredient nutrition", () => {
  render(
    <Recipes
      document={{
        ...document,
        page: "version_detail",
        data: {
          version: {
            ...family.versions[0],
            recipe_family_id: "f1",
            family,
            ingredients: [
              {
                id: "i1",
                food_item_id: "food1",
                raw_text: "Apple",
                mass_g: "100",
                kcal_contribution: "52",
              },
            ],
          },
          foods: {
            food1: {
              kcal_per_100g: "52",
              protein_per_100g: "1",
              fat_per_100g: "0.2",
              carbs_per_100g: "14",
            },
          },
          fatsecret_export: {
            status: "failed",
            error_message: "Provider rejected this export",
          },
        },
      }}
    />,
  );
  expect(screen.getByText("Provider rejected this export")).toBeVisible();
  expect(screen.getByText(/52 kcal contributed/)).toBeVisible();
});

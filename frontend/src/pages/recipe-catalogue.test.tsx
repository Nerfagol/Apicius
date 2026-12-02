import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test } from "vitest";
import Recipes from "./recipes";
import type { PageDocument } from "../types";

const doc: PageDocument = {
  schema_version: 1,
  page: "recipes",
  csrf_token: null,
  user: { id: "recipe-reader", display_name: "Reader", role: "readonly" },
  capabilities: {},
  data: {
    recipe_categories: ["Soups", "Salads"],
    available_recipe_tags: ["Family"],
    recipe_planning_labels: ["Cook soon"],
    families: [
      {
        id: "f1",
        title: "Борщ / Soup",
        category: "Soups",
        tag_names: ["Family"],
        planning_label_names: ["Cook soon"],
        is_archived: false,
      },
      {
        id: "f2",
        title: "Apple salad",
        category: "Salads",
        tag_names: [],
        planning_label_names: [],
        is_archived: false,
      },
    ],
  },
};
beforeEach(() => {
  sessionStorage.clear();
  window.history.replaceState(null, "", "/recipes");
});
afterEach(() => {
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
});

test("recipe deep-link filters apply before rendering and preserve unrelated query keys", async () => {
  window.history.replaceState(
    null,
    "",
    "/recipes?view=all&q=БОРЩ&category=Soups&sort=name&tag=Family&planning=Cook+soon&recipe_saved=1",
  );
  render(<Recipes document={doc} />);
  expect(screen.getByRole("searchbox", { name: "Search recipes" })).toHaveValue(
    "БОРЩ",
  );
  expect(screen.getByRole("combobox", { name: "Category" })).toHaveValue(
    "Soups",
  );
  expect(screen.getByRole("combobox", { name: "Sort" })).toHaveValue("name");
  expect(
    screen.queryByRole("link", { name: "Apple salad" }),
  ).not.toBeInTheDocument();
  await userEvent.click(screen.getByText("Tags and planning filters"));
  expect(screen.getByRole("combobox", { name: "Tag" })).toHaveValue("Family");
  expect(screen.getByRole("combobox", { name: "Planning" })).toHaveValue(
    "Cook soon",
  );
  await userEvent.selectOptions(
    screen.getByRole("combobox", { name: "Sort" }),
    "protein",
  );
  const query = new URLSearchParams(window.location.search);
  expect(query.get("sort")).toBe("protein");
  expect(query.get("view")).toBe("all");
  expect(query.get("recipe_saved")).toBe("1");
});

test("recipe catalogue remembers filters on a normal return and isolates user accounts", async () => {
  const first = render(<Recipes document={doc} />);
  await userEvent.type(
    screen.getByRole("searchbox", { name: "Search recipes" }),
    "salad",
  );
  first.unmount();
  window.history.replaceState(null, "", "/recipes");
  const second = render(<Recipes document={doc} />);
  expect(screen.getByRole("searchbox", { name: "Search recipes" })).toHaveValue(
    "salad",
  );
  expect(
    screen.queryByRole("link", { name: "Борщ / Soup" }),
  ).not.toBeInTheDocument();
  second.unmount();
  window.history.replaceState(null, "", "/recipes");
  render(
    <Recipes
      document={{ ...doc, user: { ...doc.user!, id: "another-reader" } }}
    />,
  );
  expect(screen.getByRole("searchbox", { name: "Search recipes" })).toHaveValue(
    "",
  );
  expect(screen.getByRole("link", { name: "Борщ / Soup" })).toBeVisible();
});

test("home recent recipes ignore catalogue filter queries and never rewrite the home URL", () => {
  window.history.replaceState(null, "", "/?q=absent&sort=name");
  render(
    <Recipes
      document={{
        ...doc,
        page: "dashboard",
        data: { ...doc.data, recent_families: doc.data.families },
      }}
    />,
  );
  expect(screen.getByRole("link", { name: "Борщ / Soup" })).toBeVisible();
  expect(screen.getByRole("link", { name: "Apple salad" })).toBeVisible();
  expect(window.location.search).toBe("?q=absent&sort=name");
});

test("unknown sort queries fall back to the default recipe sort", () => {
  window.history.replaceState(null, "", "/recipes?sort=unknown");
  render(<Recipes document={doc} />);
  expect(screen.getByRole("combobox", { name: "Sort" })).toHaveValue("updated");
});

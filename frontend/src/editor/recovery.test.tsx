import { StrictMode } from "react";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import RecipeEditor from "../pages/editor";
import type { PageDocument } from "../types";
import { submitForm } from "../api";
vi.mock("../api", () => ({ jsonRequest: vi.fn(), submitForm: vi.fn() }));
const rice = {
  id: "rice",
  canonical_name: "Rice",
  category: "Grains",
  emoji: "",
  source: "manual",
  state: "raw",
};
const oats = { ...rice, id: "oats", canonical_name: "Oats" };
const page: PageDocument = {
  schema_version: 1,
  page: "recipe_new",
  csrf_token: "secret",
  user: { id: "recovery-member", display_name: "Member", role: "member" },
  capabilities: {},
  data: {
    editor_is_new: true,
    all_foods: [rice, oats],
    recipe_categories: ["Other", "Soup"],
    recipe_planning_labels: ["Batch cooking"],
    draft_form: {
      title: "Bowl",
      cover_token: "cover-secret",
      final_weight_g: "100",
      ingredients: [
        { id: "one", food_item_id: "rice", mass_g: "25", raw_text: "рис" },
        { id: "two", food_item_id: "oats", mass_g: "75" },
      ],
    },
  },
};
afterEach(() => vi.restoreAllMocks());
const edit = (value: string) =>
  fireEvent.change(screen.getByLabelText("Recipe name"), { target: { value } });
const pause = () => new Promise((resolve) => setTimeout(resolve, 650));
beforeEach(() => {
  localStorage.clear();
  vi.mocked(submitForm).mockReset();
});
it("offers a refreshed draft without applying or overwriting it until Restore", async () => {
  const first = render(
    <StrictMode>
      <RecipeEditor document={page} />
    </StrictMode>,
  );
  edit("Recovered bowl");
  fireEvent.change(screen.getByLabelText("Category"), {
    target: { value: "Soup" },
  });
  fireEvent.change(screen.getByLabelText("Cooked recipe weight in grams"), {
    target: { value: "120" },
  });
  fireEvent.click(screen.getByText("Planning"));
  fireEvent.click(screen.getByLabelText("Batch cooking"));
  fireEvent.click(screen.getByRole("button", { name: "Edit source" }));
  fireEvent.change(screen.getByLabelText("Cooking instructions source"), {
    target: { value: "Boil slowly" },
  });
  await pause();
  first.unmount();
  render(
    <StrictMode>
      <RecipeEditor document={page} />
    </StrictMode>,
  );
  expect(
    await screen.findByRole("button", { name: "Restore draft" }),
  ).toBeVisible();
  expect(screen.getByLabelText("Recipe name")).toHaveValue("Bowl");
  edit("Replacement");
  await pause();
  expect(Object.values(localStorage).join("")).toContain("Recovered bowl");
  expect(Object.values(localStorage).join("")).not.toContain("Replacement");
  fireEvent.click(screen.getByRole("button", { name: "Restore draft" }));
  expect(screen.getByLabelText("Recipe name")).toHaveValue("Recovered bowl");
  expect(screen.getAllByLabelText("Amount (g)")[0]).toHaveValue(25);
  expect(screen.getByLabelText("Category")).toHaveValue("Soup");
  expect(screen.getByLabelText("Cooked recipe weight in grams")).toHaveValue(
    120,
  );
  expect(screen.getByLabelText("Batch cooking")).toBeChecked();
  expect(
    screen.getByRole("textbox", { name: "Cooking instructions" }),
  ).toHaveTextContent("Boil slowly");
});
it("isolates users and version scopes and clears discarded offers", async () => {
  const first = render(<RecipeEditor document={page} />);
  edit("Private bowl");
  await pause();
  first.rerender(
    <RecipeEditor
      document={{ ...page, user: { ...page.user!, id: "someone-else" } }}
    />,
  );
  expect(
    screen.queryByRole("button", { name: "Restore draft" }),
  ).not.toBeInTheDocument();
  expect(screen.getByLabelText("Recipe name")).toHaveValue("Bowl");
  first.rerender(
    <RecipeEditor
      document={{
        ...page,
        data: {
          ...page.data,
          editor_is_new: false,
          version: { id: "other-version" },
        },
      }}
    />,
  );
  expect(
    screen.queryByRole("button", { name: "Restore draft" }),
  ).not.toBeInTheDocument();
  first.rerender(<RecipeEditor document={page} />);
  fireEvent.click(await screen.findByRole("button", { name: "Discard draft" }));
  first.unmount();
  render(<RecipeEditor document={page} />);
  expect(
    screen.queryByRole("button", { name: "Restore draft" }),
  ).not.toBeInTheDocument();
});
it("retains validation failures, persists no tokens/payloads, and re-resolves foods", async () => {
  const first = render(<RecipeEditor document={page} />);
  edit("Edited bowl");
  await pause();
  vi.mocked(submitForm).mockResolvedValue({
    ...page,
    data: { ...page.data, draft_errors: { recipe: "Try again" } },
  });
  fireEvent.click(screen.getByRole("button", { name: "Create Recipe" }));
  await waitFor(() => expect(screen.getByText("Try again")).toBeVisible());
  const stored = Object.values(localStorage).join("");
  expect(stored).toContain("Edited bowl");
  expect(stored).not.toContain("secret");
  expect(stored).not.toContain("canonical_name");
  first.unmount();
  render(
    <RecipeEditor
      document={{ ...page, data: { ...page.data, all_foods: [oats] } }}
    />,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Restore draft" }));
  expect(screen.getByRole("button", { name: "Choose product" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Change Oats" })).toBeVisible();
});
it("undoes the last removed full row in place and focuses its mass", async () => {
  render(<RecipeEditor document={page} />);
  fireEvent.click(screen.getByRole("button", { name: "Delete ingredient 1" }));
  expect(
    screen.queryByRole("button", { name: "Change Rice" }),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Undo removal" }));
  const rows = screen.getAllByRole("article");
  expect(
    within(rows[0]).getByRole("button", { name: "Change Rice" }),
  ).toBeVisible();
  expect(within(rows[0]).getByLabelText("Amount (g)")).toHaveValue(25);
  await waitFor(() =>
    expect(within(rows[0]).getByLabelText("Amount (g)")).toHaveFocus(),
  );
  fireEvent.click(screen.getByRole("button", { name: "Delete ingredient 1" }));
  fireEvent.click(screen.getByRole("button", { name: "Delete ingredient 1" }));
  fireEvent.click(screen.getByRole("button", { name: "Undo removal" }));
  expect(
    screen.queryByRole("button", { name: "Change Rice" }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Change Oats" })).toBeVisible();
});
it("keeps editing usable when browser storage is blocked", async () => {
  const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("Denied");
  });
  render(<RecipeEditor document={page} />);
  edit("Still editable");
  await pause();
  expect(screen.getByLabelText("Recipe name")).toHaveValue("Still editable");
  spy.mockRestore();
});
it.each(["expired", "corrupt", "future", "old-schema"])(
  "ignores %s recovery entries",
  async (kind) => {
    const first = render(<RecipeEditor document={page} />);
    edit("Stored bowl");
    await pause();
    first.unmount();
    const key = Object.keys(localStorage).find((key) =>
      key.includes("recipe-draft"),
    )!;
    const draft = JSON.parse(localStorage.getItem(key)!);
    if (kind === "corrupt") localStorage.setItem(key, "{broken");
    else {
      if (kind === "expired")
        draft.savedAt = Date.now() - 24 * 60 * 60 * 1000 - 1;
      if (kind === "future") draft.savedAt = Date.now() + 60000;
      if (kind === "old-schema") draft.version = 0;
      localStorage.setItem(key, JSON.stringify(draft));
    }
    render(<RecipeEditor document={page} />);
    expect(
      screen.queryByRole("button", { name: "Restore draft" }),
    ).not.toBeInTheDocument();
    expect(screen.getByLabelText("Recipe name")).toHaveValue("Bowl");
  },
);
it("clears recovery after a successful save and clears undo on a save attempt", async () => {
  render(<RecipeEditor document={page} />);
  edit("Saved bowl");
  await pause();
  fireEvent.click(screen.getByRole("button", { name: "Delete ingredient 1" }));
  expect(screen.getByRole("button", { name: "Undo removal" })).toBeVisible();
  vi.mocked(submitForm).mockResolvedValue({ redirect: "#saved" });
  fireEvent.click(screen.getByRole("button", { name: "Create Recipe" }));
  await waitFor(() =>
    expect(Object.values(localStorage).join("")).not.toContain("Saved bowl"),
  );
  expect(
    screen.queryByRole("button", { name: "Undo removal" }),
  ).not.toBeInTheDocument();
  await pause();
  expect(Object.values(localStorage).join("")).not.toContain("Saved bowl");
});
it("never writes browser recovery for readonly users", async () => {
  render(
    <RecipeEditor
      document={{ ...page, user: { ...page.user!, role: "readonly" } }}
    />,
  );
  fireEvent.change(screen.getByLabelText("Recipe name"), {
    target: { value: "Forbidden draft" },
  });
  await pause();
  expect(localStorage.length).toBe(0);
});
it("clears unavailable external selections while retaining their grams", async () => {
  const external = {
    ...page,
    data: {
      ...page.data,
      draft_form: {
        ...page.data.draft_form,
        ingredients: [
          {
            mass_g: "30",
            fatsecret_candidate: {
              name: "Provider product",
              id: "",
              provider_payload: "private",
            },
            fatsecret_candidate_token: "signed-secret",
          },
        ],
      },
    },
  };
  const first = render(<RecipeEditor document={external} />);
  edit("External bowl");
  await pause();
  first.unmount();
  expect(Object.values(localStorage).join("")).not.toMatch(
    /signed-secret|provider_payload|private/,
  );
  render(<RecipeEditor document={page} />);
  fireEvent.click(await screen.findByRole("button", { name: "Restore draft" }));
  expect(screen.getByRole("button", { name: "Choose product" })).toBeVisible();
  expect(screen.getByLabelText("Amount (g)")).toHaveValue(30);
});
it("captures recent edits on pagehide before the debounce and survives denied reads", async () => {
  const first = render(<RecipeEditor document={page} />);
  edit("Before refresh");
  fireEvent(window, new Event("pagehide"));
  expect(Object.values(localStorage).join("")).toContain("Before refresh");
  first.unmount();
  const denied = vi
    .spyOn(Storage.prototype, "getItem")
    .mockImplementation(() => {
      throw new Error("Denied");
    });
  render(<RecipeEditor document={page} />);
  expect(screen.getByLabelText("Recipe name")).toHaveValue("Bowl");
  denied.mockRestore();
});
it("does not recreate drafts after the current user's browser state is cleared", async () => {
  render(<RecipeEditor document={page} />);
  edit("Signing out");
  window.dispatchEvent(
    new CustomEvent("kbju:browser-state-cleared", {
      detail: { userId: page.user!.id },
    }),
  );
  localStorage.clear();
  fireEvent(window, new Event("pagehide"));
  await pause();
  expect(localStorage.length).toBe(0);
});

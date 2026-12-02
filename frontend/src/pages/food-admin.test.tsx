import { beforeEach, afterEach, expect, test, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import type { PageDocument } from "../types";
import { submitForm, jsonRequest } from "../api";
import Foods from "./foods";
import Admin from "./admin";
import Resolver from "./resolver";
vi.mock("../api", () => ({
  submitForm: vi.fn().mockResolvedValue({ redirect: "/foods" }),
  jsonRequest: vi.fn(),
  completeMutation: vi.fn(),
}));
const food = {
  id: "food-1",
  canonical_name: "Oats",
  emoji: "🌾",
  category: "Grains",
  state: "raw",
  source: "manual",
  kcal_per_100g: "380",
  protein_per_100g: "13",
  fat_per_100g: "7",
  carbs_per_100g: "68",
  aliases: [
    {
      id: "alias-1",
      alias: "porridge oats",
      language: "en",
      is_default: true,
      is_ambiguous: false,
    },
  ],
};
function page(
  name: string,
  data: Record<string, any>,
  role: "admin" | "member" | "readonly" = "admin",
): PageDocument {
  return {
    schema_version: 1,
    page: name,
    data,
    user: { id: "u", display_name: "Alex", role },
    csrf_token: "csrf",
    capabilities: {},
  };
}
function detail(
  extra: Record<string, any> = {},
  role: "admin" | "member" | "readonly" = "member",
) {
  return page(
    "food_detail",
    {
      food,
      categories: ["Grains"],
      states: ["raw"],
      usage: {
        ingredient_rows: 2,
        recipe_versions: 1,
        recipe_families: 1,
        total_references: 2,
      },
      merge_targets: [],
      ...extra,
    },
    role,
  );
}
beforeEach(() => {
  localStorage.clear(); sessionStorage.clear();
  history.replaceState(null, "", "/foods");
});
afterEach(() => {
  cleanup();
  vi.mocked(submitForm).mockClear();
});
test("readonly food details expose nutrition and aliases without mutation controls", () => {
  render(<Foods document={detail({}, "readonly")} />);
  expect(screen.getByText(/Read-only access/)).toBeInTheDocument();
  expect(screen.getByText(/porridge oats/)).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Save changes" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Archive food" }),
  ).not.toBeInTheDocument();
});
test("revision chains link history and remove maintenance controls", () => {
  render(
    <Foods
      document={detail({
        successor: { id: "food-2", canonical_name: "Oats corrected" },
      })}
    />,
  );
  expect(screen.getByRole("link", { name: /Superseded by/ })).toHaveAttribute(
    "href",
    "/foods/food-2",
  );
  expect(
    screen.getByText(/cannot be archived, restored, merged/),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Archive food" }),
  ).not.toBeInTheDocument();
});
test("archive waits for explicit confirmation", async () => {
  render(<Foods document={detail()} />);
  fireEvent.click(screen.getByRole("button", { name: "Archive food" }));
  expect(submitForm).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await waitFor(() =>
    expect(submitForm).toHaveBeenCalledWith(
      "/foods/food-1/archive",
      expect.any(FormData),
    ),
  );
});
test("catalogue filters actual foods and hides readonly creation", () => {
  render(
    <Foods
      document={page(
        "foods",
        {
          foods: [
            food,
            { ...food, id: "milk", canonical_name: "Milk", category: "Dairy" },
          ],
          categories: ["Grains", "Dairy"],
        },
        "readonly",
      )}
    />,
  );
  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: "Dairy" },
  });
  expect(screen.queryByRole("link", { name: /Oats/ })).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Milk/ })).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Add food" }),
  ).not.toBeInTheDocument();
});
const proposal = {
  id: "p1",
  kind: "exact_duplicate_merge",
  confidence: ".95",
  status: "pending",
  revision: 7,
  source_food_ids: ["food-1"],
  reasoning: "Same food",
  warnings: ["Review nutrition"],
  suggested_target_id: "food-1",
};
function review(confirm: boolean) {
  return page("admin_food_review_detail", {
    run: {
      id: "r1",
      period_key: "2026-10",
      candidate_count: 1,
      proposal_count: 1,
      status: "ready",
    },
    proposals: [proposal],
    confirm_proposal_id: confirm ? "p1" : null,
    proposal_food_map: { "food-1": food },
    discussion_by_proposal: {
      p1: [{ role: "admin", content: "Check this target" }],
    },
  });
}
test("approval preserves stale-state revision through server confirmation stage", async () => {
  const { rerender } = render(<Admin document={review(false)} />);
  expect(screen.getByText("Check this target")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() => expect(submitForm).toHaveBeenCalled());
  const first = vi.mocked(submitForm).mock.calls.at(-1)!;
  expect(first[0]).toBe("/admin/food-reviews/proposals/p1/approve");
  expect(first[1].get("revision")).toBe("7");
  expect(first[1].get("confirmed")).toBeNull();
  rerender(<Admin document={review(true)} />);
  fireEvent.click(screen.getByRole("button", { name: "Confirm and execute" }));
  await waitFor(() =>
    expect(vi.mocked(submitForm).mock.calls.at(-1)![1].get("confirmed")).toBe(
      "true",
    ),
  );
  expect(vi.mocked(submitForm).mock.calls.at(-1)![1].get("revision")).toBe("7");
});
test("admin guards roles and integrations only display safe settings", () => {
  const { rerender } = render(
    <Admin document={page("admin_users", {}, "member")} />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent("Administrator access");
  rerender(
    <Admin
      document={page("admin_integrations", {
        settings: {
          telegram_bot_token: "never-render-this",
          telegram_bot_token_configured: true,
          gemini_api_key_configured: false,
        },
      })}
    />,
  );
  expect(screen.queryByText("never-render-this")).not.toBeInTheDocument();
  expect(screen.getByText("Local parser fallback")).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "Download household data" }),
  ).toHaveAttribute("href", "/admin/export/household.json");
});
test("resolver external search requires explicit signed candidate acceptance", async () => {
  vi.mocked(jsonRequest).mockResolvedValue({
    candidates: [
      {
        name: "Reviewed oats",
        candidate_token: "signed-candidate",
        kcal_per_100g: "380",
        protein_per_100g: "13",
        fat_per_100g: "7",
        carbs_per_100g: "68",
      },
    ],
  });
  render(
    <Resolver
      document={page(
        "telegram_food_resolver",
        { ingredient: { raw_name: "Oats", mass_g: "100" }, foods: [food] },
        "member",
      )}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByText("Reviewed oats")).toBeInTheDocument();
  expect(submitForm).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByRole("button", { name: "Create local food and use" }),
  );
  await waitFor(() => expect(submitForm).toHaveBeenCalled());
  const body = vi.mocked(submitForm).mock.calls.at(-1)![1];
  expect(body.get("choice")).toBe("fatsecret");
  expect(body.get("fatsecret_candidate_token")).toBe("signed-candidate");
});

const preciseFood = {
  ...food,
  kcal_per_100g: "380.6000",
  protein_per_100g: "13.4567",
  fat_per_100g: "7.0000",
  carbs_per_100g: "68.0400",
  fiber_per_100g: "2.4567",
};
test("food database displays integer calories and exactly one decimal for nutrients", () => {
  render(
    <Foods
      document={page(
        "foods",
        { foods: [preciseFood], categories: ["Grains"] },
        "readonly",
      )}
    />,
  );
  for (const value of ["381", "13.5", "7.0", "68.0", "2.5"])
    expect(screen.getByText(value, { selector: "dd" })).toBeVisible();
  expect(screen.queryByText("380.6000")).not.toBeInTheDocument();
});
test("food detail comparisons round display but untouched editing retains exact nutrition", async () => {
  const { rerender } = render(
    <Foods document={detail({ food: preciseFood }, "readonly")} />,
  );
  for (const value of ["381", "13.5", "7.0", "68.0", "2.5"])
    expect(screen.getByText(value, { selector: "td" })).toBeVisible();
  rerender(<Foods document={detail({ food: preciseFood })} />);
  expect(screen.getByLabelText("Calories (kcal)")).toHaveValue("380.6000");
  expect(screen.getByLabelText("Protein (g)")).toHaveValue("13.4567");
  expect(screen.getByLabelText("Fibre (g, optional)")).toHaveValue("2.4567");
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(submitForm).toHaveBeenCalled());
  const payload = vi.mocked(submitForm).mock.calls.at(-1)![1];
  expect(payload.get("kcal_per_100g")).toBe("380.6000");
  expect(payload.get("protein_per_100g")).toBe("13.4567");
});

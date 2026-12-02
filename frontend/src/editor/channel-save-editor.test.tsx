import { beforeEach, expect, test, vi } from "vitest";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import Editor from "../pages/editor";
import { submitForm } from "../api";
import { buildChannelReviewPath } from "./channel-save";
import type { PageDocument } from "../types";
vi.mock("../api", () => ({ submitForm: vi.fn(), jsonRequest: vi.fn() }));
vi.mock("./channel-save", () => ({
  buildChannelReviewPath: vi.fn().mockReturnValue("#channel-review"),
}));
const food = {
  id: "food",
  canonical_name: "Oats",
  category: "Grains",
  emoji: "",
  state: "raw",
  source: "manual",
  kcal_per_100g: "100",
  protein_per_100g: "1",
  fat_per_100g: "2",
  carbs_per_100g: "3",
};
function page(isNew = false): PageDocument {
  return {
    schema_version: 1,
    page: isNew ? "recipe_new" : "version_detail",
    user: { id: "u", display_name: "Member", role: "member" },
    csrf_token: "csrf",
    capabilities: { telegram: true },
    data: {
      editor_is_new: isNew,
      is_draft: false,
      recipe_categories: ["Other"],
      all_foods: [food],
      draft_form: {
        title: "Saved soup",
        category: "Other",
        final_weight_g: "100",
        cooking_instructions: "Cook",
        ingredients: [
          { food_item_id: "food", mass_g: "100", raw_text: "Oats" },
        ],
      },
      version: {
        id: "version",
        status: "confirmed",
        version_number: 2,
        recipe_family_id: "family",
        title: "Saved soup",
      },
    },
  };
}
beforeEach(() => {
  localStorage.clear();
  history.replaceState(null, "", "/recipes/new");
  vi.clearAllMocks();
  vi.mocked(buildChannelReviewPath).mockReturnValue("#channel-review");
  vi.mocked(submitForm).mockResolvedValue({ redirect: "#saved" });
});
test.each([true, false])(
  "save/channel action first saves recipe then navigates to review; new=%s",
  async (isNew) => {
    render(<Editor document={page(isNew)} />);
    const footer = screen.getByRole("contentinfo", {
      name: "Recipe nutrition and save actions",
    });
    expect(within(footer).getAllByRole("button")).toHaveLength(isNew ? 2 : 3);
    fireEvent.click(
      screen.getByRole("button", { name: "Save and post to channel" }),
    );
    await waitFor(() =>
      expect(buildChannelReviewPath).toHaveBeenCalledWith("#saved"),
    );
    expect(submitForm).toHaveBeenCalledTimes(1);
    expect(vi.mocked(submitForm).mock.calls[0][0]).toBe(
      isNew ? "/recipes" : "/versions/version/save",
    );
    expect(vi.mocked(submitForm).mock.calls[0][1].get("save_action")).toBe(
      isNew ? "create" : "update_current",
    );
  },
);
test("channel save never bypasses validation or failed saves", async () => {
  vi.mocked(submitForm).mockRejectedValue(new Error("Save failed"));
  render(<Editor document={page()} />);
  fireEvent.change(screen.getByRole("textbox", { name: /^Recipe name/ }), {
    target: { value: "" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Save and post to channel" }),
  );
  expect(submitForm).not.toHaveBeenCalled();
  expect(buildChannelReviewPath).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole("textbox", { name: /^Recipe name/ }), {
    target: { value: "Retained edits" },
  });
  fireEvent.click(
    screen.getByRole("button", { name: "Save and post to channel" }),
  );
  await screen.findByText("Save failed");
  expect(buildChannelReviewPath).not.toHaveBeenCalled();
  expect(screen.getByRole("textbox", { name: /^Recipe name/ })).toHaveValue(
    "Retained edits",
  );
});
test("unconfigured channel and unconfirmed draft cannot post, readonly exposes no action", () => {
  const unavailable = page();
  unavailable.capabilities.telegram = false;
  const view = render(<Editor document={unavailable} />);
  expect(
    screen.getByRole("button", { name: "Save and post to channel" }),
  ).toBeDisabled();
  const draft = page();
  draft.data.is_draft = true;
  draft.data.version.status = "draft";
  view.rerender(<Editor document={draft} />);
  expect(
    screen.getByRole("button", { name: "Save and post to channel" }),
  ).toBeDisabled();
  view.rerender(
    <Editor
      document={{ ...page(), user: { ...page().user!, role: "readonly" } }}
    />,
  );
  expect(
    screen.queryByRole("button", { name: "Save and post to channel" }),
  ).not.toBeInTheDocument();
});

test("keyboard Save keeps update confirmation and More survives keyboard dismissal", async () => {
  const width = Object.getOwnPropertyDescriptor(window, "innerWidth");
  const original = Object.getOwnPropertyDescriptor(window, "visualViewport");
  const viewport = Object.assign(new EventTarget(), {
    height: 350,
    offsetTop: 0,
  });
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    value: 390,
  });
  Object.defineProperty(window, "visualViewport", {
    configurable: true,
    value: viewport,
  });
  try {
    render(<Editor document={page()} />);
    const footer = screen.getByRole("contentinfo");
    expect(within(footer).getAllByRole("button")).toHaveLength(2);
    fireEvent.click(within(footer).getByRole("button", { name: "Save" }));
    expect(
      screen.getByRole("dialog", { name: "Update Recipe?" }),
    ).toBeVisible();
    expect(submitForm).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Keep Editing" }));
    fireEvent.click(screen.getByRole("button", { name: "More save options" }));
    Object.assign(viewport, { height: window.innerHeight });
    fireEvent(window, new Event("resize"));
    const options = screen.getByRole("dialog", { name: "Recipe save options" });
    expect(options).toBeVisible();
    fireEvent.click(
      within(options).getByRole("button", { name: "Save and post to channel" }),
    );
    await waitFor(() =>
      expect(buildChannelReviewPath).toHaveBeenCalledWith("#saved"),
    );
  } finally {
    if (width) Object.defineProperty(window, "innerWidth", width);
    if (original) Object.defineProperty(window, "visualViewport", original);
    else Reflect.deleteProperty(window, "visualViewport");
  }
});

test.each(["new", "draft"])(
  "compact Save retains the %s save contract",
  async (mode) => {
    const width = Object.getOwnPropertyDescriptor(window, "innerWidth");
    const original = Object.getOwnPropertyDescriptor(window, "visualViewport");
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      value: 390,
    });
    Object.defineProperty(window, "visualViewport", {
      configurable: true,
      value: Object.assign(new EventTarget(), { height: 350, offsetTop: 0 }),
    });
    try {
      const document = page(mode === "new");
      if (mode === "draft") {
        document.data.is_draft = true;
        document.data.version.status = "draft";
      }
      render(<Editor document={document} />);
      fireEvent.click(
        within(screen.getByRole("contentinfo")).getByRole("button", {
          name: "Save",
        }),
      );
      await waitFor(() => expect(submitForm).toHaveBeenCalledTimes(1));
      expect(vi.mocked(submitForm).mock.calls[0][1].get("save_action")).toBe(
        mode === "new" ? "create" : "save_draft",
      );
      expect(buildChannelReviewPath).not.toHaveBeenCalled();
    } finally {
      if (width) Object.defineProperty(window, "innerWidth", width);
      if (original) Object.defineProperty(window, "visualViewport", original);
      else Reflect.deleteProperty(window, "visualViewport");
    }
  },
);

test("keyboard calories and protein update per cooked100g and stay unknown without yield", () => {
  const width = Object.getOwnPropertyDescriptor(window, "innerWidth");
  const original = Object.getOwnPropertyDescriptor(window, "visualViewport");
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    value: 390,
  });
  Object.defineProperty(window, "visualViewport", {
    configurable: true,
    value: Object.assign(new EventTarget(), { height: 350, offsetTop: 0 }),
  });
  try {
    render(<Editor document={page()} />);
    const stats = screen.getByRole("group", {
      name: "Estimated calories and protein per 100 g cooked",
    });
    const values = () =>
      Array.from(stats.querySelectorAll("dd")).map((e) => e.textContent);
    expect(values()).toEqual(["100", "1.0"]);
    fireEvent.change(screen.getByLabelText("Amount (g)"), {
      target: { value: "250" },
    });
    expect(values()).toEqual(["250", "2.5"]);
    fireEvent.change(screen.getByLabelText("Cooked recipe weight in grams"), {
      target: { value: "200" },
    });
    expect(values()).toEqual(["125", "1.3"]);
    fireEvent.change(screen.getByLabelText("Cooked recipe weight in grams"), {
      target: { value: "" },
    });
    expect(values()).toEqual(["—", "—"]);
    expect(
      within(screen.getByRole("contentinfo")).getAllByRole("button"),
    ).toHaveLength(2);
  } finally {
    if (width) Object.defineProperty(window, "innerWidth", width);
    if (original) Object.defineProperty(window, "visualViewport", original);
    else Reflect.deleteProperty(window, "visualViewport");
  }
});

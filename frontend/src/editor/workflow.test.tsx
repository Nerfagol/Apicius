import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import RecipeEditor from "../pages/editor";
import { QuickFood } from "./quick-food";
import { Cover } from "./cover";
import { EditorSyncNotices } from "./sync-notices";
import { Chooser } from "./chooser";
import type { PageDocument } from "../types";
import { jsonRequest, submitForm } from "../api";
vi.mock("../api", () => ({ jsonRequest: vi.fn(), submitForm: vi.fn() }));
const food: any = {
  id: "rice",
  canonical_name: "Rice",
  category: "Grains",
  emoji: "🍚",
  aliases: [{ alias: "рис" }],
  kcal_per_100g: "350",
  protein_per_100g: "7",
  fat_per_100g: "1",
  carbs_per_100g: "80",
};
const page: PageDocument = {
  schema_version: 1,
  page: "recipe_new",
  csrf_token: "csrf",
  user: { id: "u", display_name: "Member", role: "member" },
  capabilities: {
    fatsecret_lookup: true,
    label_scan: true,
    recipe_image: true,
  },
  data: {
    editor_is_new: true,
    all_foods: [food],
    default_recipe_category: "Other",
    recipe_categories: ["Other", "Soup"],
    recipe_planning_labels: ["Batch cooking"],
  },
};
beforeEach(() => {
  localStorage.clear(); sessionStorage.clear();
  history.replaceState(null, "", "/recipes/new");
  vi.mocked(jsonRequest).mockReset();
  vi.mocked(submitForm).mockReset();
});
describe("recipe workspace", () => {
  it("keeps an existing raw alias until its product is explicitly replaced", async () => {
    const doc = {
      ...page,
      page: "version_detail",
      data: {
        ...page.data,
        editor_is_new: false,
        is_draft: true,
        all_foods: [food, { ...food, id: "oats", canonical_name: "Oats" }],
        version: {
          id: "version",
          title: "Bowl",
          status: "draft",
          version_number: 1,
          final_weight_g: "50",
          family: { category: "Other" },
          ingredients: [
            {
              food_item_id: "rice",
              mass_g: "25",
              raw_text: "рис длиннозерный",
            },
          ],
        },
      },
    };
    vi.mocked(submitForm).mockResolvedValue({
      ...doc,
      data: { ...doc.data, draft_errors: { recipe: "Try again" } },
    });
    render(<RecipeEditor document={doc} />);
    expect(
      screen.getByText("g", { selector: ".editor-mass-unit" }),
    ).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
    await waitFor(() => expect(submitForm).toHaveBeenCalledTimes(1));
    expect(vi.mocked(submitForm).mock.calls[0][1].get("raw_texts")).toBe(
      "рис длиннозерный",
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Change Rice" }));
    fireEvent.click(
      await screen.findByRole("button", { name: /Oats.*Grains/ }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
    await waitFor(() => expect(submitForm).toHaveBeenCalledTimes(2));
    expect(vi.mocked(submitForm).mock.calls[1][1].get("food_item_ids")).toBe(
      "oats",
    );
    expect(vi.mocked(submitForm).mock.calls[1][1].get("raw_texts")).toBe(
      "Oats",
    );
  });

  it("preserves entered title and grams when the server returns validation errors", async () => {
    render(<RecipeEditor document={page} />);
    fireEvent.change(screen.getByLabelText("Recipe name"), {
      target: { value: "Rice bowl" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Add first ingredient/ }),
    );
    await screen.findByRole("dialog");
    fireEvent.click(screen.getByRole("button", { name: /Rice.*Grains/ }));
    fireEvent.change(screen.getByLabelText("Amount (g)"), {
      target: { value: "25" },
    });
    fireEvent.change(screen.getByLabelText("Cooked recipe weight in grams"), {
      target: { value: "50" },
    });
    vi.mocked(submitForm).mockResolvedValue({
      ...page,
      data: { ...page.data, draft_errors: { cover: "Image expired" } },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create Recipe" }));
    await waitFor(() => expect(submitForm).toHaveBeenCalled());
    const body = vi.mocked(submitForm).mock.calls[0][1];
    expect(body.get("food_item_ids")).toBe("rice");
    expect(body.get("masses_g")).toBe("25");
    expect(body.get("save_action")).toBe("create");
    expect(screen.getByLabelText("Recipe name")).toHaveValue("Rice bowl");
    expect(screen.getByLabelText("Amount (g)")).toHaveValue(25);
    expect(screen.getAllByRole("alert")[0]).toHaveTextContent("Image expired");
  });
  it("keeps focus on the cooked weight when chooser focus is queued", async () => {
    render(<RecipeEditor document={page} />);
    fireEvent.click(screen.getByRole("button", { name: /Add first ingredient/ }));
    await screen.findByRole("dialog", { name: "Choose Product" });

    const frames: FrameRequestCallback[] = [];
    const animationFrame = vi
      .spyOn(window, "requestAnimationFrame")
      .mockImplementation((callback) => {
        frames.push(callback);
        return frames.length;
      });
    try {
      fireEvent.click(screen.getByRole("button", { name: /Rice.*Grains/ }));
      const cookedWeight = screen.getByLabelText("Cooked recipe weight in grams");
      cookedWeight.focus();
      expect(cookedWeight).toHaveFocus();

      expect(frames.length).toBeGreaterThan(0);
      frames.forEach((callback) => callback(0));

      expect(cookedWeight).toHaveFocus();
    } finally {
      animationFrame.mockRestore();
    }
  });

  it("links positive-grams validation to the form instead of submitting", async () => {
    render(<RecipeEditor document={page} />);
    fireEvent.click(screen.getByRole("button", { name: "Create Recipe" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Enter a final cooked weight greater than 0 g",
    );
    expect(submitForm).not.toHaveBeenCalled();
  });
  it("confirms in-place updates and retains the exact save action", async () => {
    const doc = {
      ...page,
      page: "version_detail",
      data: {
        ...page.data,
        editor_is_new: false,
        is_draft: false,
        version: {
          id: "version",
          title: "Rice bowl",
          status: "confirmed",
          version_number: 2,
          final_weight_g: "50",
          family: { category: "Other" },
          ingredients: [{ food_item_id: "rice", mass_g: "25" }],
        },
      },
    };
    vi.mocked(submitForm).mockResolvedValue({
      ...doc,
      data: { ...doc.data, draft_errors: { recipe: "Try again" } },
    });
    render(<RecipeEditor document={doc} />);
    fireEvent.click(screen.getByRole("button", { name: "Update Recipe" }));
    const dialog = await screen.findByRole("dialog");
    expect(submitForm).not.toHaveBeenCalled();
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Update Recipe" }),
    );
    await waitFor(() => expect(submitForm).toHaveBeenCalled());
    expect(vi.mocked(submitForm).mock.calls[0][1].get("save_action")).toBe(
      "update_current",
    );
  });
  it("does not expose mutation buttons to readonly users", () => {
    render(
      <RecipeEditor
        document={{ ...page, user: { ...page.user!, role: "readonly" } }}
      />,
    );
    expect(
      screen.queryByRole("button", { name: "Create Recipe" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Delete ingredient/ }),
    ).not.toBeInTheDocument();
  });
});
describe("review-first products and covers", () => {
  it("reviews a FatSecret candidate without importing it", async () => {
    const use = vi.fn();
    vi.mocked(jsonRequest).mockResolvedValue({
      candidates: [
        {
          ...food,
          id: "",
          name: "External rice",
          canonical_name: "External rice",
          candidate_token: "signed",
          serving_description: "100 g",
        },
      ],
    });
    render(
      <Chooser
        open
        onClose={() => {}}
        onUse={use}
        foods={[]}
        recent={[]}
        scanAvailable
        externalAvailable
      />,
    );
    fireEvent.change(screen.getByRole("searchbox"), {
      target: { value: "Rice" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search FatSecret" }));
    await screen.findByText("External rice");
    expect(use).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Add to recipe" }));
    expect(use).toHaveBeenCalledWith(
      expect.objectContaining({ candidate_token: "signed", id: "" }),
    );
    expect(
      vi
        .mocked(jsonRequest)
        .mock.calls.every(([url]) => !url.includes("quick-create")),
    ).toBe(true);
  });
  it("rejects an unaccepted extracted label on close", async () => {
    vi.stubGlobal(
      "createImageBitmap",
      vi.fn().mockResolvedValue({ width: 100, height: 100, close: vi.fn() }),
    );
    vi.stubGlobal(
      "URL",
      Object.assign(URL, {
        createObjectURL: vi.fn().mockReturnValue("blob:test"),
        revokeObjectURL: vi.fn(),
      }),
    );
    vi.mocked(jsonRequest).mockResolvedValue({
      label_photo_id: "owned",
      extraction: { food_name: "Milk", kcal_per_100g: 50 },
      confidence: 0.8,
      warnings: ["Check carbs"],
    });
    const props = {
      open: true,
      onClose: vi.fn(),
      onUse: vi.fn(),
      available: true,
    };
    const view = render(<QuickFood {...props} />);
    fireEvent.click(screen.getByRole("tab", { name: "Scan label" }));
    fireEvent.change(screen.getByLabelText("Upload image"), {
      target: {
        files: [new File(["label"], "photo.jpg", { type: "image/jpeg" })],
      },
    });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Read Nutrition Label" }),
      ).toBeEnabled(),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Read Nutrition Label" }),
    );
    await screen.findByText("Review every extracted value");
    expect(props.onUse).not.toHaveBeenCalled();
    view.rerender(<QuickFood {...props} open={false} />);
    await waitFor(() =>
      expect(jsonRequest).toHaveBeenCalledWith(
        "/api/foods/label-photo/owned/reject",
        expect.objectContaining({ method: "POST" }),
      ),
    );
  });
  it("accepts reviewed label values using its uploader-owned scan reference", async () => {
    vi.stubGlobal(
      "createImageBitmap",
      vi.fn().mockResolvedValue({ width: 100, height: 100, close: vi.fn() }),
    );
    vi.stubGlobal(
      "URL",
      Object.assign(URL, {
        createObjectURL: vi.fn().mockReturnValue("blob:test"),
        revokeObjectURL: vi.fn(),
      }),
    );
    vi.mocked(jsonRequest)
      .mockResolvedValueOnce({
        label_photo_id: "owned",
        extraction: {
          food_name: "Milk",
          kcal_per_100g: 50,
          protein_per_100g: 3,
          fat_per_100g: 2,
          carbs_per_100g: 5,
        },
        confidence: 0.8,
        warnings: [],
      })
      .mockResolvedValueOnce({ ...food, id: "milk", name: "Reviewed milk" });
    const use = vi.fn();
    render(<QuickFood open onClose={() => {}} onUse={use} available />);
    fireEvent.click(screen.getByRole("tab", { name: "Scan label" }));
    fireEvent.change(screen.getByLabelText("Upload image"), {
      target: {
        files: [new File(["label"], "photo.jpg", { type: "image/jpeg" })],
      },
    });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Read Nutrition Label" }),
      ).toBeEnabled(),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Read Nutrition Label" }),
    );
    await screen.findByText("Review every extracted value");
    fireEvent.change(screen.getByLabelText("Product name"), {
      target: { value: "Reviewed milk" },
    });
    expect(use).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Accept and use" }));
    await waitFor(() => expect(use).toHaveBeenCalled());
    const call = vi
      .mocked(jsonRequest)
      .mock.calls.find(([url]) => url === "/api/foods/quick-create");
    expect(JSON.parse(call![1]!.body as string)).toMatchObject({
      name: "Reviewed milk",
      mode: "scan",
      label_photo_id: "owned",
      kcal_per_100g: "50",
    });
    expect(
      vi
        .mocked(jsonRequest)
        .mock.calls.some(([url]) => url.includes("/reject")),
    ).toBe(false);
  });
  it("discards a generated candidate canceled before selecting it", async () => {
    vi.mocked(jsonRequest).mockResolvedValue({
      token: "pending",
      preview_url: "/pending",
    });
    const onChange = vi.fn();
    render(
      <Cover
        state={{
          title: "Soup",
          category: "Soup",
          rows: [],
          weight: "",
          instructions: "",
          planning: [],
          cover: "",
        }}
        onChange={onChange}
        savedUrl=""
        available
        isNew
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Add image" }));
    fireEvent.click(
      screen.getByRole("button", { name: "Generate with Gemini" }),
    );
    await screen.findByRole("img", { name: "Recipe image preview" });
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() =>
      expect(jsonRequest).toHaveBeenCalledWith(
        "/api/recipes/cover/discard",
        expect.objectContaining({ body: JSON.stringify({ token: "pending" }) }),
      ),
    );
  });
});

describe("version synchronization notices", () => {
  it("uses the actual stale and outbox fields provided by the backend", () => {
    const view = render(
      <EditorSyncNotices
        data={{
          telegram_is_stale: true,
          telegram_outbox: { status: "failed" },
        }}
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(
      "administrator can retry",
    );
    expect(screen.getByText(/Synchronize the outdated/)).toBeInTheDocument();
    view.rerender(
      <EditorSyncNotices
        data={{
          fatsecret_has_history: true,
          fatsecret_success: null,
          telegram_outbox: { status: "pending" },
        }}
      />,
    );
    expect(
      screen.getByText("Telegram channel update is queued."),
    ).toBeInTheDocument();
    expect(screen.getByText(/Synchronize the outdated/)).toBeInTheDocument();
    view.rerender(
      <EditorSyncNotices
        data={{
          fatsecret_has_history: true,
          fatsecret_success: { status: "success" },
          telegram_outbox: { status: "succeeded" },
        }}
      />,
    );
    expect(
      screen.queryByText(/Synchronize the outdated/),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText("Telegram channel update succeeded."),
    ).toBeInTheDocument();
  });
});

describe("modern editor presentation", () => {
  it("explains the empty ingredient workspace and gives the recipe name useful guidance", () => {
    render(<RecipeEditor document={page} />);
    expect(
      screen.getByPlaceholderText("e.g. Chicken & vegetable soup"),
    ).toBeVisible();
    expect(screen.getByText("Build your ingredient list")).toBeVisible();
    expect(
      screen.getByRole("button", { name: /Add first ingredient/ }),
    ).toBeVisible();
  });
  it("uses accessible icon formatting controls without a wall of button text", () => {
    render(<RecipeEditor document={page} />);
    const bold = screen.getByRole("button", { name: "Bold" });
    expect(bold.querySelector("svg")).not.toBeNull();
    expect(bold.textContent?.trim()).toBe("");
  });
});

describe("HTTP emulator compatibility", () => {
  it("opens the chooser and keeps repeated ingredient rows distinct without randomUUID", async () => {
    const originalCrypto = globalThis.crypto;
    vi.stubGlobal("crypto", {
      getRandomValues: originalCrypto.getRandomValues.bind(originalCrypto),
    });
    try {
      render(<RecipeEditor document={page} />);
      fireEvent.click(
        screen.getByRole("button", { name: /Add first ingredient/ }),
      );
      expect(
        await screen.findByRole("dialog", { name: "Choose Product" }),
      ).toBeVisible();
      fireEvent.click(screen.getByRole("button", { name: /Rice.*Grains/ }));
      fireEvent.click(screen.getByRole("button", { name: /Add ingredient/ }));
      expect(
        await screen.findByRole("dialog", { name: "Choose Product" }),
      ).toBeVisible();
      fireEvent.click(screen.getByRole("button", { name: /Rice.*Grains/ }));
      const amounts = screen.getAllByLabelText("Amount (g)");
      expect(amounts).toHaveLength(2);
      expect(amounts[0].id).not.toBe(amounts[1].id);
      await waitFor(() => expect(amounts[1]).toHaveFocus());
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

it("anchors the save dock to the visible bottom when Android pans above its keyboard", () => {
  const viewport = new EventTarget();
  Object.assign(viewport, {height: 350, offsetTop: 350});
  const original = Object.getOwnPropertyDescriptor(window, "visualViewport");
  Object.defineProperty(window, "visualViewport", {configurable: true, value: viewport});
  try {
    render(<RecipeEditor document={page} />);
    expect(document.querySelector(".editor-footer")).toHaveClass("editor-keyboard-open");
    expect((document.querySelector(".editor-footer") as HTMLElement).style.getPropertyValue("--editor-keyboard-inset")).toBe("68px");
    Object.assign(viewport, {offsetTop: 400});
    viewport.dispatchEvent(new Event("scroll"));
    expect((document.querySelector(".editor-footer") as HTMLElement).style.getPropertyValue("--editor-keyboard-inset")).toBe("18px");
  } finally {
    if (original) Object.defineProperty(window, "visualViewport", original);
    else Reflect.deleteProperty(window, "visualViewport");
  }
});

it("detects an Android keyboard when Chrome resizes both layout and visual viewports", () => {
  const viewport = new EventTarget();
  Object.assign(viewport, {height: window.innerHeight, offsetTop: 0});
  const originalViewport = Object.getOwnPropertyDescriptor(window, "visualViewport");
  const originalHeight = Object.getOwnPropertyDescriptor(window, "innerHeight");
  const originalWidth = Object.getOwnPropertyDescriptor(window, "innerWidth");
  Object.defineProperty(window, "visualViewport", {configurable: true, value: viewport});
  try {
    render(<RecipeEditor document={page} />);
    expect(document.querySelector(".editor-footer")).not.toHaveClass("editor-keyboard-open");
    Object.assign(viewport, {height: 350});
    Object.defineProperty(window, "innerHeight", {configurable: true, value: 350});
    fireEvent(window, new Event("resize"));
    expect(document.querySelector(".editor-footer")).toHaveClass("editor-keyboard-open");
    expect((document.querySelector(".editor-footer") as HTMLElement).style.getPropertyValue("--editor-keyboard-inset")).toBe("0px");
    Object.defineProperty(window, "innerWidth", {configurable: true, value: window.innerWidth + 1});
    fireEvent(window, new Event("resize"));
    expect(document.querySelector(".editor-footer")).toHaveClass("editor-keyboard-open");
    Object.assign(viewport, {height: 768});
    Object.defineProperty(window, "innerHeight", {configurable: true, value: 768});
    fireEvent(window, new Event("resize"));
    expect(document.querySelector(".editor-footer")).not.toHaveClass("editor-keyboard-open");
  } finally {
    if (originalViewport) Object.defineProperty(window, "visualViewport", originalViewport);
    else Reflect.deleteProperty(window, "visualViewport");
    if (originalWidth) Object.defineProperty(window, "innerWidth", originalWidth);
    if (originalHeight) Object.defineProperty(window, "innerHeight", originalHeight);
  }
});

it("lets keyboard users switch product methods without leaving the tab control", () => {
  render(<QuickFood open onClose={() => {}} onUse={() => {}} available />);
  const manual = screen.getByRole("tab", {name: "Manual"});
  const scan = screen.getByRole("tab", {name: "Scan label"});
  manual.focus();
  fireEvent.keyDown(manual, {key: "ArrowRight"});
  expect(scan).toHaveFocus();
  expect(scan).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", scan.id);
  fireEvent.keyDown(scan, {key: "Home"});
  expect(manual).toHaveFocus();
  expect(manual).toHaveAttribute("aria-selected", "true");
});

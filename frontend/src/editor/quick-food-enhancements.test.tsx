import { beforeEach, expect, test, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QuickFood } from "./quick-food";
import { jsonRequest } from "../api";
vi.mock("../api", () => ({ jsonRequest: vi.fn() }));
beforeEach(() => vi.mocked(jsonRequest).mockReset());
test("missing fields are described inline, first error focused, and correction accepts zero", async () => {
  render(<QuickFood open available onClose={() => {}} onUse={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Create and use" }));
  const name = screen.getByRole("textbox", { name: "Product name" });
  expect(name).toHaveFocus();
  expect(name).toHaveAttribute("aria-invalid", "true");
  expect(name).toHaveAccessibleDescription("Enter a product name.");
  fireEvent.change(name, { target: { value: "Water" } });
  expect(name).not.toHaveAttribute("aria-invalid", "true");
  const protein = screen.getByRole("spinbutton", {
    name: "Protein (g)",
  });
  fireEvent.change(protein, { target: { value: "101" } });
  expect(protein).toHaveAttribute("aria-invalid", "true");
  fireEvent.change(protein, { target: { value: "0" } });
  expect(protein).not.toHaveAttribute("aria-invalid", "true");
  expect(jsonRequest).not.toHaveBeenCalled();
});
test("choosing an existing suggestion selects that local food without creating another", () => {
  const use = vi.fn(),
    close = vi.fn();
  const food = {
    id: "milk",
    canonical_name: "Milk",
    category: "Dairy",
    aliases: [{ alias: "молоко" }],
    kcal_per_100g: "50",
  } as any;
  render(
    <QuickFood open available foods={[food]} onClose={close} onUse={use} />,
  );
  fireEvent.change(screen.getByRole("textbox", { name: "Product name" }), {
    target: { value: "молоко" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Use existing Milk" }));
  expect(use).toHaveBeenCalledWith(food);
  expect(close).toHaveBeenCalled();
  expect(jsonRequest).not.toHaveBeenCalled();
});
test("review marks extracted, corrected and missing values while preserving full precision", async () => {
  vi.stubGlobal(
    "createImageBitmap",
    vi.fn().mockResolvedValue({ width: 10, height: 10, close: vi.fn() }),
  );
  vi.mocked(jsonRequest).mockResolvedValue({
    label_photo_id: "scan",
    extraction: {
      food_name: "Milk",
      kcal_per_100g: "50.1234",
      fat_per_100g: "2",
      carbs_per_100g: "4",
    },
    warnings: [],
    confidence: 0.8,
  });
  render(<QuickFood open available onClose={() => {}} onUse={() => {}} />);
  fireEvent.click(screen.getByRole("tab", { name: "Scan label" }));
  fireEvent.change(screen.getByLabelText("Upload image"), {
    target: {
      files: [new File(["photo"], "label.png", { type: "image/png" })],
    },
  });
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Read Nutrition Label" }),
    ).toBeEnabled(),
  );
  fireEvent.click(screen.getByRole("button", { name: "Read Nutrition Label" }));
  await screen.findByText("Review every extracted value");
  const protein = screen.getByRole("spinbutton", {
    name: "Protein (g)",
  });
  expect(protein).toHaveAccessibleDescription(
    expect.stringContaining("Missing from label"),
  );
  const kcal = screen.getByRole("spinbutton", {
    name: "Calories (kcal)",
  });
  expect(kcal).toHaveValue(50.1234);
  fireEvent.change(kcal, { target: { value: "51.25" } });
  expect(kcal).toHaveAccessibleDescription(
    expect.stringContaining("Corrected"),
  );
  fireEvent.keyDown(kcal, { key: "Enter" });
  expect(protein).toHaveFocus();
  expect(
    screen.getByRole("spinbutton", {
      name: "Fibre (g, optional)",
    }),
  ).toHaveAttribute("enterkeyhint", "done");
  expect(
    vi
      .mocked(jsonRequest)
      .mock.calls.some(([url]) => url.includes("quick-create")),
  ).toBe(false);
});

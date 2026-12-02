import { beforeEach, expect, test } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { Chooser } from "./chooser";
import { writeScoped } from "../lib/browser-state";
const foods = ["Apple", "Rice", "Wheat"].map((name) => ({
  id: name,
  canonical_name: name,
  category: "Grains",
  emoji: "",
  state: "raw",
  source: "manual",
}));
beforeEach(() => localStorage.clear());
test("chooser shows recent foods first and exposes only food selection, ignoring old pin preferences", () => {
  writeScoped("local", "alice", "pinned-foods", "household", ["Wheat"]);
  render(
    <Chooser
      open
      foods={foods}
      recent={["Rice"]}
      scanAvailable={false}
      externalAvailable={false}
      onUse={() => {}}
      onClose={() => {}}
    />,
  );
  expect(
    screen.queryByRole("button", { name: /^(Unpin|Pin) / }),
  ).not.toBeInTheDocument();
  expect(
    document.querySelector(".editor-food-result strong"),
  ).toHaveTextContent("Rice");
  expect(screen.getByText(/Recent ingredients first/)).toBeVisible();
  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: "Wheat" },
  });
  expect(document.querySelectorAll(".editor-food-result")).toHaveLength(1);
});

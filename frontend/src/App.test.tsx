import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { Login } from "./App";
import type { PageDocument } from "./types";
test("login submits the safe deep-link path supplied by the server", () => {
  const document: PageDocument = {
    schema_version: 1,
    page: "login",
    data: { next_path: "/versions/fixture?edit=1" },
    user: null,
    csrf_token: null,
    capabilities: {},
  };
  render(<Login document={document} />);
  expect(
    screen
      .getByRole("button", { name: "Continue" })
      .closest("form")
      ?.querySelector("input[name=next]"),
  ).toHaveValue("/versions/fixture?edit=1");
});

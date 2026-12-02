import { beforeEach, afterEach, expect, test, vi } from "vitest";
import {
  readScoped,
  writeScoped,
  removeScoped,
  clearBrowserState,
} from "./browser-state";
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(() => vi.restoreAllMocks());
test("browser state isolates accounts and namespaces and refuses anonymous persistence", () => {
  expect(writeScoped("local", "one", "draft", "new", { title: "Soup" })).toBe(
    true,
  );
  expect(readScoped("local", "two", "draft", "new")).toBeNull();
  expect(readScoped("local", "one", "catalogue", "new")).toBeNull();
  expect(
    writeScoped("local", undefined, "draft", "new", { title: "Private" }),
  ).toBe(false);
  expect(readScoped("local", "one", "draft", "new")).toEqual({ title: "Soup" });
  removeScoped("local", "one", "draft", "new");
  expect(readScoped("local", "one", "draft", "new")).toBeNull();
});
test("logout cleanup removes only that users app state from both storage types", () => {
  for (const kind of ["local", "session"] as const) {
    writeScoped(kind, "one", "draft", "new", { title: "Soup" });
    writeScoped(kind, "two", "draft", "new", { title: "Other" });
  }
  localStorage.setItem("unrelated", "keep");
  clearBrowserState("one");
  expect(readScoped("local", "one", "draft", "new")).toBeNull();
  expect(readScoped("session", "one", "draft", "new")).toBeNull();
  expect(readScoped("local", "two", "draft", "new")).toEqual({
    title: "Other",
  });
  expect(localStorage.getItem("unrelated")).toBe("keep");
});
test("storage denial and corrupt data never block the application", () => {
  writeScoped("local", "one", "draft", "new", { title: "Soup" });
  const key = localStorage.key(0)!;
  localStorage.setItem(key, "broken");
  expect(readScoped("local", "one", "draft", "new")).toBeNull();
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new DOMException("denied", "SecurityError");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("quota", "QuotaExceededError");
  });
  expect(readScoped("local", "one", "draft", "new")).toBeNull();
  expect(writeScoped("local", "one", "draft", "new", {})).toBe(false);
  expect(() => clearBrowserState("one")).not.toThrow();
});

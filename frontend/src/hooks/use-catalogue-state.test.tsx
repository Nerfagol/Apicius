import { renderHook, act, waitFor } from "@testing-library/react";
import { beforeEach, afterEach, expect, test, vi } from "vitest";
import { clearBrowserState, readScoped, writeScoped } from "../lib/browser-state";
import { useCatalogueState } from "./use-catalogue-state";
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  history.replaceState(null, "", "/foods");
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
});
afterEach(() => vi.restoreAllMocks());
const defaults = { q: "", category: "", sort: "name", direction: "asc" };
test("catalogue filters survive remount and URL overrides saved state without growing history", () => {
  const initialLength = history.length;
  const first = renderHook(() => useCatalogueState("u", "foods", defaults));
  act(() => {
    first.result.current.setValue("q", "творог");
    first.result.current.setValue("sort", "protein");
  });
  expect(first.result.current.state.q).toBe("творог");
  expect(first.result.current.state.sort).toBe("protein");
  expect(history.length).toBe(initialLength);
  expect(new URLSearchParams(location.search).get("q")).toBe("творог");
  first.unmount();
  history.replaceState(null, "", "/foods?q=milk");
  const second = renderHook(() => useCatalogueState("u", "foods", defaults));
  expect(second.result.current.state.q).toBe("milk");
  expect(second.result.current.state.sort).toBe("protein");
});
test("saved catalogue state separates view and account and reset retains view", () => {
  const first = renderHook(() => useCatalogueState("one", "foods", defaults));
  act(() => first.result.current.setValue("q", "private"));
  first.unmount();
  history.replaceState(null, "", "/foods?view=archived");
  const archived = renderHook(() =>
    useCatalogueState("one", "foods", defaults),
  );
  expect(archived.result.current.state.q).toBe("");
  act(() => archived.result.current.setValue("q", "archived"));
  act(() => archived.result.current.reset());
  expect(location.search).toBe("?view=archived");
  archived.unmount();
  history.replaceState(null, "", "/foods");
  const other = renderHook(() => useCatalogueState("two", "foods", defaults));
  expect(other.result.current.state.q).toBe("");
});
test("catalogue remembers scroll across return and resets it on filter change", async () => {
  const first = renderHook(() => useCatalogueState("u", "foods", defaults));
  Object.defineProperty(window, "scrollY", { configurable: true, value: 300 });
  act(() => window.dispatchEvent(new Event("pagehide")));
  first.unmount();
  Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
  const second = renderHook(() => useCatalogueState("u", "foods", defaults));
  await waitFor(() =>
    expect(window.scrollTo).toHaveBeenCalledWith({
      top: 300,
      left: 0,
      behavior: "instant",
    }),
  );
  act(() => second.result.current.setValue("q", "new"));
  expect(location.search).toContain("q=new");
});

test("logout prevents pagehide and unmount from recreating catalogue memory", () => {
  const hook = renderHook(() => useCatalogueState("u", "foods", defaults));
  act(() => hook.result.current.setValue("q", "oats"));
  expect(sessionStorage.length).toBe(1);
  act(() => clearBrowserState("u"));
  act(() => window.dispatchEvent(new Event("pagehide")));
  hook.unmount();
  expect(sessionStorage.length).toBe(0);
});

test("filter change resets actual scroll and departure preserves the reset", () => {
  vi.mocked(window.scrollTo).mockImplementation((...args: unknown[]) => {
    const options = args[0] as ScrollToOptions;
    if (typeof options === "object") Object.defineProperty(window, "scrollY", {configurable: true, value: options.top || 0});
  });
  const hook = renderHook(() => useCatalogueState("u", "foods", defaults));
  Object.defineProperty(window, "scrollY", {configurable: true, value: 500});
  act(() => hook.result.current.setValue("q", "new result set"));
  expect(window.scrollY).toBe(0);
  act(() => window.dispatchEvent(new Event("pagehide")));
  expect(readScoped<{scrollY: number}>("session", "u", "catalogue-foods", "/foods?view=active")?.scrollY).toBe(0);
});
test("explicit URL filters do not restore scroll from a different result set", async () => {
  writeScoped("session", "u", "catalogue-foods", "/foods?view=active", {values: {...defaults, q: "oats"}, scrollY: 500});
  history.replaceState(null, "", "/foods?q=milk");
  const hook = renderHook(() => useCatalogueState("u", "foods", defaults));
  expect(hook.result.current.state.q).toBe("milk");
  await new Promise(resolve => setTimeout(resolve, 60));
  expect(window.scrollTo).not.toHaveBeenCalledWith({top: 500, left: 0, behavior: "instant"});
});

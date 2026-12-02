import { beforeEach, expect, test, vi } from "vitest";
import { jsonRequest, setDocument, submitForm } from "./api";
import { readScoped, writeScoped } from "./lib/browser-state";
import type { PageDocument } from "./types";
const doc: PageDocument = {
  schema_version: 1,
  page: "recipes",
  data: {},
  user: null,
  csrf_token: "test-csrf",
  capabilities: {},
};
beforeEach(() => setDocument(doc));
test("form mutations keep repeated ingredient keys and send CSRF", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValue(
      new Response(JSON.stringify({ redirect: "/recipes" }), { status: 200 }),
    );
  vi.stubGlobal("fetch", fetcher);
  const body = new FormData();
  body.append("masses_g", "100");
  body.append("masses_g", "200");
  await submitForm("/recipes", body);
  const init = fetcher.mock.calls[0][1];
  expect(init.body.getAll("masses_g")).toEqual(["100", "200"]);
  expect(new Headers(init.headers).get("X-CSRF-Token")).toBe("test-csrf");
});
test("structured provider failures remain useful to the form", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(
        new Response(JSON.stringify({ detail: "Provider unavailable" }), {
          status: 503,
        }),
      ),
  );
  await expect(
    jsonRequest("/api/foods/quick-create", { method: "POST" }),
  ).rejects.toThrow("Provider unavailable");
});
test("unsafe redirect results cannot navigate out of this origin", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(
        new Response(JSON.stringify({ redirect: "https://evil.test" }), {
          status: 200,
        }),
      ),
  );
  await expect(submitForm("/recipes", new FormData())).rejects.toThrow(
    /redirect/i,
  );
});

for (const ok of [true, false]) {
  test(`logout ${ok ? "clears only active user" : "failure preserves"} browser state`, async () => {
    localStorage.clear(); sessionStorage.clear();
    setDocument({...doc, user: {id: "owner", display_name: "Owner", role: "member"}});
    writeScoped("local", "owner", "recipe-draft", "new", {title: "Soup"});
    writeScoped("session", "owner", "catalogue-foods", "active", {q: "Oats"});
    writeScoped("local", "other", "recipe-draft", "new", {title: "Other"});
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(ok ? {redirect: "/login"} : {detail: "Try again"}), {status: ok ? 200 : 503})));
    if (ok) await submitForm("/logout", new FormData());
    else await expect(submitForm("/logout", new FormData())).rejects.toThrow("Try again");
    expect(readScoped("local", "owner", "recipe-draft", "new") === null).toBe(ok);
    expect(readScoped("session", "owner", "catalogue-foods", "active") === null).toBe(ok);
    expect(readScoped("local", "other", "recipe-draft", "new")).toEqual({title: "Other"});
  });
}

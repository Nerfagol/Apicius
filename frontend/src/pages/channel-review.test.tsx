import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";
import { setDocument } from "../api";
import type { PageDocument } from "../types";
import ChannelReview from "./channel-review";

const preview = "Saved soup <b>literal text</b>\nIngredients: 100 g carrots";
function savedDocument(): PageDocument {
  return {
    schema_version: 1,
    page: "version_detail",
    user: { id: "member", display_name: "Member", role: "member" },
    csrf_token: "test-csrf",
    capabilities: { telegram: true },
    data: {
      version: {
        id: "saved-v2",
        title: "Saved soup",
        version_number: 2,
        status: "confirmed",
        final_weight_g: "500",
      },
      telegram_preview_text: preview,
    },
  };
}
let fetchMock: ReturnType<typeof vi.fn>;
beforeEach(() => {
  window.history.replaceState(
    { saved: true },
    "",
    "/versions/saved-v2?recipe_saved=updated&review_channel=1&keep=yes#ingredients",
  );
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});

test("opens only for the explicit review marker and renders the saved preview as plain text without requests", () => {
  render(<ChannelReview document={savedDocument()} />);
  const dialog = screen.getByRole("dialog", { name: "Review channel post" });
  expect(within(dialog).getByText("Saved soup · Version 2")).toBeVisible();
  const text = within(dialog).getByTestId("channel-review-preview");
  expect(text.textContent).toBe(preview);
  expect(text.querySelector("b")).toBeNull();
  expect(fetchMock).not.toHaveBeenCalled();
});

test.each(["", "?review_channel=0", "?recipe_saved=updated"])(
  "does not open for query %s",
  (query) => {
    window.history.replaceState(null, "", `/versions/saved-v2${query}`);
    render(<ChannelReview document={savedDocument()} />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  },
);

for (const gate of [
  "readonly",
  "anonymous",
  "unconfirmed",
  "unconfigured",
] as const) {
  test(`does not expose review or a stale form when ${gate}`, () => {
    const { rerender } = render(<ChannelReview document={savedDocument()} />);
    const staleForm = screen
      .getByRole("button", { name: "Post to channel" })
      .closest("form")!;
    const changed = savedDocument();
    if (gate === "readonly") changed.user!.role = "readonly";
    if (gate === "anonymous") changed.user = null;
    if (gate === "unconfirmed") changed.data.version.status = "draft";
    if (gate === "unconfigured") changed.capabilities.telegram = false;
    rerender(<ChannelReview document={changed} />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(staleForm.isConnected).toBe(false);
    fireEvent.submit(staleForm);
    expect(fetchMock).not.toHaveBeenCalled();
  });
}

test.each(["Cancel", "Close Review channel post"])(
  "%s keeps the saved recipe and removes only the review marker without requests",
  async (name) => {
    render(<ChannelReview document={savedDocument()} />);
    expect(screen.getByText(/Your recipe is saved/)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(
      window.location.pathname + window.location.search + window.location.hash,
    ).toBe("/versions/saved-v2?recipe_saved=updated&keep=yes#ingredients");
    expect(window.history.state).toEqual({ saved: true });
    expect(fetchMock).not.toHaveBeenCalled();
  },
);

test.each([false, true])(
  "posts only after explicit action, preserving CSRF and the saved version (existing post: %s)",
  async (existing) => {
    const doc = savedDocument();
    if (existing) doc.data.telegram_post = { id: "post1" };
    setDocument(doc);
    fetchMock.mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => doc,
    });
    render(<ChannelReview document={doc} />);
    expect(fetchMock).not.toHaveBeenCalled();
    const button = screen.getByRole("button", {
      name: existing ? "Update channel post" : "Post to channel",
    });
    expect(button.closest("form")).toHaveAttribute("method", "post");
    await userEvent.click(button);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toBe("/versions/saved-v2/post-to-telegram");
    expect(options.method).toBe("POST");
    expect(options.body.get("csrf_token")).toBe("test-csrf");
    expect(options.headers.get("X-CSRF-Token")).toBe("test-csrf");
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(window.location.search).toBe("?recipe_saved=updated&keep=yes");
  },
);

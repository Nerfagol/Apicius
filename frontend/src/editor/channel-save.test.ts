import { expect, test } from "vitest";
import { buildChannelReviewPath } from "./channel-save";
test("saved version review preserves save notices and hash without opening another origin", () => {
  expect(
    buildChannelReviewPath("/versions/abc?recipe_saved=updated#method"),
  ).toBe("/versions/abc?recipe_saved=updated&review_channel=1#method");
  expect(() =>
    buildChannelReviewPath("https://outside.test/versions/abc"),
  ).toThrow();
});

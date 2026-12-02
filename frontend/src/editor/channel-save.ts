import { safePath } from "../api";
/** Open review only after the existing save API has returned its saved-version URL. */
export function buildChannelReviewPath(path: string): string {
  const url = new URL(safePath(path), window.location.origin);
  url.searchParams.set("review_channel", "1");
  return url.pathname + url.search + url.hash;
}

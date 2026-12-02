import type { PageDocument, RedirectResult } from "./types";
import { clearBrowserState } from "./lib/browser-state";
export const PAGE_ACCEPT = "application/vnd.kbju.page+json";
let activeDocument: PageDocument | null = null;
export function setDocument(document: PageDocument) {
  activeDocument = document;
}
export function safePath(path: string) {
  if (!path.startsWith("/") || path.startsWith("//") || /[\\\r\n]/.test(path))
    throw new Error("Unsafe redirect");
  return path;
}
export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public payload: any,
  ) {
    super(message);
  }
}
export async function jsonRequest<T = any>(
  url: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", headers.get("Accept") || PAGE_ACCEPT);
  if (
    init.method &&
    !["GET", "HEAD"].includes(init.method.toUpperCase()) &&
    activeDocument?.csrf_token
  )
    headers.set("X-CSRF-Token", activeDocument.csrf_token);
  const response = await fetch(safePath(url), {
    ...init,
    headers,
    credentials: "same-origin",
    redirect: "error",
  });
  let payload: any;
  try {
    payload = response.status === 204 ? null : await response.json();
  } catch {
    throw new ApiError(
      "The server returned an unreadable response. Please try again.",
      response.status,
      null,
    );
  }
  if (payload?.redirect) safePath(payload.redirect);
  if (!response.ok && !payload?.schema_version) {
    if (response.status === 401 && payload?.redirect)
      window.location.assign(payload.redirect);
    const detail =
      typeof payload?.detail === "string"
        ? payload.detail
        : Array.isArray(payload?.detail)
          ? payload.detail.map((entry: any) => entry.msg).join("; ")
          : "This action could not be completed.";
    throw new ApiError(detail, response.status, payload);
  }
  return payload as T;
}
export async function requestPage(
  url = window.location.pathname + window.location.search,
): Promise<PageDocument> {
  const result = await jsonRequest<PageDocument | RedirectResult>(url, {
    headers: { Accept: PAGE_ACCEPT },
  });
  if ("redirect" in result) {
    window.location.assign(safePath(result.redirect));
    throw new Error("Redirecting…");
  }
  if (result.schema_version !== 1)
    throw new Error("Please refresh to load the current application.");
  setDocument(result);
  return result;
}
export async function submitForm(
  action: string,
  body: FormData,
): Promise<PageDocument | RedirectResult> {
  if (activeDocument?.csrf_token)
    body.set("csrf_token", activeDocument.csrf_token);
  const userId = activeDocument?.user?.id;
  const result = await jsonRequest<PageDocument | RedirectResult>(action, {
    method: "POST",
    body,
    headers: { Accept: PAGE_ACCEPT },
  });
  if (action === "/logout" && "redirect" in result && result.redirect === "/login") clearBrowserState(userId);
  return result;
}
export function completeMutation(result: PageDocument | RedirectResult) {
  if ("redirect" in result) window.location.assign(safePath(result.redirect));
  else {
    setDocument(result);
    window.dispatchEvent(new CustomEvent("kbju:page", { detail: result }));
  }
}

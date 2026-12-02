/** Browser-only preferences/drafts. Never store authentication or provider tokens. */
export type StorageKind = "local" | "session";
const PREFIX = "kbju:v1:";
function userPrefix(userId: string | undefined) {
  return userId ? `${PREFIX}${encodeURIComponent(userId)}:` : null;
}
function keyFor(userId: string | undefined, namespace: string, scope: string) {
  const prefix = userPrefix(userId);
  return prefix
    ? `${prefix}${encodeURIComponent(namespace)}:${encodeURIComponent(scope)}`
    : null;
}
function storage(kind: StorageKind): Storage {
  return kind === "local" ? window.localStorage : window.sessionStorage;
}
export function readScoped<T>(
  kind: StorageKind,
  userId: string | undefined,
  namespace: string,
  scope: string,
): T | null {
  try {
    const key = keyFor(userId, namespace, scope);
    if (!key) return null;
    const raw = storage(kind).getItem(key);
    return raw === null ? null : (JSON.parse(raw) as T);
  } catch {
    return null;
  }
}
export function writeScoped(
  kind: StorageKind,
  userId: string | undefined,
  namespace: string,
  scope: string,
  value: unknown,
): boolean {
  try {
    const key = keyFor(userId, namespace, scope);
    if (!key) return false;
    storage(kind).setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}
export function removeScoped(
  kind: StorageKind,
  userId: string | undefined,
  namespace: string,
  scope: string,
): void {
  try {
    const key = keyFor(userId, namespace, scope);
    if (key) storage(kind).removeItem(key);
  } catch {
    /* Storage can be disabled. */
  }
}
export function clearBrowserState(userId: string | undefined): void {
  const prefix = userPrefix(userId);
  if (!prefix) return;
  window.dispatchEvent(new CustomEvent("kbju:browser-state-cleared", {detail: {userId}}));
  for (const kind of ["local", "session"] as const) {
    try {
      const target = storage(kind);
      for (let i = target.length - 1; i >= 0; i--) {
        const key = target.key(i);
        if (key?.startsWith(prefix)) target.removeItem(key);
      }
    } catch {
      /* Logout must succeed even when browser storage is unavailable. */
    }
  }
}

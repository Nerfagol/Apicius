import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { readScoped, writeScoped } from "../lib/browser-state";
type Memory = { values: Record<string, string>; scrollY: number };
function validMemory(value: unknown): Memory | null {
  if (
    !value ||
    typeof value !== "object" ||
    !("values" in value) ||
    !("scrollY" in value)
  )
    return null;
  const record = value as Memory;
  return record.values &&
    typeof record.values === "object" &&
    !Array.isArray(record.values) &&
    Number.isFinite(record.scrollY) &&
    record.scrollY >= 0 &&
    record.scrollY < 10_000_000
    ? record
    : null;
}
export function useCatalogueState<T extends Record<string, string>>(
  userId: string | undefined,
  namespace: "foods" | "recipes",
  defaults: T,
  enabled = true,
) {
  const defaultsSignature = JSON.stringify(defaults);
  const initial = useMemo(
    () => JSON.parse(defaultsSignature) as T,
    [defaultsSignature],
  );
  const view =
    new URLSearchParams(window.location.search).get("view") || "active";
  const scope = `${window.location.pathname}?view=${view}`;
  const owner = `${userId || ""}:${namespace}:${scope}`;
  const storeNamespace = `catalogue-${namespace}`;
  const read = useCallback(
    () =>
      validMemory(
        readScoped<unknown>("session", userId, storeNamespace, scope),
      ),
    [userId, storeNamespace, scope],
  );
  const load = useCallback(() => {
    const values = { ...initial } as Record<string, string>,
      saved = enabled ? read() : null,
      params = new URLSearchParams(location.search);
    if (enabled)
      for (const key of Object.keys(values)) {
        const remembered = saved?.values[key];
        if (typeof remembered === "string" && remembered.length <= 200)
          values[key] = remembered;
        if (params.has(key))
          values[key] = (params.get(key) || "").slice(0, 200);
      }
    return values as T;
  }, [initial, read, enabled]);
  const [snapshot, setSnapshot] = useState(() => ({ owner, values: load() }));
  const state = snapshot.owner === owner ? snapshot.values : load();
  const live = useRef({ owner, values: state });
  if (live.current.owner !== owner) live.current = { owner, values: state };
  useEffect(() => {
    if (snapshot.owner !== owner) setSnapshot({ owner, values: load() });
  }, [owner, load, snapshot.owner]);
  const restoring = useRef(false);
  const restoreGeneration = useRef(0);
  const stopped = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (!enabled) return;
    const saved = read();
    const loaded = load();
    const matching = saved && Object.keys(initial).every(key =>
      (typeof saved.values[key] === "string" ? saved.values[key] : initial[key]) === loaded[key]);
    const scrollY = matching ? saved.scrollY : 0;
    const generation = ++restoreGeneration.current;
    let first = 0,
      second = 0;
    restoring.current = Boolean(scrollY);
    if (scrollY)
      first = requestAnimationFrame(() => {
        second = requestAnimationFrame(() => {
          if (restoreGeneration.current !== generation) return;
          window.scrollTo({ top: scrollY, left: 0, behavior: "instant" });
          restoring.current = false;
        });
      });
    else if (saved?.scrollY) window.scrollTo({top: 0, left: 0, behavior: "instant"});
    return () => {
      cancelAnimationFrame(first);
      cancelAnimationFrame(second);
      restoring.current = false;
    };
  }, [owner, enabled, read, load, initial]);
  useEffect(() => {
    if (!enabled) return;
    const cleared = (event: Event) => {
      if ((event as CustomEvent<{userId: string}>).detail?.userId === userId) stopped.current = owner;
    };
    const capture = () => {
      if (stopped.current !== owner && live.current.owner === owner && !restoring.current)
        writeScoped("session", userId, storeNamespace, scope, {
          values: live.current.values,
          scrollY: Math.max(0, window.scrollY),
        });
    };
    window.addEventListener("kbju:browser-state-cleared", cleared);
    window.addEventListener("pagehide", capture);
    return () => {
      capture();
      window.removeEventListener("pagehide", capture);
      window.removeEventListener("kbju:browser-state-cleared", cleared);
    };
  }, [owner, enabled, userId, storeNamespace, scope]);
  const apply = useCallback(
    (values: T) => {
      live.current = { owner, values };
      setSnapshot({ owner, values });
      if (!enabled || stopped.current === owner) return;
      restoreGeneration.current++;
      restoring.current = false;
      window.scrollTo({top: 0, left: 0, behavior: "instant"});
      writeScoped("session", userId, storeNamespace, scope, {
        values,
        scrollY: 0,
      });
      const params = new URLSearchParams(location.search);
      for (const key of Object.keys(initial)) {
        if (values[key] === initial[key]) params.delete(key);
        else params.set(key, values[key]);
      }
      const query = params.toString();
      history.replaceState(
        history.state,
        "",
        location.pathname + (query ? "?" + query : "") + location.hash,
      );
    },
    [owner, enabled, userId, storeNamespace, scope, initial],
  );
  const setValue = useCallback(
    (key: keyof T, value: string) => {
      if (!Object.hasOwn(initial, key)) return;
      apply({ ...live.current.values, [key]: value.slice(0, 200) } as T);
    },
    [apply, initial],
  );
  const reset = useCallback(() => apply({ ...initial }), [apply, initial]);
  return { state, setValue, reset };
}

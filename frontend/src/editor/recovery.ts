import { useEffect, useRef, useState } from "react";
import { readScoped, writeScoped, removeScoped } from "../lib/browser-state";
import type { EditorFood, EditorState } from "./model";
const namespace = "recipe-draft";
const lifetime = 24 * 60 * 60 * 1000;
type Draft = {
  version: 1;
  savedAt: number;
  title: string;
  category: string;
  weight: string;
  instructions: string;
  planning: string[];
  rows: { foodId: string | null; mass: string; raw: string }[];
};
const string = (value: unknown): value is string => typeof value === "string";
function valid(value: unknown): value is Draft {
  if (!value || typeof value !== "object") return false;
  const d = value as Draft;
  return (
    d.version === 1 &&
    Number.isFinite(d.savedAt) &&
    d.savedAt <= Date.now() &&
    Date.now() - d.savedAt < lifetime &&
    [d.title, d.category, d.weight, d.instructions].every(string) &&
    Array.isArray(d.planning) &&
    d.planning.every(string) &&
    Array.isArray(d.rows) &&
    d.rows.length <= 1000 &&
    d.rows.every(
      (row) =>
        row &&
        (row.foodId === null || string(row.foodId)) &&
        string(row.mass) &&
        string(row.raw),
    )
  );
}
function capture(state: EditorState): Draft {
  return {
    version: 1,
    savedAt: Date.now(),
    title: state.title,
    category: state.category,
    weight: state.weight,
    instructions: state.instructions,
    planning: [...state.planning],
    rows: state.rows.map((row) => ({
      foodId: row.food?.candidate_token ? null : row.food?.id || null,
      mass: row.mass,
      raw: row.raw || "",
    })),
  };
}
export function useRecipeRecovery(
  userId: string | undefined,
  scope: string,
  enabled: boolean,
  state: EditorState,
  dirty: boolean,
) {
  const [offer, setOffer] = useState<Draft | null>(() => {
    if (!enabled) return null;
    const value = readScoped<unknown>("local", userId, namespace, scope);
    if (valid(value)) return value;
    return null;
  });
  const stopped = useRef(false);
  const latest = useRef({ state, dirty, offer });
  latest.current = { state, dirty, offer };
  function persist() {
    const current = latest.current;
    if (enabled && !stopped.current && !current.offer && current.dirty)
      writeScoped("local", userId, namespace, scope, capture(current.state));
  }
  useEffect(() => {
    if (!enabled || offer || !dirty) return;
    const timer = window.setTimeout(persist, 500);
    return () => window.clearTimeout(timer);
  }, [state, dirty, offer, enabled]);
  useEffect(() => {
    const stopAfterLogout = (event: Event) => {
      if ((event as CustomEvent<{ userId: string }>).detail?.userId === userId)
        stopped.current = true;
    };
    window.addEventListener("pagehide", persist);
    window.addEventListener("kbju:browser-state-cleared", stopAfterLogout);
    return () => {
      window.removeEventListener("pagehide", persist);
      window.removeEventListener("kbju:browser-state-cleared", stopAfterLogout);
      persist();
    };
  }, []);
  function clear() {
    stopped.current = true;
    removeScoped("local", userId, namespace, scope);
    setOffer(null);
  }
  function discard() {
    removeScoped("local", userId, namespace, scope);
    setOffer(null);
  }
  function restore(foods: EditorFood[]): Partial<EditorState> | null {
    if (!offer) return null;
    const patch = {
      title: offer.title,
      category: offer.category,
      weight: offer.weight,
      instructions: offer.instructions,
      planning: offer.planning,
      rows: offer.rows.map((row, index) => ({
        id: `recovered-${index}`,
        food:
          foods.find(
            (food) => food.id === row.foodId && !food.candidate_token,
          ) || null,
        mass: row.mass,
        raw: row.raw,
      })),
    };
    setOffer(null);
    return patch;
  }
  return { offer, restore, discard, clear };
}

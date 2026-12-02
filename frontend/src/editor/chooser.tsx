import { useEffect, useRef, useState } from "react";
import { jsonRequest } from "../api";
import { Button, Dialog, Input, Select } from "../ui";
import {
  filterFoods,
  isAvailableLocalFood,
  foodName,
  ingredientNutrition,
  nutrientLabels,
  type EditorFood,
} from "./model";
import { QuickFood } from "./quick-food";
export function Nutrition({
  food,
  mass = "100",
}: {
  food: EditorFood | null;
  mass?: string;
}) {
  const values = ingredientNutrition(food, mass);
  return (
    <dl className="editor-nutrition">
      {nutrientLabels.map((label, i) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>
            {values
              ? Number(values[i].toFixed(i === 0 ? 0 : 1)).toLocaleString()
              : "—"}
          </dd>
        </div>
      ))}
    </dl>
  );
}
export function Chooser({
  open,
  onClose,
  onUse,
  foods,
  recent,
  scanAvailable,
  externalAvailable,
}: {
  open: boolean;
  onClose: () => void;
  onUse: (food: EditorFood) => void;
  foods: EditorFood[];
  recent: string[];
  scanAvailable: boolean;
  externalAvailable: boolean;
}) {
  const [query, setQuery] = useState(""),
    [category, setCategory] = useState(""),
    [quick, setQuick] = useState(false),
    [external, setExternal] = useState(false),
    [candidates, setCandidates] = useState<EditorFood[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [suggestions, setSuggestions] = useState<string[]>([]);
  const epoch = useRef(0);
  useEffect(() => {
    if (!open) {
      epoch.current++;
      setExternal(false);
      setQuick(false);
      setError("");
      setBusy(false);
    } else {
      setQuery("");
      setCategory("");
    }
  }, [open]);
  useEffect(() => {
    if (!open || !externalAvailable || query.trim().length < 2) {
      setSuggestions([]);
      return;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      jsonRequest<any>(
        `/api/foods/fatsecret/autocomplete?query=${encodeURIComponent(query)}`,
        { signal: controller.signal },
      )
        .then((result) =>
          setSuggestions(
            (result.suggestions || [])
              .map((item: any) =>
                typeof item === "string"
                  ? item
                  : item.name || item.expression || "",
              )
              .filter(Boolean),
          ),
        )
        .catch(() => {});
    }, 300);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query, open, externalAvailable]);
  async function search(expression = query) {
    const current = ++epoch.current;
    setExternal(true);
    setBusy(true);
    setError("");
    setCandidates([]);
    try {
      const result = await jsonRequest<any>(
        `/api/foods/fatsecret/search?expression=${encodeURIComponent(expression)}`,
      );
      if (current === epoch.current) setCandidates(result.candidates || []);
    } catch (e) {
      if (current === epoch.current) setError((e as Error).message);
    } finally {
      if (current === epoch.current) setBusy(false);
    }
  }
  const localFoods = foods.filter(isAvailableLocalFood);
  const filtered = filterFoods(localFoods, query, category, recent);
  return (
    <>
      <Dialog
        open={open && !quick && !external}
        onOpenChange={(value) => {
          if (!value) onClose();
        }}
        title="Choose Product"
        description="Local foods and reviewed imports"
        className="editor-chooser"
      >
        <Input
          autoFocus
          type="search"
          aria-label="Search local foods"
          placeholder="Search ingredients or products…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <Select
          aria-label="Food category"
          value={category}
          onChange={(e) => setCategory(e.target.value)}
        >
          <option value="">All categories</option>
          {Array.from(
            new Set(localFoods.map((food) => food.category || "Other")),
          )
            .sort()
            .map((value) => (
              <option key={value}>{value}</option>
            ))}
        </Select>
        <p>
          {!query.trim() && recent.length
            ? "Recent ingredients first"
            : "Your foods"}{" "}
          · {filtered.length} results
        </p>
        <div className="editor-food-results">
          {filtered.map((food) => (
            <Button
              type="button"
              variant="ghost"
              className="editor-food-result"
              key={food.id}
              onClick={() => onUse(food)}
            >
              <span aria-hidden="true">{food.emoji || "•"}</span>
              <span>
                <strong>{foodName(food)}</strong>
                <small>
                  {food.category || "Other"}
                  {recent.includes(food.id) ? " · Recent" : ""}
                </small>
              </span>
            </Button>
          ))}
          {!filtered.length && (
            <p role="status">
              No local foods match. Try another name or add a product.
            </p>
          )}
        </div>
        {externalAvailable && suggestions.length > 0 && (
          <div aria-label="FatSecret search suggestions">
            {suggestions.map((item, i) => (
              <Button
                type="button"
                variant="ghost"
                key={i}
                onClick={() => void search(item)}
              >
                {item}
              </Button>
            ))}
          </div>
        )}
        <div className="editor-dialog-actions">
          <Button
            type="button"
            variant="outline"
            disabled={!query.trim() || !externalAvailable}
            onClick={() => void search()}
          >
            Search FatSecret
          </Button>
          <Button type="button" onClick={() => setQuick(true)}>
            Add New Product
          </Button>
        </div>
        {!externalAvailable && <p>FatSecret search is unavailable.</p>}
      </Dialog>
      <Dialog
        open={open && external}
        onOpenChange={(value) => {
          if (!value) {
            epoch.current++;
            setExternal(false);
          }
        }}
        title="Choose from FatSecret"
        description="Review nutrition per 100 g. Imports are saved only when you save the recipe."
        className="editor-chooser"
      >
        <p role="status">
          {busy
            ? "Loading FatSecret foods…"
            : `${candidates.length} foods ready to review`}
        </p>
        {error && <p role="alert">{error}</p>}
        {candidates.map((food, index) => (
          <article className="editor-candidate" key={index}>
            <h3>{foodName(food)}</h3>
            <p>
              {food.region || "US"} dataset · normalized from{" "}
              {food.serving_description || "100 g"}
            </p>
            <Nutrition food={food} />
            <Button
              type="button"
              onClick={() => {
                onUse({ ...food, id: "", canonical_name: foodName(food) });
                setExternal(false);
              }}
            >
              Add to recipe
            </Button>
          </article>
        ))}
        <Button
          type="button"
          variant="outline"
          onClick={() => {
            epoch.current++;
            setExternal(false);
          }}
        >
          Back to local foods
        </Button>
      </Dialog>
      <QuickFood
        open={open && quick}
        onClose={() => setQuick(false)}
        onUse={onUse}
        available={scanAvailable}
        foods={localFoods}
      />
    </>
  );
}

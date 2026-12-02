import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { Camera, ImageUp, PencilLine, ScanLine } from "lucide-react";
import "./quick-food.css";
import { jsonRequest } from "../api";
import { Button, Dialog, Field, Input, Notice } from "../ui";
import { foodName, type EditorFood } from "./model";
import { productKeys, similarFoods, validateProduct } from "./product-input";
import { formatFoodNutrient } from "../lib/nutrition-format";
const names: Record<string, string> = {
  name: "Product name",
  kcal_per_100g: "Calories (kcal)",
  protein_per_100g: "Protein (g)",
  fat_per_100g: "Fat (g)",
  carbs_per_100g: "Carbs (g)",
  fiber_per_100g: "Fibre (g, optional)",
};
export function QuickFood({
  open,
  onClose,
  onUse,
  available,
  foods = [],
}: {
  open: boolean;
  onClose: () => void;
  onUse: (food: EditorFood) => void;
  available: boolean;
  foods?: EditorFood[];
}) {
  const id = useId();
  const [mode, setMode] = useState<"manual" | "scan">("manual"),
    [values, setValues] = useState<Record<string, string>>({}),
    [photo, setPhoto] = useState<File | null>(null),
    [preview, setPreview] = useState(""),
    [label, setLabel] = useState(""),
    [review, setReview] = useState<any>(null),
    [busy, setBusy] = useState(""),
    [error, setError] = useState(""),
    [errors, setErrors] = useState<Record<string, string>>({});
  const inputs = useRef<Record<string, HTMLInputElement | null>>({});
  const suggestions = similarFoods(foods, values.name || "");
  const reviewHint = (key: string) => {
    if (mode !== "scan" || !review) return "";
    const original = String(
      review.extraction?.[key === "name" ? "food_name" : key] ?? "",
    ).trim();
    const current = (values[key] || "").trim();
    if (!current)
      return key === "fiber_per_100g"
        ? "Not shown on label · optional."
        : original
          ? "Value needed."
          : "Missing from label · enter a value.";
    if (!original) return "Added during review.";
    const same =
      key === "name"
        ? current === original
        : Number(current) === Number(original);
    return same
      ? "Extracted from label."
      : `Corrected · label showed ${original}.`;
  };
  function updateValue(key: string, value: string) {
    const next = { ...values, [key]: value };
    setValues(next);
    if (key in errors)
      setErrors((previous) => ({
        ...previous,
        [key]: validateProduct(next)[key] || "",
      }));
  }
  function keyboard(event: KeyboardEvent<HTMLInputElement>, key: string) {
    if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
    event.preventDefault();
    const next =
      productKeys[productKeys.indexOf(key as (typeof productKeys)[number]) + 1];
    if (next) inputs.current[next]?.focus();
    else event.currentTarget.blur();
  }
  function fieldProps(key: string) {
    return {
      ref: (element: HTMLInputElement | null) => {
        inputs.current[key] = element;
      },
      id: `${id}-${key}`,
      "aria-invalid": errors[key] ? (true as const) : undefined,
      "aria-describedby":
        [
          errors[key] && `${id}-${key}-error`,
          reviewHint(key) && `${id}-${key}-review`,
        ]
          .filter(Boolean)
          .join(" ") || undefined,
      enterKeyHint:
        key === "fiber_per_100g" ? ("done" as const) : ("next" as const),
      onKeyDown: (event: KeyboardEvent<HTMLInputElement>) =>
        keyboard(event, key),
      onBlur: () =>
        setErrors((previous) => ({
          ...previous,
          [key]: validateProduct(values)[key] || "",
        })),
    };
  }
  function feedback(key: string) {
    return (
      <>
        {errors[key] && (
          <span id={`${id}-${key}-error`} className="field-error">
            {errors[key]}
          </span>
        )}
        {reviewHint(key) && (
          <small id={`${id}-${key}-review`} className="quick-food-review-hint">
            {reviewHint(key)}
          </small>
        )}
      </>
    );
  }
  const photoEpoch = useRef(0),
    epoch = useRef(0),
    labelRef = useRef(""),
    openRef = useRef(open);
  openRef.current = open;
  const reject = (id: string) =>
    id
      ? jsonRequest(`/api/foods/label-photo/${encodeURIComponent(id)}/reject`, {
          method: "POST",
        }).catch(() => {})
      : Promise.resolve();
  useEffect(() => {
    labelRef.current = label;
  }, [label]);
  useEffect(() => {
    setPreview("");
    if (!photo) return;
    let active = true;
    const reader = new FileReader();
    reader.onload = () => {
      if (active && openRef.current && typeof reader.result === "string")
        setPreview(reader.result);
    };
    reader.onerror = () => {
      if (active && openRef.current)
        setError("The photo preview could not be read. Choose another image.");
    };
    reader.readAsDataURL(photo);
    return () => {
      active = false;
      if (reader.readyState === 1) reader.abort();
    };
  }, [photo]);
  useEffect(() => {
    if (!open) {
      photoEpoch.current++;
      epoch.current++;
      void reject(labelRef.current);
      labelRef.current = "";
      setLabel("");
      setPhoto(null);
      setReview(null);
      setValues({});
      setErrors({});
      setError("");
      setBusy("");
    }
  }, [open]);
  useEffect(
    () => () => {
      photoEpoch.current++;
      epoch.current++;
      void reject(labelRef.current);
    },
    [],
  );
  async function extract() {
    if (!photo) return;
    const current = ++epoch.current;
    setBusy("Reading nutrition label…");
    setError("");
    void reject(labelRef.current);
    setLabel("");
    labelRef.current = "";
    const body = new FormData();
    body.set("photo", photo);
    try {
      const result = await jsonRequest<any>("/api/foods/label-photo/extract", {
        method: "POST",
        body,
      });
      if (current !== epoch.current || !openRef.current) {
        void reject(result.label_photo_id);
        return;
      }
      labelRef.current = result.label_photo_id;
      setLabel(result.label_photo_id);
      setReview(result);
      const extracted = Object.fromEntries(
        Object.keys(names).map((key) => [
          key,
          String(result.extraction?.[key === "name" ? "food_name" : key] ?? ""),
        ]),
      );
      setValues(extracted);
      setErrors(validateProduct(extracted));
    } catch (e) {
      if (current === epoch.current) setError((e as Error).message);
    } finally {
      if (current === epoch.current) setBusy("");
    }
  }
  async function choosePhoto(file: File | undefined) {
    if (!file) return;
    const selection = ++photoEpoch.current;
    setError("");
    if (
      !["image/jpeg", "image/png", "image/webp"].includes(file.type) ||
      file.size > 10 * 1024 * 1024
    ) {
      setError("Choose JPEG, PNG, or WebP up to 10 MB and 40 megapixels.");
      return;
    }
    try {
      const bitmap = await createImageBitmap(file);
      const pixels = bitmap.width * bitmap.height;
      bitmap.close();
      if (selection !== photoEpoch.current || !openRef.current) return;
      if (pixels > 40_000_000) {
        setError("Choose an image up to 40 megapixels.");
        return;
      }
    } catch {
      /* The server validates image content and decoded pixel count. */
    }
    if (selection !== photoEpoch.current || !openRef.current) return;
    epoch.current++;
    void reject(labelRef.current);
    labelRef.current = "";
    setLabel("");
    setReview(null);
    setPhoto(file);
    setBusy("");
  }
  async function create() {
    if (mode === "scan" && !label) {
      setError("Read and review a label photo before creating this product.");
      return;
    }
    const invalid = validateProduct(values);
    setErrors(invalid);
    if (Object.keys(invalid).length) {
      setError("Check the highlighted fields before creating this product.");
      inputs.current[productKeys.find((key) => invalid[key])!]?.focus();
      return;
    }
    const current = ++epoch.current;
    setBusy("Creating product…");
    setError("");
    try {
      const food = await jsonRequest<EditorFood>("/api/foods/quick-create", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...Object.fromEntries(
            Object.entries(values).map(([key, value]) => [key, value.trim()]),
          ),
          mode,
          label_photo_id: mode === "scan" ? label : null,
        }),
      });
      if (current !== epoch.current) return;
      if (mode === "manual") void reject(labelRef.current);
      labelRef.current = "";
      setLabel("");
      onUse({
        ...food,
        canonical_name: food.canonical_name || food.name || "",
      });
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      if (current === epoch.current) setBusy("");
    }
  }
  return (
    <Dialog
      open={open}
      onOpenChange={(value) => {
        if (!value && busy !== "Creating product…") onClose();
      }}
      title="Add New Product"
      description="Enter nutrition per 100 g. Review extracted values before creating a local food."
      className="editor-product-dialog"
    >
      <div
        className="quick-food-methods"
        role="tablist"
        aria-label="Product creation method"
      >
        {(["manual", "scan"] as const).map((tab) => (
          <Button
            key={tab}
            type="button"
            role="tab"
            id={`${id}-${tab}`}
            aria-controls={`${id}-panel`}
            tabIndex={mode === tab ? 0 : -1}
            aria-selected={mode === tab}
            variant={mode === tab ? "default" : "outline"}
            disabled={!!busy}
            onClick={() => setMode(tab)}
            onKeyDown={(event) => {
              if (
                !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)
              )
                return;
              event.preventDefault();
              const next =
                event.key === "Home"
                  ? "manual"
                  : event.key === "End"
                    ? "scan"
                    : tab === "manual"
                      ? "scan"
                      : "manual";
              setMode(next);
              event.currentTarget.parentElement
                ?.querySelector<HTMLButtonElement>(`[id="${id}-${next}"]`)
                ?.focus();
            }}
          >
            {tab === "manual" ? (
              <PencilLine size={18} aria-hidden="true" />
            ) : (
              <ScanLine size={18} aria-hidden="true" />
            )}
            {tab === "manual" ? "Manual" : "Scan label"}
          </Button>
        ))}
      </div>
      <div
        id={`${id}-panel`}
        role="tabpanel"
        aria-labelledby={`${id}-${mode}`}
        className="quick-food-panel"
      >
        {mode === "scan" && (
          <section aria-label="Scan label" className="quick-food-scan">
            <div className="quick-food-photo-actions">
              {[true, false].map((camera) => (
                <label key={String(camera)} className="quick-food-photo-action">
                  {camera ? (
                    <Camera size={20} aria-hidden="true" />
                  ) : (
                    <ImageUp size={20} aria-hidden="true" />
                  )}
                  <span>{camera ? "Take photo" : "Upload image"}</span>
                  <input
                    className="sr-only"
                    aria-label={camera ? "Take photo" : "Upload image"}
                    type="file"
                    accept="image/jpeg,image/png,image/webp"
                    capture={camera ? "environment" : undefined}
                    disabled={!!busy}
                    onChange={(e) => void choosePhoto(e.target.files?.[0])}
                  />
                </label>
              ))}
            </div>
            <p className="quick-food-photo-hint">
              {photo ? photo.name + " · " : ""}JPEG, PNG, or WebP · up to 10 MB
              and 40 MP
            </p>
            {preview && (
              <img
                className="editor-label-preview"
                src={preview}
                alt="Selected nutrition label"
              />
            )}
            <Button
              type="button"
              disabled={!photo || !!busy || !available}
              onClick={() => void extract()}
            >
              Read Nutrition Label
            </Button>
            {!available && (
              <p>
                Label scanning is unavailable. Manual entry remains available.
              </p>
            )}
            {review && (
              <Notice>
                <strong>Review every extracted value</strong>
                <p>
                  Confidence {Math.round(Number(review.confidence || 0) * 100)}%
                </p>
                <ul>
                  {(review.warnings || []).map((warning: string, i: number) => (
                    <li key={i}>{warning}</li>
                  ))}
                </ul>
              </Notice>
            )}
          </section>
        )}
        <div className="quick-food-fields">
          <Field label="Product name">
            <Input
              {...fieldProps("name")}
              aria-label="Product name"
              value={values.name || ""}
              onChange={(event) => updateValue("name", event.target.value)}
              disabled={!!busy}
              autoComplete="off"
              required
              maxLength={200}
            />
            {feedback("name")}
          </Field>
          {suggestions.length > 0 && (
            <section
              className="quick-food-duplicates"
              aria-label="Similar household foods"
            >
              <h3>Already in your foods?</h3>
              <p>
                Use an existing product, or continue below to create a separate
                one.
              </p>
              {suggestions.map((food) => (
                <div className="quick-food-duplicate" key={food.id}>
                  <div>
                    <strong>{foodName(food)}</strong>
                    <small>
                      {food.category || "Local food"} ·{" "}
                      {formatFoodNutrient(food.kcal_per_100g, "kcal_per_100g")}{" "}
                      kcal / 100 g
                    </small>
                  </div>
                  <Button
                    variant="outline"
                    disabled={!!busy}
                    aria-label={`Use existing ${foodName(food)}`}
                    onClick={() => {
                      void reject(labelRef.current);
                      labelRef.current = "";
                      setLabel("");
                      onUse(food);
                      onClose();
                    }}
                  >
                    Use existing
                  </Button>
                </div>
              ))}
            </section>
          )}
          <fieldset className="quick-food-nutrition">
            <legend>
              Nutrition <span>per 100 g</span>
            </legend>
            <div className="quick-food-nutrient-grid">
              {Object.entries(names)
                .filter(([key]) => key !== "name")
                .map(([key, name]) => (
                  <Field
                    key={key}
                    className={
                      key === "kcal_per_100g" ? "quick-food-energy" : ""
                    }
                    label={
                      <>
                        {key === "kcal_per_100g"
                          ? "Calories"
                          : name.split(" (")[0]}
                        {key === "fiber_per_100g" && (
                          <small className="quick-food-optional">
                            Optional
                          </small>
                        )}
                      </>
                    }
                  >
                    <span className="quick-food-number">
                      <Input
                        {...fieldProps(key)}
                        aria-label={name}
                        value={values[key] || ""}
                        onChange={(event) =>
                          updateValue(key, event.target.value)
                        }
                        disabled={!!busy}
                        type="number"
                        min="0"
                        step="any"
                        inputMode="decimal"
                        required={key !== "fiber_per_100g"}
                      />
                      <span aria-hidden="true">
                        {key === "kcal_per_100g" ? "kcal" : "g"}
                      </span>
                    </span>
                    {feedback(key)}
                  </Field>
                ))}
            </div>
          </fieldset>
        </div>
      </div>
      {error && (
        <p role="alert" className="editor-error">
          {error}
        </p>
      )}
      <p role="status" className="quick-food-status">
        {busy}
      </p>
      <div className="editor-dialog-actions">
        <Button
          type="button"
          variant="outline"
          disabled={busy === "Creating product…"}
          onClick={onClose}
        >
          Cancel
        </Button>
        <Button
          type="button"
          disabled={!!busy || (mode === "scan" && !label)}
          onClick={() => void create()}
        >
          {mode === "scan" ? "Accept and use" : "Create and use"}
        </Button>
      </div>
    </Dialog>
  );
}

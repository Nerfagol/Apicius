import { useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  MoreHorizontal,
  Plus,
  Trash2,
  UtensilsCrossed,
  Scale,
  Check,
  Send,
} from "lucide-react";
import type { PageDocument, RecipeVersion } from "../types";
import { submitForm } from "../api";
import { Button, Dialog, Field, Input, Select, Notice } from "../ui";
import { Chooser, Nutrition } from "../editor/chooser";
import { Cover } from "../editor/cover";
import { Instructions } from "../editor/instructions";
import {
  foodName,
  ingredientNutrition,
  nutrientLabels,
  recipeForm,
  validateRecipe,
  type EditorFood,
  type EditorState,
  type Row,
} from "../editor/model";
import { useRecipeRecovery } from "../editor/recovery";
import { EditorSyncNotices } from "../editor/sync-notices";
import { buildChannelReviewPath } from "../editor/channel-save";
import "../editor/editor.css";
function initialState(document: PageDocument): EditorState {
  const d = document.data,
    form = d.draft_form,
    version = d.version as RecipeVersion | undefined,
    foods = [
      ...(d.all_foods || []),
      ...Object.values(d.foods || {}),
    ] as EditorFood[];
  return {
    title: form?.title ?? version?.title ?? "",
    category:
      form?.category ??
      version?.family?.category ??
      d.default_recipe_category ??
      "Other",
    weight: String(form?.final_weight_g ?? version?.final_weight_g ?? ""),
    instructions: form?.cooking_instructions ?? version?.comment ?? "",
    planning: form?.planning_labels || [],
    cover: form?.cover_token || "",
    rows: (form?.ingredients ?? version?.ingredients ?? []).map(
      (ingredient: any, index: number) => ({
        id: ingredient.id || `initial-${index}`,
        food: ingredient.fatsecret_candidate
          ? {
              ...ingredient.fatsecret_candidate,
              id: "",
              candidate_token: ingredient.fatsecret_candidate_token,
            }
          : foods.find((food) => food.id === ingredient.food_item_id) || null,
        mass: String(ingredient.mass_g ?? ""),
        raw: ingredient.raw_text || "",
      }),
    ),
  };
}
function RecipeEditorWorkspace({ document: page }: { document: PageDocument }) {
  const [document, setDocument] = useState(page),
    [state, setState] = useState(() => initialState(page)),
    [baseline, setBaseline] = useState(() =>
      JSON.stringify(initialState(page)),
    ),
    [errors, setErrors] = useState<Record<string, string>>(
      page.data.draft_errors || {},
    ),
    [busy, setBusy] = useState(false),
    [chooser, setChooser] = useState<string | null>(null),
    [foods, setFoods] = useState<EditorFood[]>(page.data.all_foods || []),
    [confirm, setConfirm] = useState(false),
    [menu, setMenu] = useState(false),
    [keyboardOpen, setKeyboardOpen] = useState(false),
    [saveOptions, setSaveOptions] = useState(false),
    [leave, setLeave] = useState(""),
    [message, setMessage] = useState(""),
    [removed, setRemoved] = useState<{ row: Row; index: number } | null>(null);
  const summary = useRef<HTMLDivElement>(null),
    footer = useRef<HTMLElement>(null),
    main = useRef<HTMLDivElement>(null),
    trigger = useRef<HTMLElement | null>(null),
    dirty = JSON.stringify(state) !== baseline,
    dirtyRef = useRef(dirty),
    saving = useRef(false);
  const nextIngredientId = useRef(0);
  dirtyRef.current = dirty;
  const d = document.data,
    v = d.version as RecipeVersion | undefined,
    isNew = d.editor_is_new ?? document.page === "recipe_new",
    draft = d.is_draft ?? v?.status === "draft",
    editable =
      document.user?.role === "admin" || document.user?.role === "member",
    back = isNew
      ? "/recipes"
      : `/recipes/${v?.recipe_family_id || v?.family?.id}`,
    categories = d.recipe_categories || ["Other"];
  const channelReady = Boolean(document.capabilities.telegram);
  const channelSaveAllowed =
    channelReady && (isNew || v?.status === "confirmed");
  const channelHelp = !channelReady
    ? "Telegram channel posting is not configured."
    : !isNew && v?.status !== "confirmed"
      ? "Save and confirm this draft before channel posting."
      : isNew
        ? "Save the recipe, then review the channel message."
        : "Saves changes to this version, then opens the message preview.";
  const recovery = useRecipeRecovery(
    document.user?.id,
    isNew ? "new" : `version:${v?.id}`,
    editable,
    state,
    dirty,
  );
  useEffect(() => {
    const next = initialState(page);
    setDocument(page);
    setState(next);
    setBaseline(JSON.stringify(next));
    setErrors(page.data.draft_errors || {});
    setFoods(page.data.all_foods || []);
  }, [page]);
  useEffect(() => {
    const prevent = (event: BeforeUnloadEvent) => {
      if (dirtyRef.current && !saving.current) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", prevent);
    const navigate = (event: MouseEvent) => {
      const link = (event.target as HTMLElement).closest("a");
      if (
        !link ||
        !dirtyRef.current ||
        saving.current ||
        link.target === "_blank" ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        link.hash ||
        !link.href.startsWith(location.origin)
      )
        return;
      event.preventDefault();
      event.stopPropagation();
      setLeave(link.href);
    };
    window.document.addEventListener("click", navigate, true);
    return () => {
      window.removeEventListener("beforeunload", prevent);
      window.document.removeEventListener("click", navigate, true);
    };
  }, []);
  useEffect(() => {
    window.document.body.classList.add("react-recipe-editor");
    const panel = footer.current;
    let viewportWidth = window.innerWidth;
    let restingHeight = window.innerHeight;
    const resize = () => {
      const viewport = window.visualViewport;
      // Android may resize both viewports; compare against the resting height.
      // Ignore small width/zoom rounding changes while Android pans a focused
      // input; only a substantial width change starts an orientation baseline.
      if (Math.abs(window.innerWidth - viewportWidth) > 80) {
        viewportWidth = window.innerWidth;
        restingHeight = window.innerHeight;
      } else restingHeight = Math.max(restingHeight, window.innerHeight);
      const keyboard = restingHeight - (viewport?.height || window.innerHeight);
      panel?.classList.toggle("editor-keyboard-open", keyboard > 120);
      setKeyboardOpen(keyboard > 120 && window.innerWidth < 1024);
      for (const [name, value] of [
        ["--editor-visible-height", viewport?.height || window.innerHeight],
        ["--editor-visible-top", viewport?.offsetTop || 0],
      ] as const) {
        const pixels = `${value}px`;
        if (window.document.body.style.getPropertyValue(name) !== pixels)
          window.document.body.style.setProperty(name, pixels);
      }
      // Fixed elements use the layout viewport, which can extend behind the
      // keyboard. Account for both viewport resizing and Android's visual pan.
      panel?.style.setProperty(
        "--editor-keyboard-inset",
        `${Math.max(0, window.innerHeight - (viewport?.height || window.innerHeight) - (viewport?.offsetTop || 0))}px`,
      );
      const height = panel?.getBoundingClientRect().height || 180;
      main.current?.style.setProperty(
        "--editor-footer-height",
        `${height + 32}px`,
      );
    };
    const observer =
      typeof ResizeObserver !== "undefined" ? new ResizeObserver(resize) : null;
    if (panel) observer?.observe(panel);
    window.visualViewport?.addEventListener("resize", resize);
    window.visualViewport?.addEventListener("scroll", resize);
    window.addEventListener("resize", resize);
    resize();
    return () => {
      window.document.body.classList.remove("react-recipe-editor");
      window.document.body.style.removeProperty("--editor-visible-height");
      window.document.body.style.removeProperty("--editor-visible-top");
      observer?.disconnect();
      window.visualViewport?.removeEventListener("resize", resize);
      window.visualViewport?.removeEventListener("scroll", resize);
      window.removeEventListener("resize", resize);
    };
  }, []);
  const update = (patch: Partial<EditorState>) =>
    setState((previous) => ({ ...previous, ...patch }));
  function updateRow(id: string, patch: Partial<Row>) {
    setState((previous) => ({
      ...previous,
      rows: previous.rows.map((row) =>
        row.id === id ? { ...row, ...patch } : row,
      ),
    }));
  }
  function choose(id: string, event: React.MouseEvent<HTMLButtonElement>) {
    trigger.current = event.currentTarget;
    setChooser(id);
  }
  function closeChooserWithFocus(target: () => HTMLElement | null) {
    const dom = window.document;
    const previousFocus = dom.activeElement;
    setChooser(null);
    requestAnimationFrame(() => {
      // The dialog can disappear before this callback and the user may already
      // have moved on to another field.
      if (dom.activeElement === dom.body || dom.activeElement === previousFocus) {
        target()?.focus();
      }
    });
  }
  function closeChooser() {
    closeChooserWithFocus(() => trigger.current);
  }
  function useFood(food: EditorFood) {
    if (!chooser) return;
    updateRow(chooser, { food, raw: foodName(food) });
    if (food.id && !foods.some((item) => item.id === food.id))
      setFoods((previous) => [...previous, food]);
    const rowId = chooser;
    closeChooserWithFocus(() =>
      window.document.getElementById(`mass-${rowId}`),
    );
  }
  function addIngredient() {
    // Local React/DOM identity only; works on HTTP emulator and LAN origins too.
    const id = `editor-row-${++nextIngredientId.current}`;
    setState((previous) => ({
      ...previous,
      rows: [...previous.rows, { id, food: null, mass: "" }],
    }));
    requestAnimationFrame(() => {
      trigger.current = window.document.getElementById(`food-${id}`);
      setChooser(id);
    });
  }
  async function save(action: string, reviewChannel = false) {
    if (!editable || busy || (reviewChannel && !channelSaveAllowed)) return;
    setRemoved(null);
    const invalid = validateRecipe(state);
    setErrors(invalid);
    if (Object.keys(invalid).length) {
      setConfirm(false);
      requestAnimationFrame(() => summary.current?.focus());
      return;
    }
    setBusy(true);
    saving.current = true;
    setMessage("Saving recipe…");
    try {
      const result = await submitForm(
        isNew ? "/recipes" : `/versions/${v?.id}/save`,
        recipeForm(state, action, document.csrf_token),
      );
      if ("redirect" in result) {
        const destination = reviewChannel
          ? buildChannelReviewPath(result.redirect)
          : result.redirect;
        recovery.clear();
        setBaseline(JSON.stringify(state));
        location.assign(destination);
        return;
      }
      setDocument(result);
      setErrors(
        result.data.draft_errors || {
          recipe:
            "The recipe could not be saved. Check the fields and try again.",
        },
      );
      setMessage("Check the highlighted fields.");
      requestAnimationFrame(() => summary.current?.focus());
    } catch (e) {
      setErrors({ recipe: (e as Error).message });
      setMessage("Recipe was not saved. Your edits are preserved.");
      requestAnimationFrame(() => summary.current?.focus());
    } finally {
      setBusy(false);
      saving.current = false;
      setConfirm(false);
    }
  }
  const totals = state.rows.reduce(
      (sum, row) => {
        const values = ingredientNutrition(row.food, row.mass);
        return sum.map((value, index) => value + (values?.[index] || 0));
      },
      [0, 0, 0, 0],
    ),
    validWeight = Number(state.weight) > 0;
  const fieldError = (key: string) =>
    errors[key]
      ? { "aria-invalid": true as const, "aria-describedby": `error-${key}` }
      : {};
  return (
    <div className="editor-workspace" ref={main}>
      <header className="editor-focus-header">
        <a href={back} aria-label="Back to recipes">
          <ArrowLeft size={19} aria-hidden="true" />
        </a>
        <div>
          <strong>{isNew ? "New Recipe" : "Recipe Editor"}</strong>
          {v && (
            <small>
              v{v.version_number} · {v.status}
            </small>
          )}
        </div>
        <Button
          type="button"
          variant="ghost"
          aria-label="Editor actions"
          aria-expanded={menu}
          onClick={() => setMenu(!menu)}
        >
          <MoreHorizontal size={20} aria-hidden="true" />
        </Button>
        {menu && (
          <div className="editor-context-menu">
            <p>
              {dirty
                ? "Unsaved changes"
                : isNew
                  ? "Not saved yet"
                  : "No unsaved changes"}
            </p>
            <p>
              Last saved:{" "}
              {v?.updated_at
                ? new Date(v.updated_at).toLocaleString()
                : "Never"}
            </p>
            <a href={back}>
              {isNew ? "Discard new recipe" : "Back to recipe history"}
            </a>
            {v && <a href={`/versions/${v.id}`}>View saved version</a>}
          </div>
        )}
      </header>
      <div className="editor-desktop-heading">
        <a href={back}>
          <ArrowLeft size={15} aria-hidden="true" />{" "}
          {isNew ? "Recipes" : "Recipe history"}
        </a>
        <h1>{isNew ? "New Recipe" : `Edit ${v?.title || "recipe"}`}</h1>
        <p>
          {isNew
            ? "Add ingredients and the cooked weight to calculate nutrition."
            : `Version ${v?.version_number} · ${v?.status}`}
        </p>
      </div>
      {!editable && <Notice>This recipe is read only.</Notice>}
      {!isNew && <EditorSyncNotices data={d} />}
      {editable && recovery.offer && (
        <section className="editor-recovery" aria-label="Unsaved browser draft">
          <div>
            <strong>Unsaved recipe draft found</strong>
            <p>Restore your edits from this browser, or discard this draft.</p>
          </div>
          <div className="editor-recovery-actions">
            <Button
              type="button"
              variant="outline"
              onClick={() => recovery.discard()}
            >
              Discard draft
            </Button>
            <Button
              type="button"
              onClick={() => {
                const restored = recovery.restore([
                  ...foods,
                  ...Object.values(d.foods || {}),
                ] as EditorFood[]);
                if (restored) {
                  update(restored);
                  setRemoved(null);
                  setMessage(
                    "Draft restored. Choose products again where needed.",
                  );
                }
              }}
            >
              Restore draft
            </Button>
          </div>
        </section>
      )}
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void save(isNew ? "create" : draft ? "save_draft" : "save_new");
        }}
      >
        <div className="editor-fields">
          <div
            ref={summary}
            tabIndex={-1}
            role="alert"
            hidden={!Object.keys(errors).length}
            className="editor-error-summary"
          >
            <h2>Check the highlighted fields</h2>
            <ul>
              {Object.entries(errors).map(([key, error]) => (
                <li key={key} id={`error-${key}`}>
                  <a
                    href={`#${key.startsWith("ingredient_") ? `food-${state.rows[Number(key.split("_")[1]) - 1]?.id}` : key === "final_weight_g" ? "final-weight-g" : key}`}
                    onClick={() =>
                      requestAnimationFrame(() =>
                        window.document
                          .getElementById(
                            key.startsWith("ingredient_")
                              ? `${key.endsWith("_mass") ? "mass" : "food"}-${state.rows[Number(key.split("_")[1]) - 1]?.id}`
                              : key === "final_weight_g"
                                ? "final-weight-g"
                                : key,
                          )
                          ?.focus(),
                      )
                    }
                  >
                    {error}
                  </a>
                </li>
              ))}
            </ul>
          </div>
          <fieldset disabled={!editable || busy} className="editor-fieldset">
            <section
              className="editor-section"
              aria-labelledby="details-heading"
            >
              <div className="editor-section-heading">
                <h2 id="details-heading">Recipe Details</h2>
              </div>
              <div className="editor-details-grid">
                <Field label="Recipe name" error={errors.title}>
                  <Input
                    id="title"
                    name="title"
                    autoComplete="off"
                    placeholder="e.g. Chicken & vegetable soup"
                    className="editor-title-input"
                    maxLength={200}
                    required
                    value={state.title}
                    onChange={(event) => update({ title: event.target.value })}
                    {...fieldError("title")}
                  />
                </Field>
                <Field label="Category" error={errors.category}>
                  <Select
                    id="category"
                    value={state.category}
                    onChange={(event) =>
                      update({ category: event.target.value })
                    }
                    {...fieldError("category")}
                  >
                    {categories.map((value: string) => (
                      <option key={value}>{value}</option>
                    ))}
                  </Select>
                </Field>
              </div>
              <div className="editor-detail-tools">
                {editable && (
                  <Cover
                    state={state}
                    onChange={(cover) => update({ cover })}
                    savedUrl={v?.family?.cover_url || ""}
                    available={
                      d.recipe_image_available ??
                      document.capabilities.recipe_image ??
                      false
                    }
                    isNew={isNew}
                  />
                )}
                {errors.cover && (
                  <p role="alert" className="editor-error">
                    {errors.cover}
                  </p>
                )}
                {isNew && (
                  <details className="editor-planning">
                    <summary>
                      <Plus size={15} aria-hidden="true" />
                      Planning <span>optional</span>
                    </summary>
                    <div>
                      {(d.recipe_planning_labels || []).map((label: string) => (
                        <label key={label}>
                          <input
                            type="checkbox"
                            checked={state.planning.includes(label)}
                            onChange={(e) =>
                              update({
                                planning: e.target.checked
                                  ? [...state.planning, label]
                                  : state.planning.filter(
                                      (item) => item !== label,
                                    ),
                              })
                            }
                          />{" "}
                          {label}
                        </label>
                      ))}
                    </div>
                  </details>
                )}
              </div>
            </section>
            <section
              className="editor-section"
              aria-labelledby="ingredients-heading"
            >
              <div className="editor-section-heading">
                <h2 id="ingredients-heading">Ingredients</h2>
                <span>
                  {state.rows.length}{" "}
                  {state.rows.length === 1 ? "product" : "products"}
                </span>
              </div>
              <p className="editor-section-description">
                Nutrition shown for the weight you enter.
              </p>
              {editable && removed && (
                <div className="editor-undo" role="status">
                  <span>Ingredient removed.</span>
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => {
                      const { row, index } = removed;
                      setState((previous) => ({
                        ...previous,
                        rows: [
                          ...previous.rows.slice(0, index),
                          row,
                          ...previous.rows.slice(index),
                        ],
                      }));
                      setRemoved(null);
                      setMessage("Ingredient restored.");
                      requestAnimationFrame(() =>
                        window.document
                          .getElementById(`mass-${row.id}`)
                          ?.focus(),
                      );
                    }}
                  >
                    Undo removal
                  </Button>
                </div>
              )}
              {!state.rows.length && (
                <div className="editor-empty-ingredients">
                  <UtensilsCrossed
                    size={24}
                    strokeWidth={1.6}
                    aria-hidden="true"
                  />
                  <div>
                    <h3>Build your ingredient list</h3>
                    <p>
                      Choose from your household foods, or add a new product.
                    </p>
                  </div>
                </div>
              )}
              {!!state.rows.length && (
                <div className="editor-ledger-heading" aria-hidden="true">
                  <span>Product</span>
                  <span>Amount</span>
                  <span>Nutrition for amount</span>
                  <span />
                </div>
              )}
              {state.rows.map((row, index) => (
                <article className="editor-ingredient" key={row.id}>
                  <div className="editor-ingredient-food">
                    <Button
                      id={`food-${row.id}`}
                      type="button"
                      variant="ghost"
                      className="editor-food-choice"
                      aria-label={
                        row.food
                          ? `Change ${foodName(row.food)}`
                          : "Choose product"
                      }
                      {...fieldError(`ingredient_${index + 1}_food`)}
                      onClick={(e) => choose(row.id, e)}
                    >
                      <span aria-hidden="true">
                        {row.food?.candidate_token
                          ? "FS"
                          : row.food?.emoji || "+"}
                      </span>
                      <span>
                        <strong>
                          {row.food ? foodName(row.food) : "Choose product"}
                        </strong>
                        <small>
                          {row.food?.candidate_token
                            ? `${row.food.region || "US"} FatSecret · saved with recipe`
                            : row.food?.category || "Search local foods"}
                          {row.food?.is_archived ? " · Archived" : ""}
                        </small>
                      </span>
                    </Button>
                    {errors[`ingredient_${index + 1}_food`] && (
                      <p
                        className="editor-error"
                        id={`error-ingredient_${index + 1}_food`}
                      >
                        {errors[`ingredient_${index + 1}_food`]}
                      </p>
                    )}
                  </div>
                  <Field
                    label="Amount (g)"
                    error={errors[`ingredient_${index + 1}_mass`]}
                  >
                    <div className="editor-mass-input">
                      <Input
                        id={`mass-${row.id}`}
                        aria-label="Amount (g)"
                        type="number"
                        inputMode="decimal"
                        min="0.1"
                        step="0.1"
                        value={row.mass}
                        onChange={(e) =>
                          updateRow(row.id, { mass: e.target.value })
                        }
                        {...fieldError(`ingredient_${index + 1}_mass`)}
                      />
                      <span className="editor-mass-unit" aria-hidden="true">
                        g
                      </span>
                    </div>
                  </Field>
                  <Nutrition food={row.food} mass={row.mass} />
                  {editable && (
                    <Button
                      type="button"
                      variant="ghost"
                      className="editor-remove"
                      aria-label={`Delete ingredient ${index + 1}`}
                      onClick={() => {
                        setRemoved({ row, index });
                        setMessage("Ingredient removed. Undo is available.");
                        setState((previous) => ({
                          ...previous,
                          rows: previous.rows.filter(
                            (item) => item.id !== row.id,
                          ),
                        }));
                        requestAnimationFrame(() =>
                          window.document
                            .getElementById("add-ingredient")
                            ?.focus(),
                        );
                      }}
                    >
                      <Trash2 size={17} aria-hidden="true" />
                    </Button>
                  )}
                </article>
              ))}
              {editable && (
                <Button
                  id="add-ingredient"
                  type="button"
                  variant="outline"
                  onClick={addIngredient}
                >
                  <Plus size={17} aria-hidden="true" />
                  {state.rows.length
                    ? "Add ingredient"
                    : "Add first ingredient"}
                </Button>
              )}
            </section>
            <section className="editor-section editor-yield-section">
              <div className="editor-section-heading">
                <h2>Cooked recipe weight</h2>
                <Scale size={18} aria-hidden="true" />
              </div>
              <Field
                label="Cooked recipe weight in grams"
                error={errors.final_weight_g}
              >
                <Input
                  id="final-weight-g"
                  placeholder="0"
                  type="number"
                  inputMode="decimal"
                  min="0.1"
                  step="0.1"
                  value={state.weight}
                  onChange={(e) => update({ weight: e.target.value })}
                  {...fieldError("final_weight_g")}
                />
              </Field>
              <p>
                Weigh the finished dish without the container. This determines
                nutrition per 100 g.
              </p>
            </section>
            <section className="editor-section editor-instructions-section">
              <h2>Instructions</h2>
              <Instructions
                disabled={!editable || busy}
                value={state.instructions}
                onChange={(instructions) => update({ instructions })}
              />
            </section>
          </fieldset>
        </div>
        <footer
          ref={footer}
          className="editor-footer"
          aria-label="Recipe nutrition and save actions"
        >
          <div className="editor-estimate-content">
            <div className="editor-estimate-heading">
              <strong>Recipe estimate</strong>
              <span>Per 100 g cooked</span>
            </div>
            <strong className="sr-only">Estimated nutrition per 100 g</strong>
            <dl className="editor-footer-metrics">
              <div>
                <dt>Weight</dt>
                <dd>{state.weight || "—"} g</dd>
              </div>
              {nutrientLabels.map((label, index) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>
                    {validWeight
                      ? Number(
                          (
                            (totals[index] * 100) /
                            Number(state.weight)
                          ).toFixed(index === 0 ? 0 : 1),
                        )
                      : "—"}
                  </dd>
                </div>
              ))}
            </dl>
          </div>
          <p className="editor-estimate-help">
            {state.rows.length && validWeight
              ? "Based on your ingredients and final cooked weight."
              : "Add ingredients and a cooked weight to see your estimate."}
          </p>
          {editable && keyboardOpen ? (
            <div className="editor-keyboard-actions">
              <div
                className="editor-keyboard-nutrition"
                role="group"
                aria-label="Estimated calories and protein per 100 g cooked"
              >
                <span>Per 100 g cooked</span>
                <dl>
                  <div>
                    <dt>kcal</dt>
                    <dd>
                      {validWeight
                        ? ((totals[0] * 100) / Number(state.weight)).toFixed(0)
                        : "—"}
                    </dd>
                  </div>
                  <div>
                    <dt>Protein (g)</dt>
                    <dd>
                      {validWeight
                        ? ((totals[1] * 100) / Number(state.weight)).toFixed(1)
                        : "—"}
                    </dd>
                  </div>
                </dl>
              </div>
              <Button
                type="button"
                className="editor-keyboard-save"
                disabled={busy}
                onPointerDown={(event) => event.preventDefault()}
                onClick={() => {
                  if (isNew || draft)
                    void save(isNew ? "create" : "save_draft");
                  else setConfirm(true);
                }}
              >
                <Check size={17} aria-hidden="true" />
                {busy ? "Saving…" : "Save"}
              </Button>
              <Button
                type="button"
                variant="outline"
                aria-label="More save options"
                aria-haspopup="dialog"
                disabled={busy}
                onPointerDown={(event) => event.preventDefault()}
                onClick={() => setSaveOptions(true)}
              >
                <MoreHorizontal size={20} aria-hidden="true" />
              </Button>
            </div>
          ) : (
            editable && (
              <div className="editor-save-actions">
                <span>
                  {dirty
                    ? "Unsaved changes"
                    : isNew
                      ? "Not saved yet"
                      : "No unsaved changes"}
                </span>
                {isNew || draft ? (
                  <Button type="submit" disabled={busy}>
                    {!busy && <Check size={17} aria-hidden="true" />}
                    {busy ? "Saving…" : isNew ? "Create Recipe" : "Save draft"}
                  </Button>
                ) : (
                  <>
                    <Button
                      type="button"
                      variant="outline"
                      disabled={busy}
                      onClick={() => void save("save_new")}
                    >
                      Create New Version
                    </Button>
                    <Button
                      type="button"
                      disabled={busy}
                      onClick={() => setConfirm(true)}
                    >
                      Update Recipe
                    </Button>
                  </>
                )}
                <Button
                  type="button"
                  variant="outline"
                  className="editor-channel-save"
                  aria-describedby="channel-save-help"
                  title={channelHelp}
                  disabled={busy || !channelSaveAllowed}
                  onClick={() =>
                    void save(isNew ? "create" : "update_current", true)
                  }
                >
                  <Send size={17} aria-hidden="true" />
                  Save and post to channel
                </Button>
                <small id="channel-save-help" className="editor-channel-hint">
                  {channelHelp}
                </small>
              </div>
            )
          )}
          <span className="sr-only" role="status">
            {message}
          </span>
        </footer>
      </form>
      <Dialog
        open={saveOptions && editable}
        onOpenChange={(open) => {
          setSaveOptions(open);
          if (!open)
            requestAnimationFrame(() =>
              footer.current?.querySelector("button")?.focus(),
            );
        }}
        title="Recipe save options"
        description="Choose how to save. Channel posting opens a message review first."
      >
        <div className="editor-save-options">
          <Button
            type="button"
            disabled={busy}
            onClick={() => {
              setSaveOptions(false);
              if (isNew || draft) void save(isNew ? "create" : "save_draft");
              else setConfirm(true);
            }}
          >
            {isNew ? "Create Recipe" : draft ? "Save draft" : "Update Recipe"}
          </Button>
          {!isNew && !draft && (
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              onClick={() => {
                setSaveOptions(false);
                void save("save_new");
              }}
            >
              Create New Version
            </Button>
          )}
          <Button
            type="button"
            variant="outline"
            disabled={busy || !channelSaveAllowed}
            aria-describedby="save-options-channel-help"
            onClick={() => {
              setSaveOptions(false);
              void save(isNew ? "create" : "update_current", true);
            }}
          >
            <Send size={17} aria-hidden="true" />
            Save and post to channel
          </Button>
          <small id="save-options-channel-help">{channelHelp}</small>
        </div>
      </Dialog>
      <Chooser
        open={chooser !== null && editable}
        onClose={closeChooser}
        onUse={useFood}
        foods={foods}
        recent={d.ingredient_editor_recent_food_ids || []}
        scanAvailable={
          d.label_scan_available ?? document.capabilities.label_scan ?? false
        }
        externalAvailable={document.capabilities.fatsecret_lookup ?? false}
      />
      <Dialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Update Recipe?"
        description={`This corrects version ${v?.version_number} in place and recalculates its nutrition. Existing Telegram and FatSecret copies may need synchronization.`}
      >
        <dl>
          <dt>Recipe</dt>
          <dd>{state.title}</dd>
          <dt>Ingredients</dt>
          <dd>{state.rows.length}</dd>
          <dt>Cooked weight</dt>
          <dd>{state.weight} g</dd>
        </dl>
        <div className="editor-dialog-actions">
          <Button
            type="button"
            variant="outline"
            onClick={() => setConfirm(false)}
          >
            Keep Editing
          </Button>
          <Button
            type="button"
            disabled={busy}
            onClick={() => void save("update_current")}
          >
            Update Recipe
          </Button>
        </div>
      </Dialog>
      <Dialog
        open={!!leave}
        onOpenChange={(value) => {
          if (!value) setLeave("");
        }}
        title="Leave without saving?"
        description="This recipe has unsaved changes."
      >
        <div className="editor-dialog-actions">
          <Button type="button" variant="outline" onClick={() => setLeave("")}>
            Keep Editing
          </Button>
          <Button
            type="button"
            variant="destructive"
            onClick={() => {
              saving.current = true;
              location.assign(leave);
            }}
          >
            Leave without saving
          </Button>
        </div>
      </Dialog>
    </div>
  );
}

export default function RecipeEditor({ document }: { document: PageDocument }) {
  const isNew = document.data.editor_is_new ?? document.page === "recipe_new";
  const key = JSON.stringify([
    document.user?.id,
    isNew ? "new" : document.data.version?.id,
    document.user?.role,
  ]);
  return <RecipeEditorWorkspace key={key} document={document} />;
}

function prefersReducedMotion() {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
}

function csrfToken() {
  return document.querySelector('meta[name="csrf-token"]')?.content || "";
}

function clampNumber(value, min, max) {
  return Math.min(Math.max(value, min), max);
}

function foodOptionName(option) {
  return option?.getAttribute("data-food-name") || option?.textContent?.trim() || "";
}

function normalizeFoodSearch(value) {
  return String(value || "")
    .normalize("NFKD")
    .replace(/\p{Diacritic}/gu, "")
    .toLocaleLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

const canonicalFoodCatalogueCache = new WeakMap();

function parseCanonicalFoodCatalogue(catalogue) {
  if (!(catalogue instanceof HTMLSelectElement)) {
    return [];
  }
  const cached = canonicalFoodCatalogueCache.get(catalogue);
  if (cached) {
    return cached;
  }
  const records = Array.from(catalogue.options)
    .filter((option) => option.value)
    .map((option) => {
      let aliases = [];
      try {
        const parsed = JSON.parse(option.getAttribute("data-food-aliases") || "[]");
        aliases = Array.isArray(parsed)
          ? parsed.filter((alias) => typeof alias === "string")
          : [];
      } catch (_error) {
        aliases = [];
      }
      const nutrient = (attribute) => {
        const value = Number.parseFloat(option.getAttribute(attribute) || "0");
        return Number.isFinite(value) ? String(value) : "0";
      };
      const name = foodOptionName(option);
      return Object.freeze({
        id: option.value,
        name,
        normalizedName: normalizeFoodSearch(name),
        aliases: Object.freeze(aliases),
        category: option.getAttribute("data-food-category") || "Other",
        emoji: option.getAttribute("data-food-emoji") || "",
        recent: option.getAttribute("data-food-recent") === "true",
        kcal: nutrient("data-kcal-per-100g"),
        protein: nutrient("data-protein-per-100g"),
        fat: nutrient("data-fat-per-100g"),
        carbs: nutrient("data-carbs-per-100g"),
        fiber: nutrient("data-fiber-per-100g"),
      });
    });
  const frozen = Object.freeze(records);
  canonicalFoodCatalogueCache.set(catalogue, frozen);
  catalogue.dataset.catalogParseCount = "1";
  return frozen;
}

function ingredientRowHasFood(row) {
  const foodId = row.querySelector('[name="food_item_ids"]');
  const source = row.querySelector("[data-ingredient-source]");
  return Boolean(foodId?.value) || source?.value === "fatsecret";
}

function ingredientRowNutrient(row, key) {
  const source = row.querySelector("[data-ingredient-source]");
  if (source?.value === "fatsecret") {
    const picker = row.querySelector("[data-food-picker]");
    const datasetKey = `initialFatsecret${key.charAt(0).toUpperCase()}${key.slice(1)}`;
    return picker?.dataset[datasetKey] || "0";
  }
  const legacyOption = row.querySelector('select[name="food_item_ids"]')?.selectedOptions?.[0];
  if (legacyOption) {
    const attribute = key === "kcal" ? "data-kcal-per-100g" : `data-${key}-per-100g`;
    return legacyOption.getAttribute(attribute) || "0";
  }
  const picker = row.querySelector("[data-food-picker]");
  const datasetKey = `initialFood${key.charAt(0).toUpperCase()}${key.slice(1)}`;
  return picker?.dataset[datasetKey] || "0";
}

async function responseJson(response) {
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.detail || "FatSecret is unavailable. Try again.");
  }
  return payload;
}

class FoodCatalogue {
  constructor(element) {
    this.element = element;
    this.records = [...parseCanonicalFoodCatalogue(element)];
    this.byId = new Map(this.records.map((food) => [food.id, food]));
  }

  get(id) {
    return this.byId.get(id) || null;
  }

  add(payload) {
    const food = Object.freeze({
      id: String(payload.id),
      name: String(payload.name),
      normalizedName: normalizeFoodSearch(payload.name),
      aliases: Object.freeze([]),
      category: String(payload.category || "Other"),
      emoji: String(payload.emoji || ""),
      recent: true,
      kcal: String(payload.kcal_per_100g || "0"),
      protein: String(payload.protein_per_100g || "0"),
      fat: String(payload.fat_per_100g || "0"),
      carbs: String(payload.carbs_per_100g || "0"),
      fiber: String(payload.fiber_per_100g || "0"),
    });
    this.records = [food, ...this.records.filter((record) => record.id !== food.id)];
    this.byId.set(food.id, food);
    return food;
  }

  search(value, limit = 12) {
    const query = normalizeFoodSearch(value);
    const candidates = query
      ? this.records
      : this.records.some((food) => food.recent)
        ? this.records.filter((food) => food.recent)
        : this.records;
    return candidates
      .map((food) => {
        if (!query) return { food, rank: 3 };
        const terms = [food.normalizedName, ...food.aliases.map(normalizeFoodSearch)];
        if (terms.some((term) => term === query)) return { food, rank: 0 };
        if (terms.some((term) => term.startsWith(query))) return { food, rank: 1 };
        if (terms.some((term) => term.includes(query))) return { food, rank: 2 };
        return null;
      })
      .filter(Boolean)
      .sort((left, right) => left.rank - right.rank || left.food.name.localeCompare(right.food.name))
      .slice(0, limit)
      .map(({ food }) => food);
  }
}

class RowAdapter {
  constructor(row, catalogue) {
    this.row = row;
    this.catalogue = catalogue;
    this.picker = row.querySelector("[data-food-picker]");
    this.foodId = row.querySelector('[name="food_item_ids"]');
    this.rawText = row.querySelector("[data-raw-text-input]");
    this.source = row.querySelector("[data-ingredient-source]");
    this.candidateToken = row.querySelector("[data-fatsecret-candidate-token]");
    this.choice = row.querySelector("[data-food-choice]");
    this.initialState = this.snapshot();
    this.render();
  }

  snapshot() {
    return {
      foodId: this.foodId?.value || "",
      rawText: this.rawText?.value || "",
      source: this.source?.value || "local",
      candidateToken: this.candidateToken?.value || "",
      pickerData: { ...this.picker?.dataset },
    };
  }

  referencedFood() {
    if (!this.picker || !this.foodId?.value) return null;
    const current = this.catalogue.get(this.foodId.value);
    if (current) return current;
    if (this.picker.dataset.initialFoodId !== this.foodId.value) return null;
    return Object.freeze({
      id: this.foodId.value,
      name: this.picker.dataset.initialFoodName || this.rawText?.value || "Archived food",
      emoji: this.picker.dataset.initialFoodEmoji || "",
      category: this.picker.dataset.initialFoodCategory || "Other",
      aliases: Object.freeze([]),
      normalizedName: normalizeFoodSearch(this.picker.dataset.initialFoodName || ""),
      kcal: this.picker.dataset.initialFoodKcal || "0",
      protein: this.picker.dataset.initialFoodProtein || "0",
      fat: this.picker.dataset.initialFoodFat || "0",
      carbs: this.picker.dataset.initialFoodCarbs || "0",
      fiber: this.picker.dataset.initialFoodFiber || "0",
      archived: this.picker.dataset.initialFoodArchived === "true",
    });
  }

  readSelection() {
    if (this.source?.value === "fatsecret" && this.candidateToken?.value) {
      return {
        kind: "external",
        name: this.picker?.dataset.initialFatsecretName || this.rawText?.value || "FatSecret food",
        region: this.picker?.dataset.initialFatsecretRegion || "US",
        kcal: this.picker?.dataset.initialFatsecretKcal || "0",
        protein: this.picker?.dataset.initialFatsecretProtein || "0",
        fat: this.picker?.dataset.initialFatsecretFat || "0",
        carbs: this.picker?.dataset.initialFatsecretCarbs || "0",
        fiber: this.picker?.dataset.initialFatsecretFiber || "0",
      };
    }
    const food = this.referencedFood();
    return food ? { kind: "local", food } : null;
  }

  hasFood() {
    return this.readSelection() !== null;
  }

  nutrient(key) {
    const selection = this.readSelection();
    if (!selection) return "0";
    return selection.kind === "local" ? selection.food[key] || "0" : selection[key] || "0";
  }

  formattedNutrient(key) {
    const grams = Number.parseFloat(this.row.querySelector('input[name="masses_g"]')?.value || "");
    if (!Number.isFinite(grams) || grams <= 0) return "—";
    const value = Number.parseFloat(this.nutrient(key)) * grams / 100;
    if (!Number.isFinite(value)) return "—";
    if (key === "kcal" || Number.isInteger(value)) return value.toFixed(0);
    return value.toFixed(1).replace(/\.0$/, "");
  }

  commitLocal(food) {
    if (!this.picker || !this.foodId || !this.rawText || !this.source || !this.candidateToken) return;
    this.foodId.value = food.id;
    this.rawText.value = food.name;
    this.source.value = "local";
    this.candidateToken.value = "";
    Object.assign(this.picker.dataset, {
      initialFoodId: food.id,
      initialFoodName: food.name,
      initialFoodEmoji: food.emoji,
      initialFoodCategory: food.category,
      initialFoodKcal: food.kcal,
      initialFoodProtein: food.protein,
      initialFoodFat: food.fat,
      initialFoodCarbs: food.carbs,
      initialFoodFiber: food.fiber,
      initialFoodArchived: "false",
    });
    ["Name", "Region", "Kcal", "Protein", "Fat", "Carbs", "Fiber"].forEach((key) => {
      delete this.picker.dataset[`initialFatsecret${key}`];
    });
    this.render();
    this.foodId.dispatchEvent(new Event("change", { bubbles: true }));
  }

  commitExternal(candidate) {
    if (!this.picker || !this.foodId || !this.rawText || !this.source || !this.candidateToken) return;
    this.foodId.value = "";
    this.rawText.value = candidate.name;
    this.source.value = "fatsecret";
    this.candidateToken.value = candidate.candidate_token;
    Object.assign(this.picker.dataset, {
      initialFatsecretName: candidate.name,
      initialFatsecretRegion: candidate.region || "US",
      initialFatsecretKcal: String(candidate.kcal_per_100g),
      initialFatsecretProtein: String(candidate.protein_per_100g),
      initialFatsecretFat: String(candidate.fat_per_100g),
      initialFatsecretCarbs: String(candidate.carbs_per_100g),
      initialFatsecretFiber: candidate.fiber_per_100g == null ? "" : String(candidate.fiber_per_100g),
    });
    this.render();
    this.foodId.dispatchEvent(new Event("change", { bubbles: true }));
  }

  restore() {
    if (this.foodId) this.foodId.value = this.initialState.foodId;
    if (this.rawText) this.rawText.value = this.initialState.rawText;
    if (this.source) this.source.value = this.initialState.source;
    if (this.candidateToken) this.candidateToken.value = this.initialState.candidateToken;
    if (this.picker) {
      Object.keys(this.picker.dataset).forEach((key) => {
        if (key.startsWith("initialFood") || key.startsWith("initialFatsecret")) {
          delete this.picker.dataset[key];
        }
      });
      Object.assign(this.picker.dataset, this.initialState.pickerData);
    }
    this.render();
  }

  setSubmissionEnabled(enabled) {
    this.row.querySelectorAll("[name]").forEach((control) => {
      control.disabled = !enabled;
    });
  }

  setIndex(index) {
    const rowIndex = String(index + 1);
    const prefix = `ingredient-${rowIndex}`;
    this.row.dataset.ingredientRowIndex = rowIndex;
    this.row.style.setProperty("--row-index", String(index));
    if (this.foodId) this.foodId.id = `${prefix}-food`;
    if (this.choice) {
      this.choice.id = `${prefix}-food-choice`;
      this.choice.setAttribute("aria-label", `${this.hasFood() ? "Replace" : "Choose"} product for ingredient ${rowIndex}`);
    }
    const mass = this.row.querySelector('input[name="masses_g"]');
    if (mass) mass.id = `${prefix}-mass`;
    const massLabel = this.row.querySelector(".recipe-ingredient-amount label");
    if (massLabel) massLabel.htmlFor = `${prefix}-mass`;
  }

  render() {
    if (!this.picker) return;
    const selected = this.picker.querySelector("[data-selected-food]");
    const emoji = this.picker.querySelector("[data-selected-food-emoji]");
    const name = this.picker.querySelector("[data-selected-food-name]");
    const meta = this.picker.querySelector("[data-selected-food-meta]");
    const archived = this.picker.querySelector("[data-archived-food-badge]");
    const selection = this.readSelection();
    selected?.classList.toggle("is-empty", !selection);
    const changeLabel = this.picker.querySelector("[data-food-change-label]");
    if (changeLabel) changeLabel.hidden = !selection;
    if (selection?.kind === "external") {
      if (emoji) emoji.textContent = "FS";
      if (name) name.textContent = selection.name;
      if (meta) meta.textContent = `${selection.region} FatSecret`;
      if (archived) archived.hidden = true;
    } else if (selection?.kind === "local") {
      if (emoji) emoji.textContent = selection.food.emoji;
      if (name) name.textContent = selection.food.name;
      if (meta) meta.textContent = selection.food.category;
      if (archived) archived.hidden = !selection.food.archived;
    } else {
      if (emoji) emoji.textContent = "+";
      if (name) name.textContent = "Choose product";
      if (meta) meta.textContent = "Search the local catalogue";
      if (archived) archived.hidden = true;
    }
    ["kcal", "protein", "fat", "carbs"].forEach((key) => {
      const output = this.row.querySelector(`[data-nutrition-${key}]`);
      if (output) output.textContent = selection ? this.formattedNutrient(key) : "—";
    });
  }
}

class IngredientRowsController {
  constructor(editor, catalogue) {
    this.editor = editor;
    this.catalogue = catalogue;
    this.body = editor.querySelector("[data-ingredient-body]");
    this.addButton = editor.querySelector("[data-add-ingredient]");
    this.template = editor.querySelector("template[data-row-template]");
    this.status = editor.closest("section")?.querySelector("[data-row-status]");
    this.adapters = new WeakMap();
    this.selector = null;
    this.provisional = null;
    this.abort = new AbortController();
    this.rows().forEach((row) => this.adapter(row));
    this.reindex();
    this.editor.addEventListener("click", (event) => this.onClick(event), { signal: this.abort.signal });
    this.editor.addEventListener("input", (event) => {
      if (event.target.name !== "masses_g") return;
      const row = event.target.closest("[data-ingredient-row]");
      if (row) this.adapter(row).render();
    }, { signal: this.abort.signal });
  }

  setSelector(selector) {
    this.selector = selector;
  }

  rows() {
    return Array.from(this.body?.querySelectorAll("[data-ingredient-row]") || []);
  }

  adapter(row) {
    let adapter = this.adapters.get(row);
    if (!adapter) {
      adapter = new RowAdapter(row, this.catalogue);
      this.adapters.set(row, adapter);
    }
    return adapter;
  }

  reindex() {
    this.rows().forEach((row, index) => this.adapter(row).setIndex(index));
    const count = this.rows().filter((row) => !row.hidden).length;
    const empty = this.editor.querySelector("[data-ingredient-empty]");
    const countLabel = this.editor.closest("section")?.querySelector("[data-ingredient-count]");
    const addLabel = this.addButton?.querySelector("[data-add-ingredient-label]");
    if (empty) empty.hidden = count > 0;
    if (countLabel) countLabel.textContent = count ? `${count} ${count === 1 ? "ingredient" : "ingredients"}` : "";
    if (addLabel) addLabel.textContent = count ? "Add ingredient" : "Add first ingredient";
  }

  announce(message) {
    if (this.status) this.status.textContent = message;
  }

  onClick(event) {
    const change = event.target.closest("[data-change-food]");
    if (change) {
      const row = change.closest("[data-ingredient-row]");
      if (row) this.selector?.openForRow(this.adapter(row), change);
      return;
    }
    const remove = event.target.closest("[data-remove-ingredient]");
    if (remove) {
      const row = remove.closest("[data-ingredient-row]");
      if (row) this.remove(row);
      return;
    }
    if (event.target.closest("[data-add-ingredient]")) this.add();
  }

  add() {
    if (!this.body || !this.template || this.provisional) return;
    const fragment = this.template.content.cloneNode(true);
    const row = fragment.querySelector("[data-template-row]");
    if (!row) return;
    row.removeAttribute("data-template-row");
    row.setAttribute("data-ingredient-row", "");
    row.hidden = true;
    this.body.append(row);
    const adapter = this.adapter(row);
    adapter.setSubmissionEnabled(false);
    this.provisional = adapter;
    this.reindex();
    this.selector?.openForRow(adapter, this.addButton, { provisional: true });
  }

  commitProvisional(adapter) {
    if (this.provisional !== adapter) return;
    adapter.setSubmissionEnabled(true);
    adapter.row.hidden = false;
    this.provisional = null;
    this.reindex();
    this.announce("Ingredient row added.");
    this.editor.closest("form")?.dispatchEvent(new Event("draftchange"));
  }

  cancelProvisional(adapter) {
    if (this.provisional !== adapter) return;
    adapter.row.remove();
    this.provisional = null;
    this.reindex();
    this.announce("Ingredient was not added.");
  }

  remove(row) {
    const ordered = this.rows();
    const index = ordered.indexOf(row);
    row.remove();
    this.reindex();
    const remaining = this.rows();
    const focusRow = remaining[Math.min(index, remaining.length - 1)];
    (focusRow ? this.adapter(focusRow).choice : this.addButton)?.focus({ preventScroll: true });
    this.announce("Ingredient row removed.");
    this.editor.closest("form")?.dispatchEvent(new Event("draftchange"));
  }

  restore() {
    this.rows().forEach((row) => this.adapter(row).restore());
  }
}

class ExternalFoodDialogController {
  constructor(dialog) {
    this.dialog = dialog;
    this.query = dialog?.querySelector("[data-fatsecret-dialog-query]");
    this.region = dialog?.querySelector("[data-fatsecret-dialog-region]");
    this.status = dialog?.querySelector("[data-fatsecret-dialog-status]");
    this.list = dialog?.querySelector("[data-fatsecret-candidate-list]");
    this.current = null;
    this.requestAbort = null;
    this.generation = 0;
    this.abort = new AbortController();
    dialog?.querySelectorAll("[data-fatsecret-dialog-close]").forEach((button) => {
      button.addEventListener("click", () => this.close(), { signal: this.abort.signal });
    });
    dialog?.addEventListener("click", (event) => {
      if (event.target === dialog) this.close();
    }, { signal: this.abort.signal });
    dialog?.addEventListener("close", () => this.finishClose(), { signal: this.abort.signal });
    this.list?.addEventListener("click", (event) => this.onCandidateClick(event), { signal: this.abort.signal });
  }

  open({ sessionId, expression, trigger, isCurrent, onCommit }) {
    if (!(this.dialog instanceof HTMLDialogElement) || !this.status || !this.list) return;
    this.cancel({ restoreFocus: false });
    const generation = ++this.generation;
    this.current = { sessionId, trigger, isCurrent, onCommit, committed: false, restoreFocus: true };
    if (this.query) this.query.textContent = `Results for “${expression}”`;
    this.status.textContent = "Loading FatSecret foods…";
    this.list.replaceChildren();
    this.dialog.showModal();
    this.dialog.querySelector("[data-fatsecret-dialog-close]")?.focus({ preventScroll: true });
    this.requestAbort = new AbortController();
    fetch(`/api/foods/fatsecret/search?expression=${encodeURIComponent(expression)}`, {
      headers: { Accept: "application/json" },
      signal: this.requestAbort.signal,
    })
      .then(responseJson)
      .then((payload) => {
        if (!this.current || generation !== this.generation || !this.current.isCurrent(sessionId)) return;
        if (this.region) this.region.textContent = payload.region || "US";
        this.renderCandidates(payload.candidates || []);
      })
      .catch((error) => {
        if (error.name !== "AbortError" && this.current && generation === this.generation) {
          this.status.textContent = error.message;
          this.list.replaceChildren();
        }
      });
  }

  renderCandidates(candidates) {
    if (!this.status || !this.list) return;
    this.list.replaceChildren();
    this.current.candidates = candidates;
    if (!candidates.length) {
      this.status.textContent = "No gram-based FatSecret foods with complete nutrition were found.";
      return;
    }
    this.status.textContent = `${candidates.length} food${candidates.length === 1 ? "" : "s"} ready to review.`;
    candidates.forEach((candidate, index) => {
      const card = document.createElement("article");
      const title = document.createElement("h3");
      const serving = document.createElement("p");
      const metrics = document.createElement("dl");
      const add = document.createElement("button");
      card.className = "fatsecret-candidate-card list-group-item";
      title.className = "h3 mb-1";
      title.textContent = candidate.name;
      serving.className = "small text-secondary mb-1";
      serving.textContent = `Normalized to 100 g from ${candidate.serving_description}.`;
      metrics.className = "fatsecret-candidate-metrics row g-2 mb-2";
      [
        ["Kcal", candidate.kcal_per_100g, ""],
        ["Protein", candidate.protein_per_100g, " g"],
        ["Fat", candidate.fat_per_100g, " g"],
        ["Carbs", candidate.carbs_per_100g, " g"],
      ].forEach(([label, value, suffix]) => {
        const wrapper = document.createElement("div");
        const term = document.createElement("dt");
        const detail = document.createElement("dd");
        wrapper.className = "col-6 col-sm-3";
        term.className = "d-block small text-secondary";
        detail.className = "d-block mb-0";
        term.textContent = label;
        detail.textContent = `${value}${suffix}`;
        wrapper.append(term, detail);
        metrics.append(wrapper);
      });
      add.type = "button";
      add.className = "btn btn-primary";
      add.dataset.externalCandidateIndex = String(index);
      add.textContent = "Add to recipe";
      card.append(title, serving, metrics, add);
      this.list.append(card);
    });
  }

  onCandidateClick(event) {
    const button = event.target.closest("[data-external-candidate-index]");
    const index = Number.parseInt(button?.dataset.externalCandidateIndex || "", 10);
    const candidate = Number.isFinite(index) ? this.current?.candidates?.[index] : null;
    if (!candidate || !this.current?.isCurrent(this.current.sessionId)) return;
    this.current.committed = true;
    this.current.restoreFocus = false;
    this.current.onCommit(candidate);
    this.close({ restoreFocus: false });
  }

  close({ restoreFocus = true } = {}) {
    if (!this.current) return;
    this.current.restoreFocus = restoreFocus;
    this.requestAbort?.abort();
    this.requestAbort = null;
    if (this.dialog?.open) this.dialog.close();
    else this.finishClose();
  }

  cancel({ restoreFocus = false } = {}) {
    if (!this.current) return;
    this.close({ restoreFocus });
  }

  finishClose() {
    const current = this.current;
    if (!current) return;
    this.current = null;
    this.requestAbort?.abort();
    this.requestAbort = null;
    this.list?.replaceChildren();
    if (current.restoreFocus && current.trigger?.isConnected) {
      current.trigger.focus({ preventScroll: true });
    }
  }

}

class QuickFoodController {
  constructor(dialog, selector) {
    this.dialog = dialog;
    this.selector = selector;
    this.root = dialog?.querySelector("[data-quick-food-form]");
    this.mode = "manual";
    this.labelPhotoId = "";
    this.accepted = false;
    this.returnFocus = null;
    this.restoreFocusAfterClose = false;
    this.requestEpoch = 0;
    this.currentRequest = null;
    this.pendingKind = "";
    this.abort = new AbortController();
    if (!(dialog instanceof HTMLDialogElement) || !this.root) return;
    this.tabs = Array.from(this.root.querySelectorAll("[data-quick-food-tab]"));
    this.panels = Array.from(this.root.querySelectorAll("[data-quick-food-panel]"));
    this.fields = new Map(
      Array.from(this.root.querySelectorAll("[data-quick-food-field]")).map((field) => [
        field.dataset.quickFoodField,
        field,
      ]),
    );
    this.photos = Array.from(this.root.querySelectorAll("[data-quick-food-photo], [data-quick-food-camera]"));
    this.selectedPhoto = null;
    this.previewReader = null;
    this.photoPreview = this.root.querySelector("[data-quick-food-photo-preview]");
    this.processing = this.root.querySelector("[data-quick-food-processing]");
    this.photoPreview?.addEventListener("error", () => {
      if (!this.photoPreview?.hasAttribute("src")) return;
      this.clearPhotoPreview();
      this.setError("This image could not be previewed. Choose another JPEG, PNG, or WebP image.");
    }, { signal: this.abort.signal });
    this.selectedPhotoName = this.root.querySelector("[data-quick-food-selected-photo]");
    this.photos.forEach((input) => input.addEventListener("change", () => {
      const file = input.files?.[0];
      if (!file) return;
      this.selectedPhoto = file;
      this.photos.forEach((other) => { if (other !== input) other.value = ""; });
      if (this.selectedPhotoName) this.selectedPhotoName.textContent = file.name;
      if (this.labelPhotoId) this.rejectLabel(this.labelPhotoId);
      this.labelPhotoId = "";
      if (this.review) this.review.hidden = true;
      this.fields.forEach((field) => { field.value = ""; });
      this.setError("");
      this.showPhotoPreview(file);
      if (this.status) this.status.textContent = "Image selected. Read the label to review its nutrition.";
    }, { signal: this.abort.signal }));
    this.extractButton = this.root.querySelector("[data-quick-food-extract]");
    this.submitButton = this.root.querySelector("[data-quick-food-submit]");
    this.error = this.root.querySelector("[data-quick-food-error]");
    this.status = this.root.querySelector("[data-quick-food-status]");
    this.review = this.root.querySelector("[data-quick-food-review]");
    this.confidence = this.root.querySelector("[data-quick-food-confidence]");
    this.warnings = this.root.querySelector("[data-quick-food-warnings]");
    this.tabs.forEach((tab) => {
      tab.addEventListener(
        "click",
        () => this.setMode(tab.dataset.quickFoodTab),
        { signal: this.abort.signal },
      );
      tab.addEventListener(
        "keydown",
        (event) => this.onTabKeydown(event),
        { signal: this.abort.signal },
      );
    });
    this.closeButtons = Array.from(this.root.querySelectorAll("[data-quick-food-close]"));
    this.closeButtons.forEach((button) => button.addEventListener(
      "click",
      () => this.close(),
      { signal: this.abort.signal },
    ));
    this.extractButton?.addEventListener("click", () => this.extract(), { signal: this.abort.signal });
    this.submitButton?.addEventListener("click", () => this.create(), { signal: this.abort.signal });
    this.dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      if (this.pendingKind === "create") return;
      this.close();
    }, { signal: this.abort.signal });
    this.dialog.addEventListener("close", () => {
      document.body.classList.remove("quick-food-open");
      this.clearPhotoPreview();
      this.restoreNestedFocus();
    }, { signal: this.abort.signal });
  }

  open() {
    if (!(this.dialog instanceof HTMLDialogElement) || !this.selector.session) return;
    this.returnFocus = document.activeElement instanceof HTMLElement
      && document.activeElement.isConnected
      ? document.activeElement
      : null;
    this.restoreFocusAfterClose = true;
    this.reset();
    this.dialog.showModal();
    document.body.classList.add("quick-food-open");
    window.setTimeout(() => this.fields.get("name")?.focus({ preventScroll: true }), 0);
  }

  reset() {
    this.mode = "manual";
    this.labelPhotoId = "";
    this.accepted = false;
    this.fields.forEach((field) => { field.value = ""; });
    this.photos.forEach((input) => { input.value = ""; });
    this.selectedPhoto = null;
    this.clearPhotoPreview();
    if (this.selectedPhotoName) this.selectedPhotoName.textContent = "";
    if (this.review) this.review.hidden = true;
    if (this.warnings) this.warnings.replaceChildren();
    if (this.status) this.status.textContent = "";
    this.setError("");
    this.setMode("manual");
    this.setLoading("");
  }

  clearPhotoPreview() {
    this.previewReader?.abort();
    this.previewReader = null;
    if (this.photoPreview) {
      this.photoPreview.hidden = true;
      this.photoPreview.removeAttribute("src");
    }
  }

  showPhotoPreview(file) {
    this.clearPhotoPreview();
    if (!this.photoPreview) return;
    if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) return;
    if (file.size > 10 * 1024 * 1024) return;
    const reader = new FileReader();
    this.previewReader = reader;
    reader.addEventListener("load", () => {
      if (this.previewReader !== reader) return;
      this.previewReader = null;
      this.photoPreview.src = String(reader.result);
      this.photoPreview.hidden = false;
    });
    reader.addEventListener("error", () => {
      if (this.previewReader !== reader) return;
      this.clearPhotoPreview();
      this.setError("This image could not be previewed. Choose another JPEG, PNG, or WebP image.");
    });
    reader.readAsDataURL(file);
  }

  setMode(mode, { focusTab = false } = {}) {
    this.mode = mode === "scan" ? "scan" : "manual";
    this.tabs.forEach((tab) => {
      const active = tab.dataset.quickFoodTab === this.mode;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      if (active && focusTab) tab.focus({ preventScroll: true });
    });
    this.panels.forEach((panel) => {
      panel.hidden = panel.dataset.quickFoodPanel !== this.mode;
    });
    this.setError("");
  }

  onTabKeydown(event) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    const currentIndex = this.tabs.indexOf(event.currentTarget);
    if (currentIndex < 0) return;
    event.preventDefault();
    let nextIndex;
    if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = this.tabs.length - 1;
    } else {
      const direction = event.key === "ArrowRight" ? 1 : -1;
      nextIndex = (currentIndex + direction + this.tabs.length) % this.tabs.length;
    }
    const nextTab = this.tabs[nextIndex];
    this.setMode(nextTab?.dataset.quickFoodTab, { focusTab: true });
  }

  setError(message, { focus = true } = {}) {
    if (!this.error) return;
    this.error.textContent = message;
    this.error.hidden = !message;
    if (message && focus) this.error.focus({ preventScroll: true });
  }

  setLoading(kind = "") {
    const busy = kind === "extract" || kind === "create";
    const creating = kind === "create";
    if (this.processing) this.processing.hidden = kind !== "extract";
    this.closeButtons.forEach((button) => { button.disabled = creating; });
    this.tabs.forEach((tab) => { tab.disabled = busy; });
    this.fields.forEach((field) => { field.disabled = busy; });
    this.photos.forEach((input) => { input.disabled = busy; });
    if (this.extractButton) this.extractButton.disabled = busy;
    if (this.submitButton) this.submitButton.disabled = busy;
    if (busy) {
      this.dialog?.setAttribute("aria-busy", "true");
    } else {
      this.dialog?.removeAttribute("aria-busy");
    }
    if (!this.status) return;
    const busyMessages = {
      extract: "Reading nutrition label…",
      create: "Creating product…",
    };
    if (busy) {
      this.status.textContent = busyMessages[kind];
    } else if (Object.values(busyMessages).includes(this.status.textContent)) {
      this.status.textContent = "";
    }
  }

  beginRequest(kind) {
    if (this.currentRequest) return null;
    const request = { id: ++this.requestEpoch, kind };
    this.currentRequest = request;
    this.pendingKind = kind;
    this.setLoading(kind);
    return request;
  }

  isCurrentRequest(request) {
    return this.currentRequest?.id === request.id
      && this.currentRequest.kind === request.kind
      && this.dialog.open;
  }

  finishRequest(request) {
    if (this.currentRequest?.id !== request.id) return;
    this.currentRequest = null;
    this.pendingKind = "";
    this.setLoading("");
  }

  invalidateRequest() {
    this.requestEpoch += 1;
    this.currentRequest = null;
    this.pendingKind = "";
    this.setLoading("");
  }

  async extract() {
    const file = this.selectedPhoto;
    if (!file) {
      this.setError("Take or choose a nutrition label photo first.");
      return;
    }
    this.setError("");
    const request = this.beginRequest("extract");
    if (!request) return;
    if (this.labelPhotoId) {
      this.rejectLabel(this.labelPhotoId);
      this.labelPhotoId = "";
    }
    const formData = new FormData();
    formData.append("photo", file);
    try {
      const response = await fetch("/api/foods/label-photo/extract", {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken(), Accept: "application/json" },
        body: formData,
      });
      const payload = await responseJson(response);
      if (!this.isCurrentRequest(request)) {
        if (payload.label_photo_id) this.rejectLabel(payload.label_photo_id);
        return;
      }
      this.labelPhotoId = payload.label_photo_id;
      const extraction = payload.extraction || {};
      const values = {
        name: extraction.food_name,
        kcal_per_100g: extraction.kcal_per_100g,
        protein_per_100g: extraction.protein_per_100g,
        fat_per_100g: extraction.fat_per_100g,
        carbs_per_100g: extraction.carbs_per_100g,
        fiber_per_100g: extraction.fiber_per_100g,
      };
      Object.entries(values).forEach(([key, value]) => {
        const field = this.fields.get(key);
        if (field) field.value = value == null ? "" : String(value);
      });
      if (this.confidence) {
        const confidence = Number.parseFloat(payload.confidence || "0");
        this.confidence.textContent = `Confidence ${Math.round(confidence * 100)}%`;
      }
      if (this.warnings) {
        this.warnings.replaceChildren();
        (payload.warnings || []).forEach((warning) => {
          const item = document.createElement("li");
          item.textContent = warning;
          this.warnings.append(item);
        });
      }
      if (this.review) this.review.hidden = false;
      this.fields.get("name")?.focus({ preventScroll: true });
      if (this.status) this.status.textContent = "Label read. Review every value before creation.";
    } catch (error) {
      if (this.isCurrentRequest(request)) {
        this.setError(error.message || "The label could not be read. Try another photo or enter values manually.");
      }
    } finally {
      this.finishRequest(request);
    }
  }

  values() {
    return Object.fromEntries(
      Array.from(this.fields, ([key, field]) => [key, field.value.trim()]),
    );
  }

  async create() {
    if (this.mode === "scan" && !this.labelPhotoId) {
      this.setError("Read and review a label photo before creating this product.");
      return;
    }
    const values = this.values();
    const required = ["name", "kcal_per_100g", "protein_per_100g", "fat_per_100g", "carbs_per_100g"];
    const missing = required.find((key) => !values[key]);
    if (missing) {
      this.setError(
        "Complete the product name, calories, protein, fat, and carbs per 100 g.",
        { focus: false },
      );
      this.fields.get(missing)?.focus({ preventScroll: true });
      return;
    }
    this.setError("");
    const request = this.beginRequest("create");
    if (!request) return;
    try {
      const response = await fetch("/api/foods/quick-create", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken(),
          Accept: "application/json",
        },
        body: JSON.stringify({ ...values, mode: this.mode, label_photo_id: this.labelPhotoId || null }),
      });
      const payload = await responseJson(response);
      if (!this.isCurrentRequest(request)) return;
      const food = this.selector.catalogue.add(payload);
      const unusedLabelPhotoId = this.mode === "manual" ? this.labelPhotoId : "";
      this.accepted = this.mode === "scan";
      this.restoreFocusAfterClose = false;
      this.dialog.close();
      if (unusedLabelPhotoId) this.rejectLabel(unusedLabelPhotoId);
      this.selector.commitLocal(food);
    } catch (error) {
      if (this.isCurrentRequest(request)) {
        this.setError(error.message || "The product could not be created. Check the values and try again.");
      }
    } finally {
      this.finishRequest(request);
    }
  }

  close() {
    if (!(this.dialog instanceof HTMLDialogElement) || !this.dialog.open) return;
    if (this.pendingKind === "create") return;
    const rejectedId = !this.accepted ? this.labelPhotoId : "";
    this.invalidateRequest();
    this.restoreFocusAfterClose = true;
    this.dialog.close();
    if (rejectedId) this.rejectLabel(rejectedId);
    this.labelPhotoId = "";
  }

  restoreNestedFocus() {
    const target = this.restoreFocusAfterClose ? this.returnFocus : null;
    this.returnFocus = null;
    this.restoreFocusAfterClose = false;
    if (!target?.isConnected || !this.selector.session || this.dialog.open) return;
    window.requestAnimationFrame(() => {
      if (!target.isConnected || !this.selector.session || this.dialog.open) return;
      target.focus({ preventScroll: true });
    });
  }

  rejectLabel(labelPhotoId) {
    fetch(`/api/foods/label-photo/${encodeURIComponent(labelPhotoId)}/reject`, {
      method: "POST",
      headers: { "X-CSRF-Token": csrfToken(), Accept: "application/json" },
    }).catch(() => {});
  }
}

class FoodSelectorController {
  constructor(panel, catalogue, rowsController) {
    this.panel = panel;
    this.catalogue = catalogue;
    this.rowsController = rowsController;
    this.search = panel.querySelector("[data-food-search]");
    this.results = panel.querySelector("[data-food-results]");
    this.resultsLabel = panel.querySelector("[data-food-results-label]");
    this.status = panel.querySelector("[data-food-selector-status]");
    this.externalButton = panel.querySelector("[data-external-food-search]");
    this.externalSuggestions = panel.querySelector("[data-external-food-suggestions]");
    this.quickButton = panel.querySelector("[data-quick-food-open]");
    this.session = null;
    this.sessionSequence = 0;
    this.dismissAfterShow = false;
    this.matches = [];
    this.abort = new AbortController();
    const OffcanvasClass = window.tabler?.Offcanvas
      || window.tabler?.bootstrap?.Offcanvas
      || window.bootstrap?.Offcanvas;
    this.offcanvas = OffcanvasClass?.getOrCreateInstance(panel) || null;
    this.externalDialog = new ExternalFoodDialogController(
      panel.closest("form")?.querySelector("[data-fatsecret-food-dialog]"),
    );
    this.quickFood = new QuickFoodController(
      panel.closest("form")?.querySelector("[data-quick-food-dialog]"),
      this,
    );
    this.search?.addEventListener("input", () => this.render(), { signal: this.abort.signal });
    this.search?.addEventListener("keydown", (event) => this.onKeydown(event), { signal: this.abort.signal });
    this.results?.addEventListener("click", (event) => this.onResultClick(event), { signal: this.abort.signal });
    this.externalButton?.addEventListener("click", () => this.requestExternal({ explicit: true }), { signal: this.abort.signal });
    this.quickButton?.addEventListener("click", () => this.quickFood.open(), { signal: this.abort.signal });
    this.externalSuggestions?.addEventListener("click", (event) => this.onExternalSuggestionClick(event), { signal: this.abort.signal });
    this.panel.addEventListener("hide.bs.offcanvas", (event) => {
      // Let Tabler finish setting up the focus trap before it tears it down.
      if (this.panel.classList.contains("showing")) {
        event.preventDefault();
        this.dismissAfterShow = true;
      }
    }, { signal: this.abort.signal });
    this.panel.addEventListener("shown.bs.offcanvas", () => {
      if (this.dismissAfterShow) {
        this.dismissAfterShow = false;
        this.offcanvas?.hide();
      } else {
        this.focusSearch();
      }
    }, { signal: this.abort.signal });
    this.panel.addEventListener("hidden.bs.offcanvas", () => this.finishSession(), { signal: this.abort.signal });
  }

  openForRow(row, trigger, { provisional = false } = {}) {
    if (!this.search || !this.results) return;
    if (this.session) this.finishSession({ restoreFocus: false });
    const selection = row.readSelection();
    this.session = {
      id: ++this.sessionSequence,
      row,
      trigger,
      provisional,
      committed: false,
      activeIndex: -1,
      normalizedQuery: "",
      localMatches: [],
      debounceTimer: 0,
      requestGeneration: 0,
      requestAbort: null,
    };
    this.panel.dataset.activeIngredientRow = row.row.dataset.ingredientRowIndex || "";
    this.search.value = selection?.kind === "local" ? selection.food.name : selection?.name || "";
    this.render();
    if (this.offcanvas) {
      this.offcanvas.show();
      if (this.panel.classList.contains("showing")) this.panel.focus({ preventScroll: true });
    } else {
      this.panel.classList.add("show");
      this.panel.removeAttribute("aria-hidden");
    }
    if (!this.offcanvas) window.setTimeout(() => this.focusSearch(), 0);
  }

  focusSearch() {
    if (!this.session || !this.search) return;
    this.search.focus({ preventScroll: true });
    this.search.select();
  }

  render() {
    if (!this.session || !this.search || !this.results) return;
    this.matches = this.catalogue.search(this.search.value);
    this.session.normalizedQuery = normalizeFoodSearch(this.search.value);
    if (this.resultsLabel) {
      this.resultsLabel.textContent = this.session.normalizedQuery ? "Local Results" : this.catalogue.records.some((food) => food.recent) ? "Recent Ingredients" : "Your foods";
    }
    this.session.localMatches = this.matches;
    this.session.activeIndex = -1;
    this.cancelExternalRequest();
    this.externalSuggestions?.replaceChildren();
    this.results.replaceChildren();
    this.matches.forEach((food, index) => {
      const button = document.createElement("button");
      const avatar = document.createElement("span");
      const copy = document.createElement("span");
      const title = document.createElement("span");
      const meta = document.createElement("span");
      button.type = "button";
      button.id = `${this.panel.id}-option-${this.session.id}-${index}`;
      button.className = "list-group-item list-group-item-action food-selector-result";
      button.dataset.localFoodId = food.id;
      button.setAttribute("role", "option");
      button.setAttribute("aria-selected", "false");
      avatar.className = "avatar avatar-sm";
      avatar.textContent = food.emoji || "🍽️";
      copy.className = "min-w-0 flex-grow-1 food-selector-result-copy";
      title.className = "d-block fw-semibold text-wrap";
      title.textContent = food.name;
      meta.className = "d-block small text-secondary text-wrap food-selector-result-kcal";
      meta.textContent = `${food.kcal} kcal / 100 g`;
      copy.append(title, meta);
      button.append(avatar, copy);
      this.results.append(button);
    });
    if (!this.matches.length) {
      const empty = document.createElement("p");
      empty.className = "text-secondary p-3 mb-0";
      empty.textContent = "No matching food in the local database.";
      this.results.append(empty);
    }
    this.search.setAttribute("aria-expanded", "true");
    if (this.status) this.status.textContent = `${this.matches.length} matching food${this.matches.length === 1 ? "" : "s"}.`;
    if (this.externalButton) this.externalButton.disabled = this.session.normalizedQuery.length < 3;
    if (!this.matches.length && this.session.normalizedQuery.length >= 3) {
      const sessionId = this.session.id;
      this.session.debounceTimer = window.setTimeout(() => {
        if (this.session?.id === sessionId) this.requestExternal({ explicit: false });
      }, 350);
    }
  }

  cancelExternalRequest() {
    if (!this.session) return;
    window.clearTimeout(this.session.debounceTimer);
    this.session.debounceTimer = 0;
    this.session.requestAbort?.abort();
    this.session.requestAbort = null;
    this.session.requestGeneration += 1;
  }

  requestExternal({ explicit }) {
    const session = this.session;
    if (!session || !this.search || session.normalizedQuery.length < 3) return;
    if (!explicit && session.localMatches.length) return;
    this.cancelExternalRequest();
    const generation = session.requestGeneration;
    const query = session.normalizedQuery;
    const requestAbort = new AbortController();
    session.requestAbort = requestAbort;
    if (this.status) this.status.textContent = "Searching FatSecret suggestions…";
    fetch(`/api/foods/fatsecret/autocomplete?query=${encodeURIComponent(query)}`, {
      headers: { Accept: "application/json" },
      signal: requestAbort.signal,
    })
      .then(responseJson)
      .then((payload) => {
        if (
          this.session !== session
          || generation !== session.requestGeneration
          || normalizeFoodSearch(this.search.value) !== query
        ) return;
        this.renderExternalSuggestions(payload.suggestions || [], payload.region || "US");
      })
      .catch((error) => {
        if (error.name !== "AbortError" && this.session === session && generation === session.requestGeneration) {
          if (this.status) this.status.textContent = "FatSecret unavailable; local search still works.";
        }
      })
      .finally(() => {
        if (this.session === session && session.requestAbort === requestAbort) {
          session.requestAbort = null;
        }
      });
  }

  renderExternalSuggestions(suggestions, region) {
    if (!this.session || !this.externalSuggestions) return;
    this.externalSuggestions.replaceChildren();
    if (!suggestions.length) {
      if (this.status) this.status.textContent = "No FatSecret suggestions found.";
      return;
    }
    const label = document.createElement("p");
    label.className = "small text-secondary mb-2";
    label.textContent = `FatSecret ${region} suggestions`;
    this.externalSuggestions.append(label);
    suggestions.forEach((suggestion) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "list-group-item list-group-item-action";
      button.dataset.externalSuggestion = suggestion;
      button.textContent = suggestion;
      this.externalSuggestions.append(button);
    });
    if (this.status) this.status.textContent = `${suggestions.length} FatSecret suggestion${suggestions.length === 1 ? "" : "s"} available for review.`;
  }

  onExternalSuggestionClick(event) {
    const button = event.target.closest("[data-external-suggestion]");
    const session = this.session;
    if (!button || !session) return;
    this.externalDialog.open({
      sessionId: session.id,
      expression: button.dataset.externalSuggestion,
      trigger: button,
      isCurrent: (sessionId) => this.session?.id === sessionId,
      onCommit: (candidate) => this.commitExternal(candidate, session),
    });
  }

  onResultClick(event) {
    const button = event.target.closest("[data-local-food-id]");
    const food = button ? this.catalogue.get(button.dataset.localFoodId) : null;
    if (food) this.commitLocal(food);
  }

  setActiveResult(nextIndex) {
    const buttons = Array.from(this.results?.querySelectorAll('[role="option"]') || []);
    if (!this.session || !buttons.length) {
      this.search?.removeAttribute("aria-activedescendant");
      return;
    }
    this.session.activeIndex = (nextIndex + buttons.length) % buttons.length;
    buttons.forEach((button, index) => {
      const active = index === this.session.activeIndex;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
      if (active) this.search.setAttribute("aria-activedescendant", button.id);
    });
  }

  onKeydown(event) {
    if (!this.session) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      this.setActiveResult(this.session.activeIndex + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      this.setActiveResult(this.session.activeIndex < 0 ? this.matches.length - 1 : this.session.activeIndex - 1);
    } else if (event.key === "Enter" && this.matches.length) {
      event.preventDefault();
      this.commitLocal(this.matches[this.session.activeIndex >= 0 ? this.session.activeIndex : 0]);
    } else if (event.key === "Escape") {
      event.preventDefault();
      this.close();
    }
  }

  commitLocal(food) {
    const session = this.session;
    if (!session) return;
    session.row.commitLocal(food);
    session.committed = true;
    if (session.provisional) this.rowsController.commitProvisional(session.row);
    this.close();
  }

  commitExternal(candidate, expectedSession = this.session) {
    const session = this.session;
    if (!session || session !== expectedSession) return;
    session.row.commitExternal(candidate);
    session.committed = true;
    if (session.provisional) this.rowsController.commitProvisional(session.row);
    this.close();
  }

  settleForSubmit() {
    if (!this.session) return;
    if (this.offcanvas) this.offcanvas.hide();
    this.finishSession({ restoreFocus: false });
  }

  close() {
    if (!this.session) return;
    if (this.offcanvas) this.offcanvas.hide();
    else {
      this.panel.classList.remove("show");
      this.panel.setAttribute("aria-hidden", "true");
      this.finishSession();
    }
  }

  finishSession({ restoreFocus = true } = {}) {
    const session = this.session;
    if (!session) return;
    this.cancelExternalRequest();
    this.externalDialog.cancel({ restoreFocus: false });
    this.session = null;
    delete this.panel.dataset.activeIngredientRow;
    this.search?.setAttribute("aria-expanded", "false");
    this.search?.removeAttribute("aria-activedescendant");
    if (this.search) this.search.value = "";
    this.results?.replaceChildren();
    this.externalSuggestions?.replaceChildren();
    if (this.externalButton) this.externalButton.disabled = true;
    if (session.provisional && !session.committed) this.rowsController.cancelProvisional(session.row);
    const focusTarget = session.committed
      ? session.row.row.querySelector('input[name="masses_g"]')
      : session.trigger;
    if (restoreFocus && focusTarget?.isConnected) focusTarget.focus({ preventScroll: true });
  }
}

const recipeEditorControllers = new WeakMap();

class RecipeEditorController {
  constructor(form) {
    this.form = form;
    this.editor = form.querySelector("[data-ingredient-editor]");
    this.catalogElement = form.querySelector("[data-food-catalog]");
    this.panel = form.querySelector("[data-food-selector-offcanvas]");
    if (!this.editor || !this.catalogElement || !this.panel) {
      throw new Error("Recipe editor controls are incomplete.");
    }
    this.catalogue = new FoodCatalogue(this.catalogElement);
    this.rows = new IngredientRowsController(this.editor, this.catalogue);
    this.selector = new FoodSelectorController(this.panel, this.catalogue, this.rows);
    this.rows.setSelector(this.selector);
    this.form.addEventListener("reset", () => {
      this.selector.close();
      window.setTimeout(() => this.rows.restore(), 0);
    });
  }
}

function setupRecipeEditorController(form) {
  let controller = recipeEditorControllers.get(form);
  if (!controller) {
    controller = new RecipeEditorController(form);
    recipeEditorControllers.set(form, controller);
  }
  return controller;
}

function setupIngredientEditor(editor) {
  const form = editor.closest("[data-draft-form]");
  if (form?.querySelector("[data-food-catalog]")) {
    return setupRecipeEditorController(form).rows;
  }
  return null;
}

function appendInlineSource(parent, value) {
  const pattern = /(\*\*.+?\*\*|_.+?_)/g;
  let cursor = 0;
  let match = pattern.exec(value);

  while (match) {
    if (match.index > cursor) {
      parent.append(document.createTextNode(value.slice(cursor, match.index)));
    }

    const token = match[0];
    if (token.startsWith("**") && token.endsWith("**")) {
      const strong = document.createElement("strong");
      strong.textContent = token.slice(2, -2);
      parent.append(strong);
    } else if (token.startsWith("_") && token.endsWith("_")) {
      const emphasis = document.createElement("em");
      emphasis.textContent = token.slice(1, -1);
      parent.append(emphasis);
    }

    cursor = match.index + token.length;
    match = pattern.exec(value);
  }

  if (cursor < value.length) {
    parent.append(document.createTextNode(value.slice(cursor)));
  }
}

function createInstructionBlock(tagName, text) {
  const block = document.createElement(tagName);
  if (text) {
    appendInlineSource(block, text);
  } else {
    block.append(document.createElement("br"));
  }
  return block;
}

function sourceToInstructionDom(source, editor) {
  const lines = source.split(/\r?\n/);
  let activeList = null;

  const closeList = () => {
    activeList = null;
  };

  const ensureList = (tagName) => {
    if (activeList?.tagName?.toLowerCase() === tagName) {
      return activeList;
    }
    const list = document.createElement(tagName);
    editor.append(list);
    activeList = list;
    return list;
  };

  editor.replaceChildren();

  if (!source.trim()) {
    editor.append(createInstructionBlock("p", ""));
    return;
  }

  lines.forEach((line) => {
    if (line === "") {
      closeList();
      editor.append(createInstructionBlock("p", ""));
      return;
    }

    if (line.startsWith("### ")) {
      closeList();
      editor.append(createInstructionBlock("h3", line.slice(4)));
      return;
    }

    if (line.startsWith("## ")) {
      closeList();
      editor.append(createInstructionBlock("h2", line.slice(3)));
      return;
    }

    if (line.startsWith("- ")) {
      const item = document.createElement("li");
      appendInlineSource(item, line.slice(2));
      ensureList("ul").append(item);
      return;
    }

    const orderedMatch = line.match(/^(\d+)\.\s+(.*)$/);
    if (orderedMatch) {
      const item = document.createElement("li");
      appendInlineSource(item, orderedMatch[2]);
      ensureList("ol").append(item);
      return;
    }

    closeList();
    editor.append(createInstructionBlock("p", line));
  });
}

function serializeInstructionInline(node) {
  if (node.nodeType === Node.TEXT_NODE) {
    return node.nodeValue || "";
  }

  if (node.nodeType !== Node.ELEMENT_NODE) {
    return "";
  }

  const element = /** @type {HTMLElement} */ (node);
  const tagName = element.tagName.toLowerCase();
  const content = Array.from(element.childNodes).map(serializeInstructionInline).join("");

  if (tagName === "strong" || tagName === "b") {
    return `**${content}**`;
  }
  if (tagName === "em" || tagName === "i") {
    return `_${content}_`;
  }
  if (tagName === "br") {
    return "\n";
  }
  return content;
}

function serializeInstructionBlock(node, index = 0) {
  if (node.nodeType === Node.TEXT_NODE) {
    return node.nodeValue || "";
  }

  if (node.nodeType !== Node.ELEMENT_NODE) {
    return "";
  }

  const element = /** @type {HTMLElement} */ (node);
  const tagName = element.tagName.toLowerCase();
  const content = serializeInstructionInline(element).trimEnd();

  if (tagName === "h2") {
    return content ? `## ${content}` : "";
  }
  if (tagName === "h3") {
    return content ? `### ${content}` : "";
  }
  if (tagName === "li") {
    return content ? `${index + 1}. ${content}` : "";
  }
  return content;
}

function instructionDomToSource(editor) {
  const lines = [];

  const appendNode = (node) => {
    if (node.nodeType !== Node.ELEMENT_NODE) {
      const text = serializeInstructionBlock(node);
      if (text) {
        lines.push(text);
      }
      return;
    }

    const element = /** @type {HTMLElement} */ (node);
    const tagName = element.tagName.toLowerCase();

    if (tagName === "ul") {
      Array.from(element.children).forEach((item) => {
        const content = serializeInstructionInline(item).trimEnd();
        lines.push(content ? `- ${content}` : "");
      });
      return;
    }

    if (tagName === "ol") {
      Array.from(element.children).forEach((item, index) => {
        const content = serializeInstructionInline(item).trimEnd();
        lines.push(content ? `${index + 1}. ${content}` : "");
      });
      return;
    }

    const containsBlockChildren = Array.from(element.children).some((child) =>
      ["div", "h2", "h3", "ol", "p", "ul"].includes(child.tagName.toLowerCase()),
    );
    if ((tagName === "div" || tagName === "p") && containsBlockChildren) {
      Array.from(element.childNodes).forEach(appendNode);
      return;
    }

    lines.push(serializeInstructionBlock(element));
  };

  Array.from(editor.childNodes).forEach(appendNode);

  return lines.join("\n").replace(/\n+$/g, "");
}

function setupRichInstructionsEditor(root) {
  const source = root.querySelector("[data-rich-instructions-source]");
  const composer = root.querySelector("[data-rich-instructions-composer]");
  const editor = root.querySelector("[data-rich-instructions-editor]");
  const toolbar = root.querySelector("[data-rich-instructions-toolbar]");
  const status = root.querySelector("[data-rich-instructions-status]");
  const emojiPicker = root.querySelector("[data-emoji-picker]");
  const emojiTrigger = root.querySelector("[data-emoji-picker-trigger]");
  const form = root.closest("form");

  if (!(source instanceof HTMLTextAreaElement) || !composer || !editor || !toolbar) {
    return;
  }

  let emojiCloseTimer = null;
  const compactPopoverLayout = window.matchMedia("(max-width: 720px)");
  const popoverAnchors = new Map();

  const visibleRect = (element) => {
    if (!(element instanceof HTMLElement)) {
      return null;
    }
    const rect = element.getClientRects()[0];
    if (!rect || rect.width <= 0 || rect.height <= 0) {
      return null;
    }
    return rect;
  };

  const viewportBounds = () => {
    const viewport = window.visualViewport;
    const top = viewport?.offsetTop || 0;
    const height = viewport?.height || window.innerHeight;
    return { top, bottom: top + height };
  };

  const updatePopoverBounds = (popover) => {
    if (!(popover instanceof HTMLElement) || !popover.classList.contains("rich-viewport-popover")) {
      return;
    }
    const viewport = viewportBounds();
    let topInset = viewport.top + 8;
    let bottomInset = window.innerHeight - viewport.bottom + 8;

    document.querySelectorAll(
      ".mobile-topbar, .recipe-shell-header, [data-version-header], [data-draft-live-metrics]",
    )
      .forEach((panel) => {
        const rect = visibleRect(panel);
        if (rect && rect.bottom > viewport.top && rect.top < viewport.bottom) {
          topInset = Math.max(topInset, rect.bottom + 8);
        }
      });
    document.querySelectorAll(
      "[data-draft-actions], .mobile-bottom-nav, .recipe-shell-primary-nav",
    ).forEach((panel) => {
      const rect = visibleRect(panel);
      const position = panel instanceof HTMLElement ? getComputedStyle(panel).position : "static";
      if (rect && position !== "static" && rect.top < viewport.bottom && rect.bottom > viewport.top) {
        bottomInset = Math.max(bottomInset, window.innerHeight - rect.top + 8);
      }
    });

    const availableHeight = Math.max(96, viewport.bottom - topInset - bottomInset);
    popover.style.setProperty("--rich-popover-top-inset", `${Math.ceil(topInset)}px`);
    popover.style.setProperty("--rich-popover-bottom-inset", `${Math.ceil(bottomInset)}px`);
    popover.style.setProperty("--rich-popover-max-height", `${Math.floor(availableHeight)}px`);
  };

  const portalPopover = (popover) => {
    if (!(popover instanceof HTMLElement) || !compactPopoverLayout.matches || popoverAnchors.has(popover)) {
      return;
    }
    const parent = popover.parentNode;
    if (!parent) {
      return;
    }
    const anchor = document.createComment("rich-popover-anchor");
    parent.insertBefore(anchor, popover);
    document.body.append(popover);
    popoverAnchors.set(popover, anchor);
    popover.classList.add("rich-viewport-popover");
    updatePopoverBounds(popover);
  };

  const restorePopover = (popover) => {
    const anchor = popoverAnchors.get(popover);
    if (!(popover instanceof HTMLElement) || !anchor?.parentNode) {
      return;
    }
    anchor.parentNode.insertBefore(popover, anchor);
    anchor.remove();
    popoverAnchors.delete(popover);
    popover.classList.remove("rich-viewport-popover");
    popover.style.removeProperty("--rich-popover-top-inset");
    popover.style.removeProperty("--rich-popover-bottom-inset");
    popover.style.removeProperty("--rich-popover-max-height");
  };

  const refreshOpenPopovers = () => {
    updatePopoverBounds(emojiPicker);
  };

  const setStatus = (message) => {
    if (status) {
      status.textContent = message;
    }
  };

  const updateEditorEmptyState = (value = instructionDomToSource(editor)) => {
    editor.setAttribute("data-empty", String(!value.trim()));
  };

  const syncSource = () => {
    const value = instructionDomToSource(editor);
    source.value = value;
    updateEditorEmptyState(value);
    form?.dispatchEvent(new Event("draftchange"));
  };

  const keepEditorClearOfDock = () => {
    if (document.activeElement !== editor) {
      return;
    }
    const dock = form?.querySelector(".recipe-editor-ledger-dock");
    if (!(dock instanceof HTMLElement) || getComputedStyle(dock).position !== "fixed") {
      return;
    }
    const editorBounds = editor.getBoundingClientRect();
    const dockBounds = dock.getBoundingClientRect();
    const overlap = editorBounds.bottom - dockBounds.top + 12;
    if (overlap > 0 && editorBounds.top < dockBounds.top) {
      window.scrollBy({ top: overlap, left: 0, behavior: "auto" });
    }
  };

  const resizeEditor = () => {
    editor.style.height = "auto";
    editor.style.height = `${editor.scrollHeight}px`;
    window.requestAnimationFrame(keepEditorClearOfDock);
  };

  const focusEditor = () => {
    editor.focus({ preventScroll: true });
  };

  const runCommand = (command, value = null) => {
    focusEditor();
    document.execCommand(command, false, value);
    resizeEditor();
    syncSource();
    updateActiveStates();
    setStatus("Formatting saved to draft field");
  };

  const insertText = (text) => {
    focusEditor();
    if (!document.execCommand("insertText", false, text)) {
      const selection = window.getSelection();
      const range = selection?.rangeCount ? selection.getRangeAt(0) : null;
      if (range) {
        range.deleteContents();
        range.insertNode(document.createTextNode(text));
        range.collapse(false);
      }
    }
    resizeEditor();
    syncSource();
    setStatus("Text inserted");
  };

  function openEmojiPicker() {
    if (!emojiPicker || !emojiTrigger) {
      return;
    }

    window.clearTimeout(emojiCloseTimer);
    emojiPicker.hidden = false;
    portalPopover(emojiPicker);
    updatePopoverBounds(emojiPicker);
    emojiTrigger.setAttribute("aria-expanded", "true");
    emojiTrigger.focus({ preventScroll: true });

    requestAnimationFrame(() => {
      emojiPicker.classList.add("is-open");
    });
  }

  function closeEmojiPicker({ focusTrigger = false } = {}) {
    if (!emojiPicker || !emojiTrigger) {
      return;
    }

    window.clearTimeout(emojiCloseTimer);
    emojiPicker.classList.remove("is-open");
    emojiTrigger.setAttribute("aria-expanded", "false");

    if (focusTrigger) {
      emojiTrigger.focus({ preventScroll: true });
    }

    emojiCloseTimer = window.setTimeout(
      () => {
        if (!emojiPicker.classList.contains("is-open")) {
          emojiPicker.hidden = true;
          restorePopover(emojiPicker);
        }
      },
      prefersReducedMotion() ? 1 : 160,
    );
  }

  const toggleEmojiPicker = () => {
    if (!emojiPicker || !emojiTrigger) {
      return;
    }

    if (emojiPicker.hidden) {
      openEmojiPicker();
    } else {
      closeEmojiPicker();
    }
  };

  const updateActiveStates = () => {
    toolbar.querySelectorAll("[aria-pressed]").forEach((button) => {
      const command = button.getAttribute("data-format-command");
      const block = button.getAttribute("data-format-block");
      let isActive = false;

      if (command) {
        try {
          isActive = document.queryCommandState(command);
        } catch (_error) {
          isActive = false;
        }
      }

      if (block) {
        try {
          isActive = document.queryCommandValue("formatBlock").toLowerCase().includes(block);
        } catch (_error) {
          isActive = false;
        }
      }

      button.setAttribute("aria-pressed", String(isActive));
    });
  };

  sourceToInstructionDom(source.value, editor);
  editor.hidden = false;
  toolbar.hidden = false;
  composer.classList.add("is-enhanced");
  source.classList.add("is-enhanced");
  source.setAttribute("aria-hidden", "true");
  source.tabIndex = -1;
  updateEditorEmptyState();
  resizeEditor();

  toolbar.addEventListener("pointerdown", (event) => {
    if (event.pointerType !== "touch" && document.activeElement === editor) {
      event.preventDefault();
    }
  });
  const handleToolbarAction = (event) => {
    const button = event.target instanceof Element ? event.target.closest("button") : null;
    if (!button) {
      return;
    }

    const command = button.getAttribute("data-format-command");
    const block = button.getAttribute("data-format-block");
    const emoji = button.getAttribute("data-insert-emoji");

    if (command) {
      runCommand(command);
    } else if (block) {
      runCommand("formatBlock", block);
    } else if (button.hasAttribute("data-insert-break")) {
      runCommand("insertLineBreak");
    } else if (emoji !== null) {
      insertText(`${emoji} `);
      closeEmojiPicker();
      setStatus("Emoji inserted");
    }

  };
  toolbar.addEventListener("click", handleToolbarAction);
  [emojiPicker].forEach((popover) => {
    popover?.addEventListener("click", (event) => {
      if (popover.classList.contains("rich-viewport-popover")) {
        handleToolbarAction(event);
      }
    });
  });

  emojiTrigger?.addEventListener("click", (event) => {
    event.preventDefault();
    toggleEmojiPicker();
  });
  editor.addEventListener("input", () => {
    resizeEditor();
    syncSource();
    setStatus("Formatting saved to draft field");
  });
  editor.addEventListener("focus", () => {
    window.requestAnimationFrame(keepEditorClearOfDock);
  });
  editor.addEventListener("keyup", () => {
    updateActiveStates();
  });
  editor.addEventListener("mouseup", () => {
    updateActiveStates();
  });
  document.addEventListener("selectionchange", () => {
    if (root.contains(document.activeElement)) {
      updateActiveStates();
    }
  });
  document.addEventListener("click", (event) => {
    const emojiIsOpen = emojiPicker && !emojiPicker.hidden;
    if (!emojiIsOpen) {
      return;
    }

    if (
      emojiIsOpen &&
      event.target instanceof Node &&
      !emojiPicker.contains(event.target) &&
      !emojiTrigger?.contains(event.target)
    ) {
      closeEmojiPicker();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && emojiPicker && !emojiPicker.hidden) {
      closeEmojiPicker({ focusTrigger: true });
    }
  });
  window.addEventListener("resize", () => {
    resizeEditor();
    refreshOpenPopovers();
  });
  window.visualViewport?.addEventListener("resize", refreshOpenPopovers);
  window.visualViewport?.addEventListener("scroll", refreshOpenPopovers);
  document.addEventListener("scroll", refreshOpenPopovers, { capture: true, passive: true });

  editor.addEventListener("paste", (event) => {
    event.preventDefault();
    insertText(event.clipboardData?.getData("text/plain") || "");
  });

  form?.addEventListener("submit", syncSource);
  updateActiveStates();
}

function setupTableFilter(container) {
  const input = container.querySelector("[data-table-filter-input]");
  const status = container.querySelector("[data-table-filter-status]");
  const card = container.closest(".data-table-card, .panel") || container.parentElement;
  const rows = Array.from(card?.querySelectorAll("[data-filter-row]") || []);
  const emptyRow = card?.querySelector("[data-filter-empty]");

  if (!input || rows.length === 0) {
    if (status) {
      status.textContent = "";
    }
    return;
  }

  const normalize = (value) => value.toLocaleLowerCase().replace(/\s+/g, " ").trim();
  const rowText = new Map(rows.map((row) => [row, normalize(row.textContent || "")]));

  const update = () => {
    const query = normalize(input.value);
    let visibleCount = 0;

    rows.forEach((row) => {
      const matches = !query || rowText.get(row)?.includes(query);
      row.hidden = !matches;
      row.setAttribute("aria-hidden", String(!matches));
      if (matches) {
        visibleCount += 1;
      }
    });

    if (emptyRow) {
      emptyRow.hidden = visibleCount > 0;
    }
    if (status) {
      status.textContent = query ? `${visibleCount} shown` : "";
    }
  };

  input.addEventListener("input", update);
  update();
}

function setupCatalogTable(catalog) {
  const rows = Array.from(catalog.querySelectorAll("[data-filter-row]"));
  const tbody = catalog.querySelector("tbody");
  const emptyRow = catalog.querySelector("[data-filter-empty]");
  const search = catalog.querySelector("[data-catalog-search]");
  const status = catalog.querySelector("[data-catalog-status]");
  const categoryButtons = Array.from(catalog.querySelectorAll("[data-category-value]"));
  const sortButtons = Array.from(catalog.querySelectorAll("[data-sort-key]"));
  const sortSelect = catalog.querySelector("[data-catalog-sort-select]");
  const directionButton = catalog.querySelector("[data-catalog-sort-direction]");
  const filterToggle = catalog.querySelector("[data-catalog-filter-toggle]");
  const filterPanel = catalog.querySelector("[data-catalog-filter-panel]");
  const filterCloseButtons = Array.from(
    catalog.querySelectorAll("[data-catalog-filter-close]"),
  );
  const filterClearButton = catalog.querySelector("[data-catalog-filter-clear]");
  const filterCount = catalog.querySelector("[data-catalog-filter-count]");
  let category = "";
  let sortKey = catalog.getAttribute("data-sort-default") || "name";
  let sortDirection = catalog.getAttribute("data-sort-direction-default") || "asc";
  let filterReturnFocus = null;

  if (!tbody || rows.length === 0) {
    if (status) status.textContent = "0 items";
    return;
  }

  const normalize = (value) =>
    String(value || "").toLocaleLowerCase().replace(/\s+/g, " ").trim();
  const searchableText = new Map(
    rows.map((row) => [
      row,
      normalize(row.getAttribute("data-search-text") || row.textContent || ""),
    ]),
  );

  const sortValue = (row) => row.getAttribute(`data-sort-${sortKey}`) || "";
  const compareRows = (left, right) => {
    const leftValue = sortValue(left);
    const rightValue = sortValue(right);
    const leftNumber = Number(leftValue);
    const rightNumber = Number(rightValue);
    const comparison =
      leftValue !== "" && rightValue !== "" && Number.isFinite(leftNumber) && Number.isFinite(rightNumber)
        ? leftNumber - rightNumber
        : leftValue.localeCompare(rightValue, undefined, { numeric: true, sensitivity: "base" });
    return sortDirection === "desc" ? -comparison : comparison;
  };

  const updateSortState = () => {
    sortButtons.forEach((button) => {
      const active = button.getAttribute("data-sort-key") === sortKey;
      const header = button.closest("th");
      button.classList.toggle("is-active", active);
      if (header) {
        header.setAttribute(
          "aria-sort",
          active ? (sortDirection === "asc" ? "ascending" : "descending") : "none",
        );
      }
    });
    if (sortSelect) sortSelect.value = sortKey;
    if (directionButton) {
      const ascending = sortDirection === "asc";
      directionButton.textContent = ascending ? "↑" : "↓";
      directionButton.setAttribute(
        "aria-label",
        ascending ? "Sorted ascending; reverse direction" : "Sorted descending; reverse direction",
      );
      directionButton.setAttribute("title", ascending ? "Ascending" : "Descending");
    }
  };

  const update = () => {
    const query = normalize(search?.value);
    let visibleCount = 0;

    rows.sort(compareRows).forEach((row) => {
      tbody.append(row);
      const matchesSearch = !query || searchableText.get(row)?.includes(query);
      const matchesCategory = !category || row.getAttribute("data-category") === category;
      const visible = Boolean(matchesSearch && matchesCategory);
      row.hidden = !visible;
      row.setAttribute("aria-hidden", String(!visible));
      if (visible) visibleCount += 1;
    });
    if (emptyRow) {
      emptyRow.hidden = visibleCount > 0;
      tbody.append(emptyRow);
    }
    if (status) {
      status.textContent = `${visibleCount} of ${rows.length} ${rows.length === 1 ? "item" : "items"}`;
    }
    updateSortState();
  };

  const updateFilterToggle = () => {
    if (!filterToggle) return;
    const isOpen = filterPanel instanceof HTMLDialogElement && filterPanel.open;
    const activeCount = category ? 1 : 0;
    filterToggle.setAttribute("aria-expanded", String(isOpen));
    filterToggle.setAttribute(
      "aria-label",
      `${isOpen ? "Hide" : "Show"} food filters${
        activeCount ? `; ${activeCount} active filter` : ""
      }`,
    );
    if (filterCount) {
      filterCount.textContent = String(activeCount);
      filterCount.hidden = activeCount === 0;
    }
  };

  const closeFilterDrawer = ({ restoreFocus = false } = {}) => {
    if (filterPanel instanceof HTMLDialogElement && filterPanel.open) {
      filterPanel.close();
    }
    document.body.classList.remove("has-open-dialog");
    updateFilterToggle();
    if (restoreFocus) {
      (filterReturnFocus instanceof HTMLElement ? filterReturnFocus : filterToggle)?.focus({
        preventScroll: true,
      });
    }
  };

  const openFilterDrawer = () => {
    if (!(filterPanel instanceof HTMLDialogElement) || filterPanel.open) return;
    filterReturnFocus = document.activeElement;
    filterPanel.showModal();
    document.body.classList.add("has-open-dialog");
    updateFilterToggle();
    window.setTimeout(() => {
      filterPanel.querySelector("[data-category-value]")?.focus({ preventScroll: true });
    }, 0);
  };

  search?.addEventListener("input", update);
  categoryButtons.forEach((button) => {
    button.addEventListener("click", () => {
      category = button.getAttribute("data-category-value") || "";
      categoryButtons.forEach((candidate) => {
        candidate.setAttribute("aria-pressed", String(candidate === button));
      });
      update();
      updateFilterToggle();
    });
  });
  filterToggle?.addEventListener("click", () => {
    if (filterPanel instanceof HTMLDialogElement && filterPanel.open) {
      closeFilterDrawer({ restoreFocus: true });
    } else {
      openFilterDrawer();
    }
  });
  filterCloseButtons.forEach((button) => {
    button.addEventListener("click", () => closeFilterDrawer({ restoreFocus: true }));
  });
  filterClearButton?.addEventListener("click", () => {
    const allButton = categoryButtons.find(
      (button) => (button.getAttribute("data-category-value") || "") === "",
    );
    category = "";
    categoryButtons.forEach((button) => {
      button.setAttribute("aria-pressed", String(button === allButton));
    });
    update();
    updateFilterToggle();
    allButton?.focus({ preventScroll: true });
  });
  if (filterPanel instanceof HTMLDialogElement) {
    filterPanel.addEventListener("cancel", (event) => {
      event.preventDefault();
      closeFilterDrawer({ restoreFocus: true });
    });
    filterPanel.addEventListener("click", (event) => {
      if (event.target === filterPanel) closeFilterDrawer({ restoreFocus: true });
    });
    filterPanel.addEventListener("close", () => {
      document.body.classList.remove("has-open-dialog");
      updateFilterToggle();
    });
  }
  sortButtons.forEach((button) => {
    button.addEventListener("click", () => {
      const nextKey = button.getAttribute("data-sort-key") || sortKey;
      if (nextKey === sortKey) {
        sortDirection = sortDirection === "asc" ? "desc" : "asc";
      } else {
        sortKey = nextKey;
        sortDirection = nextKey === "updated" ? "desc" : "asc";
      }
      update();
    });
  });
  sortSelect?.addEventListener("change", () => {
    sortKey = sortSelect.value;
    sortDirection = sortKey === "updated" ? "desc" : "asc";
    update();
  });
  directionButton?.addEventListener("click", () => {
    sortDirection = sortDirection === "asc" ? "desc" : "asc";
    update();
  });
  catalog.addEventListener("catalogrowchange", (event) => {
    const row = event.detail?.row;
    if (!(row instanceof HTMLElement) || !rows.includes(row)) return;
    row.setAttribute("data-search-text", row.textContent || "");
    searchableText.set(row, normalize(row.textContent || ""));
    update();
  });
  update();
  updateFilterToggle();
}

function setupMacroBars(card) {
  const value = Number.parseFloat(card.getAttribute("data-macro-value") || "0");
  const scale = Number.parseFloat(card.getAttribute("data-macro-scale") || "0");
  const fill = card.querySelector(".macro-bar-fill");

  if (!fill || !Number.isFinite(value) || !Number.isFinite(scale) || scale <= 0) {
    return;
  }

  const percentage = clampNumber((value / scale) * 100, 0, 100);
  const applyWidth = () => {
    card.style.setProperty("--macro-percent", `${percentage}%`);
  };

  if (prefersReducedMotion()) {
    applyWidth();
    card.setAttribute("data-macro-ready", "true");
  } else {
    requestAnimationFrame(() => {
      applyWidth();
      window.setTimeout(() => {
        card.setAttribute("data-macro-ready", "true");
      }, 320);
    });
  }
}

const DRAFT_NUTRIENT_KEYS = ["kcal", "protein", "fat", "carbs", "fiber"];

function calculateDraftNutrition(form) {
  const finalWeight = Number.parseFloat(
    form.querySelector('input[name="final_weight_g"]')?.value || "",
  );
  const totals = Object.fromEntries(DRAFT_NUTRIENT_KEYS.map((key) => [key, 0]));
  let ingredientCount = 0;
  let complete = Number.isFinite(finalWeight) && finalWeight > 0;

  form.querySelectorAll("[data-ingredient-row]").forEach((row) => {
    const mass = row.querySelector('input[name="masses_g"]');
    const hasFood = ingredientRowHasFood(row);
    const hasMass = mass instanceof HTMLInputElement && Boolean(mass.value.trim());

    if (!hasFood && !hasMass) {
      return;
    }

    ingredientCount += 1;
    const grams = Number.parseFloat(mass?.value || "");
    if (!hasFood || !hasMass || !Number.isFinite(grams) || grams <= 0) {
      complete = false;
      return;
    }

    const scale = grams / 100;
    DRAFT_NUTRIENT_KEYS.forEach((key) => {
      const value = Number.parseFloat(ingredientRowNutrient(row, key));
      totals[key] += Number.isFinite(value) ? value * scale : 0;
    });
  });

  if (ingredientCount === 0) {
    complete = false;
  }

  const per100 = Object.fromEntries(
    DRAFT_NUTRIENT_KEYS.map((key) => [key, complete ? (totals[key] * 100) / finalWeight : null]),
  );
  return { complete, finalWeight, ingredientCount, totals, per100 };
}

function setupDraftLiveMetrics(form) {
  const metrics = form.querySelector("[data-draft-live-metrics]");
  if (!metrics) {
    return;
  }
  const status = metrics.querySelector("[data-live-preview-status]");
  const cards = new Map(
    Array.from(metrics.querySelectorAll("[data-live-metric]")).map((card) => [
      card.getAttribute("data-live-metric"),
      card,
    ]),
  );
  let debounceTimer = null;

  const render = ({ announce = false } = {}) => {
    const nutrition = calculateDraftNutrition(form);
    metrics.dataset.previewState = nutrition.complete ? "ready" : "incomplete";
    cards.forEach((card, key) => {
      const value = nutrition.per100[key];
      const output = card.querySelector("[data-live-metric-value]");
      const scale = Number.parseFloat(card.getAttribute("data-macro-scale") || "0");
      const isReady = Number.isFinite(value);
      if (output) {
        output.textContent = isReady ? (key === "kcal" ? value.toFixed(0) : value.toFixed(1)) : "—";
      }
      card.classList.toggle("is-incomplete", !isReady);
      card.setAttribute("data-macro-value", isReady ? String(value) : "0");
      card.style.setProperty(
        "--macro-percent",
        `${isReady && scale > 0 ? clampNumber((value / scale) * 100, 0, 100) : 0}%`,
      );
      card.setAttribute("data-macro-ready", "true");
    });
    if (status) {
      status.textContent = nutrition.complete
        ? `${nutrition.finalWeight} g cooked recipe${announce ? " · Estimate updated" : ""}`
        : nutrition.ingredientCount === 0
          ? "Add an ingredient to begin."
          : !Number.isFinite(nutrition.finalWeight) || nutrition.finalWeight <= 0
            ? "Enter cooked weight to calculate."
            : "Enter a product and weight for every ingredient.";
    }
  };

  const scheduleRender = () => {
    window.clearTimeout(debounceTimer);
    debounceTimer = window.setTimeout(() => render({ announce: true }), 100);
  };

  form.addEventListener("input", scheduleRender);
  form.addEventListener("change", scheduleRender);
  form.addEventListener("draftchange", scheduleRender);
  render();
}

function setupRecipeTotalsDialog(dialog) {
  if (!(dialog instanceof HTMLDialogElement)) {
    return;
  }

  const trigger = document.querySelector(
    `[data-recipe-totals-open][aria-controls="${dialog.id}"]`,
  );
  const close = dialog.querySelector("[data-recipe-totals-close]");

  trigger?.addEventListener("click", () => {
    dialog.showModal();
    close?.focus({ preventScroll: true });
  });
  close?.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) {
      dialog.close();
    }
  });
  dialog.addEventListener("close", () => {
    trigger?.focus({ preventScroll: true });
  });
}

class PendingSubmissionController {
  constructor(form, { confirmTrigger = null, editorController = null } = {}) {
    this.form = form;
    this.confirmTrigger = confirmTrigger;
    this.editorController = editorController;
    this.state = "idle";
    this.proxy = null;
    this.disabledControls = [];
    this.status = form.querySelector("[data-submit-status]");
    window.addEventListener("pageshow", (event) => {
      if (event.persisted || this.state === "submitting") this.reset();
    });
  }

  begin(event) {
    if (this.state === "submitting") {
      event.preventDefault();
      return false;
    }
    const submitter = event.submitter;
    const action = submitter?.getAttribute("name") === "save_action"
      ? submitter.value
      : "";
    if (!["create", "save_draft", "update_current", "save_new"].includes(action)) {
      event.preventDefault();
      return false;
    }

    this.state = "submitting";
    this.proxy = document.createElement("input");
    this.proxy.type = "hidden";
    this.proxy.name = "save_action";
    this.proxy.value = action;
    this.proxy.dataset.saveActionProxy = "";
    this.form.append(this.proxy);

    const controls = [
      ...this.form.querySelectorAll('button[type="submit"][name="save_action"]'),
      this.confirmTrigger,
    ].filter((control) => control instanceof HTMLButtonElement);
    this.disabledControls = Array.from(new Set(controls)).map((control) => ({
      control,
      wasDisabled: control.disabled,
    }));
    this.disabledControls.forEach(({ control }) => {
      control.disabled = true;
      control.setAttribute("aria-disabled", "true");
    });
    submitter?.classList.add("is-pending");
    submitter?.setAttribute("aria-busy", "true");
    this.form.dataset.submitPending = "true";
    this.form.setAttribute("aria-busy", "true");
    if (this.status) this.status.textContent = "Saving recipe…";
    return true;
  }

  reset() {
    this.proxy?.remove();
    this.proxy = null;
    this.disabledControls.forEach(({ control, wasDisabled }) => {
      control.disabled = wasDisabled;
      control.removeAttribute("aria-disabled");
      control.classList.remove("is-pending");
      control.removeAttribute("aria-busy");
    });
    this.disabledControls = [];
    this.form.removeAttribute("data-submit-pending");
    this.form.removeAttribute("aria-busy");
    if (this.status) this.status.textContent = "";
    this.state = "idle";
  }
}

class RecipeValidationController {
  constructor(form, summary, errorList) {
    this.form = form;
    this.summary = summary;
    this.errorList = errorList;
  }

  removeErrors() {
    this.form.querySelectorAll("[data-client-error]").forEach((element) => element.remove());
    this.form.querySelectorAll('[aria-invalid="true"]').forEach((element) => {
      if (!element.hasAttribute("data-server-invalid")) {
        element.removeAttribute("aria-invalid");
        element.removeAttribute("aria-describedby");
        element.classList.remove("is-invalid");
      }
    });
  }

  addError(field, message) {
    if (!field?.id) return null;
    const error = document.createElement("div");
    error.className = "invalid-feedback d-block";
    error.id = `${field.id}-client-error`;
    error.dataset.clientError = "";
    error.textContent = message;
    field.setAttribute("aria-invalid", "true");
    field.setAttribute("aria-describedby", error.id);
    field.classList.add("is-invalid");
    (field.closest(".input-group") || field).insertAdjacentElement("afterend", error);
    return { field, message };
  }

  show(errors) {
    if (!this.summary || !this.errorList) return;
    this.errorList.replaceChildren();
    errors.forEach(({ field, message }) => {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = `#${field.id}`;
      link.textContent = message;
      link.addEventListener("click", (event) => {
        event.preventDefault();
        field.focus({ preventScroll: true });
        field.scrollIntoView({ block: "center", behavior: prefersReducedMotion() ? "auto" : "smooth" });
      });
      item.append(link);
      this.errorList.append(item);
    });
    this.summary.hidden = errors.length === 0;
    if (errors.length) {
      this.summary.focus({ preventScroll: true });
      window.setTimeout(() => {
        errors[0].field.focus({ preventScroll: true });
        errors[0].field.scrollIntoView({ block: "center", behavior: prefersReducedMotion() ? "auto" : "smooth" });
      }, 0);
    }
  }

  validate() {
    this.removeErrors();
    const errors = [];
    const title = this.form.querySelector('input[name="title"]');
    if (!(title instanceof HTMLInputElement) || !title.value.trim()) {
      const error = this.addError(title, "Enter a recipe name.");
      if (error) errors.push(error);
    }
    const category = this.form.querySelector('select[name="category"]');
    if (!(category instanceof HTMLSelectElement) || !category.value) {
      const error = this.addError(category, "Choose a recipe category.");
      if (error) errors.push(error);
    }
    const finalWeight = this.form.querySelector('input[name="final_weight_g"]');
    const weight = Number.parseFloat(finalWeight?.value || "");
    if (!(finalWeight instanceof HTMLInputElement) || !Number.isFinite(weight) || weight <= 0) {
      const error = this.addError(finalWeight, "Enter a final cooked weight greater than 0 g.");
      if (error) errors.push(error);
    }

    let ingredientCount = 0;
    const rows = Array.from(this.form.querySelectorAll("[data-ingredient-row]"))
      .filter((row) => !row.hidden && Boolean(row.querySelector("[name]:not(:disabled)")));
    rows.forEach((row, index) => {
      const choice = row.querySelector("[data-food-choice]");
      const mass = row.querySelector('input[name="masses_g"]');
      const hasFood = ingredientRowHasFood(row);
      const massValue = Number.parseFloat(mass?.value || "");
      const hasMass = mass instanceof HTMLInputElement && Boolean(mass.value.trim());
      const hasIngredientData = hasFood || hasMass;
      if (hasIngredientData) ingredientCount += 1;
      if (hasIngredientData && !hasFood) {
        const error = this.addError(choice, `Choose a food for ingredient ${index + 1}.`);
        if (error) errors.push(error);
      }
      if (hasIngredientData && (!Number.isFinite(massValue) || massValue <= 0)) {
        const error = this.addError(mass, `Enter grams greater than 0 for ingredient ${index + 1}.`);
        if (error) errors.push(error);
      }
    });

    if (ingredientCount === 0) {
      const firstChoice = rows[0]?.querySelector("[data-food-choice]");
      const heading = this.form.querySelector("#ingredients-heading");
      const target = firstChoice || heading;
      if (target instanceof HTMLElement) {
        if (!target.id) target.id = "ingredients-heading";
        if (target === heading) target.tabIndex = -1;
        const error = this.addError(target, "Add at least one ingredient with a food and grams.");
        if (error) errors.push(error);
      }
    }
    this.show(errors);
    return errors.length === 0;
  }
}

function setupDraftForm(form) {
  const status = form.querySelector("[data-draft-change-status]");
  const editorPage = form.closest("[data-recipe-editor-page]");
  const editorSaveStatus = editorPage?.querySelector("[data-editor-save-status]");
  const cleanStatus = editorPage?.getAttribute("data-editor-mode") === "create"
    ? "Not saved yet"
    : "No unsaved changes";
  const summary = form.querySelector("[data-form-error-summary]");
  const errorList = form.querySelector("[data-form-error-list]");
  const confirmTrigger = form.querySelector("[data-confirm-draft]");
  const confirmDialog = form.querySelector("[data-confirm-draft-dialog]");
  const confirmCancel = form.querySelector("[data-confirm-draft-cancel]");
  const confirmSubmit = form.querySelector("[data-confirm-draft-submit]");
  let initialValues = "";
  let submitting = false;
  let dialogTrigger = null;
  const validation = new RecipeValidationController(form, summary, errorList);
  const editorController = recipeEditorControllers.get(form);
  const pending = new PendingSubmissionController(form, { confirmTrigger, editorController });
  if (editorController) {
    editorController.validation = validation;
    editorController.pending = pending;
  }

  const serialize = () => JSON.stringify(Array.from(new FormData(form).entries()));
  const activeRows = () => Array.from(form.querySelectorAll("[data-ingredient-row]"));

  const setDirtyState = () => {
    const dirty = serialize() !== initialValues;
    const message = dirty ? "Unsaved changes" : cleanStatus;
    form.toggleAttribute("data-draft-dirty", dirty);
    if (status) {
      status.textContent = message;
    }
    if (editorSaveStatus) {
      editorSaveStatus.textContent = message;
      editorSaveStatus.setAttribute("data-state", dirty ? "dirty" : "clean");
    }
    return dirty;
  };

  const removeClientErrors = () => {
    form.querySelectorAll("[data-client-error]").forEach((element) => element.remove());
    form.querySelectorAll('[aria-invalid="true"]').forEach((element) => {
      if (element.hasAttribute("data-server-invalid")) {
        return;
      }
      element.removeAttribute("aria-invalid");
      element.removeAttribute("aria-describedby");
      element.classList.remove("is-invalid");
    });
  };

  const addFieldError = (field, message) => {
    if (!field.id) {
      return null;
    }
    const id = `${field.id}-client-error`;
    const error = document.createElement("div");
    error.className = "invalid-feedback d-block";
    error.id = id;
    error.setAttribute("data-client-error", "");
    error.textContent = message;
    field.setAttribute("aria-invalid", "true");
    field.setAttribute("aria-describedby", id);
    field.classList.add("is-invalid");
    const fieldGroup = field.closest(".input-group");
    (fieldGroup || field).insertAdjacentElement("afterend", error);
    return { field, message };
  };

  const showErrors = (errors) => {
    if (!summary || !errorList) {
      return;
    }
    errorList.replaceChildren();
    errors.forEach(({ field, message }) => {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = `#${field.id}`;
      link.textContent = message;
      link.addEventListener("click", (event) => {
        event.preventDefault();
        field.focus({ preventScroll: true });
        field.scrollIntoView({ block: "center", behavior: prefersReducedMotion() ? "auto" : "smooth" });
      });
      item.append(link);
      errorList.append(item);
    });
    summary.hidden = errors.length === 0;
    if (errors.length) {
      const first = errors[0].field;
      summary.focus({ preventScroll: true });
      window.setTimeout(() => {
        first.focus({ preventScroll: true });
        first.scrollIntoView({ block: "center", behavior: prefersReducedMotion() ? "auto" : "smooth" });
      }, 0);
    }
  };

  const validate = () => validation.validate();

  const number = (value) => Number.parseFloat(value || "0") || 0;
  const buildConfirmationSummary = () => {
    if (!confirmDialog) {
      return;
    }
    const summary = confirmDialog.querySelector("[data-confirmation-summary]");
    const weight = number(form.querySelector('input[name="final_weight_g"]')?.value);
    const totals = { kcal: 0, protein: 0, fat: 0, carbs: 0, fiber: 0 };
    const rows = activeRows().filter((row) => {
      return ingredientRowHasFood(row);
    });
    rows.forEach((row) => {
      const scale = number(row.querySelector('input[name="masses_g"]')?.value) / 100;
      totals.kcal += number(ingredientRowNutrient(row, "kcal")) * scale;
      totals.protein += number(ingredientRowNutrient(row, "protein")) * scale;
      totals.fat += number(ingredientRowNutrient(row, "fat")) * scale;
      totals.carbs += number(ingredientRowNutrient(row, "carbs")) * scale;
      totals.fiber += number(ingredientRowNutrient(row, "fiber")) * scale;
    });
    const values = [
      ["Ingredients", String(rows.length)],
      ["Final weight", `${weight} g`],
      ["Estimated nutrition", `${totals.kcal.toFixed(0)} kcal · P ${totals.protein.toFixed(1)} g · F ${totals.fat.toFixed(1)} g · C ${totals.carbs.toFixed(1)} g · Fibre ${totals.fiber.toFixed(1)} g`],
    ];
    summary?.replaceChildren(...values.flatMap(([term, detail]) => {
      const dt = document.createElement("dt");
      const dd = document.createElement("dd");
      dt.textContent = term;
      dd.textContent = detail;
      return [dt, dd];
    }));
  };

  const closeDialog = () => {
    if (confirmDialog?.open) {
      confirmDialog.close();
    }
  };

  confirmTrigger?.addEventListener("click", () => {
    if (!validate() || !(confirmDialog instanceof HTMLDialogElement)) {
      return;
    }
    dialogTrigger = confirmTrigger;
    buildConfirmationSummary();
    confirmDialog.showModal();
    confirmDialog.focus({ preventScroll: true });
  });
  confirmCancel?.addEventListener("click", closeDialog);
  confirmDialog?.addEventListener("click", (event) => {
    if (event.target === confirmDialog) {
      closeDialog();
    }
  });
  confirmDialog?.addEventListener("close", () => {
    dialogTrigger?.focus({ preventScroll: true });
  });

  form.addEventListener("input", setDirtyState);
  form.addEventListener("change", setDirtyState);
  form.addEventListener("draftchange", setDirtyState);
  form.addEventListener("submit", (event) => {
    if (pending.state === "submitting") {
      event.preventDefault();
      return;
    }
    editorController?.selector.settleForSubmit();
    if (!validate()) {
      event.preventDefault();
      return;
    }
    submitting = true;
    dialogTrigger = null;
    closeDialog();
    if (!pending.begin(event)) {
      submitting = false;
      return;
    }
    window.queueMicrotask(() => {
      if (event.defaultPrevented) {
        pending.reset();
        submitting = false;
      }
    });
    window.setTimeout(() => {
      if (event.defaultPrevented && pending.state === "submitting") {
        pending.reset();
        submitting = false;
      }
    }, 0);
  });
  window.addEventListener("beforeunload", (event) => {
    if (!submitting && setDirtyState()) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  document.querySelectorAll(".version-nav a, [data-draft-leave]").forEach((link) => {
    link.addEventListener("click", (event) => {
      if (!submitting && setDirtyState() && !window.confirm("You have unsaved changes. Leave the editor?")) {
        event.preventDefault();
      }
    });
  });

  initialValues = serialize();
  if (summary && !summary.hidden) {
    const firstError = summary.querySelector("a");
    window.setTimeout(() => firstError?.click(), 0);
  } else {
    setDirtyState();
  }
}

function setupSubmitFeedback(form) {
  if (form.matches("[data-draft-form]")) {
    return;
  }
  form.addEventListener("submit", (event) => {
    if (event.defaultPrevented) {
      return;
    }
    const submitter = event.submitter;
    form.setAttribute("data-submit-pending", "true");
    form.setAttribute("aria-busy", "true");

    if (submitter instanceof HTMLButtonElement) {
      submitter.classList.add("is-pending");
      submitter.setAttribute("aria-busy", "true");
    }

    const status = form.querySelector("[data-submit-status]");
    if (status) {
      status.textContent = "Submitting...";
    }
  });
}

function setupUiDialog(dialog) {
  if (!(dialog instanceof HTMLDialogElement) || !dialog.id) {
    return;
  }
  const triggers = document.querySelectorAll(`[data-ui-dialog-open="${dialog.id}"]`);
  const closeButtons = dialog.querySelectorAll("[data-ui-dialog-close]");
  const form = dialog.querySelector("[data-ui-dialog-form]");
  let returnFocus = null;
  let initialState = form instanceof HTMLFormElement ? new FormData(form) : null;
  let submitting = false;

  const serialized = () => {
    if (!(form instanceof HTMLFormElement)) return "";
    return JSON.stringify([...new FormData(form).entries()]);
  };
  let initialSerialized = serialized();
  const isDirty = () => form instanceof HTMLFormElement && serialized() !== initialSerialized;
  const open = (trigger = null) => {
    if (dialog.open) return;
    returnFocus = trigger instanceof HTMLElement ? trigger : document.activeElement;
    initialState = form instanceof HTMLFormElement ? new FormData(form) : null;
    initialSerialized = serialized();
    dialog.showModal();
    document.body.classList.add("has-open-dialog");
    window.setTimeout(() => {
      const firstField = dialog.querySelector("input:not([type='hidden']), select, textarea, button");
      firstField?.focus({ preventScroll: true });
    }, 0);
  };
  const close = ({ force = false } = {}) => {
    if (!dialog.open) return;
    if (!force && isDirty() && !window.confirm("Discard your unsaved changes?")) return;
    dialog.close();
  };

  triggers.forEach((trigger) => trigger.addEventListener("click", () => open(trigger)));
  closeButtons.forEach((button) => button.addEventListener("click", () => close()));
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) close();
  });
  dialog.addEventListener("cancel", (event) => {
    if (isDirty()) {
      event.preventDefault();
      close();
    }
  });
  dialog.addEventListener("close", () => {
    document.body.classList.toggle("has-open-dialog", Boolean(document.querySelector("dialog[open]")));
    if (!submitting && form instanceof HTMLFormElement && initialState) {
      // Closing a creation flow is a true cancel: reopen with the same clean defaults.
      form.reset();
    }
    returnFocus?.focus?.({ preventScroll: true });
  });
  form?.addEventListener("submit", () => {
    submitting = true;
  });

}

function keepFocusedEditorControlClearOfDock() {
  if (!document.body.classList.contains("is-keyboard-open")) return;
  const active = document.activeElement;
  const form = active instanceof HTMLElement ? active.closest("[data-draft-form]") : null;
  const dock = form?.querySelector(".recipe-editor-ledger-dock");
  if (!(dock instanceof HTMLElement) || getComputedStyle(dock).position !== "fixed") return;

  const activeBounds = active.getBoundingClientRect();
  const dockBounds = dock.getBoundingClientRect();
  const overlap = activeBounds.bottom + 12 - dockBounds.top;
  if (overlap > 0) {
    window.scrollBy({ top: overlap, left: 0, behavior: "auto" });
  }
}

function setupVisualViewport() {
  const viewport = window.visualViewport;
  if (!viewport) return;
  const update = () => {
    const keyboardInset = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop);
    document.documentElement.style.setProperty("--keyboard-inset", `${keyboardInset}px`);
    document.body.classList.toggle("is-keyboard-open", keyboardInset > 120 || viewport.height < 520);
    window.requestAnimationFrame(keepFocusedEditorControlClearOfDock);
  };
  viewport.addEventListener("resize", update);
  viewport.addEventListener("scroll", update);
  update();
}

function resetReviewSubmitFeedback(form, submitter) {
  form?.removeAttribute("data-submit-pending");
  form?.removeAttribute("aria-busy");
  if (submitter instanceof HTMLButtonElement) {
    submitter.classList.remove("is-pending");
    submitter.removeAttribute("aria-busy");
  }
}

function showReviewUpdateError(card, message) {
  let notice = card.querySelector("[data-review-update-error]");
  if (!notice) {
    notice = document.createElement("div");
    notice.className = "notice-banner error";
    notice.setAttribute("role", "alert");
    notice.setAttribute("data-review-update-error", "");
    card.append(notice);
  }
  notice.textContent = message;
}

async function updateFoodReviewCard(element, event) {
  event.preventDefault();
  const card = element.closest("[data-review-proposal]");
  if (!card?.id) return;
  const cardTop = card.getBoundingClientRect().top;
  const form = element instanceof HTMLFormElement ? element : null;
  const submitter = event.submitter;
  const url = form?.action || element.href;

  try {
    const response = await fetch(url, {
      method: form ? "POST" : "GET",
      body: form ? new FormData(form, submitter) : undefined,
      credentials: "same-origin",
      headers: {
        Accept: "text/html",
        ...(form ? { "X-CSRF-Token": csrfToken() } : {}),
      },
    });
    if (!response.ok) {
      throw new Error("The review action could not be completed.");
    }
    const responseDocument = new DOMParser().parseFromString(
      await response.text(),
      "text/html",
    );
    const replacement = responseDocument.getElementById(card.id);
    if (!replacement) {
      throw new Error("The updated proposal could not be loaded.");
    }

    const liveReplacement = document.importNode(replacement, true);
    card.replaceWith(liveReplacement);
    liveReplacement.querySelectorAll('form[method="post"]').forEach(setupSubmitFeedback);
    setupFoodReviewPositionReturn(liveReplacement);

    const positionDifference = liveReplacement.getBoundingClientRect().top - cardTop;
    if (Math.abs(positionDifference) > 1) {
      window.scrollTo(window.scrollX, window.scrollY + positionDifference);
    }
    const responseUrl = new URL(response.url);
    window.history.replaceState(
      {},
      "",
      `${responseUrl.pathname}${responseUrl.search}#${liveReplacement.id}`,
    );
  } catch (error) {
    resetReviewSubmitFeedback(form, submitter);
    showReviewUpdateError(card, error.message || "The review action could not be completed.");
  }
}

function setupFoodReviewPositionReturn(root = document) {
  root.querySelectorAll("[data-preserve-review-position]").forEach((element) => {
    if (element.dataset.reviewPositionReady === "true") return;
    element.dataset.reviewPositionReady = "true";
    const eventName = element instanceof HTMLFormElement ? "submit" : "click";
    element.addEventListener(eventName, (event) => updateFoodReviewCard(element, event));
  });
}

document.addEventListener("DOMContentLoaded", () => {
  document
    .querySelectorAll("[data-draft-form] [data-ingredient-editor]")
    .forEach(setupIngredientEditor);
  document.querySelectorAll("[data-rich-instructions]").forEach(setupRichInstructionsEditor);
  document.querySelectorAll("[data-table-filter]").forEach(setupTableFilter);
  document.querySelectorAll("[data-catalog]").forEach(setupCatalogTable);
  document.querySelectorAll("[data-macro-value][data-macro-scale]").forEach(setupMacroBars);
  document.querySelectorAll("[data-recipe-totals-dialog]").forEach(setupRecipeTotalsDialog);
  document.querySelectorAll("[data-draft-form]").forEach(setupDraftForm);
  document.querySelectorAll("[data-draft-form]").forEach(setupDraftLiveMetrics);
  document.querySelectorAll("[data-ui-dialog]").forEach(setupUiDialog);
  document.querySelectorAll('form[method="post"]').forEach(setupSubmitFeedback);
  setupFoodReviewPositionReturn();
  setupVisualViewport();
});

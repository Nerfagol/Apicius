(() => {
  "use strict";

  const ROOT_SELECTOR = "[data-recipe-catalogue]";
  const ITEM_SELECTOR = "[data-recipe-family-item][data-filter-row]";
  const controllers = new WeakMap();

  function normalize(value) {
    return String(value || "")
      .normalize("NFKD")
      .replace(/\p{Diacritic}/gu, "")
      .toLocaleLowerCase()
      .replace(/\s+/g, " ")
      .trim();
  }

  function parseStringArray(value) {
    try {
      const parsed = JSON.parse(value || "[]");
      return Array.isArray(parsed) ? parsed.map(String) : [];
    } catch (_error) {
      return [];
    }
  }

  function csrfToken(form) {
    return (
      document.querySelector('meta[name="csrf-token"]')?.content ||
      form?.querySelector('input[name="csrf_token"]')?.value ||
      ""
    );
  }

  function prefersReducedMotion() {
    return window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
  }

  function setBodyDialogState() {
    document.body.classList.toggle(
      "has-open-dialog",
      Boolean(document.querySelector("dialog[open]")),
    );
  }

  function isVisibleFocusTarget(element) {
    return Boolean(
      element instanceof HTMLElement &&
        element.isConnected &&
        !element.matches(":disabled") &&
        !element.closest('[hidden], [aria-hidden="true"]') &&
        element.getClientRects().length,
    );
  }

  function restoreCatalogueFocus(root, preferredTarget) {
    const search = root.querySelector("[data-catalog-search]");
    const activeFilters = Array.from(
      root.querySelectorAll(
        '[data-category-filters] [aria-pressed="true"], ' +
          '[data-planning-filters] [aria-pressed="true"], ' +
          '[data-tag-filters] [aria-pressed="true"]',
      ),
    );
    const contextualFilters = activeFilters.filter((filter) =>
      Boolean(
        filter.getAttribute("data-category-value") ||
          filter.getAttribute("data-planning-filter-value") ||
          filter.getAttribute("data-tag-filter-value"),
      ),
    );
    const filterToggle = root.querySelector("[data-catalog-filter-toggle]");
    const hasContextualFilter = contextualFilters.length > 0;
    const fallback = [
      normalize(search?.value) ? search : null,
      ...contextualFilters,
      ...(hasContextualFilter ? [filterToggle, search] : [search, filterToggle]),
      ...activeFilters,
      root.querySelector("[data-catalog-sort-select]"),
    ].find(isVisibleFocusTarget);
    const target = isVisibleFocusTarget(preferredTarget) ? preferredTarget : fallback;
    if (target) {
      requestAnimationFrame(() => {
        if (isVisibleFocusTarget(target)) target.focus({ preventScroll: true });
      });
    }
  }

  function actionFocusOwner(trigger) {
    if (!(trigger instanceof HTMLElement)) return null;
    const toggle = trigger
      .closest(".dropdown")
      ?.querySelector("[data-recipe-actions-toggle]");
    return toggle instanceof HTMLElement ? toggle : trigger;
  }

  function setPressed(buttons, activeButton) {
    buttons.forEach((button) => {
      button.setAttribute("aria-pressed", String(button === activeButton));
    });
  }

  class CatalogueListController {
    constructor(root) {
      this.root = root;
      this.list = root.querySelector("[data-recipe-family-list]");
      this.items = this.list
        ? Array.from(this.list.querySelectorAll(`:scope > ${ITEM_SELECTOR}`))
        : [];
      this.emptyState = this.list?.querySelector(":scope > [data-filter-empty]") || null;
      this.search = root.querySelector("[data-catalog-search]");
      this.status = root.querySelector("[data-catalog-status]");
      this.categoryButtons = Array.from(
        root.querySelectorAll("[data-category-filters] [data-category-value]"),
      );
      this.planningButtons = Array.from(
        root.querySelectorAll("[data-planning-filters] [data-planning-filter-value]"),
      );
      this.tagButtons = Array.from(
        root.querySelectorAll("[data-tag-filters] [data-tag-filter-value]"),
      );
      this.sortSelect = root.querySelector("[data-catalog-sort-select]");
      this.directionButton = root.querySelector("[data-catalog-sort-direction]");
      this.filterToggle = root.querySelector("[data-catalog-filter-toggle]");
      this.filterPanel = root.querySelector("[data-catalog-filter-panel]");
      this.filterCloseButtons = Array.from(
        root.querySelectorAll("[data-catalog-filter-close]"),
      );
      this.filterClearButton = root.querySelector("[data-catalog-filter-clear]");
      this.filterCount = root.querySelector("[data-catalog-filter-count]");
      this.filtersExpanded = Boolean(
        this.filterToggle?.getAttribute("aria-expanded") === "true" &&
          this.filterPanel &&
          this.filterPanel instanceof HTMLDialogElement &&
          this.filterPanel.open,
      );
      this.originalPositions = new Map(this.items.map((item, index) => [item, index]));
      this.searchableText = new Map(
        this.items.map((item) => [item, this.readSearchableText(item)]),
      );
      this.category = "";
      this.planningLabel = "";
      this.tag = "";
      this.sortKey =
        root.getAttribute("data-sort-default") ||
        this.list?.getAttribute("data-sort-default") ||
        "updated";
      this.sortDirection =
        root.getAttribute("data-sort-direction-default") ||
        this.list?.getAttribute("data-sort-direction-default") ||
        "desc";
    }

    connect() {
      this.search?.addEventListener("input", () => this.update());
      this.categoryButtons.forEach((button) => {
        button.addEventListener("click", () => {
          this.category = normalize(button.getAttribute("data-category-value"));
          setPressed(this.categoryButtons, button);
          this.update();
          this.revealFilter(button);
        });
      });
      this.planningButtons.forEach((button) => this.bindPlanningFilter(button));
      this.tagButtons.forEach((button) => this.bindTagFilter(button));
      this.sortSelect?.addEventListener("change", () => {
        const option = this.sortSelect.selectedOptions[0];
        this.sortKey = option?.getAttribute("data-sort-key") || this.sortSelect.value || "updated";
        this.sortDirection =
          option?.getAttribute("data-sort-direction") ||
          (this.sortKey === "updated" ? "desc" : "asc");
        this.update();
      });
      this.directionButton?.addEventListener("click", () => {
        this.sortDirection = this.sortDirection === "asc" ? "desc" : "asc";
        this.update();
      });
      this.filterToggle?.addEventListener("click", () => {
        this.setFiltersExpanded(!this.filtersExpanded);
      });
      this.filterCloseButtons.forEach((button) => {
        button.addEventListener("click", () =>
          this.setFiltersExpanded(false, { restoreFocus: true }),
        );
      });
      this.filterClearButton?.addEventListener("click", () => this.clearFilters());
      if (this.filterPanel instanceof HTMLDialogElement) {
        this.filterPanel.addEventListener("cancel", (event) => {
          event.preventDefault();
          this.setFiltersExpanded(false, { restoreFocus: true });
        });
        this.filterPanel.addEventListener("click", (event) => {
          if (event.target === this.filterPanel) {
            this.setFiltersExpanded(false, { restoreFocus: true });
          }
        });
        this.filterPanel.addEventListener("close", () => {
          this.filtersExpanded = false;
          document.body.classList.remove("has-open-dialog");
          this.updateFilterToggle();
        });
      }
      this.root.addEventListener("keydown", (event) => {
        if (event.key !== "Escape" || !this.filtersExpanded) return;
        if (
          event.target !== this.filterToggle &&
          !this.filterPanel?.contains(event.target)
        ) {
          return;
        }
        event.preventDefault();
        event.stopPropagation();
        this.setFiltersExpanded(false, { restoreFocus: true });
      });
      this.root.addEventListener("catalogrowchange", (event) => {
        const item = event.detail?.row;
        if (!(item instanceof HTMLElement) || !this.items.includes(item)) return;
        item.setAttribute("data-search-text", item.textContent || "");
        this.searchableText.set(item, this.readSearchableText(item));
        this.update();
      });
      this.root.addEventListener("catalogorganizationchange", (event) => {
        this.addTagFilters(event.detail?.tags);
      });
      this.update();
    }

    setFiltersExpanded(expanded, { restoreFocus = false } = {}) {
      if (!this.filterToggle || !this.filterPanel) return;
      this.filtersExpanded = Boolean(expanded);
      if (this.filterPanel instanceof HTMLDialogElement) {
        if (this.filtersExpanded && !this.filterPanel.open) {
          this.filterPanel.showModal();
          document.body.classList.add("has-open-dialog");
          window.setTimeout(() => {
            this.filterPanel?.querySelector("[data-category-value]")?.focus({
              preventScroll: true,
            });
          }, 0);
        } else if (!this.filtersExpanded && this.filterPanel.open) {
          this.filterPanel.close();
        }
      } else {
        this.filterPanel.hidden = !this.filtersExpanded;
      }
      this.filterToggle.setAttribute("aria-expanded", String(this.filtersExpanded));
      this.updateFilterToggle();
      if (restoreFocus) this.filterToggle.focus({ preventScroll: true });
    }

    clearFilters() {
      this.category = "";
      this.planningLabel = "";
      this.tag = "";
      const selectAll = (buttons, attribute) => {
        const allButton = buttons.find(
          (button) => !normalize(button.getAttribute(attribute)),
        );
        if (allButton) setPressed(buttons, allButton);
        return allButton;
      };
      const categoryAll = selectAll(this.categoryButtons, "data-category-value");
      selectAll(this.planningButtons, "data-planning-filter-value");
      selectAll(this.tagButtons, "data-tag-filter-value");
      this.update();
      categoryAll?.focus({ preventScroll: true });
    }

    updateFilterToggle() {
      if (!this.filterToggle) return;
      const activeCount = [this.category, this.planningLabel, this.tag].filter(Boolean)
        .length;
      const action = this.filtersExpanded ? "Hide" : "Show";
      const activeDescription = activeCount
        ? `; ${activeCount} active ${activeCount === 1 ? "filter" : "filters"}`
        : "";
      this.filterToggle.setAttribute(
        "aria-label",
        `${action} recipe filters${activeDescription}`,
      );
      if (this.filterCount) {
        this.filterCount.textContent = String(activeCount);
        this.filterCount.hidden = activeCount === 0;
      }
    }

    readSearchableText(item) {
      return normalize(item.getAttribute("data-search-text") || item.textContent || "");
    }

    tokenSet(item, attribute) {
      return new Set(
        String(item.getAttribute(attribute) || "")
          .split("|||")
          .map(normalize)
          .filter(Boolean),
      );
    }

    sortValue(item) {
      return item.getAttribute(`data-sort-${this.sortKey}`) || "";
    }

    compare(left, right) {
      const leftValue = this.sortValue(left);
      const rightValue = this.sortValue(right);
      const leftNumber = Number(leftValue);
      const rightNumber = Number(rightValue);
      let comparison;
      if (
        leftValue !== "" &&
        rightValue !== "" &&
        Number.isFinite(leftNumber) &&
        Number.isFinite(rightNumber)
      ) {
        comparison = leftNumber - rightNumber;
      } else {
        comparison = leftValue.localeCompare(rightValue, undefined, {
          numeric: true,
          sensitivity: "base",
        });
      }
      if (comparison === 0) {
        comparison =
          (this.originalPositions.get(left) ?? 0) -
          (this.originalPositions.get(right) ?? 0);
      }
      return this.sortDirection === "desc" ? -comparison : comparison;
    }

    updateDirectionButton() {
      if (!this.directionButton) return;
      const ascending = this.sortDirection === "asc";
      this.directionButton.setAttribute("data-sort-direction", this.sortDirection);
      this.directionButton.setAttribute(
        "aria-label",
        ascending
          ? "Sorted ascending; reverse direction"
          : "Sorted descending; reverse direction",
      );
      this.directionButton.setAttribute("title", ascending ? "Ascending" : "Descending");
      const label = this.directionButton.querySelector("[data-sort-direction-label]");
      const icon = this.directionButton.querySelector("[data-sort-direction-icon]");
      if (label) label.textContent = ascending ? "Ascending" : "Descending";
      if (icon) icon.textContent = ascending ? "\u2191" : "\u2193";
      if (!label && !icon) this.directionButton.textContent = ascending ? "\u2191" : "\u2193";
    }

    syncSortSelect() {
      if (!this.sortSelect) return;
      const matching = Array.from(this.sortSelect.options).find((option) => {
        const optionKey = option.getAttribute("data-sort-key") || option.value;
        const optionDirection = option.getAttribute("data-sort-direction");
        return (
          optionKey === this.sortKey &&
          (!optionDirection || optionDirection === this.sortDirection)
        );
      });
      if (matching) this.sortSelect.value = matching.value;
    }

    update() {
      if (!this.list) {
        if (this.status) this.status.textContent = "0 of 0 items";
        return;
      }
      const query = normalize(this.search?.value);
      let visibleCount = 0;
      this.items.sort((left, right) => this.compare(left, right));
      this.items.forEach((item) => {
        this.list.append(item);
        const visible = Boolean(
          (!query || this.searchableText.get(item)?.includes(query)) &&
          (!this.category || normalize(item.getAttribute("data-category")) === this.category) &&
          (!this.planningLabel ||
            this.tokenSet(item, "data-planning-labels").has(this.planningLabel)) &&
          (!this.tag || this.tokenSet(item, "data-tags").has(this.tag)),
        );
        item.hidden = !visible;
        item.setAttribute("aria-hidden", String(!visible));
        if (visible) visibleCount += 1;
      });
      if (this.emptyState) {
        this.emptyState.hidden = this.items.length === 0 || visibleCount > 0;
        this.list.append(this.emptyState);
      }
      this.syncSortSelect();
      this.updateDirectionButton();
      this.updateFilterToggle();
      if (this.status) {
        this.status.textContent = `${visibleCount} of ${this.items.length} ${
          this.items.length === 1 ? "item" : "items"
        }`;
      }
    }

    revealFilter(button) {
      button.scrollIntoView({
        behavior: prefersReducedMotion() ? "auto" : "smooth",
        block: "nearest",
        inline: "center",
      });
    }

    bindPlanningFilter(button) {
      button.addEventListener("click", () => {
        this.planningLabel = normalize(button.getAttribute("data-planning-filter-value"));
        setPressed(this.planningButtons, button);
        this.update();
        this.revealFilter(button);
      });
    }

    bindTagFilter(button) {
      button.addEventListener("click", () => {
        this.tag = normalize(button.getAttribute("data-tag-filter-value"));
        setPressed(this.tagButtons, button);
        this.update();
        this.revealFilter(button);
      });
    }

    addTagFilters(tags) {
      if (!Array.isArray(tags)) return;
      const strip = this.root.querySelector("[data-tag-filters]");
      const group = this.root.querySelector("[data-tag-filter-group]");
      if (!strip) return;
      tags.map(String).forEach((tagName) => {
        const normalizedTag = normalize(tagName);
        if (
          !normalizedTag ||
          this.tagButtons.some(
            (button) =>
              normalize(button.getAttribute("data-tag-filter-value")) === normalizedTag,
          )
        ) {
          return;
        }
        const button = document.createElement("button");
        button.type = "button";
        button.className = "category-filter-chip btn btn-sm";
        button.setAttribute("data-tag-filter-value", normalizedTag);
        button.setAttribute("aria-pressed", "false");
        button.textContent = tagName;
        this.tagButtons.push(button);
        this.bindTagFilter(button);
        strip.append(button);
      });
      if (group && this.tagButtons.length > 1) group.hidden = false;
    }
  }

  class RecipeCategoryController {
    constructor(root, dialog) {
      this.root = root;
      this.dialog = dialog;
      this.form = dialog.querySelector("[data-recipe-category-form]");
      this.categoryInput = this.form?.querySelector('[name="category"]') || null;
      this.options = Array.from(
        dialog.querySelectorAll("[data-recipe-category-option], [role=\"option\"][data-category-value]"),
      );
      this.closeButtons = Array.from(
        dialog.querySelectorAll("[data-recipe-category-close]"),
      );
      this.recipeName = dialog.querySelector("[data-recipe-category-dialog-recipe]");
      this.status = dialog.querySelector("[data-recipe-category-status]");
      this.triggers = Array.from(root.querySelectorAll("[data-recipe-category-trigger]"));
      this.triggerData = new Map(
        this.triggers.map((trigger) => [
          trigger,
          {
            endpoint: trigger.getAttribute("data-category-action") || "",
            currentCategory: trigger.getAttribute("data-current-category") || "",
            title: trigger.getAttribute("data-recipe-title") || "",
          },
        ]),
      );
      this.activeTrigger = null;
      this.returnFocus = null;
      this.activeItem = null;
      this.endpoint = "";
      this.currentCategory = "";
      this.pending = false;
      this.disabledControls = [];
    }

    connect() {
      if (!(this.dialog instanceof HTMLDialogElement) || !(this.form instanceof HTMLFormElement)) {
        return;
      }
      this.triggers.forEach((trigger) => {
        trigger.addEventListener("click", () => this.open(trigger));
      });
      this.options.forEach((option) => {
        option.addEventListener("click", (event) => {
          event.preventDefault();
          this.choose(option);
        });
      });
      this.closeButtons.forEach((button) => {
        button.addEventListener("click", () => this.close());
      });
      this.dialog.addEventListener("keydown", (event) => this.handleKeydown(event));
      this.dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        this.close();
      });
      this.dialog.addEventListener("click", (event) => {
        if (event.target === this.dialog) this.close();
      });
      this.dialog.addEventListener("close", () => this.afterClose());
      this.form.addEventListener("submit", (event) => {
        event.preventDefault();
        const selected = this.options.find(
          (option) =>
            option.getAttribute("data-category-value") === this.categoryInput?.value,
        );
        if (selected) {
          const submitter = event.submitter instanceof HTMLElement
            ? event.submitter
            : selected;
          this.choose(selected, submitter);
        }
      });
    }

    open(trigger) {
      if (this.pending || this.dialog.open) return;
      const data = this.triggerData.get(trigger);
      if (!data || !data.endpoint) return;
      this.activeTrigger = trigger;
      this.returnFocus = actionFocusOwner(trigger);
      this.activeItem = trigger.closest(ITEM_SELECTOR);
      this.endpoint = data.endpoint;
      this.currentCategory = data.currentCategory;
      this.form.setAttribute("action", data.endpoint);
      if (this.categoryInput) this.categoryInput.value = data.currentCategory;
      if (this.recipeName) this.recipeName.textContent = data.title || "this recipe";
      this.clearStatus();
      this.syncOptions();
      this.dialog.showModal();
      document.body.classList.add("has-open-dialog");
      const selected = this.options.find(
        (option) => option.getAttribute("data-category-value") === this.currentCategory,
      );
      (selected || this.options[0])?.focus({ preventScroll: true });
    }

    syncOptions() {
      const selectedValue = this.categoryInput?.value || this.currentCategory;
      this.options.forEach((option) => {
        const selected =
          option.getAttribute("data-category-value") === selectedValue;
        option.setAttribute("aria-selected", String(selected));
        option.classList.toggle("is-selected", selected);
        option.tabIndex = selected ? 0 : -1;
      });
    }

    selectOption(option, { focus = false } = {}) {
      const selectedValue = option.getAttribute("data-category-value") || "";
      if (this.categoryInput) this.categoryInput.value = selectedValue;
      this.syncOptions();
      if (focus) option.focus({ preventScroll: true });
    }

    handleKeydown(event) {
      if (this.pending || !this.options.length) return;
      const currentIndex = Math.max(0, this.options.indexOf(document.activeElement));
      let nextIndex = null;
      if (event.key === "ArrowDown" || event.key === "ArrowRight") {
        nextIndex = (currentIndex + 1) % this.options.length;
      } else if (event.key === "ArrowUp" || event.key === "ArrowLeft") {
        nextIndex = (currentIndex - 1 + this.options.length) % this.options.length;
      } else if (event.key === "Home") {
        nextIndex = 0;
      } else if (event.key === "End") {
        nextIndex = this.options.length - 1;
      }
      if (nextIndex === null) return;
      event.preventDefault();
      this.selectOption(this.options[nextIndex], { focus: true });
    }

    close() {
      if (!this.pending && this.dialog.open) this.dialog.close();
    }

    afterClose() {
      const returnFocus = this.returnFocus;
      this.form.setAttribute("action", "");
      if (this.categoryInput) this.categoryInput.value = "";
      if (this.recipeName) this.recipeName.textContent = "";
      this.clearStatus();
      this.endpoint = "";
      this.activeItem = null;
      this.activeTrigger = null;
      this.returnFocus = null;
      setBodyDialogState();
      restoreCatalogueFocus(this.root, returnFocus);
    }

    clearStatus() {
      if (!this.status) return;
      this.status.textContent = "";
      this.status.classList.remove("is-error", "text-danger");
    }

    setPending(value, activeControl = null) {
      this.pending = value;
      this.dialog.setAttribute("aria-busy", String(value));
      this.form.setAttribute("aria-busy", String(value));
      if (value) {
        this.disabledControls = Array.from(
          this.dialog.querySelectorAll(
            'button, input[type="submit"], input[type="image"]',
          ),
        ).map((control) => ({
          control,
          wasDisabled: control.disabled,
          ariaDisabled: control.getAttribute("aria-disabled"),
          ariaBusy: control.getAttribute("aria-busy"),
          wasPending: control.classList.contains("is-pending"),
        }));
        this.disabledControls.forEach(({ control }) => {
          control.disabled = true;
          control.setAttribute("aria-disabled", "true");
        });
        if (activeControl instanceof HTMLElement) {
          activeControl.setAttribute("aria-busy", "true");
          activeControl.classList.add("is-pending");
        }
      } else {
        this.disabledControls.forEach(({
          control,
          wasDisabled,
          ariaDisabled,
          ariaBusy,
          wasPending,
        }) => {
          control.disabled = wasDisabled;
          control.classList.toggle("is-pending", wasPending);
          if (ariaDisabled === null) control.removeAttribute("aria-disabled");
          else control.setAttribute("aria-disabled", ariaDisabled);
          if (ariaBusy === null) control.removeAttribute("aria-busy");
          else control.setAttribute("aria-busy", ariaBusy);
        });
        this.disabledControls = [];
        this.dialog.removeAttribute("aria-busy");
        this.form.removeAttribute("aria-busy");
      }
    }

    async choose(option, activeControl = option) {
      const nextCategory = option.getAttribute("data-category-value") || "";
      if (this.pending || !this.endpoint || !this.activeItem) return;
      this.selectOption(option);
      if (nextCategory === this.currentCategory) {
        this.close();
        return;
      }
      const body = new FormData(this.form);
      this.setPending(true, activeControl);
      if (this.status) this.status.textContent = `Saving ${nextCategory}...`;
      try {
        const response = await fetch(this.endpoint, {
          method: "POST",
          body,
          headers: {
            "X-CSRF-Token": csrfToken(this.form),
            "X-Requested-With": "recipe-category-picker",
          },
        });
        if (!response.ok) throw new Error("Category update failed");
        this.applyCategory(nextCategory, option);
        this.currentCategory = nextCategory;
        if (this.status) this.status.textContent = `Saved as ${nextCategory}`;
        this.setPending(false);
        this.dialog.close();
      } catch (_error) {
        this.setPending(false);
        if (this.status) {
          this.status.textContent = "Could not save the category. Try again.";
          this.status.classList.add("is-error", "text-danger");
        }
      }
    }

    applyCategory(nextCategory, option) {
      this.activeItem.setAttribute("data-category", nextCategory);
      this.activeItem.setAttribute("data-sort-category", normalize(nextCategory));
      this.activeItem.querySelectorAll("[data-category-display]").forEach((display) => {
        display.textContent = nextCategory;
      });
      const iconId = option.getAttribute("data-category-icon") || "recipe-icon-other";
      this.activeItem.querySelectorAll("[data-category-icon-use]").forEach((iconUse) => {
        iconUse.setAttribute("href", `#${iconId}`);
      });
      this.activeItem.querySelectorAll("[data-recipe-category-trigger]").forEach((trigger) => {
        const title = trigger.getAttribute("data-recipe-title") || "this recipe";
        trigger.setAttribute("data-current-category", nextCategory);
        trigger.setAttribute(
          "aria-label",
          `Change category for ${title}; current category ${nextCategory}`,
        );
        const data = this.triggerData.get(trigger);
        if (data) data.currentCategory = nextCategory;
      });
      this.root.dispatchEvent(
        new CustomEvent("catalogrowchange", { detail: { row: this.activeItem } }),
      );
    }
  }

  class RecipeOrganizationController {
    constructor(root, dialog) {
      this.root = root;
      this.dialog = dialog;
      this.form = dialog.querySelector("[data-recipe-organization-form]");
      this.tagInput = dialog.querySelector("[data-recipe-organization-tags]");
      this.recipeName = dialog.querySelector(
        "[data-recipe-organization-name], [data-recipe-organization-dialog-recipe]",
      );
      this.status = dialog.querySelector("[data-recipe-organization-status]");
      this.closeButtons = Array.from(
        dialog.querySelectorAll("[data-recipe-organization-close]"),
      );
      this.triggers = Array.from(root.querySelectorAll("[data-recipe-organization-trigger]"));
      this.triggerData = new Map(
        this.triggers.map((trigger) => [
          trigger,
          {
            endpoint: trigger.getAttribute("data-organization-action") || "",
            title: trigger.getAttribute("data-recipe-title") || "",
            tags: parseStringArray(trigger.getAttribute("data-recipe-tags")),
            planningLabels: parseStringArray(trigger.getAttribute("data-planning-labels")),
          },
        ]),
      );
      this.activeTrigger = null;
      this.returnFocus = null;
      this.activeItem = null;
      this.endpoint = "";
      this.pending = false;
      this.disabledControls = [];
    }

    connect() {
      if (!(this.dialog instanceof HTMLDialogElement) || !(this.form instanceof HTMLFormElement)) {
        return;
      }
      this.triggers.forEach((trigger) => {
        trigger.addEventListener("click", () => this.open(trigger));
      });
      this.closeButtons.forEach((button) => {
        button.addEventListener("click", () => this.close());
      });
      this.dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        this.close();
      });
      this.dialog.addEventListener("click", (event) => {
        if (event.target === this.dialog) this.close();
      });
      this.dialog.addEventListener("close", () => this.afterClose());
      this.form.addEventListener("submit", (event) => this.submit(event));
      this.tagInput?.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" || event.isComposing) return;
        event.preventDefault();
        const value = this.tagInput.value.trimEnd();
        this.tagInput.value = value && !value.endsWith(",") ? `${value}, ` : value;
        this.tagInput.setSelectionRange(this.tagInput.value.length, this.tagInput.value.length);
      });
    }

    open(trigger) {
      if (this.pending || this.dialog.open) return;
      const data = this.triggerData.get(trigger);
      if (!data || !data.endpoint) return;
      this.activeTrigger = trigger;
      this.returnFocus = actionFocusOwner(trigger);
      this.activeItem = trigger.closest(ITEM_SELECTOR);
      this.endpoint = data.endpoint;
      this.form.setAttribute("action", data.endpoint);
      if (this.recipeName) this.recipeName.textContent = data.title;
      if (this.tagInput) this.tagInput.value = data.tags.join(", ");
      this.form.querySelectorAll('input[name="planning_labels"]').forEach((input) => {
        input.checked = data.planningLabels.includes(input.value);
      });
      this.clearStatus();
      this.dialog.showModal();
      document.body.classList.add("has-open-dialog");
      this.tagInput?.focus({ preventScroll: true });
    }

    close() {
      if (!this.pending && this.dialog.open) this.dialog.close();
    }

    afterClose() {
      const returnFocus = this.returnFocus;
      this.form.reset();
      this.form.setAttribute("action", "");
      if (this.recipeName) this.recipeName.textContent = "";
      this.clearStatus();
      this.endpoint = "";
      this.activeItem = null;
      this.activeTrigger = null;
      this.returnFocus = null;
      setBodyDialogState();
      restoreCatalogueFocus(this.root, returnFocus);
    }

    clearStatus() {
      if (!this.status) return;
      this.status.textContent = "";
      this.status.classList.remove("is-error", "text-danger");
    }

    setPending(value) {
      this.pending = value;
      this.dialog.setAttribute("aria-busy", String(value));
      this.form.setAttribute("aria-busy", String(value));
      if (value) {
        this.disabledControls = Array.from(
          this.dialog.querySelectorAll('button, input[type="submit"], input[type="image"]'),
        ).map((control) => ({ control, wasDisabled: control.disabled }));
        this.disabledControls.forEach(({ control }) => {
          control.disabled = true;
        });
      } else {
        this.disabledControls.forEach(({ control, wasDisabled }) => {
          control.disabled = wasDisabled;
        });
        this.disabledControls = [];
        this.dialog.removeAttribute("aria-busy");
        this.form.removeAttribute("aria-busy");
      }
    }

    renderOrganization(container, tags, planningLabels) {
      const fragment = document.createDocumentFragment();
      planningLabels.forEach((label) => {
        const chip = document.createElement("span");
        chip.className = "badge bg-azure-lt text-azure-lt-fg";
        chip.textContent = label;
        chip.setAttribute("aria-label", `Planning label: ${label}`);
        fragment.append(chip);
      });
      tags.forEach((tagName) => {
        const chip = document.createElement("span");
        chip.className = "badge bg-secondary-lt text-secondary-lt-fg";
        chip.textContent = tagName;
        chip.setAttribute("aria-label", `Tag: ${tagName}`);
        fragment.append(chip);
      });
      container.replaceChildren(fragment);
    }

    async submit(event) {
      event.preventDefault();
      if (this.pending || !this.endpoint || !this.activeItem) return;
      const formData = new FormData(this.form);
      this.setPending(true);
      if (this.status) {
        this.status.textContent = "Saving organisation...";
        this.status.classList.remove("is-error", "text-danger");
      }
      try {
        const response = await fetch(this.endpoint, {
          method: "POST",
          body: formData,
          headers: {
            "X-CSRF-Token": csrfToken(this.form),
            "X-Requested-With": "recipe-organization",
          },
        });
        let payload = {};
        try {
          payload = await response.json();
        } catch (_error) {
          payload = {};
        }
        if (!response.ok) {
          throw new Error(payload.detail || "Organisation update failed");
        }
        const tags = Array.isArray(payload.tags) ? payload.tags.map(String) : [];
        const planningLabels = Array.isArray(payload.planning_labels)
          ? payload.planning_labels.map(String)
          : [];
        this.activeItem
          .querySelectorAll("[data-recipe-organization-display]")
          .forEach((container) => this.renderOrganization(container, tags, planningLabels));
        this.activeItem
          .querySelectorAll("[data-recipe-organization-trigger]")
          .forEach((trigger) => {
            const data = this.triggerData.get(trigger);
            if (data) {
              data.tags = [...tags];
              data.planningLabels = [...planningLabels];
            }
            trigger.setAttribute("data-recipe-tags", JSON.stringify(tags));
            trigger.setAttribute("data-planning-labels", JSON.stringify(planningLabels));
          });
        this.activeItem.setAttribute(
          "data-tags",
          tags.map(normalize).filter(Boolean).join("|||"),
        );
        this.activeItem.setAttribute(
          "data-planning-labels",
          planningLabels.map(normalize).filter(Boolean).join("|||"),
        );
        this.root.dispatchEvent(
          new CustomEvent("catalogorganizationchange", { detail: { tags } }),
        );
        this.root.dispatchEvent(
          new CustomEvent("catalogrowchange", { detail: { row: this.activeItem } }),
        );
        if (this.status) this.status.textContent = "Organisation saved.";
        this.setPending(false);
        this.dialog.close();
      } catch (error) {
        this.setPending(false);
        if (this.status) {
          this.status.textContent =
            error instanceof Error ? error.message : "Could not save. Try again.";
          this.status.classList.add("is-error", "text-danger");
        }
      }
    }
  }

  class RecipeImageController {
    constructor(root, dialog) {
      this.root = root;
      this.dialog = dialog;
      this.uploadForm = dialog.querySelector("[data-recipe-image-upload-form]");
      this.generateForm = dialog.querySelector("[data-recipe-image-generate-form]");
      this.fileInput = dialog.querySelector("[data-recipe-image-file]");
      this.preview = dialog.querySelector("[data-recipe-image-preview]");
      this.placeholder = dialog.querySelector("[data-recipe-image-placeholder]");
      this.source = dialog.querySelector("[data-recipe-image-source]");
      this.recipeName = dialog.querySelector("[data-recipe-image-name]");
      this.status = dialog.querySelector("[data-recipe-image-status]");
      this.uploadLabel = dialog.querySelector("[data-recipe-image-upload-label]");
      this.generateLabel = dialog.querySelector("[data-recipe-image-generate-label]");
      this.generateButton = dialog.querySelector("[data-recipe-image-generate-submit]");
      this.closeButtons = Array.from(
        dialog.querySelectorAll("[data-recipe-image-close]"),
      );
      this.triggers = Array.from(root.querySelectorAll("[data-recipe-image-trigger]"));
      this.activeTrigger = null;
      this.returnFocus = null;
      this.pending = false;
      this.disabledControls = [];
      this.objectUrl = null;
    }

    connect() {
      if (
        !(this.dialog instanceof HTMLDialogElement) ||
        !(this.uploadForm instanceof HTMLFormElement) ||
        !(this.generateForm instanceof HTMLFormElement)
      ) {
        return;
      }
      this.triggers.forEach((trigger) => {
        trigger.addEventListener("click", () => this.open(trigger));
      });
      this.closeButtons.forEach((button) => {
        button.addEventListener("click", () => this.close());
      });
      this.fileInput?.addEventListener("change", () => this.previewSelectedFile());
      this.uploadForm.addEventListener("submit", (event) =>
        this.submit(event, "upload"),
      );
      this.generateForm.addEventListener("submit", (event) =>
        this.submit(event, "generate"),
      );
      this.dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        this.close();
      });
      this.dialog.addEventListener("click", (event) => {
        if (event.target === this.dialog) this.close();
      });
      this.dialog.addEventListener("close", () => this.afterClose());
    }

    open(trigger) {
      if (this.pending || this.dialog.open) return;
      const uploadAction = trigger.getAttribute("data-upload-action") || "";
      const generateAction = trigger.getAttribute("data-generate-action") || "";
      if (!uploadAction || !generateAction) return;
      const hasImage = trigger.getAttribute("data-has-image") === "true";
      const coverUrl = trigger.getAttribute("data-cover-url") || "";
      const source = trigger.getAttribute("data-cover-source") || "";
      const geminiAvailable =
        trigger.getAttribute("data-gemini-available") === "true";

      this.activeTrigger = trigger;
      this.returnFocus = actionFocusOwner(trigger);
      this.uploadForm.setAttribute("action", uploadAction);
      this.generateForm.setAttribute("action", generateAction);
      if (this.recipeName) {
        this.recipeName.textContent =
          trigger.getAttribute("data-recipe-title") || "this recipe";
      }
      if (this.uploadLabel) {
        this.uploadLabel.textContent = hasImage ? "Replace image" : "Upload image";
      }
      if (this.generateLabel) {
        this.generateLabel.textContent = hasImage
          ? "Rerun Gemini"
          : "Generate with Gemini";
      }
      if (this.generateButton instanceof HTMLButtonElement) {
        this.generateButton.disabled = !geminiAvailable;
        this.generateButton.setAttribute("aria-disabled", String(!geminiAvailable));
      }
      this.showPreview(coverUrl, source, hasImage);
      this.clearStatus();
      this.dialog.showModal();
      document.body.classList.add("has-open-dialog");
      this.fileInput?.focus({ preventScroll: true });
    }

    showPreview(url, source, hasImage) {
      if (this.preview instanceof HTMLImageElement) {
        if (hasImage && url) {
          this.preview.src = url;
          this.preview.alt = `Current image for ${this.recipeName?.textContent || "recipe"}`;
          this.preview.hidden = false;
        } else {
          this.preview.removeAttribute("src");
          this.preview.alt = "";
          this.preview.hidden = true;
        }
      }
      if (this.placeholder instanceof HTMLElement) {
        this.placeholder.hidden = hasImage && Boolean(url);
      }
      if (this.source instanceof HTMLElement) {
        this.source.textContent =
          source === "gemini" ? "AI-generated" : source === "upload" ? "Uploaded" : "";
        this.source.hidden = !this.source.textContent;
      }
    }

    previewSelectedFile() {
      const file = this.fileInput?.files?.[0];
      if (!file || !(this.preview instanceof HTMLImageElement)) return;
      this.revokeObjectUrl();
      this.objectUrl = URL.createObjectURL(file);
      this.preview.src = this.objectUrl;
      this.preview.alt = `Selected image for ${this.recipeName?.textContent || "recipe"}`;
      this.preview.hidden = false;
      if (this.placeholder instanceof HTMLElement) this.placeholder.hidden = true;
      if (this.source instanceof HTMLElement) {
        this.source.textContent = "Ready to upload";
        this.source.hidden = false;
      }
    }

    submit(event, kind) {
      if (this.pending) {
        event.preventDefault();
        return;
      }
      const form = event.currentTarget;
      if (!(form instanceof HTMLFormElement) || !form.getAttribute("action")) {
        event.preventDefault();
        return;
      }
      if (kind === "upload" && !this.fileInput?.files?.length) {
        event.preventDefault();
        this.fileInput?.reportValidity();
        return;
      }
      this.pending = true;
      this.dialog.setAttribute("aria-busy", "true");
      form.setAttribute("aria-busy", "true");
      form.setAttribute("data-submit-pending", "true");
      this.disabledControls = Array.from(
        this.dialog.querySelectorAll('button, input[type="submit"]'),
      ).map((control) => ({
        control,
        wasDisabled: control.disabled,
        ariaDisabled: control.getAttribute("aria-disabled"),
        ariaBusy: control.getAttribute("aria-busy"),
      }));
      this.disabledControls.forEach(({ control }) => {
        control.disabled = true;
        control.setAttribute("aria-disabled", "true");
      });
      if (event.submitter instanceof HTMLElement) {
        event.submitter.setAttribute("aria-busy", "true");
        event.submitter.classList.add("is-pending");
      }
      if (this.status) {
        this.status.textContent =
          kind === "generate"
            ? "Gemini is generating and saving the image..."
            : "Uploading and preparing the image...";
      }
      const familyId = this.activeTrigger?.getAttribute("data-family-id");
      if (familyId) sessionStorage.setItem("recipeCatalogueImageFocus", familyId);
    }

    close() {
      if (!this.pending && this.dialog.open) this.dialog.close();
    }

    afterClose() {
      const returnFocus = this.returnFocus;
      this.reset();
      this.uploadForm.setAttribute("action", "");
      this.generateForm.setAttribute("action", "");
      if (this.recipeName) this.recipeName.textContent = "";
      this.activeTrigger = null;
      this.returnFocus = null;
      setBodyDialogState();
      restoreCatalogueFocus(this.root, returnFocus);
    }

    clearStatus() {
      if (this.status) this.status.textContent = "";
    }

    reset() {
      this.disabledControls.forEach(
        ({ control, wasDisabled, ariaDisabled, ariaBusy }) => {
          control.disabled = wasDisabled;
          control.classList.remove("is-pending");
          if (ariaDisabled === null) control.removeAttribute("aria-disabled");
          else control.setAttribute("aria-disabled", ariaDisabled);
          if (ariaBusy === null) control.removeAttribute("aria-busy");
          else control.setAttribute("aria-busy", ariaBusy);
        },
      );
      this.disabledControls = [];
      this.uploadForm.reset();
      this.uploadForm.removeAttribute("aria-busy");
      this.uploadForm.removeAttribute("data-submit-pending");
      this.generateForm.removeAttribute("aria-busy");
      this.generateForm.removeAttribute("data-submit-pending");
      this.dialog.removeAttribute("aria-busy");
      this.clearStatus();
      this.revokeObjectUrl();
      this.pending = false;
    }

    resetAfterPageShow() {
      if (!this.pending) return;
      this.reset();
      if (this.dialog.open) this.dialog.close();
    }

    revokeObjectUrl() {
      if (!this.objectUrl) return;
      URL.revokeObjectURL(this.objectUrl);
      this.objectUrl = null;
    }
  }

  class ConfirmationDialogController {
    constructor(root, action, pendingMessage) {
      this.root = root;
      this.action = action;
      this.pendingMessage = pendingMessage;
      this.dialog = root.querySelector(`[data-recipe-${action}-dialog]`);
      this.form = this.dialog?.querySelector(`[data-recipe-${action}-form]`) || null;
      this.recipeName =
        this.dialog?.querySelector(`[data-recipe-${action}-name]`) || null;
      this.closeButtons = this.dialog
        ? Array.from(
            this.dialog.querySelectorAll(
              `[data-recipe-${action}-close], [data-recipe-${action}-dismiss]`,
            ),
          )
        : [];
      this.initialFocus =
        this.dialog?.querySelector(`[data-recipe-${action}-close]`) || null;
      this.triggers = Array.from(root.querySelectorAll(`[data-recipe-${action}-trigger]`));
      this.status = this.form?.querySelector("[data-submit-status]") || null;
      this.returnFocus = null;
      this.pending = false;
      this.disabledControls = [];
    }

    connect() {
      if (!(this.dialog instanceof HTMLDialogElement) || !(this.form instanceof HTMLFormElement)) {
        return;
      }
      this.triggers.forEach((trigger) => {
        trigger.addEventListener("click", () => this.open(trigger));
      });
      this.closeButtons.forEach((button) => {
        button.addEventListener("click", () => this.close());
      });
      this.dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        this.close();
      });
      this.dialog.addEventListener("click", (event) => {
        if (event.target === this.dialog) this.close();
      });
      this.dialog.addEventListener("close", () => this.afterClose());
      this.form.addEventListener("submit", (event) => this.submit(event));
    }

    open(trigger) {
      if (this.pending || this.dialog.open) return;
      const endpoint = trigger.getAttribute(`data-${this.action}-action`) || "";
      if (!endpoint) return;
      this.returnFocus = actionFocusOwner(trigger);
      this.form.setAttribute("action", endpoint);
      if (this.recipeName) {
        this.recipeName.textContent = trigger.getAttribute("data-recipe-title") || "this recipe";
      }
      this.dialog.showModal();
      document.body.classList.add("has-open-dialog");
      this.initialFocus?.focus({ preventScroll: true });
    }

    close() {
      if (!this.pending && this.dialog.open) this.dialog.close();
    }

    afterClose() {
      const returnFocus = this.returnFocus;
      this.resetPending();
      this.form.setAttribute("action", "");
      if (this.recipeName) this.recipeName.textContent = "";
      this.returnFocus = null;
      setBodyDialogState();
      restoreCatalogueFocus(this.root, returnFocus);
    }

    submit(event) {
      if (this.pending) {
        event.preventDefault();
        return;
      }
      if (event.defaultPrevented) return;
      if (!this.form.getAttribute("action")) {
        event.preventDefault();
        return;
      }
      this.pending = true;
      this.form.classList.add("is-pending");
      this.form.setAttribute("data-submit-pending", "true");
      this.form.setAttribute("aria-busy", "true");
      this.disabledControls = Array.from(this.dialog.querySelectorAll("button, input[type=submit], input[type=image]"))
        .map((control) => ({
          control,
          wasDisabled: control.disabled,
          ariaDisabled: control.getAttribute("aria-disabled"),
          ariaBusy: control.getAttribute("aria-busy"),
          wasPending: control.classList.contains("is-pending"),
        }));
      this.disabledControls.forEach(({ control }) => {
        control.disabled = true;
        control.setAttribute("aria-disabled", "true");
      });
      const submitter = event.submitter;
      if (submitter instanceof HTMLElement) {
        submitter.setAttribute("aria-busy", "true");
        submitter.classList.add("is-pending");
      }
      if (this.status) this.status.textContent = this.pendingMessage;
    }

    resetPending() {
      this.disabledControls.forEach(
        ({ control, wasDisabled, ariaDisabled, ariaBusy, wasPending }) => {
          control.disabled = wasDisabled;
          control.classList.toggle("is-pending", wasPending);
          if (ariaDisabled === null) control.removeAttribute("aria-disabled");
          else control.setAttribute("aria-disabled", ariaDisabled);
          if (ariaBusy === null) control.removeAttribute("aria-busy");
          else control.setAttribute("aria-busy", ariaBusy);
        },
      );
      this.disabledControls = [];
      this.form.classList.remove("is-pending");
      this.form.removeAttribute("data-submit-pending");
      this.form.removeAttribute("aria-busy");
      if (this.status) this.status.textContent = "";
      this.pending = false;
    }

    resetAfterPageShow() {
      if (!this.pending) return;
      this.resetPending();
      if (this.dialog.open) this.dialog.close();
      else {
        this.form.setAttribute("action", "");
        if (this.recipeName) this.recipeName.textContent = "";
        this.returnFocus = null;
      }
    }
  }

  class NativePendingFormController {
    constructor(form) {
      this.form = form;
      this.pending = false;
      this.controls = [];
      this.status = form.querySelector("[data-submit-status]");
      this.message = form.getAttribute("data-pending-message") || "Restoring recipe...";
    }

    connect() {
      this.form.addEventListener("submit", (event) => this.submit(event));
    }

    submit(event) {
      if (this.pending) {
        event.preventDefault();
        return;
      }
      if (event.defaultPrevented) return;
      this.pending = true;
      this.form.classList.add("is-pending");
      this.form.setAttribute("data-submit-pending", "true");
      this.form.setAttribute("aria-busy", "true");
      this.controls = Array.from(
        this.form.querySelectorAll('button[type="submit"], input[type="submit"], input[type="image"]'),
      ).map((control) => ({
        control,
        wasDisabled: control.disabled,
        ariaBusy: control.getAttribute("aria-busy"),
      }));
      this.controls.forEach(({ control }) => {
        control.disabled = true;
        control.setAttribute("aria-busy", "true");
        control.classList.add("is-pending");
      });
      if (this.status) this.status.textContent = this.message;
    }

    reset() {
      this.controls.forEach(({ control, wasDisabled, ariaBusy }) => {
        control.disabled = wasDisabled;
        control.classList.remove("is-pending");
        if (ariaBusy === null) control.removeAttribute("aria-busy");
        else control.setAttribute("aria-busy", ariaBusy);
      });
      this.controls = [];
      this.form.classList.remove("is-pending");
      this.form.removeAttribute("data-submit-pending");
      this.form.removeAttribute("aria-busy");
      if (this.status) this.status.textContent = "";
      this.pending = false;
    }
  }

  class RecipeCatalogueController {
    constructor(root) {
      this.root = root;
      this.listController = new CatalogueListController(root);
      const categoryDialog = root.querySelector("[data-recipe-category-dialog]");
      this.categoryController = categoryDialog
        ? new RecipeCategoryController(root, categoryDialog)
        : null;
      const organizationDialog = root.querySelector("[data-recipe-organization-dialog]");
      this.organizationController = organizationDialog
        ? new RecipeOrganizationController(root, organizationDialog)
        : null;
      const imageDialog = root.querySelector("[data-recipe-image-dialog]");
      this.imageController = imageDialog
        ? new RecipeImageController(root, imageDialog)
        : null;
      this.confirmationControllers = [
        ["copy", "Copying recipe..."],
        ["archive", "Archiving recipe..."],
        ["delete", "Deleting recipe..."],
      ].map(
        ([action, pendingMessage]) => new ConfirmationDialogController(root, action, pendingMessage),
      );
      const list = root.querySelector("[data-recipe-family-list]");
      this.restoreControllers = list
        ? Array.from(
            list.querySelectorAll('[data-recipe-restore-form], form[action$="/restore"]'),
          ).map((form) => new NativePendingFormController(form))
        : [];
      this.handlePageShow = () => {
        this.confirmationControllers.forEach((controller) => controller.resetAfterPageShow());
        this.restoreControllers.forEach((controller) => controller.reset());
        this.imageController?.resetAfterPageShow();
      };
    }

    connect() {
      this.listController.connect();
      this.categoryController?.connect();
      this.organizationController?.connect();
      this.imageController?.connect();
      this.confirmationControllers.forEach((controller) => controller.connect());
      this.restoreControllers.forEach((controller) => controller.connect());
      window.addEventListener("pageshow", this.handlePageShow);
      const focusFamily =
        this.root.getAttribute("data-cover-focus-family") ||
        sessionStorage.getItem("recipeCatalogueImageFocus");
      if (focusFamily) {
        sessionStorage.removeItem("recipeCatalogueImageFocus");
        requestAnimationFrame(() => {
          const trigger = this.root.querySelector(
            `[data-recipe-image-trigger][data-family-id="${CSS.escape(focusFamily)}"]`,
          );
          const owner = actionFocusOwner(trigger);
          if (isVisibleFocusTarget(owner)) owner.focus({ preventScroll: true });
        });
      }
    }
  }

  function initializeRecipeCatalogues(scope = document) {
    scope.querySelectorAll(ROOT_SELECTOR).forEach((root) => {
      if (!(root instanceof HTMLElement) || root.dataset.catalogueReady === "true") return;
      const controller = new RecipeCatalogueController(root);
      controller.connect();
      controllers.set(root, controller);
      root.dataset.catalogueReady = "true";
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => initializeRecipeCatalogues(), {
      once: true,
    });
  } else {
    initializeRecipeCatalogues();
  }
})();

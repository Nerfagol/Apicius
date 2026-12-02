(() => {
  "use strict";

  const ROOT_SELECTOR = "[data-recipe-history]";
  const ITEM_SELECTOR = "[data-recipe-version-item]";
  const controllers = new WeakMap();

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

  function setBodyDialogState() {
    document.body.classList.toggle(
      "has-open-dialog",
      Boolean(document.querySelector("dialog[open]")),
    );
  }

  class HistorySortController {
    constructor(root) {
      this.root = root;
      this.list =
        root.querySelector("[data-history-list]") ||
        root.querySelector("[data-recipe-version-list]");
      this.items = this.list
        ? Array.from(this.list.querySelectorAll(`:scope > ${ITEM_SELECTOR}`))
        : [];
      this.sortSelect = root.querySelector("[data-catalog-sort-select]");
      this.directionButton = root.querySelector("[data-catalog-sort-direction]");
      this.status = root.querySelector("[data-catalog-status]");
      this.originalPositions = new Map(this.items.map((item, index) => [item, index]));
      this.sortKey =
        root.getAttribute("data-sort-default") ||
        this.list?.getAttribute("data-sort-default") ||
        "updated";
      this.sortDirection =
        root.getAttribute("data-sort-direction-default") ||
        this.list?.getAttribute("data-sort-direction-default") ||
        "desc";
    }

    selectedSortOption() {
      return this.sortSelect?.selectedOptions?.[0] || null;
    }

    applySelectedSort() {
      const option = this.selectedSortOption();
      if (!option) return;
      this.sortKey = option.getAttribute("data-sort-key") || option.value || "version";
      this.sortDirection =
        option.getAttribute("data-sort-direction") ||
        (this.sortKey === "updated" || this.sortKey === "version" ? "desc" : "asc");
    }

    syncSortSelect() {
      if (!this.sortSelect) return;
      const matchingOption = Array.from(this.sortSelect.options).find((option) => {
        const key = option.getAttribute("data-sort-key") || option.value;
        const direction = option.getAttribute("data-sort-direction") || "asc";
        return key === this.sortKey && direction === this.sortDirection;
      });
      if (matchingOption) this.sortSelect.value = matchingOption.value;
    }

    connect() {
      if (!this.list) {
        if (this.status) this.status.textContent = "0 of 0 items";
        return;
      }

      this.sortSelect?.addEventListener("change", () => {
        this.applySelectedSort();
        this.update();
      });
      this.directionButton?.addEventListener("click", () => {
        this.sortDirection = this.sortDirection === "asc" ? "desc" : "asc";
        this.update();
      });
      this.update();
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
          (this.originalPositions.get(left) ?? 0) - (this.originalPositions.get(right) ?? 0);
      }
      return this.sortDirection === "desc" ? -comparison : comparison;
    }

    updateDirectionButton() {
      if (!this.directionButton) return;
      const ascending = this.sortDirection === "asc";
      const accessibleLabel = ascending
        ? "Sorted ascending; reverse direction"
        : "Sorted descending; reverse direction";
      this.directionButton.setAttribute("aria-label", accessibleLabel);
      this.directionButton.setAttribute("title", ascending ? "Ascending" : "Descending");
      this.directionButton.setAttribute("data-sort-direction", this.sortDirection);
      const visibleLabel = this.directionButton.querySelector("[data-sort-direction-label]");
      if (visibleLabel) visibleLabel.textContent = ascending ? "Ascending" : "Descending";
      const icon = this.directionButton.querySelector("[data-sort-direction-icon]");
      if (icon) icon.textContent = ascending ? "\u2191" : "\u2193";
      if (!visibleLabel && !icon) this.directionButton.textContent = ascending ? "\u2191" : "\u2193";
    }

    update() {
      this.items.sort((left, right) => this.compare(left, right));
      this.items.forEach((item) => this.list.append(item));
      this.syncSortSelect();
      this.updateDirectionButton();
      if (this.status) {
        const sortLabel = this.selectedSortOption()?.textContent?.trim() || "selected order";
        this.status.textContent = `${this.items.length} ${
          this.items.length === 1 ? "version" : "versions"
        } sorted ${sortLabel}`;
      }
    }
  }

  class RecipeOrganizationController {
    constructor(root, dialog) {
      this.root = root;
      this.dialog = dialog;
      this.form = dialog.querySelector("[data-recipe-organization-form]");
      this.tagInput = dialog.querySelector("[data-recipe-organization-tags]");
      this.recipeName = dialog.querySelector("[data-recipe-organization-name]");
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
      if (!data) return;

      this.activeTrigger = trigger;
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
      const returnFocus = this.activeTrigger;
      this.form.reset();
      this.form.setAttribute("action", "");
      if (this.recipeName) this.recipeName.textContent = "";
      this.clearStatus();
      this.endpoint = "";
      this.activeTrigger = null;
      setBodyDialogState();
      if (returnFocus?.isConnected) returnFocus.focus({ preventScroll: true });
    }

    clearStatus() {
      if (!this.status) return;
      this.status.textContent = "";
      this.status.classList.remove("is-error", "text-danger");
    }

    setPending(value) {
      this.pending = value;
      this.form.setAttribute("aria-busy", String(value));
      this.dialog.setAttribute("aria-busy", String(value));
      if (value) {
        this.disabledControls = Array.from(
          this.dialog.querySelectorAll('button, input[type="submit"], input[type="image"]'),
        ).map((control) => ({
          control,
          wasDisabled: control.disabled,
          ariaDisabled: control.getAttribute("aria-disabled"),
        }));
        this.disabledControls.forEach(({ control }) => {
          control.disabled = true;
          control.setAttribute("aria-disabled", "true");
        });
      } else {
        this.disabledControls.forEach(({ control, wasDisabled, ariaDisabled }) => {
          control.disabled = wasDisabled;
          if (ariaDisabled === null) control.removeAttribute("aria-disabled");
          else control.setAttribute("aria-disabled", ariaDisabled);
        });
        this.disabledControls = [];
        this.form.removeAttribute("aria-busy");
        this.dialog.removeAttribute("aria-busy");
      }
    }

    renderOrganization(container, tags, planningLabels) {
      const fragment = document.createDocumentFragment();
      planningLabels.forEach((label) => {
        const chip = document.createElement("span");
        chip.className = "badge bg-azure-lt text-azure-lt-fg";
        chip.textContent = label;
        fragment.append(chip);
      });
      tags.forEach((tagName) => {
        const chip = document.createElement("span");
        chip.className = "badge bg-secondary-lt text-secondary-lt-fg";
        chip.textContent = tagName;
        fragment.append(chip);
      });
      container.replaceChildren(fragment);
    }

    async submit(event) {
      event.preventDefault();
      if (this.pending || !this.endpoint) return;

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
        this.root.querySelectorAll("[data-recipe-organization-display]").forEach((container) => {
          this.renderOrganization(container, tags, planningLabels);
        });
        this.triggers.forEach((trigger) => {
          const current = this.triggerData.get(trigger);
          if (current) {
            current.tags = [...tags];
            current.planningLabels = [...planningLabels];
          }
          trigger.setAttribute("data-recipe-tags", JSON.stringify(tags));
          trigger.setAttribute("data-planning-labels", JSON.stringify(planningLabels));
        });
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

  class VersionDeleteController {
    constructor(root, dialog) {
      this.root = root;
      this.dialog = dialog;
      this.form = dialog.querySelector("[data-version-delete-form]");
      this.versionName = dialog.querySelector("[data-version-delete-name]");
      this.closeButtons = Array.from(
        dialog.querySelectorAll("[data-version-delete-close], [data-version-delete-dismiss]"),
      );
      this.initialFocus = dialog.querySelector("[data-version-delete-close]");
      this.triggers = Array.from(root.querySelectorAll("[data-version-delete-trigger]"));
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
      this.returnFocus = trigger;
      const versionNumber = trigger.getAttribute("data-version-number") || "this version";
      const action = trigger.getAttribute("data-delete-action") || "";
      this.form.setAttribute("action", action);
      if (this.versionName) this.versionName.textContent = `v${versionNumber}`;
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
      if (this.versionName) this.versionName.textContent = "";
      this.returnFocus = null;
      setBodyDialogState();
      if (returnFocus?.isConnected) returnFocus.focus({ preventScroll: true });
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
      this.form.setAttribute("data-submit-pending", "true");
      this.form.setAttribute("aria-busy", "true");
      this.disabledControls = Array.from(
        this.dialog.querySelectorAll('button, input[type="submit"], input[type="image"]'),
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
      const submitter = event.submitter;
      if (submitter instanceof HTMLElement) {
        submitter.setAttribute("aria-busy", "true");
        submitter.classList.add("is-pending");
      }
      if (this.status) this.status.textContent = "Deleting version...";
    }

    resetPending() {
      this.disabledControls.forEach(
        ({ control, wasDisabled, ariaDisabled, ariaBusy, wasPending }) => {
          control.disabled = wasDisabled;
          control.classList.toggle("is-pending", wasPending);
          if (ariaBusy === null) control.removeAttribute("aria-busy");
          else control.setAttribute("aria-busy", ariaBusy);
          if (ariaDisabled === null) control.removeAttribute("aria-disabled");
          else control.setAttribute("aria-disabled", ariaDisabled);
        },
      );
      this.disabledControls = [];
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
        if (this.versionName) this.versionName.textContent = "";
        this.returnFocus = null;
      }
    }
  }

  class RecipeHistoryController {
    constructor(root) {
      this.root = root;
      this.sortController = new HistorySortController(root);
      const organizationDialog = root.querySelector("[data-recipe-organization-dialog]");
      this.organizationController = organizationDialog
        ? new RecipeOrganizationController(root, organizationDialog)
        : null;
      const versionDeleteDialog = root.querySelector("[data-version-delete-dialog]");
      this.versionDeleteController = versionDeleteDialog
        ? new VersionDeleteController(root, versionDeleteDialog)
        : null;
      this.handlePageShow = () => this.versionDeleteController?.resetAfterPageShow();
    }

    connect() {
      this.sortController.connect();
      this.organizationController?.connect();
      this.versionDeleteController?.connect();
      window.addEventListener("pageshow", this.handlePageShow);
      this.focusComparisonTarget();
    }

    focusComparisonTarget() {
      if (window.location.hash !== "#version-comparison") return;
      const section = this.root.querySelector("#version-comparison");
      if (!section) return;
      const target = section.querySelector("[data-comparison-heading], h2, h3") || section;
      if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
      window.requestAnimationFrame(() => {
        section.scrollIntoView({ block: "start", behavior: "auto" });
        target.focus({ preventScroll: true });
      });
    }
  }

  function initializeRecipeHistories(scope = document) {
    scope.querySelectorAll(ROOT_SELECTOR).forEach((root) => {
      if (!(root instanceof HTMLElement) || root.dataset.historyReady === "true") return;
      const controller = new RecipeHistoryController(root);
      controller.connect();
      controllers.set(root, controller);
      root.dataset.historyReady = "true";
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => initializeRecipeHistories(), { once: true });
  } else {
    initializeRecipeHistories();
  }
})();

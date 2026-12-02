(() => {
  "use strict";

  const ROOT_SELECTOR = "[data-recipe-version-read]";
  const SUBMITTER_SELECTOR = [
    "button:not([type])",
    'button[type="submit"]',
    'input[type="submit"]',
    'input[type="image"]',
  ].join(",");
  const MACRO_SOURCE_ATTRIBUTES = new Map([
    ["kcal", "data-version-kcal-per-100g"],
    ["protein", "data-version-protein-per-100g"],
    ["fat", "data-version-fat-per-100g"],
    ["carbs", "data-version-carbs-per-100g"],
  ]);
  const controllers = new WeakMap();

  function prefersReducedMotion() {
    return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  }

  function clampNumber(value, minimum, maximum) {
    return Math.min(Math.max(value, minimum), maximum);
  }

  class RecipeTotalsDialogController {
    constructor(root, dialog) {
      this.root = root;
      this.dialog = dialog;
      this.closeButton = dialog.querySelector("[data-recipe-totals-close]");
      this.triggers = Array.from(root.querySelectorAll("[data-recipe-totals-open]")).filter(
        (trigger) => trigger.getAttribute("aria-controls") === dialog.id,
      );
      this.returnFocus = null;
    }

    connect() {
      this.triggers.forEach((trigger) => {
        trigger.addEventListener("click", () => this.open(trigger));
      });
      this.closeButton?.addEventListener("click", () => this.close());
      this.dialog.addEventListener("click", (event) => {
        if (event.target === this.dialog) {
          this.close();
        }
      });
      this.dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        this.close();
      });
      this.dialog.addEventListener("close", () => this.restoreFocus());
    }

    open(trigger) {
      if (this.dialog.open) {
        return;
      }
      this.returnFocus = trigger;
      this.dialog.showModal();
      this.closeButton?.focus({ preventScroll: true });
    }

    close() {
      if (this.dialog.open) {
        this.dialog.close();
      }
    }

    restoreFocus() {
      if (this.returnFocus?.isConnected) {
        this.returnFocus.focus({ preventScroll: true });
      }
      this.returnFocus = null;
    }
  }

  class TelegramPreviewCopyController {
    constructor(root, button) {
      this.root = root;
      this.button = button;
      this.card = button.closest(".telegram-preview-card");
      this.preview = this.card?.querySelector("[data-telegram-preview]") ?? null;
      this.status = this.card?.querySelector("[data-copy-status]") ?? null;
      this.successTimer = null;
    }

    connect() {
      if (!this.card || !this.root.contains(this.card) || !this.preview) {
        return;
      }
      this.button.addEventListener("click", () => this.copy());
    }

    setStatus(message) {
      if (this.status) {
        this.status.textContent = message;
      }
    }

    fallbackCopy(text) {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.setAttribute("readonly", "");
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.append(textarea);
      textarea.select();
      try {
        return document.execCommand("copy");
      } finally {
        textarea.remove();
      }
    }

    async copy() {
      const text = this.preview?.textContent ?? "";
      if (!text.trim()) {
        this.setStatus("Nothing to copy");
        return;
      }

      try {
        if (navigator.clipboard?.writeText) {
          try {
            await navigator.clipboard.writeText(text);
          } catch (clipboardError) {
            if (!this.fallbackCopy(text)) {
              throw clipboardError;
            }
          }
        } else if (!this.fallbackCopy(text)) {
          throw new Error("Copy command unavailable");
        }
        this.setStatus("Copied");
        this.button.classList.add("is-success");
        window.clearTimeout(this.successTimer);
        this.successTimer = window.setTimeout(() => {
          this.button.classList.remove("is-success");
          this.successTimer = null;
        }, 1600);
      } catch (_error) {
        this.setStatus("Select and copy manually");
      }
    }
  }

  class ExternalFormPendingController {
    constructor(form) {
      this.form = form;
      this.status = form.querySelector("[data-submit-status]");
      this.state = "idle";
      this.submitterMirror = null;
      this.controls = [];
      this.activeSubmitter = null;
    }

    connect() {
      this.form.addEventListener("submit", (event) => this.submit(event));
    }

    submit(event) {
      if (this.state === "submitting") {
        event.preventDefault();
        return;
      }
      if (event.defaultPrevented) {
        return;
      }

      const submitter = event.submitter;
      this.activeSubmitter = submitter instanceof HTMLElement ? submitter : null;
      this.preserveSubmitterValue(submitter);
      this.disableSubmitters();
      this.state = "submitting";
      this.form.setAttribute("data-submit-pending", "true");
      this.form.setAttribute("aria-busy", "true");
      this.activeSubmitter?.classList.add("is-pending");
      this.activeSubmitter?.setAttribute("aria-busy", "true");
      if (this.status) {
        this.status.textContent = "Submitting...";
      }
    }

    preserveSubmitterValue(submitter) {
      if (
        !(submitter instanceof HTMLButtonElement || submitter instanceof HTMLInputElement) ||
        !submitter.name
      ) {
        return;
      }
      const mirror = document.createElement("input");
      mirror.type = "hidden";
      mirror.name = submitter.name;
      mirror.value = submitter.value;
      mirror.dataset.pendingSubmitterMirror = "";
      this.form.append(mirror);
      this.submitterMirror = mirror;
    }

    disableSubmitters() {
      this.controls = Array.from(this.form.querySelectorAll(SUBMITTER_SELECTOR)).map((control) => ({
        control,
        wasDisabled: control.disabled,
        ariaDisabled: control.getAttribute("aria-disabled"),
      }));
      this.controls.forEach(({ control }) => {
        control.disabled = true;
        control.setAttribute("aria-disabled", "true");
      });
    }

    reset() {
      this.submitterMirror?.remove();
      this.submitterMirror = null;
      this.controls.forEach(({ control, wasDisabled, ariaDisabled }) => {
        control.disabled = wasDisabled;
        if (ariaDisabled === null) {
          control.removeAttribute("aria-disabled");
        } else {
          control.setAttribute("aria-disabled", ariaDisabled);
        }
      });
      this.controls = [];
      this.activeSubmitter?.classList.remove("is-pending");
      this.activeSubmitter?.removeAttribute("aria-busy");
      this.activeSubmitter = null;
      this.form.removeAttribute("data-submit-pending");
      this.form.removeAttribute("aria-busy");
      if (this.status) {
        this.status.textContent = "";
      }
      this.state = "idle";
    }
  }

  class RecipeVersionReadController {
    constructor(root) {
      this.root = root;
      this.macroTimers = [];
      this.totalsDialogs = [];
      this.copyControllers = [];
      this.pendingForms = [];
      this.handlePageShow = (event) => {
        if (event.persisted || this.pendingForms.some((controller) => controller.state === "submitting")) {
          this.pendingForms.forEach((controller) => controller.reset());
        }
      };
    }

    connect() {
      this.initializeMacroBars();
      this.totalsDialogs = Array.from(
        this.root.querySelectorAll("[data-recipe-totals-dialog]"),
        (dialog) => new RecipeTotalsDialogController(this.root, dialog),
      );
      this.totalsDialogs.forEach((controller) => controller.connect());
      this.copyControllers = Array.from(
        this.root.querySelectorAll("[data-copy-preview]"),
        (button) => new TelegramPreviewCopyController(this.root, button),
      );
      this.copyControllers.forEach((controller) => controller.connect());
      this.pendingForms = Array.from(
        this.root.querySelectorAll("form[data-version-external-form]"),
        (form) => new ExternalFormPendingController(form),
      );
      this.pendingForms.forEach((controller) => controller.connect());
      window.addEventListener("pageshow", this.handlePageShow);
    }

    initializeMacroBars() {
      this.root.querySelectorAll("[data-macro-value][data-macro-scale]").forEach((card) => {
        const label = card.querySelector(".small.text-secondary")?.textContent.trim().toLowerCase();
        const sourceAttribute = MACRO_SOURCE_ATTRIBUTES.get(label);
        const preciseValue = sourceAttribute ? this.root.getAttribute(sourceAttribute) : null;
        const preciseNumber = preciseValue === null ? Number.NaN : Number.parseFloat(preciseValue);
        if (Number.isFinite(preciseNumber)) {
          card.setAttribute("data-macro-value", String(preciseNumber));
        }
        const value = Number.parseFloat(card.getAttribute("data-macro-value") || "0");
        const scale = Number.parseFloat(card.getAttribute("data-macro-scale") || "0");
        const fill = card.querySelector(".macro-bar-fill");
        if (!fill || !Number.isFinite(value) || !Number.isFinite(scale) || scale <= 0) {
          return;
        }

        const percentage = clampNumber((value / scale) * 100, 0, 100);
        const applyWidth = () => card.style.setProperty("--macro-percent", `${percentage}%`);
        if (prefersReducedMotion()) {
          applyWidth();
          card.setAttribute("data-macro-ready", "true");
          return;
        }
        window.requestAnimationFrame(() => {
          applyWidth();
          const timer = window.setTimeout(() => {
            card.setAttribute("data-macro-ready", "true");
          }, 320);
          this.macroTimers.push(timer);
        });
      });
    }
  }

  function initializeRecipeVersionReads(scope = document) {
    scope.querySelectorAll(ROOT_SELECTOR).forEach((root) => {
      if (!(root instanceof HTMLElement) || root.dataset.versionReadReady === "true") {
        return;
      }
      const controller = new RecipeVersionReadController(root);
      controller.connect();
      controllers.set(root, controller);
      root.dataset.versionReadReady = "true";
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => initializeRecipeVersionReads(), {
      once: true,
    });
  } else {
    initializeRecipeVersionReads();
  }
})();

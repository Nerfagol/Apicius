---
name: Family KBJU
description: A calm household recipe ledger for gram-based entry, deterministic nutrition, and review-first food workflows.
colors:
  primary: "#066fd1"
  workspace-action: "#0667b9"
  workspace-action-hover: "#05589f"
  primary-soft: "rgb(230.1, 240.6, 250.4)"
  surface: "#ffffff"
  surface-secondary: "#f9fafb"
  workspace-canvas: "#f6f8fb"
  text: "#1f2937"
  workspace-ink: "#172033"
  text-secondary: "rgba(31, 41, 55, 0.75)"
  workspace-muted: "#5b6472"
  border: "#e5e7eb"
  workspace-border: "#dce1e9"
  workspace-rule: "#d8e3f2"
  success: "#2fb344"
  warning: "#f76707"
  danger: "#d63939"
typography:
  headline:
    fontFamily: '"Inter Var", Inter, -apple-system, BlinkMacSystemFont, "San Francisco", "Segoe UI", Roboto, "Helvetica Neue", sans-serif'
    fontSize: "1.5rem"
    fontWeight: 600
    lineHeight: 1.3
  title:
    fontFamily: '"Inter Var", Inter, -apple-system, BlinkMacSystemFont, "San Francisco", "Segoe UI", Roboto, "Helvetica Neue", sans-serif'
    fontSize: "1rem"
    fontWeight: 700
    lineHeight: 1.35
  body:
    fontFamily: '"Inter Var", Inter, -apple-system, BlinkMacSystemFont, "San Francisco", "Segoe UI", Roboto, "Helvetica Neue", sans-serif'
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.4285714286
  compact:
    fontFamily: '"Inter Var", Inter, -apple-system, BlinkMacSystemFont, "San Francisco", "Segoe UI", Roboto, "Helvetica Neue", sans-serif'
    fontSize: "0.75rem"
    fontWeight: 500
    lineHeight: 1.35
  label:
    fontFamily: '"Inter Var", Inter, -apple-system, BlinkMacSystemFont, "San Francisco", "Segoe UI", Roboto, "Helvetica Neue", sans-serif'
    fontSize: "0.6875rem"
    fontWeight: 600
    lineHeight: 1.35
rounded:
  none: "0"
  sm: "4px"
  md: "6px"
  lg: "8px"
  recipe-card: "10px"
spacing:
  tight: "4px"
  control: "8px"
  compact: "12px"
  standard: "16px"
  section: "24px"
  page: "32px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.surface}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "44px"
  button-workspace-primary:
    backgroundColor: "{colors.workspace-action}"
    textColor: "{colors.surface}"
    rounded: "{rounded.none}"
    padding: "8px 12px"
    height: "44px"
  button-workspace-outline:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.workspace-action}"
    rounded: "{rounded.none}"
    padding: "8px 12px"
    height: "44px"
  field:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "44px"
  field-workspace:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.workspace-ink}"
    rounded: "{rounded.none}"
    padding: "0 8px"
    height: "44px"
  filter-chip:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-secondary}"
    rounded: "999px"
    padding: "8px 12px"
    height: "44px"
  ledger-card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.recipe-card}"
    padding: "10px"
  ingredient-delete:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.danger}"
    rounded: "{rounded.sm}"
    size: "44px"
---

# Design System: Family KBJU

## Overview

**Creative North Star: "The recipe ledger."**

Family KBJU is a calm operating tool for household recipe work: identify a recipe, assemble gram-based ingredients, set cooked yield, write instructions, and save while deterministic nutrition remains visible. Hierarchy, compact spacing, and measured numbers do the explanatory work; the interface does not borrow the emotional language of a diet tracker or a marketing site.

The global Tabler shell is the durable product frame. The focused recipe editor is a concentrated expression of the same world: below 768 px it temporarily replaces the global shell with a task header, then uses ruled sections, direct controls, and a persistent nutrition/save dock. The older green and large-radius vocabulary in compatibility CSS is not a source for new or refreshed recipe surfaces.

**Key characteristics:**

- One azure color family for orientation and action, with semantic colors reserved for real workflow meaning.
- White working surfaces, quiet cool canvases, hairline rules, and depth only where context floats.
- Ingredients and grams at the center, with compact per-100 g notation and tabular numeric alignment.
- Touch-safe direct controls, visible keyboard focus, and layouts that absorb long bilingual content.

## Colors

The shell uses the standard Tabler azure; the focused editor uses the deeper `workspace-action` register of that same hue for its links, focus, and primary mutation. Cool neutral surfaces carry nearly all visual weight.

### Primary

- **Tabler azure:** `primary` orients the global shell, navigation, links, and ordinary product actions.
- **Workspace azure:** `workspace-action` concentrates action within the focused editor; `workspace-action-hover` is its interaction state. These are a tonal register, not a second brand color.
- **Selected azure:** `primary-soft` provides low-emphasis selection and active-navigation surfaces, never page-scale decoration.

### Neutral

- **Working surface:** `surface` is the background for fields, rows, sheets, dialogs, and the editor form.
- **Quiet product canvas:** `surface-secondary` supports the broader Tabler shell; `workspace-canvas` is the cooler backdrop around the focused editor on larger viewports.
- **Reading hierarchy:** `text` is the broader product foreground. `workspace-ink` carries editor titles and values, while `workspace-muted` carries helper text, compact nutrition notation, and secondary labels.
- **Hairline separation:** `border` is the default product divider. `workspace-border` frames focused fields and floating editor layers; `workspace-rule` separates compact editor sections.

### Semantic status

- **Confirmed:** `success` is reserved for positive persisted status.
- **Needs clarification:** `warning` is reserved for a state requiring attention.
- **Destructive or failed:** `danger` identifies deletion, errors, and failed operations.

**The One Azure Family Rule.** Use the shell and workspace azures as contextual tones of one action family; never place them as competing primary treatments inside the same component.

## Typography

**Display Font:** none; product headings use the same workhorse sans-serif stack as the UI.

**Body Font:** the Tabler sans-serif stack recorded in `body`.

**Character:** compact, measured, and utilitarian. Weight, whitespace, alignment, and numeric rhythm establish hierarchy; no display face or ornamental type is needed.

### Hierarchy

- **Headline:** `headline` identifies the page or desktop editing task.
- **Title:** `title` identifies focused headers, chooser sheets, and product dialogs.
- **Body:** `body` is the default for standard forms, tables, menus, and explanatory copy.
- **Compact:** `compact` is the working scale for ingredient names, chooser results, buttons, and secondary editor copy.
- **Label:** `label` is for field labels, section headings, nutrition labels, confidence notes, and result-group captions. Uppercase is limited to tiny data-oriented captions, not decorative kickers.

**The Numbers-as-Data Rule.** Use tabular numerals for nutrition, gram weights, dates, versions, confidence, and any values users compare; never turn them into decorative display figures.

## Layout

Outside editing, the product uses its responsive Tabler shell: a 4 rem header, fluid content, and three-item bottom navigation below 768 px that moves inline at tablet widths. The recipe catalogue and history keep their data-rich cards and labelled responsive rows.

Home is the quick-resume surface for recipe work. It uses the catalogue's image-first card language for the six most recently changed active recipe families, keeps food and recipe totals as quiet linked context, and sends search, sorting, filtering, and management back to the full Recipes catalogue. Home cards open the latest saved version, show the canonical workflow status plus kcal, Protein, Fat, and Carbs per 100 g, and never expose catalogue management menus; the New recipe action remains role-safe.

The recipe editor follows one uninterrupted story: Recipe Details, Ingredients, Final Yield, Instructions, then the save decision. Below 768 px the global header and navigation disappear, a 3.5 rem focused back/title/menu header appears, and the editor fills the viewport. At 768 px and above the standard shell remains, the desktop heading returns, and the working form is capped at 58 rem.

The mobile editor menu is context and navigation, not a second save surface. Its “Editor actions” trigger opens a contained menu with the last saved time, a truthful clean/dirty state, and role-safe routes to the saved version, recipe history, or new-recipe discard. Create and Update remain exclusively in the persistent dock.

Editor sections use 12 px inline padding on phones and 24 px at tablet widths. The main page reserves enough bottom space for the fixed nutrition/save dock; when a software keyboard is detected on a phone, the dock condenses into a nutrition-only strip immediately above the keyboard and the active control is scrolled clear of it. Mobile ingredient rows place product, gram input, and a 44 px delete target on the first line, with compact kcal / P / F / C notation beneath. At desktop widths those four values become an aligned metric grid.

The ingredient chooser is a full-height sheet on phones and a 27 rem right drawer on desktop. Its search stays at the top, results own the scroll, and Search FatSecret plus Add New Product stay visible at the bottom. Quick product creation is full-screen on phones and a contained dialog on larger screens; Manual and Scan label share one reviewed set of per-100 g fields.

Long Russian and English names must wrap or truncate within owned cells, never create horizontal page overflow. Validate editor behavior at 320, 390, 430, 768, 1024, and 1440 px.

**The First Viewport Rule.** On a phone, name, category, and the first ingredient must be reachable immediately, while the persistent dock remains visible without covering editable content.

**The Persistent Estimate Rule.** Keep the per-100 g estimate attached to the save decision while the keyboard is closed. While a phone keyboard is open, keep kcal, Protein, Fat, and Carbs visible in a compact strip above it, hide save actions, and never obscure the active field.

## Elevation & Depth

The system is flat by default. Resting sections, ingredient rows, fields, and result lists use white surfaces and hairline rules. Shadows are structural cues for floating context only: the global mobile navigation, the focused mobile header, the nutrition/save dock, the desktop editor shell, off-canvas layers, and dialogs.

### Shadow Vocabulary

- **Recipe-card lift:** `0 .125rem .375rem rgba(var(--tblr-body-color-rgb), .06)` gives catalogue cards a restrained separation from the canvas.
- **Mobile-navigation separation:** `0 -.25rem .75rem rgba(24, 36, 51, .06)` separates the standard fixed navigation.
- **Focused dock separation:** `0 -10px 28px -24px rgba(23, 32, 51, .65)` keeps the nutrition/save decision legible without making it feel like a card.
- **Product-dialog lift:** `0 24px 70px -28px rgba(23, 32, 51, .65)` is reserved for the desktop quick-product review layer.

**The Flat-by-Default Rule.** Use tonal layering and borders at rest; introduce a shadow only when a surface is physically floating, fixed above content, or awaiting a modal decision.

## Shapes

The standard Tabler shell uses gently rounded controls: 4 px for small utilities, 6 px for fields and buttons, 8 px for menus and ordinary dialogs, and 10 px for the image-first recipe catalogue card. Filter controls remain pill-shaped.

Inside the focused recipe workspace, square fields, ruled sections, square save actions, and flush sheet edges create a compact tool-like silhouette. Direct icon controls still use a small 4 px radius and a full 44 by 44 px target. The desktop quick-product dialog may soften the floating perimeter while its internal fields and footer actions remain square.

**The Square-inside-the-Workspace Rule.** Use square geometry for the focused editor's fields and primary footer actions; do not spread that exception to catalogue cards, shell navigation, or unrelated product forms.

## Components

### Buttons

Buttons are compact, semibold, familiar, and explicit.

- **Shell primary:** use `button-primary` for the single dominant mutation on an ordinary product view.
- **Workspace primary:** use `button-workspace-primary` for Create Recipe, Update Recipe, Add New Product, and Create and use inside the focused flow.
- **Workspace secondary:** use `button-workspace-outline` for Create New Version, Search FatSecret, Cancel, and other review-preserving alternatives.
- **Direct icon actions:** keep icon-only targets at 44 px. Ingredient deletion is immediately visible in danger color and does not hide inside an overflow menu.
- **Hover / focus:** hover deepens the action tone; keyboard focus uses a visible primary outline with separation from the control edge. Disabled and pending controls retain their dimensions and label.

**The One Primary Mutation Rule.** Give one action per decision point the filled treatment; keep versioning, external search, cancellation, and reversible choices outlined.

### Inputs / Fields

- **Standard product field:** use `field` with a neutral border and 6 px radius outside focused editing.
- **Focused editor field:** use `field-workspace`, a square 44 px field with a cool hairline border and a visible workspace-azure focus treatment.
- **Gram fields:** align values to the right, keep the `g` suffix attached, and use tabular numerals. Compact ingredient and yield fields may use the established underlined treatment.
- **Instructions:** use a square ruled composer with an 11 rem phone and 13 rem desktop minimum writing height, comfortable padding, plain-text paste, auto-growth, and a workspace-azure `focus-within` treatment. Bold, italic, bulleted list, numbered list, Heading 2, and Heading 3 remain direct 44 px controls in one toolbar row. The canonical textarea remains available when enhancement does not run.

### Chips and Status Badges

- **Filters:** use `filter-chip`; selected chips use azure text, soft-azure background, and an azure-tinted border.
- **Status:** show persisted workflow terminology exactly: `draft`, `needs_clarification`, `confirmed`, `posted`, `fatsecret_created`, and `archived`.
- **Organisation metadata:** tags, planning, and category are compact context, not primary actions.

### Cards / Ledger Rows

- **Catalogue:** preserve the image-first recipe family card and its stable reading order: cover or category placeholder, version cue, title, latest-version link, status/context, saved time, then nutrition.
- **Ingredient row:** show the product name, per-100 g kcal / P / F / C, gram input, and direct delete as one compact ledger unit.
- **Nutrition:** retain readable labels for Weight, kcal, Protein, Fat, and Carbs where the catalogue or history promises them; use compact abbreviations only inside the editor row where full accessible labels remain available.
- **Editor sections:** use ruled, cardless sections rather than stacking decorative cards inside the workspace.

### Nutrition and Save Dock

Keep the live per-100 g estimate and save actions in one persistent bottom dock. On mobile, metrics sit above one or two full-width actions; on larger viewports they align horizontally inside the same 58 rem working width. A confirmed recipe presents outlined Create New Version before primary Update Recipe, with in-place update still protected by confirmation.

### Ingredient Chooser

The chooser is a mobile sheet or desktop right drawer. It opens with recent local foods, searches canonical names and aliases, reports compact `kcal / 100 g`, and keeps both Search FatSecret and Add New Product visible. FatSecret candidates remain review-first and are not silently imported.

### Quick Product Creation

Manual and Scan label are peer tabs in one product sheet. Manual mode requires name, kcal, protein, fat, and carbs per 100 g; fibre is optional. Scan accepts a camera capture or supported upload, then exposes confidence, warnings, and editable extracted values before Create and use. Closing or replacing an unaccepted scan rejects that pending label record.

### Navigation and Dialogs

- **Standard shell:** Home, Foods, and Recipes live in the header on tablet and desktop and in the safe-area-aware bottom bar on phones.
- **Focused mobile editor:** replace the standard shell with back, task title, and menu; restore the normal shell at 768 px.
- **Dialogs:** use native dialog semantics, a dark scrim, contained scrolling, visible close/cancel actions, keyboard focus management, and explicit confirmation for destructive or externally synchronized work.

## Do's and Don'ts

### Do:

- **Do** keep ingredients and grams visually central, with deterministic per-100 g nutrition visible at the save decision.
- **Do** preserve the focused mobile header and enough bottom clearance for the fixed nutrition/save dock.
- **Do** keep product search, Search FatSecret, and Add New Product discoverable without making external import automatic.
- **Do** expose confidence, warnings, and editable extracted values before creating a food from a label scan.
- **Do** maintain visible focus, native semantics, reduced-motion support, and 44 px touch targets.
- **Do** preserve role boundaries: readonly users may inspect but never receive mutation or destructive controls.

### Don't:

- **Don't** reintroduce the retired New Recipe modal or its green, elevated, large-radius styling.
- **Don't** let the nutrition/save dock cover inputs, chooser actions, validation messages, or the on-screen keyboard.
- **Don't** hide ingredient deletion in an overflow menu or shrink it below a 44 px target.
- **Don't** convert review-first FatSecret or label-photo flows into silent food creation.
- **Don't** add blur, clip-path, or page-load entry animation to the editor; motion is reserved for direct state feedback and must respect reduced-motion preferences.
- **Don't** introduce dark mode, gradients, glass effects, decorative accent colors, oversized hero type, or marketing copy into this operational interface.
- **Don't** force horizontal page scrolling or drop promised metrics to make dense content fit.

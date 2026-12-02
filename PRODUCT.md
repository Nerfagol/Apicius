# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Household members maintain a shared food catalogue and recipe library, often on a phone or
inside Telegram. Administrators additionally manage users, integrations, and food-integrity
reviews. Read-only household members can review information but cannot mutate it.

## Product Purpose

Apicius is a self-hosted household recipe manager that calculates deterministic nutrition
per 100 g of final cooked weight. It makes fast, gram-based recipe entry and reliable recipe
history practical without turning the product into a meal or calorie tracker.

## Positioning

The product combines a local family food catalogue, versioned recipes, deterministic nutrition,
and review-first external food workflows. Foods from external services never become household
foods without an explicit user decision.

## Operating Context

The web UI complements Telegram. Users search foods, enter ingredient weights in grams, inspect
nutrition summaries, save recipe versions, and optionally post or export confirmed recipes.
Russian and English names, long instructions, and dense numeric values are normal content.

## Capabilities and Constraints

- FastAPI and React with a retained Jinja interface and locally vendored Tabler.
- Preserve routes, Jinja context, form names, database behaviour, Telegram and FatSecret flows.
- Keep grams-only recipe input and deterministic nutrition calculation.
- Respect admin, member, and readonly role boundaries; destructive actions require the existing
  confirmations and remain unavailable to readonly users.
- Meal logging, targets, reminders, and nutrition-tracker dashboards remain out of scope.

## Brand Commitments

Apicius should feel familiar, dependable, compact, and calm: the quality bar is Linear and
GitHub product UI, not a marketing site. The released interface is a light theme with Tabler
azure as its one primary accent.

## Evidence on Hand

The application has server-rendered routes, existing responsive recipe components, local Tabler
assets, role and workflow tests, and browser-capable pytest fixtures. There are no approved
marketing claims, testimonials, or promotional assets to invent.

## Product Principles

1. Put recipe entry and nutrition clarity ahead of decoration.
2. Make familiar controls predictable on touch, keyboard, and Telegram WebApp viewports.
3. Preserve user control around imports, exports, and destructive actions.
4. Let hierarchy, spacing, and typography explain dense information before colour does.

## Accessibility & Inclusion

Target WCAG AA contrast, visible keyboard focus, 44 px touch targets, semantic labels and
status messaging, reduced motion, and layouts that wrap long Russian and English content rather
than overflowing.

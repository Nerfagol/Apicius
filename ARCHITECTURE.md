# ARCHITECTURE.md

Architecture reference for Apicius.

## System Overview

Apicius is a local-first household recipe manager. It accepts recipe text through
Telegram or the web UI, resolves ingredients against a local food database, calculates KBJU
nutrition deterministically per 100 g of final cooked weight, and can publish or export
confirmed recipe versions. Meal logs, daily targets, portion tracking, nutrition trends,
reminders, and nutrition-tracker dashboards are outside the system boundary.

The runtime stack is defined in `docker-compose.yml`:

- `app`: FastAPI web application on container port `8000`, exposed locally as `http://127.0.0.1:8088`.
- `bot`: aiogram Telegram bot process using the same database and application settings.
- `maintenance`: monthly food-integrity scheduler plus expired-auth/job cleanup, using the same application image and database.
- `postgres`: PostgreSQL 16 database on the private Compose network, with no host port.
- `backup`: optional scheduled database dumps and upload archives in a dedicated volume.

The app process runs Alembic migrations and one-time starter catalogue initialization before starting Uvicorn. The bot
process starts separately with `python -m app.bot.main`. In production webhook mode, FastAPI
durably accepts authenticated Telegram updates and the bot process drains the inbox and outbox.
Polling remains a mutually exclusive development and recovery mode.
Polling also persists updates before advancing its offset. A dedicated PostgreSQL connection
holds a singleton advisory lock before delivery configuration. The scheduler runs a bounded
number of inbox handlers, serializes each Telegram user's jobs across chats, and coordinates
private outbox messages and session expiry with the same user lanes. Outbox delivery stays
single-threaded; heartbeats continue while handlers await external services. Lease loss cancels
active work, while normal shutdown drains for up to 60 seconds before leaving interrupted
claims for stale-job recovery.

The maintenance process wakes periodically and, after the configured local monthly boundary,
uses a PostgreSQL advisory lock and unique period key to create at most one food review run.

## Runtime Flow

Production HTTPS requests enter through a trusted reverse proxy and reach the loopback-only
application port. `app/main.py` validates the host, adds browser security headers, mounts
`/static`, registers `app/web/routes.py`, and exposes health endpoints. React renders the web UI by default. The same routes also serve
server-rendered Jinja templates for login, dashboard, foods, the recipe catalogue, the unified
new/version recipe editor, recipe history, user administration, Telegram posting, and FatSecret
actions. Small authenticated JSON interfaces support quick local-food creation and label-photo
review inside the editor; they do not form a general public API.

Telegram messages enter through `app/bot/main.py`. Sensitive workflows are private-chat-only.
The bot checks both the environment allowlist and active database user state, applies readonly
role boundaries, provides a persistent role-aware home menu, handles commands, receives recipe
text or nutrition-label photos, and delegates recipe state transitions to
`TelegramRecipeWorkflow`. Local ingredient candidates are paged in both directions from IDs
stored on the active session, so a displayed choice always resolves from the visible page.
Returning to a saved candidate page does not repeat AI ranking or external search. Gemini
parsing, ranking, translation, classification and label extraction await native async requests
with operation-specific time budgets; the one permitted recipe correction shares its original
budget. Existing safe local fallbacks and explicit candidate review remain in place.
Expired callbacks and `/resume` restore a clear recovery message and home menu.

Web login grants include a one-time magic token and code fallback. Successful authentication
creates a revocable 90-day server-side browser session. Private Telegram web buttons receive
user-bound magic links; generic channel links preserve their destination through manual login.

Telegram recipe submission follows this path:

1. User submits recipe text with ingredient grams and final cooked weight.
2. `RecipeTextParser` uses Gemini when configured, otherwise the deterministic fallback parser.
3. `FoodResolver` and `FoodMatcher` resolve ingredients against local foods and synonyms.
4. Unresolved ingredients can be handled by retry search, external food review, label OCR, manual nutrition entry, or web entry.
5. `RecipeService` creates or updates recipe families, versions, and ingredients.
6. `NutritionCalculator` calculates totals and per-100 g KBJU values.
7. The user confirms the Telegram working copy before posting or exporting.

### Web recipe editor and product creation

`GET /recipes/new` renders the same full-page recipe workspace used by version editing. Submitting
`POST /recipes` resolves all ingredient rows, transactionally imports any explicitly accepted
FatSecret candidates, creates v1, recalculates nutrition, and commits it as confirmed. There is no
catalogue creation modal.

Confirmed versions open read-only. Members and admins enter the editor through the version page
and choose **Update Recipe** (`update_current`) for a correction or **Create New Version**
(`save_new`) for a new highest contiguous confirmed version. Updating a confirmed version retains
its confirmed status. Legacy and Telegram drafts expose their single draft-save path, which
confirms the working copy when appropriate.

The submitted title is stored on the version being created or updated. Only that version changes;
historical version titles are immutable unless that historical version itself is explicitly
updated. After every successful save, `RecipeFamily.title` and `RecipeFamily.category` are
synchronized to the submitted title and category so the catalogue reflects the latest edit.
Title changes are version-content changes and increment a confirmed version's `content_revision`;
a category-only change updates family metadata without changing the content revision.

Below 768 px, the editor hides the global shell and renders a focused back/title/menu header.
Tablet and desktop retain the standard application shell. The per-100 g estimate and save actions
remain sticky, with layout clearance for the last input, error links, the software keyboard, and
focused controls.

The ingredient chooser is a full-height mobile sheet and a right-side desktop drawer. It presents
recent foods, searches local canonical names and aliases first, and shows compact kcal-per-100 g
results. A local miss can trigger automatic FatSecret lookup, while **Search FatSecret** remains an
explicit action even when local results exist. FatSecret candidates remain review-first and are
only materialized as local foods inside the recipe-save transaction.

**Add New Product** opens a Manual / Scan label sheet. Its authenticated mutation interfaces are:

- `POST /api/foods/label-photo/extract`
- `POST /api/foods/quick-create`
- `POST /api/foods/label-photo/{id}/reject`

All three require a member-capable session and participate in the web CSRF contract. Manual mode
requires a name plus kcal, protein, fat, and carbs per 100 g; fibre is optional. Scan upload accepts
JPEG, PNG, or WebP, rejects files over 10 MB or 40 megapixels, verifies decoded format against the
declared MIME type, and stores the original under the configured upload root using a path-safe
atomic write. Gemini extracts candidate nutrition when configured.

Extraction creates an uploader-owned `LabelPhoto` in `needs_review` with structured values,
confidence, and warnings. Scan quick-create verifies ownership and a reviewable status, records
the reviewed values, creates a packaged `FoodItem`, marks the photo `accepted`, and links it to the
food. Reject marks a reviewable photo `rejected`; accepted or rejected records cannot be reused.
The browser's **Create and use** action inserts the returned local food directly into the active
ingredient row.

Confirmed versions can be posted to a private Telegram channel through `TelegramPublisher`. Local corrections never transmit automatically: an existing channel post is marked stale until the user manually updates it in place. FatSecret export uses `FatSecretExporter` to create or reuse a custom food for the current content revision. FatSecret diary logging uses `FatSecretDiaryService` to add 100 g of a confirmed recipe to the clicking user's account for the selected meal.

## Recipe Catalog And Version Lifecycle

Recipe families carry the current catalogue title and an indexed category selected from the
controlled `RECIPE_CATEGORY_OPTIONS` catalogue, defaulting to `Other`. Successful recipe saves
synchronize both values from the submitted version metadata. Members and admins can also update
category directly through `POST /recipes/{family_id}/category`; the catalogue picker and filters
reflect that value, while readonly users have display-only access.

Family-level organization is intentionally separate from category and version content. Custom tags
are normalized case-insensitively in `recipe_tags` and linked through `recipe_family_tags`.
Controlled meal-planning labels are linked through `recipe_family_planning_labels`. Members and
admins replace both sets through `POST /recipes/{family_id}/organization`; readonly users have
display-only access. Updating organization changes the family timestamp but never creates or
revises a recipe version. The web catalogue combines one category, one planning label, one tag,
and text search with AND semantics. Telegram loads these relationships explicitly for presentation
and never edits them. An organization change queues a channel update only for versions with an
existing `telegram_channel_posts` record; it never auto-publishes an unposted recipe and does not
change the version's content revision.

Family archival is reversible and separate from version workflow status. The recipe catalog shows
active families by default and supports archived/all views. Members and admins archive or restore
through dedicated POST routes; readonly users receive no mutation controls. Archived families stay
available through direct history links but are excluded from dashboard totals and recent recipes.

The family page presents version history first and exposes comparison on demand, initially selecting
the newest pair. Comparison is a deterministic, read-only projection of cooked weight, per-100 g
nutrition, ingredient gram deltas, and instructions. Ingredients match by local food identity when
available and otherwise by a normalized resolved/raw name, so comparison never mutates stored
snapshots.

The recipe catalog owns whole-family deletion through `POST /recipes/{family_id}/delete`. A
recipe-family page does not repeat that control: it presents the ordered version history and
exposes per-version deletion to members and admins. The history uses a full-width ledger from
1200 px and contained cards below 1200 px. Each responsive card shows the version link, persisted
workflow status, saved time, final weight, kcal per 100 g, protein, fat, carbs, and an authorized
delete action without expanding beyond the viewport.

Version numbers are consecutive within a family and protected by the `(recipe_family_id, version_number)` uniqueness constraint. Saving as new locks the family while allocating `max(version_number) + 1` and records the opened source in `parent_version_id`, so branching from an older version still creates the latest contiguous version.

Each version also has a zero-based `content_revision`. Updating a confirmed version increments this
value only when title, final weight, cooking instructions, ingredient identity/order, raw text, or
grams changed; a no-op or category-only save leaves it unchanged. The web UI always displays the
integer version (`v2`). External copies use `v2.1`, `v2.2`, and later suffixes after corrections.
Saving as a new integer version resets `content_revision` to zero.

Persisted statuses are `draft`, `needs_clarification`, `confirmed`, `posted`, `fatsecret_created`, and `archived`. Draft remains an internal working state for Telegram and legacy records; successful web creation and confirmed-version saves do not introduce new drafts. The UI displays persisted workflow states rather than introducing a separate `ready` state.

External synchronization is revision-aware and manual:

1. `telegram_channel_posts.synced_content_revision` records which local content revision its message represents. `TelegramPublisher` sends the first post and edits the same bot-created message when a stale post is synchronized.
2. `fatsecret_exports` is unique by recipe version and content revision. A correction creates a new FatSecret custom food while retaining earlier foods as history.
3. `fatsecret_user_food_exports` is unique by recipe version, Telegram user, and content revision, preventing diary actions from reusing stale nutrition.
4. External failures do not roll back an already committed local recipe save; the version page keeps the external copy stale and offers a retry.

Members and admins delete a version through `POST /recipes/{family_id}/versions/{version_id}/delete`. The route delegates to `RecipeService.delete_version`, which rejects a version that does not belong to the requested family. Deletion is completed in the request's database transaction:

1. Direct child versions are re-linked to the deleted version's parent.
2. The selected version and its dependent local records are removed through the existing ORM/database cascades.
3. Later versions are decremented in ascending order, flushing each change to preserve the family/version uniqueness constraint.
4. If no version remains, the empty family is deleted and the route redirects to `/recipes`; otherwise the family timestamp is refreshed and the route redirects to its version history.

This cleanup affects local records only. It does not retract Telegram messages or delete foods already created in external services.

## Module Boundaries

- Web: `app/web/routes.py`, `app/web/templates`, and `app/web/static` implement the local
  server-rendered interface, the unified recipe editor, local/FatSecret ingredient chooser, quick
  product and label-review sheet, role-aware catalogue mutations, responsive recipe cards, and
  destructive-action dialogs.
- Bot: `app/bot/main.py` owns aiogram setup, command routing, callback keyboards, Telegram message handling, and bot-facing presentation.
- Services: `app/services` owns domain behavior, including auth, recipe parsing, unit guardrails,
  food matching, food resolution, nutrition calculation, confirmed recipe saves, title/family
  metadata synchronization, content revisions, safe version deletion/renumbering, external food
  import, OCR review, label-photo validation and storage, Telegram publishing, and FatSecret flows.
- Food integrity: `FoodIntegrityService` owns archive, restore, usage, safe delete, synonym defaults,
  and atomic merges; `FoodReviewService` owns privacy-filtered candidates, Gemini advice,
  proposal-scoped discussion, status audit events, notifications, and confirmed execution.
- Persistence: `app/models` defines SQLAlchemy async ORM models; `app/db.py` defines the async engine, base metadata, and session factory; `migrations` manages schema changes with Alembic.
- Integrations: `app/integrations/gemini` wraps Gemini structured parsing and label extraction; `app/integrations/fatsecret` wraps OAuth1 signing, FatSecret custom-food export, food lookup, profile auth, and diary entry calls.
- Seeds: `app/seeds` loads common meats, vegetables, staple foods, synonyms, categories, and emoji metadata.
- Tests: `tests` covers service behavior, integrations, workflow state, web permissions,
  recipe-title history and family metadata, quick-food CSRF/permissions, label-photo
  ownership/status/image validation, recipe-category validation, version
  deletion/relinking/renumbering, Playwright-backed responsive and visual layouts, seed data,
  model schema, and message formatting.

## Data Model

Core persistent entities are grouped by responsibility:

- Users and auth: `users` stores Telegram-linked users and roles; `web_login_codes` stores one-time Telegram login codes.
- Foods: `food_items` stores local nutrition data per 100 g plus archive metadata;
  `food_aliases` maps normalized synonyms to canonical foods and stores exact-synonym default and
  ambiguity behavior; `food_merge_audits` preserves removed source snapshots.
- Food review: `food_review_runs`, `food_review_proposals`, `food_review_conversations`,
  `food_review_messages`, and `food_review_status_events` retain monthly evidence, bounded
  discussions, proposal revisions, and lifecycle history.
- Recipes: `recipe_families` groups versions and stores the current catalogue title plus an indexed
  controlled category;
  `recipe_tags`, `recipe_family_tags`, and `recipe_family_planning_labels` store shared organization
  metadata; `recipe_versions` stores its own historical title, ordered nutrition snapshots,
  workflow status, a unique per-family version number, zero-based content revision, and optional
  parent lineage;
  `recipe_ingredients` stores ingredient rows and resolved food references.
- Telegram workflow: `telegram_recipe_sessions` stores active recipe-entry state, parsed JSON, pending data, and resolved food mappings.
- Telegram delivery: `telegram_update_inbox` deduplicates webhook updates and
  `telegram_outbox` retries private-message synchronization, manual channel publication, and
  deduplicated admin food-review notifications.
- Web sessions: `web_sessions` stores hashed trusted-browser tokens, expiry, activity, and revocation.
- Label OCR: `label_photos` stores uploader ownership, the protected upload path, extraction JSON,
  confidence, review status, and the accepted local-food link. The existing model is shared by
  Telegram and web label workflows.
- FatSecret: `fatsecret_exports` and `fatsecret_user_food_exports` retain revision-specific custom-food records; `fatsecret_diary_entries` retains immutable diary audit state.
- Publishing and settings: `telegram_channel_posts` prevents duplicate channel posts and records the synchronized content revision; `app_settings` stores application-level integration values such as cached FatSecret profile auth.

Schema changes are made through SQLAlchemy models and Alembic migrations. Tests use an in-memory SQLite database through `tests/conftest.py` for focused service and route coverage.

## Integrations And Configuration

Configuration is defined in `app/config.py` and documented through `.env.example`. Do not copy values from `.env` into documentation or commits.

Important configuration groups:

- App: `APP_ENV`, `APP_BASE_URL`, `APP_ALLOWED_HOSTS`, `APP_TIMEZONE`, `SECRET_KEY`,
  `DATABASE_URL`, `TRUST_PROXY_HEADERS`, login-throttling and cleanup values, `LOG_LEVEL`,
  and `UPLOAD_DIR`.
- Telegram: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_PRIVATE_CHANNEL_ID`, `ADMIN_TELEGRAM_USER_IDS`, `ALLOWED_TELEGRAM_USER_IDS`, `LOGIN_CODE_TTL_SECONDS`.
- Gemini: `GEMINI_API_KEY`, `GEMINI_MODEL_TEXT`, `GEMINI_MODEL_VISION`, and optional
  `GEMINI_MODEL_FOOD_REVIEW`.
- External foods: `ENABLE_OPEN_FOOD_FACTS_SEARCH`, `ENABLE_USDA_SEARCH`, `USDA_API_KEY`, `OPEN_FOOD_FACTS_USER_AGENT`, `EXTERNAL_FOOD_SEARCH_LIMIT`.
- FatSecret: `FATSECRET_CONSUMER_KEY`, `FATSECRET_CONSUMER_SECRET`, `FATSECRET_PROFILE_USER_ID`, profile auth token settings, per-user auth JSON, region/language settings, and feature flags.

Gemini is optional for recipe text parsing but required for nutrition-label photo extraction. Open Food Facts can run without a key; USDA search requires `USDA_API_KEY`. FatSecret custom-food export and diary logging require FatSecret credentials and, for per-user diary logging, user OAuth token pairs.

## Development

See [contribution checks](CONTRIBUTING.md) and the [deployment guide](docs/DEPLOYMENT.md).
The FastAPI endpoint `/health` checks the process. `/ready` also exercises database
connectivity. Migrations and starter catalogue initialization run before Uvicorn starts under Compose.

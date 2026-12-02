import { useMemo, useRef, useState } from "react";
import {
  Archive,
  ArchiveRestore,
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Copy,
  History,
  ImagePlus,
  MoreHorizontal,
  Plus,
  Search,
  Trash2,
} from "lucide-react";
import Cooking from "./cooking";
import ChannelReview from "./channel-review";
import { useCatalogueState } from "../hooks/use-catalogue-state";
import type { PageDocument, RecipeFamily, RecipeVersion } from "../types";
import { canEdit } from "../types";
import {
  Button,
  Dialog,
  Field,
  Form,
  Input,
  Metrics,
  Notice,
  PageHeading,
  Select,
  Status,
  formatNumber,
} from "../ui";

function latest(family: RecipeFamily) {
  return [...(family.versions || [])].sort(
    (a, b) => b.version_number - a.version_number,
  )[0];
}
function FamilyActions({
  family,
  document,
  hasSavedVersion,
}: {
  family: RecipeFamily;
  document: PageDocument;
  hasSavedVersion: boolean;
}) {
  const [open, setOpen] = useState(false),
    [copy, setCopy] = useState(false),
    [category, setCategory] = useState(false),
    [organization, setOrganization] = useState(false),
    [image, setImage] = useState(false);
  const manageButton = useRef<HTMLButtonElement>(null);
  const copyForm = useRef<HTMLFormElement>(null);
  if (!canEdit(document)) return null;
  const url = `/recipes/${family.id}`,
    d = document.data;

  function closeCopy() {
    if (copyForm.current?.ariaBusy === "true") return;
    setCopy(false);
    requestAnimationFrame(() => manageButton.current?.focus());
  }

  return (
    <>
      <Button
        ref={manageButton}
        variant="ghost"
        size="icon"
        aria-label={`Manage ${family.title}`}
        onClick={() => setOpen(true)}
      >
        <MoreHorizontal size={20} />
      </Button>
      <Dialog open={open} onOpenChange={setOpen} title={family.title}>
        <div className="stack">
          <a className="button button-outline" href={url}>
            <History size={18} />
            Version history
          </a>
          {hasSavedVersion && (
            <Button
              variant="outline"
              onClick={() => {
                setOpen(false);
                setCopy(true);
              }}
            >
              <Copy size={18} />
              Copy Recipe
            </Button>
          )}
          <Button
            variant="outline"
            onClick={() => {
              setOpen(false);
              setCategory(true);
            }}
          >
            Change category
          </Button>
          <Button
            variant="outline"
            onClick={() => {
              setOpen(false);
              setOrganization(true);
            }}
          >
            Tags and planning
          </Button>
          <Button
            variant="outline"
            onClick={() => {
              setOpen(false);
              setImage(true);
            }}
          >
            <ImagePlus size={18} />
            Recipe image
          </Button>
          <Form
            action={`${url}/${family.is_archived ? "restore" : "archive"}`}
            confirm={
              family.is_archived
                ? undefined
                : `Archive ${family.title}? Its history will remain available.`
            }
          >
            <Button type="submit" variant="outline">
              {family.is_archived ? (
                <ArchiveRestore size={18} />
              ) : (
                <Archive size={18} />
              )}{" "}
              {family.is_archived ? "Restore recipe" : "Archive recipe"}
            </Button>
          </Form>
          <Form
            action={`${url}/delete`}
            confirm={`Permanently delete ${family.title} and every version? This cannot be undone.`}
          >
            <Button type="submit" variant="destructive">
              <Trash2 size={18} />
              Delete recipe
            </Button>
          </Form>
        </div>
      </Dialog>
      {hasSavedVersion && (
        <Dialog
          open={copy}
          onOpenChange={(open) => !open && closeCopy()}
          title="Copy Recipe"
          description={`Create “Copy of ${family.title}” from the latest saved version?`}
          className="recipe-copy-dialog"
        >
          <Form action={`${url}/copy`} ref={copyForm}>
            <div className="actions">
              <Button variant="outline" onClick={closeCopy}>
                Cancel
              </Button>
              <Button type="submit">Confirm</Button>
            </div>
          </Form>
        </Dialog>
      )}
      <Dialog
        open={category}
        onOpenChange={setCategory}
        title="Change category"
      >
        <Form action={`${url}/category`}>
          <Field label="Category">
            <Select name="category" defaultValue={family.category}>
              {(d.recipe_categories || [family.category]).map(
                (value: string) => (
                  <option key={value}>{value}</option>
                ),
              )}
            </Select>
          </Field>
          <Button type="submit">Save category</Button>
        </Form>
      </Dialog>
      <Dialog
        open={organization}
        onOpenChange={setOrganization}
        title="Tags and planning"
      >
        <Form action={`${url}/organization`}>
          <Field label="Tags, separated by commas">
            <Input
              name="tags"
              defaultValue={(family.tag_names || []).join(", ")}
            />
          </Field>
          <fieldset className="check-list">
            <legend>Planning</legend>
            {(d.recipe_planning_labels || []).map((value: string) => (
              <label key={value}>
                <input
                  type="checkbox"
                  name="planning_labels"
                  value={value}
                  defaultChecked={family.planning_label_names?.includes(value)}
                />
                {value}
              </label>
            ))}
          </fieldset>
          <Button type="submit">Save organization</Button>
        </Form>
      </Dialog>
      <Dialog open={image} onOpenChange={setImage} title="Recipe image">
        {family.cover_url && (
          <img
            className="cover-preview"
            src={family.cover_url}
            alt={family.title}
          />
        )}
        <Form action={`${url}/cover/upload`}>
          <Field label="Upload JPEG, PNG or WebP (up to 10 MB)">
            <Input
              type="file"
              name="cover_image"
              accept="image/jpeg,image/png,image/webp"
              required
            />
          </Field>
          <Button type="submit">Upload image</Button>
        </Form>
        {(d.gemini_image_available || document.capabilities.recipe_image) && (
          <Form
            action={`${url}/cover/generate`}
            confirm={`Generate and replace the image for ${family.title}?`}
          >
            <Button type="submit" variant="outline">
              Generate with Gemini
            </Button>
          </Form>
        )}
      </Dialog>
    </>
  );
}
function FamilyCard({
  family,
  document,
  home = false,
}: {
  family: RecipeFamily;
  document: PageDocument;
  home?: boolean;
}) {
  const version = latest(family);
  return (
    <article className="recipe-card">
      <a
        className="recipe-cover"
        href={version ? `/versions/${version.id}` : `/recipes/${family.id}`}
        aria-label={`Open ${family.title}`}
      >
        {family.cover_url ? (
          <img src={family.cover_url} alt="" loading="lazy" />
        ) : (
          <div className="recipe-cover-empty">
            <BookOpen size={32} />
            <span>{family.category}</span>
          </div>
        )}
      </a>
      <div className="recipe-card-body">
        <div className="recipe-card-heading">
          <div>
            <span className="muted text-xs">{family.category}</span>
            <h2>
              <a
                href={
                  version ? `/versions/${version.id}` : `/recipes/${family.id}`
                }
              >
                {family.title}
              </a>
            </h2>
          </div>
          {!home && (
            <FamilyActions
              family={family}
              document={document}
              hasSavedVersion={Boolean(version)}
            />
          )}
        </div>
        {version ? (
          <>
            <div className="version-meta">
              <span>v{version.version_number}</span>
              <Status status={version.status} />
              {family.is_archived && <span className="badge">Archived</span>}
            </div>
            <Metrics values={version} weight={version.final_weight_g} />
            <p className="nutrition-note">Nutrition per 100 g cooked</p>
          </>
        ) : (
          <p className="muted">No versions saved.</p>
        )}
        {!!(
          family.tag_names?.length || family.planning_label_names?.length
        ) && (
          <div className="tag-list">
            {[
              ...(family.tag_names || []),
              ...(family.planning_label_names || []),
            ].map((label) => (
              <span className="badge" key={label}>
                {label}
              </span>
            ))}
          </div>
        )}
        {!home && (
          <a href={`/recipes/${family.id}`} className="history-link">
            <History size={15} />
            Version history
          </a>
        )}
      </div>
    </article>
  );
}
function Catalogue({
  document,
  home = false,
}: {
  document: PageDocument;
  home?: boolean;
}) {
  const d = document.data;
  const { state, setValue, reset } = useCatalogueState(
    document.user?.id,
    "recipes",
    { q: "", category: "", sort: "updated", tag: "", planning: "" },
    !home,
  );
  const query = state.q,
    category = state.category,
    tag = state.tag,
    planning = state.planning,
    sort = ["updated", "name", "kcal", "protein"].includes(state.sort)
      ? state.sort
      : "updated";
  const families = (home ? d.recent_families : d.families) || [];
  const filtered = useMemo(
    () =>
      families
        .filter(
          (f: RecipeFamily) =>
            [
              f.title,
              f.category,
              ...(f.tag_names || []),
              ...(f.planning_label_names || []),
            ]
              .join(" ")
              .toLocaleLowerCase()
              .includes(query.toLocaleLowerCase()) &&
            (!category || f.category === category) &&
            (!tag || f.tag_names?.includes(tag)) &&
            (!planning || f.planning_label_names?.includes(planning)),
        )
        .sort((a: RecipeFamily, b: RecipeFamily) =>
          sort === "name"
            ? a.title.localeCompare(b.title)
            : sort === "kcal"
              ? Number(latest(a)?.kcal_per_100g) -
                Number(latest(b)?.kcal_per_100g)
              : sort === "protein"
                ? Number(latest(b)?.protein_per_100g) -
                  Number(latest(a)?.protein_per_100g)
                : String(b.updated_at).localeCompare(String(a.updated_at)),
        ),
    [families, query, category, tag, planning, sort],
  );
  return (
    <>
      <PageHeading
        title={home ? "Your recent recipes" : "Recipes"}
        description={
          home
            ? "Continue from your latest saved recipe."
            : "Your household recipe collection, with nutrition per 100 g cooked."
        }
      >
        {canEdit(document) && (
          <a className="button button-primary" href="/recipes/new">
            <Plus size={18} />
            New recipe
          </a>
        )}
      </PageHeading>
      {home ? (
        <p className="muted">
          <a href="/foods">{d.food_count} active foods</a>
          <span className="separator">·</span>
          <a href="/recipes">{d.recipe_count} recipe families</a>
        </p>
      ) : (
        <>
          <nav className="view-tabs" aria-label="Recipe status">
            {["active", "archived", "all"].map((value) => (
              <a
                key={value}
                href={`/recipes?view=${value}`}
                aria-current={
                  (d.catalog_view || "active") === value ? "page" : undefined
                }
              >
                {value[0].toUpperCase() + value.slice(1)}
              </a>
            ))}
          </nav>
          <div className="toolbar catalogue-toolbar">
            <Field label="Search recipes">
              <div className="search-field">
                <Search size={18} />
                <Input
                  type="search"
                  value={query}
                  onChange={(e) => setValue("q", e.target.value)}
                  placeholder="Name, category or tag"
                />
              </div>
            </Field>
            <Field label="Category">
              <Select
                value={category}
                onChange={(e) => setValue("category", e.target.value)}
              >
                <option value="">All categories</option>
                {(d.recipe_categories || []).map((value: string) => (
                  <option key={value}>{value}</option>
                ))}
              </Select>
            </Field>
            <Field label="Sort">
              <Select
                value={sort}
                onChange={(e) => setValue("sort", e.target.value)}
              >
                <option value="updated">Recently saved</option>
                <option value="name">Name</option>
                <option value="kcal">Calories: low to high</option>
                <option value="protein">Protein: high to low</option>
              </Select>
            </Field>
          </div>
          <details className="filter-details">
            <summary>Tags and planning filters</summary>
            <div className="field-grid">
              <Field label="Tag">
                <Select
                  value={tag}
                  onChange={(e) => setValue("tag", e.target.value)}
                >
                  <option value="">All tags</option>
                  {(d.available_recipe_tags || []).map((value: string) => (
                    <option key={value}>{value}</option>
                  ))}
                </Select>
              </Field>
              <Field label="Planning">
                <Select
                  value={planning}
                  onChange={(e) => setValue("planning", e.target.value)}
                >
                  <option value="">All planning labels</option>
                  {(d.recipe_planning_labels || []).map((value: string) => (
                    <option key={value}>{value}</option>
                  ))}
                </Select>
              </Field>
            </div>
          </details>
          {(query || category || tag || planning || sort !== "updated") && (
            <Button variant="ghost" onClick={reset}>
              Clear filters
            </Button>
          )}
        </>
      )}
      {d.cover_notice && <Notice tone="success">{d.cover_notice}</Notice>}
      {d.cover_error_message && (
        <Notice tone="error">{d.cover_error_message}</Notice>
      )}
      <div className="recipe-grid">
        {filtered.map((family: RecipeFamily) => (
          <FamilyCard
            key={family.id}
            family={family}
            document={document}
            home={home}
          />
        ))}
      </div>
      {!filtered.length && (
        <div className="empty">
          <BookOpen size={28} />
          <h2>{families.length ? "No matching recipes" : "No recipes yet"}</h2>
          <p>
            {families.length
              ? "Try another search or filter."
              : "Create a recipe to calculate nutrition per 100 g."}
          </p>
        </div>
      )}
      {home && (
        <a className="button button-outline" href="/recipes">
          View all recipes
          <ArrowRight size={18} />
        </a>
      )}
    </>
  );
}
function HistoryPage({ document }: { document: PageDocument }) {
  const d = document.data,
    family = d.family as RecipeFamily;
  const [sort, setSort] = useState("newest");
  const versions = [...(family.versions || [])].sort((a, b) =>
    sort === "oldest"
      ? a.version_number - b.version_number
      : sort === "kcal"
        ? Number(a.kcal_per_100g) - Number(b.kcal_per_100g)
        : b.version_number - a.version_number,
  );
  const comparison = d.comparison;
  return (
    <>
      <a className="back-link" href="/recipes">
        <ArrowLeft size={16} />
        Recipes
      </a>
      <PageHeading
        title={family.title}
        description={`${family.category} · ${versions.length} saved ${versions.length === 1 ? "version" : "versions"}`}
      />
      <div className="section-heading">
        <h2>Version history</h2>
        <Field label="Sort versions">
          <Select value={sort} onChange={(e) => setSort(e.target.value)}>
            <option value="newest">Newest version first</option>
            <option value="oldest">Oldest version first</option>
            <option value="kcal">Calories: low to high</option>
          </Select>
        </Field>
      </div>
      <div className="version-ledger">
        {versions.map((version) => (
          <article className="version-row" key={version.id}>
            <div className="version-row-name">
              <div className="version-meta">
                <strong>v{version.version_number}</strong>
                <Status status={version.status} />
              </div>
              <h3>
                <a href={`/versions/${version.id}`}>{version.title}</a>
              </h3>
              <p className="muted text-xs">
                {version.updated_at
                  ? new Date(version.updated_at).toLocaleString()
                  : ""}
              </p>
            </div>
            <Metrics values={version} weight={version.final_weight_g} />
            <div className="actions">
              <a
                className="button button-outline"
                href={`/versions/${version.id}`}
              >
                Open
              </a>
              {canEdit(document) && (
                <Form
                  action={`/recipes/${family.id}/versions/${version.id}/delete`}
                  confirm={`Delete version ${version.version_number} of ${family.title}? Later version numbers will be updated.`}
                >
                  <Button
                    type="submit"
                    variant="ghost"
                    size="icon"
                    aria-label={`Delete version ${version.version_number}`}
                  >
                    <Trash2 size={18} />
                  </Button>
                </Form>
              )}
            </div>
          </article>
        ))}
      </div>
      {versions.length > 1 && (
        <section className="panel comparison-section" id="version-comparison">
          <h2>Compare versions</h2>
          <form
            method="get"
            action={`/recipes/${family.id}#version-comparison`}
            className="toolbar"
          >
            <Field label="From">
              <Select
                name="from_version"
                defaultValue={
                  comparison?.left?.id || versions[versions.length - 1].id
                }
              >
                {versions.map((v) => (
                  <option key={v.id} value={v.id}>
                    v{v.version_number} · {v.title}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="To">
              <Select
                name="to_version"
                defaultValue={comparison?.right?.id || versions[0].id}
              >
                {versions.map((v) => (
                  <option key={v.id} value={v.id}>
                    v{v.version_number} · {v.title}
                  </option>
                ))}
              </Select>
            </Field>
            <Button type="submit">Compare</Button>
          </form>
          {comparison && (
            <>
              <div className="comparison-metrics">
                {comparison.metrics.map((metric: any) => (
                  <div key={metric.label}>
                    <h3>{metric.label}</h3>
                    <p>
                      {formatNumber(metric.left, metric.precision)} →{" "}
                      {formatNumber(metric.right, metric.precision)}{" "}
                      <small>{metric.unit}</small>
                    </p>
                    <span className="muted">
                      Change: {Number(metric.delta) > 0 ? "+" : ""}
                      {formatNumber(metric.delta, metric.precision)}
                    </span>
                  </div>
                ))}
              </div>
              <h3>Ingredient changes</h3>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Ingredient</th>
                      <th>Before (g)</th>
                      <th>After (g)</th>
                      <th>Change (g)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {comparison.ingredients.map((row: any) => (
                      <tr key={row.name}>
                        <th>{row.name}</th>
                        <td>{formatNumber(row.left_mass_g)}</td>
                        <td>{formatNumber(row.right_mass_g)}</td>
                        <td>{formatNumber(row.delta_g)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <h3>Cooking instructions</h3>
              <div className="comparison-instructions">
                <section>
                  <h4>v{comparison.left.version_number}</h4>
                  <p className="instruction-source">
                    {comparison.left.comment || "No instructions saved."}
                  </p>
                </section>
                <section>
                  <h4>v{comparison.right.version_number}</h4>
                  <p className="instruction-source">
                    {comparison.right.comment || "No instructions saved."}
                  </p>
                </section>
              </div>
            </>
          )}
        </section>
      )}
    </>
  );
}
function ReadVersion({ document }: { document: PageDocument }) {
  const d = document.data,
    v = d.version as RecipeVersion,
    family = v.family;
  const [totals, setTotals] = useState(false),
    [copied, setCopied] = useState("");
  const confirmed = v.status === "confirmed";
  const exportCurrent =
    d.fatsecret_export?.status === "success" &&
    d.fatsecret_export?.fatsecret_food_id;
  return (
    <>
      <ChannelReview document={document} />
      <a className="back-link" href={`/recipes/${v.recipe_family_id}`}>
        <ArrowLeft size={16} />
        Version history
      </a>
      <PageHeading
        title={v.title}
        description={`${family?.category || ""} · Version ${v.version_number}`}
      >
        <a href={`/versions/${v.id}?cook=1`} className="button button-outline">
          <BookOpen size={18} /> Cooking view
        </a>
        {canEdit(document) && (
          <a
            href={`/versions/${v.id}?edit=1`}
            className="button button-primary"
          >
            Edit recipe
          </a>
        )}
      </PageHeading>
      <div className="version-meta">
        <Status status={v.status} />
        <span>Saved nutrition per 100 g cooked</span>
        {family?.is_archived && <span className="badge">Archived</span>}
      </div>
      <div className="tag-list">
        {[
          ...(family?.tag_names || []),
          ...(family?.planning_label_names || []),
        ].map((label) => (
          <span className="badge" key={label}>
            {label}
          </span>
        ))}
      </div>
      {family?.cover_url && (
        <img className="read-cover" src={family.cover_url} alt={v.title} />
      )}
      <section className="panel">
        <Metrics values={v} weight={v.final_weight_g} />
        <Button variant="ghost" onClick={() => setTotals(true)}>
          View recipe totals
        </Button>
      </section>
      <div className="read-layout">
        <div>
          <section className="panel">
            <h2>Cooking instructions</h2>
            {d.instruction_display_html ? (
              <div
                className="rich-instructions"
                dangerouslySetInnerHTML={{ __html: d.instruction_display_html }}
              />
            ) : (
              <p className="muted">No cooking instructions saved.</p>
            )}
          </section>
          <section className="panel">
            <h2>Ingredients</h2>
            <ul className="ingredient-read-list">
              {v.ingredients?.map((row: any, i: number) => (
                <li key={row.id || i}>
                  <div>
                    <strong>{row.resolved_name || row.raw_text}</strong>
                    {row.food_item_id && (
                      <a
                        className="muted text-xs"
                        href={`/foods/${row.food_item_id}`}
                      >
                        View food
                      </a>
                    )}
                    {row.needs_clarification && (
                      <Notice tone="warning">
                        {row.clarification_reason || "Needs clarification"}
                      </Notice>
                    )}
                  </div>
                  <span className="numeric">{formatNumber(row.mass_g)} g</span>
                  <div className="read-ingredient-nutrition">
                    <Metrics values={d.foods?.[row.food_item_id] || {}} />
                    <p className="nutrition-note">
                      Food nutrition per 100 g ·{" "}
                      {formatNumber(row.kcal_contribution, 0)} kcal contributed
                      to recipe
                    </p>
                  </div>
                </li>
              ))}
            </ul>
          </section>
        </div>
        <aside>
          <section className="panel">
            <h2>Share and export</h2>
            <h3>Telegram</h3>
            <details>
              <summary>Message preview</summary>
              <pre className="message-preview">{d.telegram_preview_text}</pre>
              <Button
                variant="outline"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(
                      d.telegram_preview_text,
                    );
                    setCopied("Copied");
                  } catch {
                    setCopied("Copy unavailable. Select and copy the preview.");
                  }
                }}
              >
                Copy preview
              </Button>
              <p role="status">{copied}</p>
            </details>
            {d.telegram_is_stale && (
              <Notice tone="warning">
                The channel post contains an earlier revision.
              </Notice>
            )}
            {d.telegram_outbox && (
              <p className="muted">Telegram job: {d.telegram_outbox.status}</p>
            )}
            {canEdit(document) &&
            confirmed &&
            document.capabilities.telegram ? (
              <Form action={`/versions/${v.id}/post-to-telegram`}>
                <Button type="submit">
                  {d.telegram_post
                    ? "Update Telegram post"
                    : "Post to Telegram"}
                </Button>
              </Form>
            ) : (
              <p className="muted">
                {!confirmed
                  ? "Confirm the recipe before posting."
                  : "Posting requires a configured private channel and member access."}
              </p>
            )}
            <hr />
            <h3>FatSecret</h3>
            {d.fatsecret_export && (
              <Status status={d.fatsecret_export.status} />
            )}{" "}
            {d.fatsecret_export?.error_message && (
              <Notice tone="error">{d.fatsecret_export.error_message}</Notice>
            )}
            {d.fatsecret_has_history && !exportCurrent && (
              <Notice tone="warning">
                A previous recipe revision was exported. Export this revision to
                update it.
              </Notice>
            )}
            {exportCurrent && (
              <>
                <p>Current revision exported.</p>
                <a
                  className="button button-outline"
                  href={
                    d.fatsecret_export.diary_url ||
                    `https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=${encodeURIComponent(d.fatsecret_export.fatsecret_food_id)}`
                  }
                  target="_blank"
                  rel="noreferrer"
                >
                  Open in FatSecret
                </a>
              </>
            )}
            {canEdit(document) &&
              confirmed &&
              document.capabilities.fatsecret_export && (
                <>
                  <Form action={`/versions/${v.id}/export-fatsecret`}>
                    <Button type="submit" variant="outline">
                      Export to FatSecret
                    </Button>
                  </Form>
                  <Form action={`/versions/${v.id}/fatsecret-diary`}>
                    <Field label="Add 100 g to your FatSecret diary">
                      <Select name="meal">
                        <option value="breakfast">Breakfast</option>
                        <option value="lunch">Lunch</option>
                        <option value="dinner">Dinner</option>
                      </Select>
                    </Field>
                    <Button type="submit" variant="outline">
                      Add to FatSecret
                    </Button>
                  </Form>
                </>
              )}
            {!document.capabilities.fatsecret_export && (
              <p className="muted">FatSecret export is unavailable.</p>
            )}
          </section>
          {canEdit(document) && !confirmed && (
            <section className="panel">
              <h2>Recipe workflow</h2>
              <Form action={`/versions/${v.id}/calculate`}>
                <Button type="submit" variant="outline">
                  Recalculate
                </Button>
              </Form>
              <Form
                action={`/versions/${v.id}/confirm`}
                confirm="Confirm this recipe and its calculated nutrition?"
              >
                <Button type="submit">Confirm recipe</Button>
              </Form>
            </section>
          )}
        </aside>
      </div>
      <Dialog open={totals} onOpenChange={setTotals} title="Recipe totals">
        <dl className="detail-list">
          {[
            ["total_kcal", "Calories", "kcal"],
            ["total_protein_g", "Protein", "g"],
            ["total_fat_g", "Fat", "g"],
            ["total_carbs_g", "Carbs", "g"],
            ["total_fiber_g", "Fibre", "g"],
          ].map(([key, label, unit]) => (
            <div key={key}>
              <dt>{label}</dt>
              <dd>
                {formatNumber(v[key])} {unit}
              </dd>
            </div>
          ))}
        </dl>
      </Dialog>
    </>
  );
}
export default function Recipes({ document }: { document: PageDocument }) {
  if (document.page === "recipe_detail")
    return <HistoryPage document={document} />;
  if (document.page === "version_detail")
    return new URLSearchParams(window.location.search).get("cook") === "1" ? (
      <Cooking document={document} />
    ) : (
      <ReadVersion document={document} />
    );
  return <Catalogue document={document} home={document.page === "dashboard"} />;
}

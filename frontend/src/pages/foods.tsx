import { useState } from "react";
import { ArrowDown, ArrowUp } from "lucide-react";
import { useCatalogueState } from "../hooks/use-catalogue-state";
import "./foods.css";
import type { PageDocument } from "../types";
import { formatFoodNutrient } from "../lib/nutrition-format";
import {
  Button,
  Input,
  Select,
  Field,
  Dialog,
  Form,
  Notice,
  PageHeading,
} from "../ui";

type RecordData = Record<string, any>;
const nutrients = [
  ["kcal_per_100g", "Calories (kcal)"],
  ["protein_per_100g", "Protein (g)"],
  ["fat_per_100g", "Fat (g)"],
  ["carbs_per_100g", "Carbs (g)"],
  ["fiber_per_100g", "Fibre (g, optional)"],
];
function NutritionFields({ food = {} }: { food?: RecordData }) {
  return (
    <fieldset>
      <legend>Nutrition per 100 g</legend>
      <div className="field-grid">
        {nutrients.map(([name, label]) => (
          <Field key={name} label={label}>
            <Input
              name={name}
              inputMode="decimal"
              defaultValue={food[name] ?? ""}
              required={name !== "fiber_per_100g"}
            />
          </Field>
        ))}
      </div>
    </fieldset>
  );
}
function FoodFields({
  data,
  food = {},
  create = false,
}: {
  data: RecordData;
  food?: RecordData;
  create?: boolean;
}) {
  return (
    <>
      <fieldset>
        <legend>Food details</legend>
        <div className="field-grid">
          <Field label="Name">
            <Input
              name="canonical_name"
              defaultValue={food.canonical_name ?? ""}
              required
            />
          </Field>
          <Field label="Emoji">
            <Input
              name="emoji"
              defaultValue={food.emoji ?? data.default_emoji ?? "🍽️"}
            />
          </Field>
          {["category", "state", ...(create ? ["source"] : [])].map((name) => (
            <Field key={name} label={name[0].toUpperCase() + name.slice(1)}>
              <Select
                name={name}
                defaultValue={
                  food[name] ??
                  (name === "category" ? data.default_category : undefined)
                }
              >
                {(
                  data[name === "category" ? "categories" : `${name}s`] ?? []
                ).map((value: string) => (
                  <option key={value} value={value}>
                    {value}
                  </option>
                ))}
              </Select>
            </Field>
          ))}
          {!create && (
            <label>
              <input
                type="checkbox"
                name="is_ambiguous"
                value="true"
                defaultChecked={food.is_ambiguous}
              />{" "}
              Canonical name needs clarification
            </label>
          )}
        </div>
      </fieldset>
      <NutritionFields food={food} />
    </>
  );
}
function FoodComparison({
  foods,
  targetId,
}: {
  foods: RecordData[];
  targetId?: string;
}) {
  const columns = nutrients.filter(
    ([key]) =>
      key !== "fiber_per_100g" || foods.some((food) => food[key] != null),
  );
  return (
    <div className="table-wrap">
      <table className="data-table">
        <thead>
          <tr>
            <th>Food</th>
            <th>kcal</th>
            <th>Protein</th>
            <th>Fat</th>
            <th>Carbs</th>
            {columns.some(([key]) => key === "fiber_per_100g") && (
              <th>Fibre</th>
            )}
          </tr>
        </thead>
        <tbody>
          {foods.map((food) => (
            <tr key={food.id}>
              <td>
                <a href={`/foods/${food.id}`}>{food.canonical_name}</a>
                {food.id === targetId && (
                  <span className="badge">Suggested target</span>
                )}
              </td>
              {columns.map(([key]) => (
                <td key={key}>{formatFoodNutrient(food[key], key)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export { FoodComparison };
function Catalog({ document }: { document: PageDocument }) {
  const d = document.data;
  const writable = ["admin", "member"].includes(document.user?.role ?? "");
  const [open, setOpen] = useState(false);
  const { state, setValue, reset } = useCatalogueState(
    document.user?.id,
    "foods",
    {
      q: "",
      category: "",
      sort: "name",
      direction: "asc",
    },
  );
  const sortKeys: Record<string, string> = {
    name: "canonical_name",
    category: "category",
    kcal: "kcal_per_100g",
    protein: "protein_per_100g",
    fat: "fat_per_100g",
    carbs: "carbs_per_100g",
    fibre: "fiber_per_100g",
  };
  const sort = Object.hasOwn(sortKeys, state.sort) ? state.sort : "name";
  const descending = state.direction === "desc";
  const query = state.q.trim().toLowerCase();
  const foods = [...(d.foods ?? [])]
    .filter(
      (food: RecordData) =>
        (!state.category || food.category === state.category) &&
        [
          food.canonical_name,
          food.category,
          food.state,
          food.source,
          ...(food.aliases ?? []).map((alias: RecordData | string) =>
            typeof alias === "string" ? alias : alias.alias,
          ),
        ]
          .join(" ")
          .toLowerCase()
          .includes(query),
    )
    .sort((a, b) => {
      const key = sortKeys[sort];
      // Unknown fibre stays last in either direction; rounding is display-only.
      if (a[key] == null || b[key] == null) {
        if (a[key] == null && b[key] == null) return 0;
        return a[key] == null ? 1 : -1;
      }
      const result = ["name", "category"].includes(sort)
        ? String(a[key]).localeCompare(String(b[key]))
        : Number(a[key]) - Number(b[key]);
      return descending ? -result : result;
    });
  function sortColumn(key: string) {
    if (sort === key) setValue("direction", descending ? "asc" : "desc");
    else {
      setValue("sort", key);
      setValue("direction", "asc");
    }
  }
  const catalogueNutrients = [
    ["kcal_per_100g", "kcal", "kcal"],
    ["protein_per_100g", "Protein (g)", "protein"],
    ["fat_per_100g", "Fat (g)", "fat"],
    ["carbs_per_100g", "Carbs (g)", "carbs"],
    ["fiber_per_100g", "Fibre (g)", "fibre"],
  ];
  return (
    <>
      <PageHeading
        title="Foods and synonyms"
        description="Search local foods used for gram-based recipe nutrition."
      >
        {writable && <Button onClick={() => setOpen(true)}>Add food</Button>}
      </PageHeading>
      <nav className="toolbar food-catalogue-views" aria-label="Catalog status">
        {["active", "archived", "all"].map((view) => (
          <a
            key={view}
            href={`/foods?view=${view}`}
            aria-current={d.catalog_view === view ? "page" : undefined}
          >
            {view[0].toUpperCase() + view.slice(1)}
          </a>
        ))}
      </nav>
      {d.error && <Notice tone="error">{d.error}</Notice>}
      <section className="food-catalogue" aria-label="Food catalog">
        <div className="toolbar food-catalogue-filters">
          <Field label="Filter foods">
            <Input
              type="search"
              value={state.q}
              onChange={(event) => setValue("q", event.target.value)}
              placeholder="Name, synonym, category, state, source"
            />
          </Field>
          <Field label="Category">
            <Select
              value={state.category}
              onChange={(event) => setValue("category", event.target.value)}
            >
              <option value="">All categories</option>
              {(d.categories ?? []).map((c: string) => (
                <option key={c}>{c}</option>
              ))}
            </Select>
          </Field>
          <Field label="Sort by">
            <Select
              value={sort}
              onChange={(event) => setValue("sort", event.target.value)}
            >
              <option value="name">Name</option>
              <option value="category">Category</option>
              <option value="kcal">Calories</option>
              <option value="protein">Protein</option>
              <option value="fat">Fat</option>
              <option value="carbs">Carbs</option>
              <option value="fibre">Fibre</option>
            </Select>
          </Field>
          <Button
            variant="outline"
            onClick={() => setValue("direction", descending ? "asc" : "desc")}
            aria-label="Reverse sort direction"
          >
            {descending ? <ArrowDown size={16} /> : <ArrowUp size={16} />}
          </Button>
          <Button variant="ghost" onClick={reset}>
            Clear filters
          </Button>
        </div>
        <div className="food-catalogue-summary">
          <p role="status">{foods.length} foods</p>
          <p className="muted">Nutrition per 100 g</p>
        </div>
        <div className="food-ledger">
          <div className="food-ledger-head">
            {[
              ["name", "Food"],
              ...catalogueNutrients.map(([, label, key]) => [key, label]),
            ].map(([key, label]) => (
              <button
                key={key}
                type="button"
                className="food-ledger-sort"
                aria-label={`Sort by ${key === "name" ? "name" : label}`}
                aria-pressed={sort === key}
                onClick={() => sortColumn(key)}
              >
                {label}
                {sort === key &&
                  (descending ? (
                    <ArrowDown size={12} aria-hidden="true" />
                  ) : (
                    <ArrowUp size={12} aria-hidden="true" />
                  ))}
              </button>
            ))}
          </div>
          {foods.map((food) => (
            <article
              className="food-ledger-row"
              key={food.id}
              aria-label={food.canonical_name}
            >
              <div className="food-ledger-identity">
                <h3>
                  <a href={`/foods/${food.id}`}>
                    {food.emoji} {food.canonical_name}
                  </a>
                  {food.is_archived && <span className="badge">archived</span>}
                </h3>
                <p className="muted">
                  {food.category} · {food.state} · {food.source} ·{" "}
                  {d.usage_map?.[food.id]?.recipe_versions ?? 0} recipes
                </p>
              </div>
              <dl className="food-ledger-nutrition">
                {catalogueNutrients.map(([key, label]) => (
                  <div
                    key={key}
                    className={
                      key === "fiber_per_100g" && food[key] == null
                        ? "food-ledger-missing"
                        : undefined
                    }
                  >
                    <dt>{label}</dt>
                    <dd>{formatFoodNutrient(food[key], key)}</dd>
                  </div>
                ))}
              </dl>
            </article>
          ))}
          {!foods.length && (
            <p className="empty">
              No matching foods. Try another search or category.
            </p>
          )}
        </div>
      </section>
      {writable && (
        <Dialog
          open={open}
          onOpenChange={setOpen}
          title="Add food"
          description="Nutrition values are stored per 100 g."
        >
          <Form action="/foods">
            <FoodFields data={d} create />
            <div className="actions">
              <Button
                type="button"
                variant="outline"
                onClick={() => setOpen(false)}
              >
                Cancel
              </Button>
              <Button type="submit">Create food</Button>
            </div>
          </Form>
        </Dialog>
      )}
    </>
  );
}
function Detail({ document }: { document: PageDocument }) {
  const d = document.data;
  const food = d.food;
  const path = `/foods/${food.id}`;
  const writable = ["admin", "member"].includes(document.user?.role ?? "");
  const revision = d.predecessor || d.successor;
  return (
    <>
      <PageHeading
        title={`${food.emoji ?? d.default_emoji ?? ""} ${food.canonical_name}`}
        description="Nutrition values are stored per 100 g and used in recipe calculations."
      >
        <a href="/foods">Back to foods</a>
      </PageHeading>
      {d.error && <Notice tone="error">{d.error}</Notice>}
      {d.notice && <Notice>{d.notice}</Notice>}
      {food.is_archived && (
        <Notice>This food is archived and hidden from new recipes.</Notice>
      )}
      {!writable && (
        <Notice>
          Read-only access. Food details and saved recipe nutrition are
          available to view.
        </Notice>
      )}
      <section className="panel">
        <h2>Food revisions</h2>
        <p>
          Nutrition corrections create a new food record so saved recipe
          versions keep their original values.
        </p>
        <div className="actions">
          {d.predecessor && (
            <a href={`/foods/${d.predecessor.id}`}>
              Previous revision · {d.predecessor.canonical_name}
            </a>
          )}
          {d.successor && (
            <a href={`/foods/${d.successor.id}`}>
              Superseded by · {d.successor.canonical_name}
            </a>
          )}
        </div>
      </section>
      <section className="panel">
        <h2>Food usage</h2>
        <dl className="toolbar">
          {[
            ["ingredient_rows", "Ingredient rows"],
            ["recipe_versions", "Recipe versions"],
            ["recipe_families", "Recipe families"],
          ].map(([key, label]) => (
            <div key={key}>
              <dt>{label}</dt>
              <dd>{d.usage?.[key] ?? 0}</dd>
            </div>
          ))}
          <div>
            <dt>Other references</dt>
            <dd>
              {Number(d.usage?.label_photos ?? 0) +
                Number(d.usage?.active_telegram_sessions ?? 0)}
            </dd>
          </div>
        </dl>
      </section>
      <section className="panel">
        <h2>Food details</h2>
        {writable ? (
          <Form action={path}>
            <FoodFields data={d} food={food} />
            <Button type="submit">Save changes</Button>
          </Form>
        ) : (
          <>
            <p>
              {food.category} · {food.state}
              {food.is_ambiguous ? " · Needs clarification" : ""}
            </p>
            <FoodComparison foods={[food]} />
          </>
        )}
      </section>
      {food.source && (
        <section className="panel">
          <h2>Source</h2>
          <p>{food.source}</p>
          {food.source_reference && (
            <p className="muted">{food.source_reference}</p>
          )}
        </section>
      )}
      <section className="panel stack">
        <h2>Synonyms</h2>
        {(food.aliases ?? []).map((alias: RecordData) =>
          writable ? (
            <div key={alias.id} className="panel">
              <Form action={`${path}/aliases/${alias.id}`}>
                <div className="field-grid">
                  <Field label="Synonym">
                    <Input name="alias" required defaultValue={alias.alias} />
                  </Field>
                  <Field label="Language">
                    <Input
                      name="language"
                      defaultValue={alias.language ?? ""}
                    />
                  </Field>
                  <label>
                    <input
                      type="checkbox"
                      name="is_default"
                      value="true"
                      defaultChecked={alias.is_default}
                    />{" "}
                    Default for this exact synonym
                  </label>
                  <label>
                    <input
                      type="checkbox"
                      name="is_ambiguous"
                      value="true"
                      defaultChecked={alias.is_ambiguous}
                    />{" "}
                    Needs clarification
                  </label>
                </div>
                <Button type="submit" variant="outline">
                  Save synonym
                </Button>
              </Form>
              <Form
                action={`${path}/aliases/${alias.id}/delete`}
                confirm={`Delete synonym “${alias.alias}”?`}
              >
                <Button type="submit" variant="destructive">
                  Delete synonym
                </Button>
              </Form>
            </div>
          ) : (
            <p key={alias.id}>
              {alias.alias}
              {alias.language ? ` (${alias.language})` : ""}
              {alias.is_default ? " · default" : ""}
              {alias.is_ambiguous ? " · ambiguous" : ""}
            </p>
          ),
        )}
        {!food.aliases?.length && <p>No synonyms.</p>}
        {writable && (
          <Form action={`${path}/aliases`}>
            <div className="field-grid">
              <Field label="Synonym">
                <Input name="alias" required />
              </Field>
              <Field label="Language">
                <Input name="language" />
              </Field>
              <label>
                <input type="checkbox" name="is_default" value="true" /> Default
                for this exact synonym
              </label>
              <label>
                <input type="checkbox" name="is_ambiguous" value="true" /> Needs
                clarification
              </label>
            </div>
            <Button type="submit">Add synonym</Button>
          </Form>
        )}
      </section>
      {!!d.recipe_links?.length && (
        <section className="panel">
          <h2>Recipe usage</h2>
          <ul>
            {d.recipe_links.map((link: any) => {
              const version = link[0] ?? link.version;
              const family = link[1] ?? link.family;
              return (
                <li key={version.id}>
                  <a href={`/versions/${version.id}`}>
                    {family.title} · version {version.version_number}
                  </a>
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {writable && (
        <section className="panel stack">
          <h2>Archive, merge, or delete</h2>
          <p>
            The selected merge target remains authoritative. Existing recipe
            totals and ingredient snapshots are preserved.
          </p>
          {revision ? (
            <Notice>
              This food belongs to a nutrition revision chain, so it cannot be
              archived, restored, merged, or permanently deleted.
            </Notice>
          ) : (
            <>
              {food.is_archived ? (
                <>
                  <Form action={`${path}/restore`}>
                    <Button type="submit">Restore food</Button>
                  </Form>
                  <Form
                    action={`${path}/delete`}
                    confirm={`Permanently delete ${food.canonical_name}?`}
                  >
                    <Field
                      label={`Type ${food.canonical_name} to permanently delete`}
                    >
                      <Input name="confirm_name" autoComplete="off" required />
                    </Field>
                    <Button
                      variant="destructive"
                      type="submit"
                      disabled={!!d.usage?.total_references}
                    >
                      Delete permanently
                    </Button>
                    {!!d.usage?.total_references && (
                      <p>
                        Food still has references and cannot be permanently
                        deleted.
                      </p>
                    )}
                  </Form>
                </>
              ) : (
                <Form
                  action={`${path}/archive`}
                  confirm={`Archive ${food.canonical_name}? It will be hidden from new recipes.`}
                >
                  <Button variant="outline" type="submit">
                    Archive food
                  </Button>
                </Form>
              )}
              {!!d.merge_targets?.length && (
                <>
                  <details>
                    <summary>Compare possible targets</summary>
                    <FoodComparison foods={[food, ...d.merge_targets]} />
                  </details>
                  <Form
                    action={`${path}/merge`}
                    confirm="Merge and permanently remove this source? The selected target remains authoritative."
                  >
                    <Field label="Surviving target">
                      <Select name="target_food_id" required defaultValue="">
                        <option value="">Choose the authoritative food</option>
                        {d.merge_targets.map((target: RecordData) => (
                          <option key={target.id} value={target.id}>
                            {target.canonical_name} ·{" "}
                            {formatFoodNutrient(
                              target.kcal_per_100g,
                              "kcal_per_100g",
                            )}{" "}
                            kcal
                          </option>
                        ))}
                      </Select>
                    </Field>
                    <Field
                      label={`Type ${food.canonical_name} to confirm the merge`}
                    >
                      <Input name="confirm_name" required autoComplete="off" />
                    </Field>
                    <Button type="submit" variant="destructive">
                      Merge and permanently remove this source
                    </Button>
                  </Form>
                </>
              )}
            </>
          )}
        </section>
      )}
    </>
  );
}
export default function Foods({ document }: { document: PageDocument }) {
  return document.page === "food_detail" ? (
    <Detail document={document} />
  ) : (
    <Catalog document={document} />
  );
}

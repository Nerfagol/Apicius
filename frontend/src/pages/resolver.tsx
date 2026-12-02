import { useState } from "react";
import type { PageDocument } from "../types";
import { jsonRequest } from "../api";
import { Button, Input, Select, Field, Form, Notice, PageHeading } from "../ui";

type Candidate = {
  name: string;
  candidate_token: string;
  kcal_per_100g: string;
  protein_per_100g: string;
  fat_per_100g: string;
  carbs_per_100g: string;
};
export default function Resolver({ document }: { document: PageDocument }) {
  const d = document.data;
  const [query, setQuery] = useState<string>(d.ingredient?.raw_name ?? "");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const action = window.location.pathname;
  async function search() {
    if (query.trim().length < 3) {
      setStatus("Enter at least 3 characters.");
      return;
    }
    setBusy(true);
    setStatus("Searching…");
    setCandidates([]);
    try {
      const payload = await jsonRequest<{ candidates: Candidate[] }>(
        `/api/foods/fatsecret/search?expression=${encodeURIComponent(query.trim())}`,
      );
      setCandidates(payload.candidates);
      setStatus(
        payload.candidates.length
          ? "Review a result before using it."
          : "No usable gram-based results.",
      );
    } catch (error) {
      setStatus(
        error instanceof Error ? error.message : "FatSecret search failed.",
      );
    } finally {
      setBusy(false);
    }
  }
  if (!["admin", "member"].includes(document.user?.role ?? ""))
    return (
      <Notice tone="error">
        Member access is required to resolve ingredients.
      </Notice>
    );
  return (
    <>
      <PageHeading
        title={`Resolve ${d.ingredient.raw_name}`}
        description={`Choose reviewed nutrition for ${d.ingredient.mass_g} g. The Telegram draft will continue automatically.`}
      >
        {d.bot_url && <a href={d.bot_url}>Return to Telegram</a>}
      </PageHeading>
      {d.error && <Notice tone="error">{d.error}</Notice>}
      {d.resolved ? (
        <section className="panel">
          <Notice tone="success">
            Food resolved. Continue in Telegram with <strong>/resume</strong>.
          </Notice>
          {d.bot_url && <a href={d.bot_url}>Return to Telegram</a>}
        </section>
      ) : (
        <>
          <section className="panel">
            <h2>Use a local food</h2>
            <Form action={action}>
              <input type="hidden" name="choice" value="local" />
              <Field label="Food">
                <Select name="food_item_id" required defaultValue="">
                  <option value="">Choose food</option>
                  {(d.foods ?? []).map((food: Record<string, any>) => (
                    <option key={food.id} value={food.id}>
                      {food.emoji} {food.canonical_name}
                    </option>
                  ))}
                </Select>
              </Field>
              <Button type="submit">Use local food</Button>
            </Form>
          </section>
          <section className="panel stack">
            <h2>Search FatSecret</h2>
            <form
              onSubmit={(event) => {
                event.preventDefault();
                void search();
              }}
              className="toolbar"
            >
              <Field label="Search">
                <Input
                  type="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </Field>
              <Button type="submit" variant="outline" disabled={busy}>
                Search
              </Button>
            </form>
            <p role="status">{status}</p>
            {candidates.map((candidate) => (
              <article className="panel" key={candidate.candidate_token}>
                <h3>{candidate.name}</h3>
                <p>
                  {candidate.kcal_per_100g} kcal · P{" "}
                  {candidate.protein_per_100g} · F {candidate.fat_per_100g} · C{" "}
                  {candidate.carbs_per_100g} per 100 g
                </p>
                <Form action={action}>
                  <input type="hidden" name="choice" value="fatsecret" />
                  <input
                    type="hidden"
                    name="fatsecret_candidate_token"
                    value={candidate.candidate_token}
                  />
                  <Button type="submit">Create local food and use</Button>
                </Form>
              </article>
            ))}
          </section>
          <section className="panel">
            <h2>Create food manually</h2>
            <Form action={action}>
              <input type="hidden" name="choice" value="manual" />
              <div className="field-grid">
                <Field label="Name">
                  <Input
                    name="manual_name"
                    defaultValue={d.ingredient.raw_name}
                    required
                  />
                </Field>
                {[
                  ["kcal", "kcal"],
                  ["protein", "Protein"],
                  ["fat", "Fat"],
                  ["carbs", "Carbs"],
                ].map(([key, label]) => (
                  <Field key={key} label={`${label} / 100 g`}>
                    <Input
                      name={`manual_${key}`}
                      type="number"
                      min="0"
                      step="0.01"
                      required
                    />
                  </Field>
                ))}
              </div>
              <Button type="submit">Create and use food</Button>
            </Form>
          </section>
        </>
      )}
    </>
  );
}

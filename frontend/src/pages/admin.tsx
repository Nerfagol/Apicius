import { useState } from "react";
import type { PageDocument } from "../types";
import { Button, Input, Select, Field, Form, Notice, PageHeading } from "../ui";
import { FoodComparison } from "./foods";

type Data = Record<string, any>;
function Users({ data: d }: { data: Data }) {
  const [query, setQuery] = useState("");
  const users = (d.users ?? []).filter((user: Data) =>
    [user.display_name, user.username, user.telegram_user_id, user.role]
      .join(" ")
      .toLowerCase()
      .includes(query.toLowerCase()),
  );
  return (
    <>
      <PageHeading
        title="Users"
        description="Manage access without changing recipe data."
      >
        <a href="/admin/integrations">Integration health</a>
      </PageHeading>
      <section className="panel stack">
        <Field label="Filter users">
          <Input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Name, username, Telegram ID, or role"
          />
        </Field>
        <p role="status">{users.length} users</p>
        {users.map((user: Data) => (
          <article key={user.id} className="panel stack">
            <h2>{user.display_name}</h2>
            <p>
              Telegram ID: {user.telegram_user_id} · Username:{" "}
              {user.username ?? "—"}
            </p>
            <Form action={`/admin/users/${user.id}`}>
              <div className="field-grid">
                <Field label={`Role for ${user.display_name}`}>
                  <Select name="role" defaultValue={user.role}>
                    {(d.roles ?? ["admin", "member", "readonly"]).map(
                      (role: string) => (
                        <option key={role}>{role}</option>
                      ),
                    )}
                  </Select>
                </Field>
                <label>
                  <input
                    type="checkbox"
                    name="is_active"
                    value="true"
                    defaultChecked={user.is_active}
                  />{" "}
                  Active
                </label>
              </div>
              <Button type="submit">Save</Button>
            </Form>
            <Form
              action={`/admin/users/${user.id}/revoke-sessions`}
              confirm={`Revoke all login sessions for ${user.display_name}?`}
            >
              <Button type="submit" variant="outline">
                Revoke sessions
              </Button>
            </Form>
          </article>
        ))}
        {!users.length && <p className="empty">No matching users.</p>}
      </section>
    </>
  );
}
function Counts({ counts }: { counts: Data }) {
  return (
    <span>
      {Object.entries(counts ?? {})
        .map(([key, count]) => `${key}: ${count}`)
        .join(" · ") || "No jobs"}
    </span>
  );
}
function Integrations({ data: d }: { data: Data }) {
  const s = d.settings ?? {};
  const configured = (key: string) =>
    s[`${key}_configured`] ? "Configured" : "Missing";
  return (
    <>
      <PageHeading
        title="Integrations"
        description="Technical health and retry controls. Secrets are never displayed."
      />
      <section className="panel">
        <h2>Application links</h2>
        <p>
          <strong>APP_BASE_URL:</strong> {s.app_base_url}
        </p>
        {d.app_url_warning && (
          <Notice tone="warning">{d.app_url_warning}</Notice>
        )}
      </section>
      <section className="panel">
        <h2>Backup and portable export</h2>
        <p>
          Download foods, synonyms, recipe families, versions, ingredients, and
          nutrition values as UTF-8 JSON.
        </p>
        <p className="muted">
          The portable export excludes users, login sessions, credentials,
          Telegram payloads, and integration audit records. Use PostgreSQL{" "}
          <code>pg_dump</code> for a complete restorable backup.
        </p>
        <a className="button" href="/admin/export/household.json" download>
          Download household data
        </a>
      </section>
      <section className="panel stack">
        <h2>Telegram</h2>
        <dl>
          <dt>Update mode</dt>
          <dd>{s.telegram_update_mode}</dd>
          <dt>Bot token</dt>
          <dd>{configured("telegram_bot_token")}</dd>
          <dt>Configured bot</dt>
          <dd>
            {s.telegram_bot_username
              ? `@${s.telegram_bot_username.replace(/^@/, "")}`
              : "Not configured"}
          </dd>
          <dt>Webhook URL</dt>
          <dd>{s.telegram_webhook_url || "Not configured"}</dd>
          <dt>Private channel</dt>
          <dd>{configured("telegram_private_channel_id")}</dd>
          <dt>Worker heartbeat</dt>
          <dd>{d.heartbeat?.at ?? "Not observed"}</dd>
          <dt>Inbox</dt>
          <dd>
            <Counts counts={d.inbox_counts} />
          </dd>
          <dt>Outbox</dt>
          <dd>
            <Counts counts={d.outbox_counts} />
          </dd>
        </dl>
        <Form action="/admin/integrations/test-telegram">
          <Button type="submit">Run safe Telegram check</Button>
        </Form>
        {d.diagnostic && (
          <Notice tone={d.diagnostic.ok ? "success" : "error"}>
            <p>
              {d.diagnostic.message ??
                d.diagnostic.description ??
                (d.diagnostic.ok
                  ? "Telegram check succeeded."
                  : "Telegram check failed.")}
            </p>
            {d.diagnostic.channel && (
              <p>
                <strong>Channel check:</strong> {d.diagnostic.channel} —{" "}
                {d.diagnostic.channel_membership}; posting{" "}
                {d.diagnostic.can_post_messages ? "allowed" : "not allowed"}.
              </p>
            )}
            {d.diagnostic.bot && <p>Bot: {d.diagnostic.bot}</p>}
            {d.diagnostic.checked_at && (
              <p>Checked: {d.diagnostic.checked_at}</p>
            )}
            {d.diagnostic.webhook_url && (
              <p>Webhook: {d.diagnostic.webhook_url}</p>
            )}
            {d.diagnostic.pending_updates !== undefined && (
              <p>Pending updates: {d.diagnostic.pending_updates}</p>
            )}
            {d.diagnostic.last_error && <p>{d.diagnostic.last_error}</p>}
            {d.diagnostic.error && <p>{d.diagnostic.error}</p>}
          </Notice>
        )}
      </section>
      <section className="panel">
        <h2>Optional providers</h2>
        <p>
          <strong>Gemini text:</strong>{" "}
          {s.gemini_api_key_configured ? "Configured" : "Local parser fallback"}
        </p>
        <p>
          <strong>Gemini vision:</strong>{" "}
          {s.gemini_api_key_configured ? "Configured" : "Unavailable"}
        </p>
        <p>
          <strong>FatSecret OAuth1 export:</strong>{" "}
          {s.fatsecret_consumer_key_configured &&
          s.fatsecret_consumer_secret_configured
            ? "Configured"
            : "Unavailable"}
        </p>
        <p>
          <strong>FatSecret OAuth2 lookup:</strong>{" "}
          {s.fatsecret_client_id_configured &&
          s.fatsecret_client_secret_configured
            ? "Configured"
            : "OAuth1 fallback or unavailable"}
        </p>
        <p>
          Reviewed autocomplete/search{" "}
          {s.enable_fatsecret_autocomplete ? "enabled" : "disabled"},
          custom-food export{" "}
          {s.enable_fatsecret_create_custom_food ? "enabled" : "disabled"},
          per-user diary credentials for {s.fatsecret_user_auth_count ?? 0}{" "}
          user(s).
        </p>
        <p>
          Diagnostics do not create FatSecret foods or diary entries. FatSecret
          categories and barcode lookup are intentionally unused.
        </p>
      </section>
      {["outbox", "inbox"].map(
        (queue) =>
          !!d[`failed_${queue}`]?.length && (
            <section className="panel stack" key={queue}>
              <h2>
                {queue === "outbox"
                  ? "Failed Telegram jobs"
                  : "Failed Telegram updates"}
              </h2>
              {d[`failed_${queue}`].map((job: Data) => (
                <article className="panel" key={job.id}>
                  <h3>{job.event_type ?? `Update ${job.update_id}`}</h3>
                  <p>{job.last_error || "No error details"}</p>
                  <p>Attempts: {job.attempts}</p>
                  <Form
                    action={`/admin/integrations/${queue}/${job.id}/retry`}
                    confirm="Retry this Telegram job? It may perform the originally queued action."
                  >
                    <Button type="submit">Retry</Button>
                  </Form>
                </article>
              ))}
            </section>
          ),
      )}
    </>
  );
}
function Reviews({ data: d }: { data: Data }) {
  return (
    <>
      <PageHeading
        title="Food integrity reviews"
        description="Monthly deterministic checks reviewed by Gemini. Nothing changes until an administrator confirms it."
      >
        <Form action="/admin/food-reviews/run">
          <Button type="submit">Run this month’s review</Button>
        </Form>
      </PageHeading>
      <section className="panel">
        {d.runs?.length ? (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  {[
                    "Period",
                    "Status",
                    "Candidates",
                    "Proposals",
                    "Model",
                    "Updated",
                  ].map((name) => (
                    <th key={name}>{name}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {d.runs.map((run: Data) => (
                  <tr key={run.id}>
                    <td>
                      <a href={`/admin/food-reviews/${run.id}`}>
                        {run.period_key}
                      </a>
                    </td>
                    <td>{run.status}</td>
                    <td>{run.candidate_count}</td>
                    <td>{run.proposal_count}</td>
                    <td>{run.model || "Not started"}</td>
                    <td>{run.updated_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="empty">
            <strong>No reviews yet</strong>
            <p>
              The maintenance service schedules one after 09:00 on the first day
              of each month.
            </p>
          </div>
        )}
      </section>
    </>
  );
}
function ReviewDetail({ data: d }: { data: Data }) {
  const run = d.run;
  return (
    <>
      <PageHeading
        title="Monthly review"
        description={`${run.period_key} · ${run.candidate_count} deterministic candidates · ${run.proposal_count} Gemini proposals · ${run.status}`}
      >
        <a href="/admin/food-reviews">All reviews</a>
      </PageHeading>
      {d.notice && <Notice>{d.notice}</Notice>}
      {d.error && <Notice tone="error">{d.error}</Notice>}
      {run.status === "failed" && (
        <section className="panel">
          <h2>Gemini review failed</h2>
          <p>{run.error_message}</p>
          <p>
            The deterministic candidates below were retained. No catalog
            mutations occurred.
          </p>
          <Form action={`/admin/food-reviews/${run.id}/retry`}>
            <Button type="submit">Retry Gemini review</Button>
          </Form>
        </section>
      )}
      <section className="panel">
        <details>
          <summary>
            Deterministic candidate evidence ({d.candidate_groups?.length ?? 0})
          </summary>
          {(d.candidate_groups ?? []).map((group: Data, index: number) => (
            <article key={index}>
              <h3>{group.candidate_kind.replaceAll("_", " ")}</h3>
              <p>
                {typeof group.evidence === "string"
                  ? group.evidence
                  : JSON.stringify(group.evidence)}
              </p>
              <ul>
                {(group.foods ?? []).map((food: Data) => (
                  <li key={food.id}>
                    <a href={`/foods/${food.id}`}>{food.name}</a> ·{" "}
                    {food.nutrition_per_100g?.kcal} kcal
                    {food.archived ? " · archived" : ""}
                  </li>
                ))}
              </ul>
            </article>
          ))}
          {!d.candidate_groups?.length && (
            <p>No deterministic concerns were found.</p>
          )}
        </details>
      </section>
      <section className="stack" aria-label="Gemini proposals">
        {(d.proposals ?? []).map((proposal: Data) => {
          const actionable = [
            "exact_duplicate_merge",
            "semantic_duplicate_merge",
            "archive_candidate",
          ].includes(proposal.kind);
          const confirming =
            String(d.confirm_proposal_id ?? "") === String(proposal.id);
          const ids = [
            ...new Set([
              ...proposal.source_food_ids,
              ...(proposal.suggested_target_id
                ? [proposal.suggested_target_id]
                : []),
            ]),
          ];
          const discussion = d.discussion_by_proposal?.[proposal.id] ?? [];
          return (
            <article
              className="panel stack"
              id={`proposal-${proposal.id}`}
              key={`${proposal.id}-${proposal.revision}`}
            >
              <header>
                <p className="muted">{proposal.kind.replaceAll("_", " ")}</p>
                <h2>
                  Confidence {Math.round(Number(proposal.confidence) * 100)}%
                </h2>
                <span className="badge">{proposal.status}</span>
              </header>
              <p>{proposal.reasoning}</p>
              <FoodComparison
                foods={ids
                  .map((id) => d.proposal_food_map?.[String(id)])
                  .filter(Boolean)}
                targetId={proposal.suggested_target_id}
              />
              {!!proposal.warnings?.length && (
                <aside>
                  <strong>Warnings</strong>
                  <ul>
                    {proposal.warnings.map((warning: string, index: number) => (
                      <li key={index}>{warning}</li>
                    ))}
                  </ul>
                </aside>
              )}
              {!!discussion.length && (
                <details>
                  <summary>Discussion history</summary>
                  <ol>
                    {discussion.map((message: Data, index: number) => (
                      <li key={message.id ?? index}>
                        <strong>{message.role}:</strong> {message.content}
                      </li>
                    ))}
                  </ol>
                </details>
              )}
              {proposal.error_message && (
                <Notice tone="error">{proposal.error_message}</Notice>
              )}
              {proposal.status === "pending" && (
                <div className="actions">
                  {actionable && (
                    <Form
                      action={`/admin/food-reviews/proposals/${proposal.id}/approve`}
                    >
                      <input
                        type="hidden"
                        name="revision"
                        value={proposal.revision}
                      />
                      {confirming ? (
                        <>
                          <input type="hidden" name="confirmed" value="true" />
                          <strong>Final confirmation</strong>
                          <p>
                            Execute this {proposal.kind.replaceAll("_", " ")}{" "}
                            now? Gemini cannot perform this action itself.
                          </p>
                          <a
                            href={`/admin/food-reviews/${run.id}#proposal-${proposal.id}`}
                          >
                            Cancel
                          </a>
                          <Button type="submit" variant="destructive">
                            Confirm and execute
                          </Button>
                        </>
                      ) : (
                        <Button type="submit">Approve</Button>
                      )}
                    </Form>
                  )}
                  <Form
                    action={`/admin/food-reviews/proposals/${proposal.id}/reject`}
                  >
                    <input
                      type="hidden"
                      name="revision"
                      value={proposal.revision}
                    />
                    <Button type="submit" variant="outline">
                      Reject
                    </Button>
                  </Form>
                </div>
              )}
            </article>
          );
        })}
        {!d.proposals?.length && (
          <section className="panel empty">
            <strong>No Gemini proposals</strong>
            <p>The candidate evidence remains available for manual review.</p>
          </section>
        )}
      </section>
    </>
  );
}
export default function Admin({ document }: { document: PageDocument }) {
  if (document.user?.role !== "admin")
    return <Notice tone="error">Administrator access is required.</Notice>;
  if (document.page === "admin_users") return <Users data={document.data} />;
  if (document.page === "admin_integrations")
    return <Integrations data={document.data} />;
  if (document.page === "admin_food_review_detail")
    return <ReviewDetail data={document.data} />;
  return <Reviews data={document.data} />;
}

import { Notice } from "../ui";
/** These fields are the existing version_detail page DTO, shared with the saved view. */
export function EditorSyncNotices({ data }: { data: Record<string, any> }) {
  const outbox = data.telegram_outbox?.status;
  return (
    <div className="editor-sync-notices">
      {outbox === "pending" || outbox === "processing" ? (
        <Notice>Telegram channel update is queued.</Notice>
      ) : outbox === "succeeded" ? (
        <Notice tone="success">Telegram channel update succeeded.</Notice>
      ) : outbox === "failed" ? (
        <Notice tone="error">
          Telegram channel update failed. An administrator can retry it from
          Integrations.
        </Notice>
      ) : null}
      {(data.telegram_is_stale ||
        (data.fatsecret_has_history && !data.fatsecret_success)) && (
        <Notice tone="warning">
          This version was updated locally. Synchronize the outdated external
          copies when you are ready.
        </Notice>
      )}
    </div>
  );
}

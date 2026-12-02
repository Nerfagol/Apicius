import { useState } from "react";
import { completeMutation } from "../api";
import { canEdit, type PageDocument, type RecipeVersion } from "../types";
import { Button, Dialog, Form } from "../ui";

export default function ChannelReview({
  document,
}: {
  document: PageDocument;
}) {
  const [dismissed, setDismissed] = useState(false);
  const version = document.data.version as RecipeVersion | undefined;
  const requested =
    new URLSearchParams(window.location.search).get("review_channel") === "1";
  if (
    dismissed ||
    !requested ||
    !canEdit(document) ||
    version?.status !== "confirmed" ||
    !document.capabilities.telegram
  )
    return null;

  function close() {
    const url = new URL(window.location.href);
    url.searchParams.delete("review_channel");
    window.history.replaceState(
      window.history.state,
      "",
      url.pathname + url.search + url.hash,
    );
    setDismissed(true);
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && close()}
      title="Review channel post"
      description="Your recipe is saved. Review the message before posting to the channel. Cancel keeps your saved recipe without posting."
    >
      <p className="muted">
        {version.title} · Version {version.version_number}
      </p>
      <pre className="message-preview" data-testid="channel-review-preview">
        {document.data.telegram_preview_text}
      </pre>
      <Form
        action={`/versions/${version.id}/post-to-telegram`}
        onComplete={(result) => {
          close();
          completeMutation(result);
        }}
      >
        <div className="actions">
          <Button variant="outline" type="button" onClick={close}>
            Cancel
          </Button>
          <Button type="submit">
            {document.data.telegram_post
              ? "Update channel post"
              : "Post to channel"}
          </Button>
        </div>
      </Form>
    </Dialog>
  );
}

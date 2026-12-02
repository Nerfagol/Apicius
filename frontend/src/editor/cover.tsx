import { useEffect, useRef, useState } from "react";
import { ImagePlus } from "lucide-react";
import { jsonRequest } from "../api";
import { Button, Dialog, Input } from "../ui";
import { foodName, type EditorState } from "./model";
type Candidate = { token: string; preview_url: string };
export function Cover({
  state,
  onChange,
  savedUrl,
  available,
  isNew,
}: {
  state: EditorState;
  onChange: (token: string) => void;
  savedUrl: string;
  available: boolean;
  isNew: boolean;
}) {
  const [open, setOpen] = useState(false),
    [candidate, setCandidate] = useState<Candidate | null>(null),
    [busy, setBusy] = useState(""),
    [error, setError] = useState("");
  const epoch = useRef(0),
    selected = useRef(state.cover),
    candidateRef = useRef<Candidate | null>(null);
  selected.current = state.cover;
  candidateRef.current = candidate;
  const preview = state.cover
    ? `/api/recipes/cover/preview?token=${encodeURIComponent(state.cover)}`
    : savedUrl;
  const discard = (token?: string) => {
    if (token && token !== selected.current)
      void jsonRequest("/api/recipes/cover/discard", {
        method: "POST",
        keepalive: true,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      }).catch(() => {});
  };
  function close() {
    epoch.current++;
    discard(candidateRef.current?.token);
    setOpen(false);
    setBusy("");
    setError("");
    setCandidate(null);
  }
  useEffect(
    () => () => {
      epoch.current++;
      discard(candidateRef.current?.token);
    },
    [],
  );
  const title = useRef(state.title);
  useEffect(() => {
    if (title.current !== state.title) {
      title.current = state.title;
      epoch.current++;
      setBusy("");
    }
  }, [state.title]);
  async function request(url: string, init: RequestInit) {
    const current = ++epoch.current;
    setBusy(
      url.endsWith("generate")
        ? "Generating image with Gemini…"
        : "Preparing image…",
    );
    setError("");
    try {
      const result = await jsonRequest<Candidate>(url, init);
      if (current !== epoch.current) {
        discard(result.token);
        return;
      }
      discard(candidateRef.current?.token);
      setCandidate(result);
    } catch (e) {
      if (current === epoch.current) setError((e as Error).message);
    } finally {
      if (current === epoch.current) setBusy("");
    }
  }
  function upload(file?: File) {
    if (!file) return;
    if (
      !["image/jpeg", "image/png", "image/webp"].includes(file.type) ||
      file.size > 10 * 1024 * 1024
    ) {
      setError("Choose a JPEG, PNG or WebP image up to 10 MB.");
      return;
    }
    const body = new FormData();
    body.set("photo", file);
    void request("/api/recipes/cover/upload", { method: "POST", body });
  }
  function generate() {
    void request("/api/recipes/cover/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: state.title.trim(),
        category: state.category,
        ingredients: state.rows
          .filter((row) => row.food && Number(row.mass) > 0)
          .map((row) => ({ name: foodName(row.food!), mass_g: row.mass })),
        cooking_instructions: state.instructions || null,
      }),
    });
  }
  return (
    <div className="editor-cover">
      <Button
        type="button"
        variant="outline"
        onClick={() => {
          setCandidate(
            state.cover ? { token: state.cover, preview_url: preview } : null,
          );
          setOpen(true);
        }}
      >
        <ImagePlus size={16} aria-hidden="true" />
        {preview ? "Change image" : "Add image"}
      </Button>
      {preview && (
        <div className="editor-cover-selection">
          <img src={preview} alt="Selected recipe image" />
          <span>
            {state.cover
              ? "Image ready · saved with recipe"
              : "Current recipe image"}
          </span>
          {state.cover && (
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                const old = state.cover;
                selected.current = "";
                onChange("");
                discard(old);
              }}
            >
              Undo selection
            </Button>
          )}
        </div>
      )}
      <Dialog
        open={open}
        onOpenChange={(value) => {
          if (!value) close();
        }}
        title="Recipe image"
        description="Choose a photo or generate one. It will be saved with your recipe."
      >
        {!isNew && <p>This image is shared across this recipe’s versions.</p>}
        {candidate?.preview_url || savedUrl ? (
          <img
            className="editor-cover-preview"
            src={candidate?.preview_url || savedUrl}
            alt="Recipe image preview"
          />
        ) : (
          <p>No image selected</p>
        )}
        <label className="field">
          Upload image
          <Input
            type="file"
            accept="image/jpeg,image/png,image/webp"
            disabled={!!busy}
            onChange={(e) => upload(e.target.files?.[0])}
          />
        </label>
        <p>JPEG, PNG or WebP · up to 10 MB</p>
        <Button
          type="button"
          variant="outline"
          disabled={!!busy || !available || !state.title.trim()}
          onClick={generate}
        >
          Generate with Gemini
        </Button>
        <p>
          {!available
            ? "Gemini image generation is not configured."
            : !state.title.trim()
              ? "Enter a recipe name to generate an image."
              : "Uses your recipe name, ingredients and instructions."}
        </p>
        <p role="status">
          {busy ||
            (candidate
              ? "Image ready. Choose Use image to add it to this recipe."
              : "")}
        </p>
        {error && (
          <p role="alert" className="editor-error">
            {error}
          </p>
        )}
        <div className="editor-dialog-actions">
          <Button type="button" variant="outline" onClick={close}>
            Cancel
          </Button>
          <Button
            type="button"
            disabled={!!busy || !candidate}
            onClick={() => {
              if (!candidate) return;
              const old = state.cover;
              selected.current = candidate.token;
              onChange(candidate.token);
              discard(old);
              close();
            }}
          >
            Use image
          </Button>
        </div>
      </Dialog>
    </div>
  );
}

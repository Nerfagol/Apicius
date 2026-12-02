import {
  forwardRef,
  useId,
  useState,
  type ComponentProps,
  type FormEvent,
  type ReactNode,
} from "react";
import { LoaderCircle } from "lucide-react";
import { Button } from "./components/ui/button";
import { Dialog } from "./components/ui/dialog";
import { completeMutation, submitForm } from "./api";
import type { PageDocument, RedirectResult } from "./types";
export { Button, Dialog };
export const Input = forwardRef<HTMLInputElement, ComponentProps<"input">>(
  ({ className = "", ...props }, ref) => (
    <input ref={ref} className={`input ${className}`} {...props} />
  ),
);
export const Select = forwardRef<HTMLSelectElement, ComponentProps<"select">>(
  ({ className = "", ...props }, ref) => (
    <select ref={ref} className={`input ${className}`} {...props} />
  ),
);
export const Textarea = forwardRef<
  HTMLTextAreaElement,
  ComponentProps<"textarea">
>(({ className = "", ...props }, ref) => (
  <textarea ref={ref} className={`input textarea ${className}`} {...props} />
));
export function Field({
  label,
  children,
  error,
  className = "",
}: {
  label: ReactNode;
  children: ReactNode;
  error?: string;
  className?: string;
}) {
  return (
    <label className={`field ${className}`}>
      <span>{label}</span>
      {children}
      {error && <span className="field-error">{error}</span>}
    </label>
  );
}
export function Notice({
  children,
  tone = "info",
}: {
  children: ReactNode;
  tone?: string;
}) {
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={`notice notice-${tone}`}
    >
      {children}
    </div>
  );
}
export function PageHeading({
  title,
  description,
  children,
}: {
  title: string;
  description?: string;
  children?: ReactNode;
}) {
  return (
    <header className="page-heading">
      <div>
        <h1>{title}</h1>
        {description && <p className="muted">{description}</p>}
      </div>
      {children && <div className="actions">{children}</div>}
    </header>
  );
}
export function formatNumber(value: unknown, precision = 1) {
  const n = Number(value);
  return value == null || !Number.isFinite(n)
    ? "—"
    : Number(n.toFixed(precision)).toString();
}
export function Metrics({
  values,
  weight,
}: {
  values: Record<string, any>;
  weight?: string | number;
}) {
  return (
    <dl className="metrics">
      {weight !== undefined && (
        <div>
          <dt>Weight</dt>
          <dd>
            {formatNumber(weight)} <small>g</small>
          </dd>
        </div>
      )}
      {[
        ["kcal_per_100g", "kcal"],
        ["protein_per_100g", "Protein"],
        ["fat_per_100g", "Fat"],
        ["carbs_per_100g", "Carbs"],
      ].map(([key, label]) => (
        <div key={key}>
          <dt>{label}</dt>
          <dd>
            {formatNumber(values[key])}
            {key !== "kcal_per_100g" && <small> g</small>}
          </dd>
        </div>
      ))}
    </dl>
  );
}
export function Status({ status }: { status: string }) {
  return (
    <span className={`badge badge-${status}`}>
      {status.replaceAll("_", " ")}
    </span>
  );
}
export function Form({
  action,
  children,
  confirm,
  className = "",
  onComplete,
  ...props
}: Omit<ComponentProps<"form">, "onSubmit" | "action"> & {
  action: string;
  confirm?: string;
  onComplete?: (value: PageDocument | RedirectResult) => void;
}) {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [confirmation, setConfirmation] = useState<FormData | null>(null);
  const errorId = useId();
  async function send(body: FormData) {
    setBusy(true);
    setError("");
    try {
      const result = await submitForm(action, body);
      setConfirmation(null);
      (onComplete || completeMutation)(result);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Please try again.");
    } finally {
      setBusy(false);
    }
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const native = event.nativeEvent as SubmitEvent;
    const body = new FormData(event.currentTarget, native.submitter);
    if (confirm) setConfirmation(body);
    else void send(body);
  }
  return (
    <>
      <form
        action={action}
        method="post"
        className={className}
        onSubmit={submit}
        aria-busy={busy}
        aria-describedby={error ? errorId : undefined}
        {...props}
      >
        <fieldset disabled={busy} className="form-fields">
          {children}
        </fieldset>
        {busy && (
          <p role="status" className="muted flex items-center gap-2">
            <LoaderCircle size={16} className="animate-spin" />
            Saving…
          </p>
        )}
        {error && (
          <div id={errorId}>
            <Notice tone="error">{error}</Notice>
          </div>
        )}
      </form>
      <Dialog
        open={confirmation !== null}
        onOpenChange={(open) => !busy && !open && setConfirmation(null)}
        title="Confirm action"
        description={confirm}
      >
        <div className="actions">
          <Button
            variant="outline"
            disabled={busy}
            onClick={() => setConfirmation(null)}
          >
            Cancel
          </Button>
          <Button
            variant="destructive"
            disabled={busy}
            onClick={() => confirmation && void send(confirmation)}
          >
            Confirm
          </Button>
        </div>
        {error && <Notice tone="error">{error}</Notice>}
      </Dialog>
    </>
  );
}

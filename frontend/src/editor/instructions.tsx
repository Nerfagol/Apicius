import { useCallback, useEffect, useRef, useState } from "react";
import { Button, Dialog, Select, Textarea } from "../ui";
import {
  Bold,
  Italic,
  List,
  ListOrdered,
  Heading2,
  Heading3,
  Code2,
  TextCursorInput,
  Expand,
  Eye,
  PencilLine,
} from "lucide-react";
import {
  cleanInstructionPaste,
  instructionDomToSource,
  instructionSourceToDom,
} from "./instruction-format";
import "./instructions.css";
const formats = [
  { label: "Bold", name: "bold", Icon: Bold },
  { label: "Italic", name: "italic", Icon: Italic },
  { label: "Bulleted list", name: "insertUnorderedList", Icon: List },
  { label: "Numbered list", name: "insertOrderedList", Icon: ListOrdered },
  { label: "Heading 2", name: "formatBlock", arg: "h2", Icon: Heading2 },
  { label: "Heading 3", name: "formatBlock", arg: "h3", Icon: Heading3 },
];
export function Instructions({
  value,
  onChange,
  disabled = false,
}: {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  const editor = useRef<HTMLDivElement | null>(null),
    previewRoot = useRef<HTMLDivElement | null>(null),
    expandButton = useRef<HTMLButtonElement>(null),
    lastValue = useRef(value),
    currentValue = useRef(value),
    selection = useRef<Range | null>(null),
    pickerSelection = useRef<Range | null>(null);
  const [source, setSource] = useState(false),
    [preview, setPreview] = useState(false),
    [expanded, setExpanded] = useState(false),
    [active, setActive] = useState<Record<string, boolean>>({});
  currentValue.current = value;
  const attachEditor = useCallback((node: HTMLDivElement | null) => {
    editor.current = node;
    if (node) {
      instructionSourceToDom(currentValue.current, node);
      lastValue.current = currentValue.current;
    }
  }, []);
  const attachPreview = useCallback((node: HTMLDivElement | null) => {
    previewRoot.current = node;
    if (node) instructionSourceToDom(currentValue.current, node);
  }, []);
  useEffect(() => {
    if (editor.current && value !== lastValue.current) {
      instructionSourceToDom(value, editor.current);
      lastValue.current = value;
    }
    if (previewRoot.current) instructionSourceToDom(value, previewRoot.current);
  }, [value, source, preview, expanded]);
  const remember = useCallback(() => {
    const range = window.getSelection(),
      root = editor.current;
    const next: Record<string, boolean> = {};
    if (
      root &&
      range?.rangeCount &&
      root.contains(range.anchorNode) &&
      root.contains(range.focusNode)
    ) {
      selection.current = range.getRangeAt(0).cloneRange();
      const anchor =
        range.anchorNode instanceof Element
          ? range.anchorNode
          : range.anchorNode?.parentElement;
      for (const format of formats) {
        if (format.arg)
          next[format.label] = Boolean(
            anchor?.closest(format.arg) &&
            root.contains(anchor.closest(format.arg)),
          );
        else {
          try {
            next[format.label] = Boolean(
              window.document.queryCommandState?.(format.name),
            );
          } catch {
            next[format.label] = false;
          }
        }
      }
    }
    setActive((previous) =>
      formats.every(
        (format) =>
          Boolean(previous[format.label]) === Boolean(next[format.label]),
      )
        ? previous
        : next,
    );
  }, []);
  useEffect(() => {
    window.document.addEventListener("selectionchange", remember);
    return () =>
      window.document.removeEventListener("selectionchange", remember);
  }, [remember]);
  function sync() {
    if (!editor.current || disabled) return;
    const next = instructionDomToSource(editor.current);
    lastValue.current = next;
    onChange(next);
  }
  function command(name: string, arg?: string, picked?: Range | null) {
    const root = editor.current;
    if (!root || disabled) return;
    const savedSelection = (picked || selection.current)?.cloneRange();
    root.focus();
    if (
      savedSelection &&
      root.contains(savedSelection.commonAncestorContainer)
    ) {
      const range = window.getSelection();
      range?.removeAllRanges();
      range?.addRange(savedSelection);
    }
    // The native style picker can clear the live selection/active UI state.
    // Query list state only after restoring the cached range in the editor.
    if (name === "formatBlock" && arg === "p") {
      for (const list of ["insertUnorderedList", "insertOrderedList"])
        if (window.document.queryCommandState?.(list))
          window.document.execCommand(list, false);
    }
    window.document.execCommand(name, false, arg);
    sync();
    remember();
  }
  function changePreview() {
    selection.current = null;
    pickerSelection.current = null;
    setActive({});
    setPreview(!preview);
  }
  function closeExpanded() {
    setExpanded(false);
    selection.current = null;
    pickerSelection.current = null;
    requestAnimationFrame(() => expandButton.current?.focus());
  }
  const body = (
    <div className="instructions-body">
      <div className="instructions-topline">
        <p id="instructions-help">
          Write the steps in the order you cook them.
        </p>
        <div className="instructions-actions">
          {!expanded && (
            <Button
              ref={expandButton}
              variant="ghost"
              disabled={disabled}
              aria-label="Expand instructions"
              onClick={() => {
                selection.current = null;
                setExpanded(true);
              }}
            >
              <Expand size={17} aria-hidden="true" />
              Expand
            </Button>
          )}
          <Button
            variant="ghost"
            aria-label={preview ? "Continue writing" : "Preview instructions"}
            aria-pressed={preview}
            onClick={changePreview}
          >
            {preview ? (
              <PencilLine size={17} aria-hidden="true" />
            ) : (
              <Eye size={17} aria-hidden="true" />
            )}
            <span className="instructions-action-label">
              {preview ? "Write" : "Preview"}
            </span>
          </Button>
        </div>
      </div>
      {preview ? (
        <section
          className="instructions-preview rich-instructions"
          role="region"
          aria-label="Instructions preview"
        >
          {value.trim() ? (
            <div ref={attachPreview} />
          ) : (
            <p className="muted">
              Add cooking instructions to preview them here.
            </p>
          )}
        </section>
      ) : (
        <>
          <div
            className="editor-toolbar"
            role="group"
            aria-label="Instruction formatting"
          >
            {expanded && !source && (
              <Select
                className="instructions-style-select"
                aria-label="Text style"
                disabled={disabled}
                value={
                  active["Heading 2"]
                    ? "h2"
                    : active["Heading 3"]
                      ? "h3"
                      : active["Bulleted list"]
                        ? "ul"
                        : active["Numbered list"]
                          ? "ol"
                          : "p"
                }
                onPointerDown={() => {
                  remember();
                  pickerSelection.current =
                    selection.current?.cloneRange() || null;
                }}
                onFocus={() => {
                  if (!pickerSelection.current)
                    pickerSelection.current =
                      selection.current?.cloneRange() || null;
                }}
                onChange={(event) => {
                  const style = event.target.value;
                  const picked = pickerSelection.current;
                  pickerSelection.current = null;
                  if (style === "ul" || style === "ol")
                    command(
                      style === "ul"
                        ? "insertUnorderedList"
                        : "insertOrderedList",
                      undefined,
                      picked,
                    );
                  else {
                    command("formatBlock", style, picked);
                  }
                }}
              >
                <option value="p">Normal text</option>
                <option value="h2">Heading</option>
                <option value="h3">Subheading</option>
                <option value="ul">Bulleted list</option>
                <option value="ol">Numbered list</option>
              </Select>
            )}
            {!source &&
              formats.map(({ label, name, arg, Icon }) => (
                <Button
                  type="button"
                  key={label}
                  title={label}
                  variant="ghost"
                  aria-label={label}
                  aria-pressed={Boolean(active[label])}
                  data-format={name}
                  disabled={disabled}
                  onMouseDown={(event) => event.preventDefault()}
                  onPointerDown={(event) => event.preventDefault()}
                  onClick={() => command(name, arg)}
                >
                  <Icon size={17} aria-hidden="true" />
                </Button>
              ))}
            <Button
              type="button"
              variant="outline"
              disabled={disabled}
              aria-pressed={source}
              aria-label={source ? "Rich text" : "Edit source"}
              title={source ? "Rich text" : "Edit source"}
              className="instructions-source-toggle"
              onClick={() => {
                setSource(!source);
                selection.current = null;
                pickerSelection.current = null;
                setActive({});
              }}
            >
              {source ? (
                <TextCursorInput size={16} aria-hidden="true" />
              ) : (
                <Code2 size={16} aria-hidden="true" />
              )}
              <span className="editor-source-text">
                {source ? "Rich text" : "Edit source"}
              </span>
            </Button>
            {expanded && (
              <Button
                type="button"
                variant="ghost"
                className="instructions-done"
                aria-label="Done writing"
                onClick={closeExpanded}
              >
                Done
              </Button>
            )}
          </div>
          {source ? (
            <Textarea
              className="instructions-source"
              aria-label="Cooking instructions source"
              aria-describedby="instructions-help"
              value={value}
              rows={expanded ? 16 : 8}
              onChange={(event) => onChange(event.target.value)}
              disabled={disabled}
            />
          ) : (
            <div className="instructions-writing">
              {!value.trim() && (
                <span className="instructions-placeholder" aria-hidden="true">
                  Describe preparation, cooking and finishing. Use lists for the
                  steps.
                </span>
              )}
              <div
                ref={attachEditor}
                role="textbox"
                aria-label="Cooking instructions"
                aria-multiline="true"
                aria-describedby="instructions-help"
                aria-readonly={disabled}
                contentEditable={!disabled}
                suppressContentEditableWarning
                className="input editor-rich-text"
                onInput={() => {
                  sync();
                  remember();
                }}
                onKeyUp={remember}
                onMouseUp={remember}
                onBlur={remember}
                onPaste={(event) => {
                  event.preventDefault();
                  if (disabled) return;
                  const html = cleanInstructionPaste(
                    event.clipboardData.getData("text/html"),
                    event.clipboardData.getData("text/plain"),
                  );
                  if (!html) return;
                  if (!event.clipboardData.getData("text/plain")) {
                    const content = window.document.createElement("template");
                    content.innerHTML = html;
                    if (!content.content.textContent?.trim()) return;
                  }
                  const selected = window.getSelection();
                  const root = editor.current;
                  if (
                    event.clipboardData.getData("text/html").trim() &&
                    root &&
                    selected?.rangeCount &&
                    root.contains(selected.anchorNode) &&
                    root.contains(selected.focusNode)
                  ) {
                    const target = selected.getRangeAt(0);
                    const container =
                      target.commonAncestorContainer instanceof Element
                        ? target.commonAncestorContainer
                        : target.commonAncestorContainer.parentElement;
                    const block = container?.closest("p,h2,h3,li,div");
                    if (block && root.contains(block)) {
                      const before = window.document.createRange(),
                        after = window.document.createRange();
                      before.selectNodeContents(block);
                      before.setEnd(target.startContainer, target.startOffset);
                      after.selectNodeContents(block);
                      after.setStart(target.endContainer, target.endOffset);
                      if (!before.toString().trim() && !after.toString().trim())
                        window.document.execCommand("formatBlock", false, "p");
                    }
                  }
                  if (!window.document.execCommand("insertHTML", false, html)) {
                    const root = editor.current,
                      range = window.getSelection();
                    if (
                      root &&
                      range?.rangeCount &&
                      root.contains(range.anchorNode) &&
                      root.contains(range.focusNode)
                    ) {
                      const target = range.getRangeAt(0),
                        template = window.document.createElement("template");
                      template.innerHTML = html;
                      const last = template.content.lastChild;
                      target.deleteContents();
                      target.insertNode(template.content);
                      if (last) {
                        target.setStartAfter(last);
                        target.collapse(true);
                        range.removeAllRanges();
                        range.addRange(target);
                      }
                    }
                  }
                  sync();
                  remember();
                }}
              />
            </div>
          )}
        </>
      )}
      <small className="editor-format-hint">
        {preview
          ? "Preview only. Save the recipe to keep your changes."
          : "Bold, italic, lists and headings supported."}
      </small>
    </div>
  );
  return (
    <div className="editor-instructions">
      {!expanded && body}
      <Dialog
        open={expanded}
        onOpenChange={(open) => {
          if (!open) closeExpanded();
        }}
        title="Expanded instructions"
        description="Write and preview your method. Changes stay in the recipe draft."
        className="instructions-expanded"
      >
        {expanded && body}
      </Dialog>
    </div>
  );
}

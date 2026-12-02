import { useState } from "react";
import { expect, test, vi } from "vitest";
import {
  fireEvent,
  render,
  screen,
  within,
  waitFor,
} from "@testing-library/react";
import { Instructions } from "./instructions";
function Workspace({ initial = "" }: { initial?: string }) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <Instructions value={value} onChange={setValue} />
      <output data-testid="source-value">{value}</output>
    </>
  );
}
test("empty guidance never becomes saved content and preview treats HTML-looking source safely", () => {
  render(
    <Workspace
      initial={"## Prepare\n<script>alert(1)</script>\n1. Cook\n2. Serve"}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Preview instructions" }));
  const preview = screen.getByRole("region", { name: "Instructions preview" });
  expect(
    within(preview).getByRole("heading", { name: "Prepare" }),
  ).toBeVisible();
  expect(preview.querySelector("script")).toBeNull();
  expect(preview.querySelectorAll("li")).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "Continue writing" }));
  expect(
    screen.getByRole("textbox", { name: "Cooking instructions" }),
  ).toBeVisible();
});
test("expanded edits are retained when closing and focus returns to Expand", async () => {
  render(<Workspace initial="Original" />);
  fireEvent.click(screen.getByRole("button", { name: "Expand instructions" }));
  const dialog = screen.getByRole("dialog", { name: "Expanded instructions" });
  const editor = within(dialog).getByRole("textbox", {
    name: "Cooking instructions",
  });
  editor.innerHTML = "<p>Updated <strong>method</strong></p>";
  fireEvent.input(editor);
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Close Expanded instructions" }),
  );
  expect(screen.getByTestId("source-value")).toHaveTextContent(
    "Updated **method**",
  );
  expect(
    screen.getByRole("textbox", { name: "Cooking instructions" }),
  ).toHaveTextContent("Updated method");
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Expand instructions" }),
    ).toHaveFocus(),
  );
});
test("formatting reflects the selection and is disabled in preview and readonly states", () => {
  const original = Object.getOwnPropertyDescriptor(
    document,
    "queryCommandState",
  );
  Object.defineProperty(document, "queryCommandState", {
    configurable: true,
    value: vi.fn((name) => name === "bold"),
  });
  try {
    const view = render(<Instructions value="**Cook**" onChange={() => {}} />);
    const editor = screen.getByRole("textbox", {
      name: "Cooking instructions",
    });
    const range = document.createRange();
    range.selectNodeContents(editor.querySelector("strong")!);
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(range);
    fireEvent.keyUp(editor);
    expect(screen.getByRole("button", { name: "Bold" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    view.rerender(
      <Instructions value="**Cook**" onChange={() => {}} disabled />,
    );
    expect(screen.getByRole("button", { name: "Bold" })).toBeDisabled();
  } finally {
    if (original)
      Object.defineProperty(document, "queryCommandState", original);
    else Reflect.deleteProperty(document, "queryCommandState");
  }
});
test("empty hint is a placeholder and source survives preview toggles", () => {
  render(<Workspace />);
  expect(
    screen.getByText(
      "Describe preparation, cooking and finishing. Use lists for the steps.",
    ),
  ).toBeVisible();
  expect(screen.getByTestId("source-value")).toBeEmptyDOMElement();
  fireEvent.click(screen.getByRole("button", { name: "Edit source" }));
  fireEvent.change(
    screen.getByRole("textbox", { name: "Cooking instructions source" }),
    { target: { value: "### Finish\nServe warm." } },
  );
  fireEvent.click(screen.getByRole("button", { name: "Preview instructions" }));
  expect(screen.getByRole("heading", { name: "Finish" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Continue writing" }));
  expect(
    screen.getByRole("textbox", { name: "Cooking instructions source" }),
  ).toHaveValue("### Finish\nServe warm.");
});

test("readonly preview never emits an edit", () => {
  const change = vi.fn();
  render(<Instructions disabled value={"Read only\n"} onChange={change} />);
  fireEvent.click(screen.getByRole("button", { name: "Preview instructions" }));
  expect(change).not.toHaveBeenCalled();
  expect(
    screen.getByRole("region", { name: "Instructions preview" }),
  ).toHaveTextContent("Read only");
});

test("preview and expansion preserve untouched source byte for byte", () => {
  const original = "4. Cook\n5. Serve\n";
  render(<Workspace initial={original} />);
  fireEvent.click(screen.getByRole("button", { name: "Preview instructions" }));
  expect(screen.getByTestId("source-value").textContent).toBe(original);
  fireEvent.click(screen.getByRole("button", { name: "Continue writing" }));
  fireEvent.click(screen.getByRole("button", { name: "Expand instructions" }));
  expect(screen.getByTestId("source-value").textContent).toBe(original);
});

test.each([
  '<img src="https://invalid.example/photo.jpg">',
  '<p><img src="https://invalid.example/photo.jpg"></p>',
])(
  "unsupported image-only paste leaves selected instructions intact: %s",
  (markup) => {
    const original = Object.getOwnPropertyDescriptor(document, "execCommand"),
      command = vi.fn().mockReturnValue(true),
      change = vi.fn();
    Object.defineProperty(document, "execCommand", {
      configurable: true,
      value: command,
    });
    try {
      render(
        <Instructions value="Keep these instructions" onChange={change} />,
      );
      const editor = screen.getByRole("textbox", {
        name: "Cooking instructions",
      });
      editor.focus();
      const range = document.createRange();
      range.selectNodeContents(editor);
      window.getSelection()?.removeAllRanges();
      window.getSelection()?.addRange(range);
      fireEvent.paste(editor, {
        clipboardData: {
          getData: (type: string) => (type === "text/html" ? markup : ""),
        },
      });
      expect(command).not.toHaveBeenCalled();
      expect(change).not.toHaveBeenCalled();
      expect(editor).toHaveTextContent("Keep these instructions");
    } finally {
      if (original) Object.defineProperty(document, "execCommand", original);
      else Reflect.deleteProperty(document, "execCommand");
    }
  },
);

test("expanded Text style restores the selected range and Done keeps edits", async () => {
  const original = Object.getOwnPropertyDescriptor(document, "execCommand");
  const command = vi.fn((name, _ui, arg) => {
    expect(window.getSelection()?.toString()).toBe("Stir slowly");
    expect(name).toBe("formatBlock");
    const editor = screen.getByRole("textbox", {
      name: "Cooking instructions",
    });
    editor.innerHTML = `<${arg}>Stir slowly</${arg}>`;
    return true;
  });
  Object.defineProperty(document, "execCommand", {
    configurable: true,
    value: command,
  });
  try {
    render(<Workspace initial="Stir slowly" />);
    fireEvent.click(
      screen.getByRole("button", { name: "Expand instructions" }),
    );
    const editor = screen.getByRole("textbox", {
      name: "Cooking instructions",
    });
    const range = document.createRange();
    range.selectNodeContents(editor);
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(range);
    fireEvent.keyUp(editor);
    const style = screen.getByRole("combobox", { name: "Text style" });
    fireEvent.pointerDown(style);
    const collapsed = document.createRange();
    collapsed.selectNodeContents(editor);
    collapsed.collapse(true);
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(collapsed);
    fireEvent.blur(editor);
    fireEvent(document, new Event("selectionchange"));
    fireEvent.change(style, { target: { value: "h2" } });
    expect(command).toHaveBeenCalledWith("formatBlock", false, "h2");
    expect(screen.getByTestId("source-value")).toHaveTextContent(
      "## Stir slowly",
    );
    fireEvent.click(screen.getByRole("button", { name: "Done writing" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByTestId("source-value")).toHaveTextContent(
      "## Stir slowly",
    );
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Expand instructions" }),
      ).toHaveFocus(),
    );
  } finally {
    if (original) Object.defineProperty(document, "execCommand", original);
    else Reflect.deleteProperty(document, "execCommand");
  }
});

test("Normal text removes a list even when picker focus cleared active formatting", () => {
  const originalCommand = Object.getOwnPropertyDescriptor(
    document,
    "execCommand",
  );
  const originalState = Object.getOwnPropertyDescriptor(
    document,
    "queryCommandState",
  );
  const command = vi.fn((name, _ui, arg) => {
    if (name === "formatBlock" && arg === "p")
      screen.getByRole("textbox", { name: "Cooking instructions" }).innerHTML =
        "<p>Stir</p>";
    return true;
  });
  Object.defineProperty(document, "execCommand", {
    configurable: true,
    value: command,
  });
  Object.defineProperty(document, "queryCommandState", {
    configurable: true,
    value: (name: string) =>
      name === "insertUnorderedList" &&
      window.getSelection()?.toString() === "Stir",
  });
  try {
    render(<Workspace initial="- Stir" />);
    fireEvent.click(
      screen.getByRole("button", { name: "Expand instructions" }),
    );
    const editor = screen.getByRole("textbox", {
      name: "Cooking instructions",
    });
    const range = document.createRange();
    range.selectNodeContents(editor.querySelector("li")!);
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(range);
    fireEvent.keyUp(editor);
    window.getSelection()?.removeAllRanges();
    fireEvent(document, new Event("selectionchange"));
    fireEvent.change(screen.getByRole("combobox", { name: "Text style" }), {
      target: { value: "p" },
    });
    expect(command.mock.calls.map(([name]) => name)).toEqual([
      "insertUnorderedList",
      "formatBlock",
    ]);
    expect(screen.getByTestId("source-value")).toHaveTextContent("Stir");
  } finally {
    if (originalCommand)
      Object.defineProperty(document, "execCommand", originalCommand);
    else Reflect.deleteProperty(document, "execCommand");
    if (originalState)
      Object.defineProperty(document, "queryCommandState", originalState);
    else Reflect.deleteProperty(document, "queryCommandState");
  }
});

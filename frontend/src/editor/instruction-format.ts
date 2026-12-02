/** The same small source vocabulary accepted by instructions_formatting.py. */
export function instructionDomToSource(root: HTMLElement): string {
  function inline(node: Node): string {
    if (node.nodeType === Node.TEXT_NODE) return node.textContent || "";
    if (!(node instanceof HTMLElement)) return "";
    const content = Array.from(node.childNodes).map(inline).join("");
    switch (node.tagName) {
      case "B":
      case "STRONG":
        return `**${content}**`;
      case "I":
      case "EM":
        return `_${content}_`;
      case "BR":
        return "\n";
      case "SCRIPT":
      case "STYLE":
        return "";
      default:
        return content;
    }
  }
  const lines: string[] = [];
  function block(node: Node) {
    if (!(node instanceof HTMLElement)) {
      lines.push(inline(node));
      return;
    }
    if (node.tagName === "UL" || node.tagName === "OL") {
      Array.from(node.children).forEach((child, i) =>
        lines.push(
          `${node.tagName === "UL" ? "-" : `${i + 1}.`} ${inline(child).trimEnd()}`,
        ),
      );
      return;
    }
    if (
      ["DIV", "P", "H2", "H3"].includes(node.tagName) &&
      Array.from(node.children).some((child) =>
        ["DIV", "P", "H2", "H3", "UL", "OL"].includes(child.tagName),
      )
    ) {
      Array.from(node.childNodes).forEach(block);
      return;
    }
    const content = inline(node).trimEnd();
    lines.push(
      node.tagName === "H2"
        ? `## ${content}`
        : node.tagName === "H3"
          ? `### ${content}`
          : content,
    );
  }
  Array.from(root.childNodes).forEach(block);
  return lines.join("\n").replace(/\n+$/, "");
}
export function instructionSourceToDom(source: string, root: HTMLElement) {
  const doc = root.ownerDocument;
  root.replaceChildren();
  let list: HTMLElement | null = null;
  function appendInline(parent: HTMLElement, value: string) {
    const pattern = /(\*\*(.+?)\*\*|(?<!\w)_(.+?)_(?!\w))/g;
    let start = 0;
    for (const match of value.matchAll(pattern)) {
      parent.append(doc.createTextNode(value.slice(start, match.index)));
      const node = doc.createElement(match[2] ? "strong" : "em");
      node.textContent = match[2] || match[3];
      parent.append(node);
      start = match.index! + match[0].length;
    }
    parent.append(doc.createTextNode(value.slice(start)));
  }
  source.split("\n").forEach((line) => {
    const ordered = /^\d+\.\s+(.*)$/.exec(line),
      unordered = line.startsWith("- ");
    if (ordered || unordered) {
      const tag = ordered ? "ol" : "ul";
      if (!list || list.tagName.toLowerCase() !== tag) {
        list = doc.createElement(tag);
        root.append(list);
      }
      const item = doc.createElement("li");
      appendInline(item, ordered ? ordered[1] : line.slice(2));
      list.append(item);
      return;
    }
    list = null;
    const heading = line.startsWith("### ")
      ? 3
      : line.startsWith("## ")
        ? 2
        : 0;
    const node = doc.createElement(heading ? `h${heading}` : "p");
    if (line) appendInline(node, heading ? line.slice(heading + 1) : line);
    else node.append(doc.createElement("br"));
    root.append(node);
  });
}

/** Parse clipboard markup inertly and rebuild only the editor's formatting vocabulary. */
export function cleanInstructionPaste(html: string, plainText: string): string {
  const parsed = document.createElement("template");
  const cleaned = document.createElement("template");
  const doc = cleaned.content.ownerDocument;
  if (!html.trim()) {
    plainText
      .replace(/\r\n?/g, "\n")
      .split("\n")
      .forEach((line) => {
        const paragraph = doc.createElement("p");
        paragraph.append(
          line ? doc.createTextNode(line) : doc.createElement("br"),
        );
        cleaned.content.append(paragraph);
      });
    return cleaned.innerHTML;
  }
  // Template contents stay detached and inert, including resource-bearing elements.
  parsed.innerHTML = html;
  const discarded = new Set([
    "SCRIPT",
    "STYLE",
    "IFRAME",
    "FRAME",
    "FRAMESET",
    "OBJECT",
    "EMBED",
    "SVG",
    "MATH",
    "IMG",
    "PICTURE",
    "SOURCE",
    "AUDIO",
    "VIDEO",
    "TRACK",
    "LINK",
    "META",
    "BASE",
    "TEMPLATE",
    "INPUT",
    "BUTTON",
    "SELECT",
    "TEXTAREA",
  ]);
  const blocks = new Set(["P", "DIV", "H2", "H3"]);
  function append(node: Node, target: Node, inItem = false) {
    if (node.nodeType === Node.TEXT_NODE) {
      const text = node.textContent || "";
      if (
        !text.trim() &&
        Array.from(node.parentNode?.childNodes || []).some(
          (sibling) =>
            sibling instanceof HTMLElement &&
            (blocks.has(sibling.tagName) ||
              ["UL", "OL"].includes(sibling.tagName)),
        )
      )
        return;
      target.appendChild(doc.createTextNode(text));
      return;
    }
    if (!(node instanceof HTMLElement) || discarded.has(node.tagName)) return;
    const tag = node.tagName;
    if (tag === "UL" || tag === "OL") {
      if (inItem) return;
      const list = doc.createElement(tag.toLowerCase());
      // The persisted source supports flat lists only. Keep nested items in reading order.
      function items(container: Element) {
        Array.from(container.children).forEach((child) => {
          if (discarded.has(child.tagName)) return;
          if (child.tagName === "LI") {
            const item = doc.createElement("li");
            Array.from(child.childNodes).forEach((part) =>
              append(part, item, true),
            );
            while (
              item.lastChild instanceof HTMLElement &&
              item.lastChild.tagName === "BR"
            ) {
              item.lastChild.remove();
            }
            let line = doc.createElement("li");
            Array.from(item.childNodes).forEach((part) => {
              if (part instanceof HTMLElement && part.tagName === "BR") {
                list.append(line);
                line = doc.createElement("li");
              } else {
                line.append(part);
              }
            });
            list.append(line);
          }
          items(child);
        });
      }
      items(node);
      target.appendChild(list);
      return;
    }
    if (inItem && blocks.has(tag)) {
      if (
        target.lastChild &&
        !(
          target.lastChild instanceof HTMLElement &&
          target.lastChild.tagName === "BR"
        )
      ) {
        target.appendChild(doc.createElement("br"));
      }
      Array.from(node.childNodes).forEach((child) =>
        append(child, target, true),
      );
      target.appendChild(doc.createElement("br"));
      return;
    }
    const allowedTag =
      tag === "B"
        ? "strong"
        : tag === "I"
          ? "em"
          : ["STRONG", "EM", "BR", "P", "DIV", "H2", "H3"].includes(tag)
            ? tag.toLowerCase()
            : null;
    const element = allowedTag ? doc.createElement(allowedTag) : null;
    Array.from(node.childNodes).forEach((child) =>
      append(child, element || target, inItem),
    );
    if (element) target.appendChild(element);
  }
  Array.from(parsed.content.childNodes).forEach((node) =>
    append(node, cleaned.content),
  );
  function groupInline(container: Node) {
    let paragraph: HTMLElement | null = null;
    Array.from(container.childNodes).forEach((child) => {
      if (
        child instanceof HTMLElement &&
        (blocks.has(child.tagName) || ["UL", "OL"].includes(child.tagName))
      ) {
        paragraph = null;
        if (child.tagName === "DIV") groupInline(child);
      } else {
        if (!paragraph) {
          paragraph = doc.createElement("p");
          container.insertBefore(paragraph, child);
        }
        paragraph.append(child);
      }
    });
  }
  groupInline(cleaned.content);
  return cleaned.innerHTML;
}

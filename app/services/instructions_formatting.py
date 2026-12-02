from __future__ import annotations

import re

from markupsafe import Markup, escape

ORDERED_LIST_RE = re.compile(r"^(\d+)\.\s+(.*)$")
ITALIC_RE = re.compile(r"(?<!\w)_(.+?)_(?!\w)")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def instruction_source_to_telegram_text(source: str | None) -> str:
    if not source:
        return ""

    lines: list[str] = []
    for line in source.splitlines():
        lines.append(_source_line_to_telegram_text(line))
    return "\n".join(lines).rstrip()


def instruction_source_to_safe_html(source: str | None) -> Markup:
    if not source:
        return Markup("")

    parts: list[str] = []
    open_list: str | None = None

    def close_list() -> None:
        nonlocal open_list
        if open_list is not None:
            parts.append(f"</{open_list}>")
            open_list = None

    def ensure_list(tag: str) -> None:
        nonlocal open_list
        if open_list == tag:
            return
        close_list()
        parts.append(f"<{tag}>")
        open_list = tag

    for line in source.splitlines():
        if line == "":
            close_list()
            parts.append("<br>")
            continue

        if line.startswith("### "):
            close_list()
            parts.append(f"<h3>{_inline_source_to_safe_html(line[4:])}</h3>")
            continue

        if line.startswith("## "):
            close_list()
            parts.append(f"<h2>{_inline_source_to_safe_html(line[3:])}</h2>")
            continue

        if line.startswith("- "):
            ensure_list("ul")
            parts.append(f"<li>{_inline_source_to_safe_html(line[2:])}</li>")
            continue

        ordered_match = ORDERED_LIST_RE.match(line)
        if ordered_match:
            ensure_list("ol")
            parts.append(f"<li>{_inline_source_to_safe_html(ordered_match.group(2))}</li>")
            continue

        close_list()
        parts.append(f"<p>{_inline_source_to_safe_html(line)}</p>")

    close_list()
    return Markup("".join(parts))


def _source_line_to_telegram_text(line: str) -> str:
    if line.startswith("### "):
        return _inline_source_to_plain_text(line[4:])
    if line.startswith("## "):
        return _inline_source_to_plain_text(line[3:])
    if line.startswith("- "):
        return f"\u2022 {_inline_source_to_plain_text(line[2:])}"

    ordered_match = ORDERED_LIST_RE.match(line)
    if ordered_match:
        return f"{ordered_match.group(1)}. {_inline_source_to_plain_text(ordered_match.group(2))}"

    return _inline_source_to_plain_text(line)


def _inline_source_to_plain_text(value: str) -> str:
    value = BOLD_RE.sub(r"\1", value)
    return ITALIC_RE.sub(r"\1", value)


def _inline_source_to_safe_html(value: str) -> str:
    safe = str(escape(value))
    safe = BOLD_RE.sub(r"<strong>\1</strong>", safe)
    return ITALIC_RE.sub(r"<em>\1</em>", safe)

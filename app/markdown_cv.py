from __future__ import annotations

import html
import re
from typing import Any

BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")


def ensure_experience_markdown(text: str) -> str:
    """Keep Markdown source, or turn a plain paragraph into achievement bullets."""
    raw = str(text or "").replace("\r\n", "\n").strip()
    if not raw:
        return ""
    lines = [line.rstrip() for line in raw.split("\n")]
    if any(BULLET_RE.match(line) for line in lines):
        cleaned: list[str] = []
        for line in lines:
            match = BULLET_RE.match(line)
            if match:
                cleaned.append(f"- {match.group(1).strip()}")
            elif line.strip():
                cleaned.append(line.strip())
        return "\n".join(cleaned).strip()
    parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", raw) if part.strip()]
    if len(parts) <= 1:
        return f"- {raw}"
    return "\n".join(f"- {part}" for part in parts)


def _inline_html(text: str) -> str:
    escaped = html.escape(text, quote=True)
    escaped = BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = ITALIC_RE.sub(r"<em>\1</em>", escaped)
    return escaped


def render_markdown_html(text: str) -> str:
    raw = str(text or "").replace("\r\n", "\n").strip()
    if not raw:
        return ""
    blocks: list[str] = []
    list_items: list[str] = []
    paragraph: list[str] = []

    def flush_list() -> None:
        nonlocal list_items
        if list_items:
            items = "".join(f"<li>{item}</li>" for item in list_items)
            blocks.append(f'<ul class="md-list">{items}</ul>')
            list_items = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            blocks.append(f"<p>{'<br>'.join(paragraph)}</p>")
            paragraph = []

    for line in raw.split("\n"):
        match = BULLET_RE.match(line)
        if match:
            flush_paragraph()
            list_items.append(_inline_html(match.group(1).strip()))
            continue
        if not line.strip():
            flush_list()
            flush_paragraph()
            continue
        flush_list()
        paragraph.append(_inline_html(line.strip()))
    flush_list()
    flush_paragraph()
    return "".join(blocks)


def _inline_pdf(text: str) -> str:
    escaped = html.escape(text, quote=False)
    escaped = BOLD_RE.sub(r"<b>\1</b>", escaped)
    escaped = ITALIC_RE.sub(r"<i>\1</i>", escaped)
    return escaped


def markdown_pdf_blocks(text: str) -> list[tuple[str, str]]:
    """Return ('bullet'|'para', reportlab-safe markup) blocks."""
    raw = str(text or "").replace("\r\n", "\n").strip()
    if not raw:
        return []
    blocks: list[tuple[str, str]] = []
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            blocks.append(("para", "<br/>".join(paragraph)))
            paragraph = []

    for line in raw.split("\n"):
        match = BULLET_RE.match(line)
        if match:
            flush_paragraph()
            blocks.append(("bullet", _inline_pdf(match.group(1).strip())))
            continue
        if not line.strip():
            flush_paragraph()
            continue
        paragraph.append(_inline_pdf(line.strip()))
    flush_paragraph()
    return blocks


def experience_markdown_from_suggestion(suggestion: dict[str, Any]) -> str:
    payload = suggestion.get("payload") if isinstance(suggestion.get("payload"), dict) else {}
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    entry = payload.get("entry") if isinstance(payload.get("entry"), dict) else {}
    text = (
        fields.get("description")
        or entry.get("description")
        or suggestion.get("detail")
        or ""
    )
    return ensure_experience_markdown(str(text))

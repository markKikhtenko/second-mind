from __future__ import annotations

import html
import re
from dataclasses import dataclass

TELEGRAM_MESSAGE_LIMIT = 4096
_SAFE_CHUNK_LIMIT = 4000
_TAG_RE = re.compile(r"(<[^>]+>)")
_OPEN_TAG_RE = re.compile(r"^<([a-z]+)(?:\s[^>]*)?>$")
_CLOSE_TAG_RE = re.compile(r"^</([a-z]+)>$")
_ALLOWED_SCHEMES = ("http://", "https://", "tg://")


@dataclass(frozen=True, slots=True)
class TelegramChunk:
    text: str
    parse_mode: str | None = "HTML"


def _inline(markdown: str) -> str:
    """Render a deliberately small, escaped Markdown subset as Telegram HTML."""

    placeholders: list[str] = []

    def hold(value: str) -> str:
        placeholders.append(value)
        return f"\x00{len(placeholders) - 1}\x00"

    def code(match: re.Match[str]) -> str:
        return hold(f"<code>{html.escape(match.group(1), quote=False)}</code>")

    def link(match: re.Match[str]) -> str:
        label = html.escape(match.group(1), quote=False)
        raw_url = html.unescape(match.group(2).strip())
        if not raw_url.casefold().startswith(_ALLOWED_SCHEMES):
            return f"{label} ({html.escape(raw_url, quote=False)})"
        return hold(
            f'<a href="{html.escape(raw_url, quote=True)}">{label}</a>'
        )

    value = re.sub(r"`([^`\n]+)`", code, markdown)
    value = re.sub(r"\[([^\]\n]+)]\(([^)\n]+)\)", link, value)
    value = html.escape(value, quote=False)
    value = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", value)
    value = re.sub(r"__(.+?)__", r"<b>\1</b>", value)
    value = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", value)
    value = re.sub(r"(?<!_)_([^_\n]+)_(?!_)", r"<i>\1</i>", value)
    value = re.sub(r"~~(.+?)~~", r"<s>\1</s>", value)
    for index, replacement in enumerate(placeholders):
        value = value.replace(f"\x00{index}\x00", replacement)
    return value


def markdown_to_telegram_html(markdown: str) -> str:
    """Convert untrusted model Markdown without trusting embedded HTML."""

    output: list[str] = []
    paragraph: list[str] = []
    code_lines: list[str] = []
    in_code = False

    def flush_paragraph() -> None:
        if paragraph:
            output.append(_inline("\n".join(paragraph)))
            paragraph.clear()

    for line in markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        fence = re.match(r"^\s*```(?:[\w.+-]+)?\s*$", line)
        if fence:
            if in_code:
                output.append(
                    "<pre><code>"
                    + html.escape("\n".join(code_lines), quote=False)
                    + "</code></pre>"
                )
                code_lines.clear()
                in_code = False
            else:
                flush_paragraph()
                in_code = True
            continue
        if in_code:
            code_lines.append(line)
            continue
        if not line.strip():
            flush_paragraph()
            continue
        quote = re.match(r"^\s*>\s?(.*)$", line)
        if quote:
            flush_paragraph()
            output.append(f"<blockquote>{_inline(quote.group(1))}</blockquote>")
            continue
        bullet = re.match(r"^\s*[-+*]\s+(.*)$", line)
        if bullet:
            flush_paragraph()
            output.append(f"• {_inline(bullet.group(1))}")
            continue
        numbered = re.match(r"^\s*(\d+)[.)]\s+(.*)$", line)
        if numbered:
            flush_paragraph()
            output.append(f"{numbered.group(1)}. {_inline(numbered.group(2))}")
            continue
        heading = re.match(r"^\s{0,3}#{1,6}\s+(.*)$", line)
        if heading:
            flush_paragraph()
            output.append(f"<b>{_inline(heading.group(1))}</b>")
            continue
        paragraph.append(line)
    flush_paragraph()
    if in_code:
        # An unclosed model fence is still rendered safely and readably.
        output.append(
            "<pre><code>"
            + html.escape("\n".join(code_lines), quote=False)
            + "</code></pre>"
        )
    return "\n\n".join(output)


def _split_html(value: str, limit: int = _SAFE_CHUNK_LIMIT) -> list[str]:
    """Split generated HTML while closing and reopening formatting tags."""

    tokens = [token for token in _TAG_RE.split(value) if token]
    chunks: list[str] = []
    current = ""
    stack: list[tuple[str, str]] = []

    def closers() -> str:
        return "".join(f"</{name}>" for name, _opening in reversed(stack))

    def openers() -> str:
        return "".join(opening for _name, opening in stack)

    def flush() -> None:
        nonlocal current
        rendered = current + closers()
        if rendered and rendered != openers() + closers():
            chunks.append(rendered)
        current = openers()

    for token in tokens:
        closing = _CLOSE_TAG_RE.match(token)
        opening = _OPEN_TAG_RE.match(token)
        if closing:
            name = closing.group(1)
            if stack and stack[-1][0] == name:
                stack.pop()
            if len(current) + len(token) + len(closers()) > limit:
                flush()
            current += token
            continue
        if opening and not token.endswith("/>"):
            name = opening.group(1)
            projected_closer = f"</{name}>"
            if len(current) + len(token) + len(closers()) + len(projected_closer) > limit:
                flush()
            current += token
            stack.append((name, token))
            continue
        remaining = token
        while remaining:
            available = limit - len(current) - len(closers())
            if available <= 0:
                flush()
                available = limit - len(current) - len(closers())
            if len(remaining) <= available:
                current += remaining
                remaining = ""
                continue
            cut = remaining.rfind("\n", 0, available + 1)
            if cut < max(1, available // 2):
                cut = remaining.rfind(" ", 0, available + 1)
            if cut <= 0:
                cut = available
            current += remaining[:cut]
            remaining = remaining[cut:].lstrip("\n")
            flush()
    if current:
        flush()
    return chunks


def split_plain_text(value: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    value = value or " "
    chunks: list[str] = []
    while len(value) > limit:
        cut = value.rfind("\n", 0, limit + 1)
        if cut < limit // 2:
            cut = value.rfind(" ", 0, limit + 1)
        if cut <= 0:
            cut = limit
        chunks.append(value[:cut])
        value = value[cut:].lstrip("\n")
    if value:
        chunks.append(value)
    return chunks


def format_telegram_message(markdown: str) -> list[TelegramChunk]:
    try:
        rendered = markdown_to_telegram_html(markdown)
        chunks = _split_html(rendered)
        if not chunks or any(len(chunk) > TELEGRAM_MESSAGE_LIMIT for chunk in chunks):
            raise ValueError("Telegram HTML chunking failed")
        return [TelegramChunk(chunk) for chunk in chunks]
    except Exception:
        return [TelegramChunk(chunk, None) for chunk in split_plain_text(markdown)]

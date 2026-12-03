from __future__ import annotations

import re

from second_mind.telegram_formatting import (
    TELEGRAM_MESSAGE_LIMIT,
    format_telegram_message,
    markdown_to_telegram_html,
)


def test_markdown_is_converted_to_safe_telegram_html() -> None:
    rendered = markdown_to_telegram_html(
        "# Заголовок\n\n**Жирный** и *курсив*, `x < y`.\n"
        "- пункт\n> цитата\n[ссылка](https://example.com?a=1&b=2)\n"
        "<script>alert('unsafe')</script>"
    )

    assert "<b>Жирный</b>" in rendered
    assert "<i>курсив</i>" in rendered
    assert "<code>x &lt; y</code>" in rendered
    assert "• пункт" in rendered
    assert "<blockquote>цитата</blockquote>" in rendered
    assert '<a href="https://example.com?a=1&amp;b=2">ссылка</a>' in rendered
    assert "&lt;script&gt;" in rendered
    assert "<script>" not in rendered


def test_unsafe_link_is_not_emitted_as_telegram_html() -> None:
    rendered = markdown_to_telegram_html("[опасно](javascript:alert(1))")
    assert "<a " not in rendered
    assert "javascript:alert" in rendered


def test_long_response_is_split_without_broken_tags_or_code_blocks() -> None:
    source = "**" + ("слово " * 1800) + "**\n\n```python\n" + ("print('ok')\n" * 500) + "```"
    chunks = format_telegram_message(source)

    assert len(chunks) > 2
    assert all(len(chunk.text) <= TELEGRAM_MESSAGE_LIMIT for chunk in chunks)
    for chunk in chunks:
        assert chunk.text.count("<b>") == chunk.text.count("</b>")
        assert chunk.text.count("<pre>") == chunk.text.count("</pre>")
        assert chunk.text.count("<code>") == chunk.text.count("</code>")
        assert not re.search(r"<(?:b|i|pre|code)>[^<]*$", chunk.text)


def test_unclosed_code_fence_still_produces_readable_safe_html() -> None:
    chunks = format_telegram_message("before\n```\n<a>&")
    assert chunks[0].parse_mode == "HTML"
    assert "<pre><code>&lt;a&gt;&amp;</code></pre>" in chunks[0].text

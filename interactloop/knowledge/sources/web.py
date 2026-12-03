"""A web page as a source: fetch, strip to readable text, pack into passages.

Dependency-free HTML → text (stdlib html.parser): keeps headings, paragraphs,
list items and table cells; drops scripts, styles, nav, header, footer, forms.
"""

from __future__ import annotations

import hashlib
from html.parser import HTMLParser
from urllib.parse import urlparse

from interactloop.knowledge.sources.base import Passage
from interactloop.knowledge.sources.text import TextSource

_SKIP = {"script", "style", "noscript", "nav", "header", "footer", "form", "aside", "svg"}
_BLOCK = {
    "p",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "td",
    "th",
    "pre",
    "blockquote",
    "dd",
    "dt",
    "figcaption",
}


class _Readable(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.blocks: list[str] = []
        self._skip_depth = 0
        self._in_title = False
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _SKIP:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True
        elif tag in _BLOCK:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in _BLOCK:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data.strip()
        elif not self._skip_depth:
            self._buf.append(data)

    def _flush(self) -> None:
        text = " ".join("".join(self._buf).split())
        if text:
            self.blocks.append(text)
        self._buf = []

    def close(self) -> None:
        super().close()
        self._flush()


def html_to_text(html: str) -> tuple[str, str]:
    """Return (title, text with one block per paragraph)."""
    parser = _Readable()
    parser.feed(html)
    parser.close()
    return parser.title, "\n\n".join(parser.blocks)


class UrlSource:
    def __init__(self, url: str, *, max_chars: int = 1_200, timeout: float = 20.0) -> None:
        self.url = url
        self.source_id = f"url:{urlparse(url).netloc}:{hashlib.sha1(url.encode()).hexdigest()[:8]}"
        self.title = url
        self._max_chars = max_chars
        self._timeout = timeout

    async def passages(self) -> list[Passage]:
        import httpx

        async with httpx.AsyncClient(follow_redirects=True, timeout=self._timeout) as client:
            resp = await client.get(self.url, headers={"User-Agent": "interactloop/0.0"})
            resp.raise_for_status()
        title, text = html_to_text(resp.text)
        self.title = title or self.url
        inner = TextSource(self.source_id, text, title=self.title, max_chars=self._max_chars)
        return [
            Passage(
                p.id,
                p.source_id,
                p.text,
                locator=f"{self.url} · {p.locator.split('·')[-1].strip()}",
            )
            for p in await inner.passages()
        ]

"""Plain text / markdown sources. Paragraphs are merged into passages of up to
`max_chars`, so each passage is a citable unit with enough context to teach from.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from interactloop.knowledge.sources.base import Passage


def split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]


def pack_paragraphs(paragraphs: list[str], max_chars: int) -> list[str]:
    """Greedy pack: consecutive paragraphs share a passage until max_chars."""
    packed: list[str] = []
    current: list[str] = []
    size = 0
    for para in paragraphs:
        if current and size + len(para) > max_chars:
            packed.append("\n\n".join(current))
            current, size = [], 0
        current.append(para)
        size += len(para)
    if current:
        packed.append("\n\n".join(current))
    return packed


class TextSource:
    def __init__(
        self,
        source_id: str,
        text: str,
        *,
        title: str | None = None,
        min_chars: int = 20,
        max_chars: int = 1_200,
    ) -> None:
        self.source_id = source_id
        self.title = title or source_id
        self._text = text
        self._min_chars = min_chars
        self._max_chars = max_chars

    async def passages(self) -> list[Passage]:
        paragraphs = [p for p in split_paragraphs(self._text) if len(p) >= self._min_chars]
        return [
            Passage(
                self._passage_id(i, chunk),
                self.source_id,
                chunk,
                locator=f"{self.title} · part {i + 1}",
            )
            for i, chunk in enumerate(pack_paragraphs(paragraphs, self._max_chars))
        ]

    def _passage_id(self, index: int, chunk: str) -> str:
        digest = hashlib.sha1(chunk.encode()).hexdigest()[:10]
        return f"{self.source_id}:{index}:{digest}"


class FileSource(TextSource):
    """A local .txt / .md file."""

    def __init__(self, path: str | Path, **kwargs) -> None:
        path = Path(path).expanduser()
        source_id = f"file:{path.stem}:{hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:6]}"
        super().__init__(
            source_id,
            path.read_text(encoding="utf-8"),
            title=kwargs.pop("title", path.name),
            **kwargs,
        )

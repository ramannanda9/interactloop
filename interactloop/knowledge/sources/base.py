"""Source plugins: anything that can produce grounded passages.

A Source yields Passages (text with a stable ID and locator). An Extractor —
LLM-backed in practice — turns passages into concepts + prerequisites, each
concept pointing at the passages that support it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from interactloop.knowledge.checks import ExtractedCheck
from interactloop.knowledge.shapes import KnowledgeShape


@dataclass(frozen=True)
class Passage:
    id: str
    source_id: str
    text: str
    locator: str = ""  # URL#anchor, page number, file:line …


@dataclass
class ExtractedConcept:
    name: str
    summary: str
    shape: KnowledgeShape
    passage_ids: list[str]
    requires: list[str] = field(default_factory=list)  # prerequisite *names*, resolved at ingest
    checks: list[ExtractedCheck] = field(default_factory=list)


@dataclass
class Extraction:
    concepts: list[ExtractedConcept]


class Source(Protocol):
    source_id: str

    async def passages(self) -> list[Passage]: ...


class Extractor(Protocol):
    async def extract(self, passages: Sequence[Passage]) -> Extraction: ...

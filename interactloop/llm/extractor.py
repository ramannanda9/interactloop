"""LLM-backed Extractor: passages → concepts, prerequisites and check questions.

Passages are sent in batches. Names found in earlier batches (and in the global
registry) are passed back as EXISTING, so the model reuses names instead of
inventing near-duplicates. Everything the model returns is validated; anything
ungrounded or malformed is dropped and recorded in `last_rejections`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from interactloop.knowledge.checks import ExtractedCheck
from interactloop.knowledge.registry import normalize
from interactloop.knowledge.shapes import KnowledgeShape
from interactloop.knowledge.sources.base import ExtractedConcept, Extraction, Passage
from interactloop.llm.json_call import UsageMeter, complete_json
from interactloop.llm.prompts import EXTRACT_SYSTEM


class HarnessExtractor:
    def __init__(
        self,
        llm: Any,
        *,
        existing_names: Callable[[], list[str]] | None = None,
        batch_chars: int = 12_000,
        checks_per_concept: int = 2,
        max_existing: int = 300,
        meter: UsageMeter | None = None,
    ) -> None:
        self._llm = llm
        self._existing_names = existing_names or (list)
        self._batch_chars = batch_chars
        self._checks = checks_per_concept
        self._max_existing = max_existing
        self.meter = meter or UsageMeter()
        self.last_rejections: list[tuple[str, str]] = []

    async def extract(self, passages: Sequence[Passage]) -> Extraction:
        self.last_rejections = []
        merged: dict[str, ExtractedConcept] = {}
        for batch in self._batches(passages):
            existing = sorted({*self._existing_names(), *(c.name for c in merged.values())})
            concepts = await complete_json(
                self._llm,
                system=EXTRACT_SYSTEM.replace("{checks}", str(self._checks)),
                user=self._user_prompt(batch, existing[: self._max_existing]),
                source="interactloop.extract",
                validate=lambda data, b=batch: self._validate(data, {p.id for p in b}),
                meter=self.meter,
            )
            for c in concepts:
                _merge_into(merged, c)
        return Extraction(list(merged.values()))

    # ── prompt + batching ─────────────────────────────────────────────────────

    def _batches(self, passages: Sequence[Passage]) -> list[list[Passage]]:
        batches: list[list[Passage]] = [[]]
        size = 0
        for p in passages:
            if batches[-1] and size + len(p.text) > self._batch_chars:
                batches.append([])
                size = 0
            batches[-1].append(p)
            size += len(p.text)
        return [b for b in batches if b]

    @staticmethod
    def _user_prompt(batch: Sequence[Passage], existing: list[str]) -> str:
        passages = "\n\n".join(f"[{p.id}]\n{p.text}" for p in batch)
        return (
            f"EXISTING concepts (reuse these exact names when they match):\n"
            f"{json.dumps(existing)}\n\nPASSAGES:\n{passages}"
        )

    # ── validation ────────────────────────────────────────────────────────────

    def _validate(self, data: dict[str, Any], batch_ids: set[str]) -> list[ExtractedConcept]:
        raw = data.get("concepts")
        if not isinstance(raw, list):
            raise TypeError('expected {"concepts": [...]}')
        out = []
        for item in raw:
            concept = self._concept(item, batch_ids)
            if concept is not None:
                out.append(concept)
        if raw and not out:
            raise ValueError("no concept cited a passage id from this batch")
        return out

    def _concept(self, item: Any, batch_ids: set[str]) -> ExtractedConcept | None:
        if not isinstance(item, dict):
            return None
        name = str(item.get("name", "")).strip()
        summary = str(item.get("summary", "")).strip()
        if not name or len(name) > 80:
            self.last_rejections.append((name or "?", "missing or overlong name"))
            return None
        passage_ids = [p for p in item.get("passage_ids") or [] if p in batch_ids]
        if not passage_ids:
            self.last_rejections.append((name, "no valid passage_ids"))
            return None
        try:
            shape = KnowledgeShape(str(item.get("shape", "definition")).lower())
        except ValueError:
            shape = KnowledgeShape.DEFINITION
        requires = [str(r).strip() for r in item.get("requires") or [] if str(r).strip()]
        checks = [
            c
            for c in (self._check(name, raw, passage_ids) for raw in item.get("checks") or [])
            if c
        ]
        return ExtractedConcept(name, summary, shape, passage_ids, requires, checks)

    def _check(self, concept: str, raw: Any, passage_ids: list[str]) -> ExtractedCheck | None:
        try:
            options = tuple(str(o).strip() for o in raw["options"])
            answer = int(raw["answer"])
            question = str(raw["question"]).strip()
        except (KeyError, TypeError, ValueError):
            self.last_rejections.append((concept, "malformed check"))
            return None
        if not question or not 2 <= len(options) <= 5 or len(set(options)) != len(options):
            self.last_rejections.append((concept, "check needs 2-5 distinct options"))
            return None
        if not 0 <= answer < len(options):
            self.last_rejections.append((concept, "check answer out of range"))
            return None
        pid = raw.get("passage_id")
        if pid not in passage_ids:
            pid = passage_ids[0]  # anchor to the concept's own grounding
        return ExtractedCheck(question, options, answer, str(raw.get("explanation", "")), pid)


def _merge_into(merged: dict[str, ExtractedConcept], c: ExtractedConcept) -> None:
    """Same concept named in two batches → one concept with combined grounding."""
    key = normalize(c.name)
    if key not in merged:
        merged[key] = c
        return
    m = merged[key]
    m.passage_ids = list(dict.fromkeys([*m.passage_ids, *c.passage_ids]))
    m.requires = list(dict.fromkeys([*m.requires, *c.requires]))
    m.checks = [*m.checks, *c.checks]
    m.summary = m.summary or c.summary

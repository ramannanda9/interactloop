"""Concept graph — the 'map'. Concepts keyed by canonical registry IDs, plus
prerequisite edges ("A requires B"). Edges that would create a cycle are rejected.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from interactloop.knowledge.shapes import KnowledgeShape


@dataclass
class Concept:
    id: str
    name: str
    summary: str = ""
    shape: KnowledgeShape = KnowledgeShape.DEFINITION
    passage_ids: set[str] = field(default_factory=set)  # grounding: where claims come from
    provisional: bool = False  # added live off-map; not yet verified


class CycleError(ValueError):
    pass


class ConceptGraph:
    def __init__(self) -> None:
        self._concepts: dict[str, Concept] = {}
        self._requires: dict[str, set[str]] = defaultdict(set)  # concept → its prerequisites
        self._enables: dict[str, set[str]] = defaultdict(set)  # prerequisite → dependents

    # ── concepts ──────────────────────────────────────────────────────────────

    def add(self, concept: Concept) -> Concept:
        """Insert or merge (grounding passages accumulate; first summary wins)."""
        existing = self._concepts.get(concept.id)
        if existing is None:
            self._concepts[concept.id] = concept
            return concept
        existing.passage_ids |= concept.passage_ids
        existing.summary = existing.summary or concept.summary
        existing.provisional = existing.provisional and concept.provisional
        return existing

    def get(self, concept_id: str) -> Concept:
        return self._concepts[concept_id]

    def __contains__(self, concept_id: object) -> bool:
        return concept_id in self._concepts

    def __len__(self) -> int:
        return len(self._concepts)

    def concepts(self) -> list[Concept]:
        return list(self._concepts.values())

    # ── edges ─────────────────────────────────────────────────────────────────

    def add_prerequisite(self, concept_id: str, requires_id: str) -> None:
        for cid in (concept_id, requires_id):
            if cid not in self._concepts:
                raise KeyError(f"unknown concept {cid!r}")
        if concept_id == requires_id or self._reaches(requires_id, concept_id):
            raise CycleError(f"{concept_id!r} → {requires_id!r} would create a cycle")
        self._requires[concept_id].add(requires_id)
        self._enables[requires_id].add(concept_id)

    def prerequisites(self, concept_id: str) -> set[str]:
        return set(self._requires.get(concept_id, ()))

    def dependents(self, concept_id: str) -> set[str]:
        return set(self._enables.get(concept_id, ()))

    def _reaches(self, start: str, target: str) -> bool:
        """True if `target` is a (transitive) prerequisite of `start`."""
        stack, seen = [start], set()
        while stack:
            node = stack.pop()
            if node == target:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(self._requires.get(node, ()))
        return False

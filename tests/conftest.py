from __future__ import annotations

import pytest

from interactloop.knowledge import Concept, ConceptGraph, KnowledgeShape

HOUR = 3600.0


@pytest.fixture
def chain_graph() -> ConceptGraph:
    """growth-rate ← compound-interest ← exponential-growth (a chain), plus an unrelated root."""
    g = ConceptGraph()
    for cid, shape in [
        ("growth-rate", KnowledgeShape.DEFINITION),
        ("compound-interest", KnowledgeShape.QUANTITY),
        ("exponential-growth", KnowledgeShape.MECHANISM),
        ("inflation", KnowledgeShape.DEFINITION),
    ]:
        g.add(Concept(cid, cid.replace("-", " "), shape=shape, passage_ids={f"p:{cid}"}))
    g.add_prerequisite("compound-interest", "growth-rate")
    g.add_prerequisite("exponential-growth", "compound-interest")
    return g

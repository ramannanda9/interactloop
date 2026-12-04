from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest

from interactloop.knowledge import (
    Concept,
    ConceptGraph,
    ConceptRegistry,
    CycleError,
    KnowledgeShape,
    apply_extraction,
    ingest,
)
from interactloop.knowledge.sources.base import ExtractedConcept, Extraction, Passage
from interactloop.knowledge.sources.text import TextSource


class FakeEmbedder:
    """Maps known phrases to fixed vectors; everything else is orthogonal-ish."""

    def __init__(self, table: dict[str, list[float]]) -> None:
        self._table = table

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for t in texts:
            name = t.split(":")[0].strip().lower()
            out.append(self._table.get(name, [0.0, 0.0, 1.0]))
        return out


class FakeJudge:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.calls = 0

    def same(self, *_: str) -> bool:
        self.calls += 1
        return self.answer


class TestRegistry:
    def test_same_name_resolves_to_same_id(self) -> None:
        r = ConceptRegistry()
        a = r.resolve("Exponential Growth")
        b = r.resolve("exponential-growth")
        assert a.created and not b.created and a.concept_id == b.concept_id == "exponential-growth"

    def test_high_similarity_auto_merges_across_topics(self) -> None:
        emb = FakeEmbedder({"exponential growth": [1, 0, 0], "compounding growth": [0.99, 0.05, 0]})
        r = ConceptRegistry(embedder=emb)
        first = r.resolve("Exponential growth", "finance")
        second = r.resolve("Compounding growth", "epidemiology")
        assert second.via == "embedding" and second.concept_id == first.concept_id

    def test_middle_band_asks_the_judge(self) -> None:
        emb = FakeEmbedder({"inflation": [1, 0, 0], "price level rise": [0.85, 0.5, 0]})
        judge = FakeJudge(answer=True)
        r = ConceptRegistry(embedder=emb, judge=judge)
        first = r.resolve("Inflation")
        second = r.resolve("Price level rise")
        assert judge.calls == 1 and second.via == "judge" and second.concept_id == first.concept_id

    def test_judge_says_no_mints_new_id(self) -> None:
        emb = FakeEmbedder({"inflation": [1, 0, 0], "price level rise": [0.85, 0.5, 0]})
        r = ConceptRegistry(embedder=emb, judge=FakeJudge(answer=False))
        assert r.resolve("Inflation").concept_id != r.resolve("Price level rise").concept_id

    def test_lookup_never_mints(self) -> None:
        r = ConceptRegistry()
        assert r.lookup("unknown thing") is None and len(r) == 0


class TestGraph:
    def test_rejects_cycles(self, chain_graph: ConceptGraph) -> None:
        with pytest.raises(CycleError):
            chain_graph.add_prerequisite("growth-rate", "exponential-growth")

    def test_merging_accumulates_grounding(self) -> None:
        g = ConceptGraph()
        g.add(Concept("x", "x", passage_ids={"p1"}))
        g.add(Concept("x", "x", summary="later", passage_ids={"p2"}))
        assert g.get("x").passage_ids == {"p1", "p2"}


class StubExtractor:
    """Stands in for the LLM extractor: emits a fixed extraction over given passages."""

    async def extract(self, passages: Sequence[Passage]) -> Extraction:
        p0, p1 = passages[0].id, passages[1].id
        return Extraction(
            [
                ExtractedConcept(
                    "Growth rate", "% change per period", KnowledgeShape.DEFINITION, [p0]
                ),
                ExtractedConcept(
                    "Compound interest",
                    "interest on interest",
                    KnowledgeShape.QUANTITY,
                    [p1],
                    requires=["Growth rate"],
                ),
                ExtractedConcept("Hallucinated", "no source", KnowledgeShape.DEFINITION, ["nope"]),
            ]
        )


class TestIngest:
    def test_end_to_end_with_text_source(self) -> None:
        text = (
            "A growth rate is the percent change per period.\n\n"
            "Compound interest earns interest on previously earned interest."
        )
        g, r = ConceptGraph(), ConceptRegistry()
        report = asyncio.run(ingest(TextSource("doc", text, max_chars=60), StubExtractor(), r, g))
        assert set(report.added) == {"growth-rate", "compound-interest"}
        assert g.prerequisites("compound-interest") == {"growth-rate"}
        assert report.rejected_concepts == [("Hallucinated", "no grounding passage")]

    def test_reingest_merges_instead_of_duplicating(self) -> None:
        g, r = ConceptGraph(), ConceptRegistry()
        extraction = Extraction(
            [ExtractedConcept("Growth rate", "", KnowledgeShape.DEFINITION, ["p"])]
        )
        asyncio.run(apply_extraction(extraction, r, g, {"p"}))
        report = asyncio.run(apply_extraction(extraction, r, g, {"p"}))
        assert report.merged == ["growth-rate"] and len(g) == 1

    def test_unknown_prerequisite_is_rejected_not_minted(self) -> None:
        g, r = ConceptGraph(), ConceptRegistry()
        extraction = Extraction(
            [
                ExtractedConcept(
                    "Compound interest", "", KnowledgeShape.QUANTITY, ["p"], requires=["Logarithms"]
                )
            ]
        )
        report = asyncio.run(apply_extraction(extraction, r, g, {"p"}))
        assert report.rejected_edges[0][1] == "Logarithms" and r.lookup("Logarithms") is None


class AsyncJudge:
    def __init__(self, answer: bool) -> None:
        self.answer = answer

    async def same(self, *_: str) -> bool:
        return self.answer


def test_async_judge_via_aresolve() -> None:
    emb = FakeEmbedder({"inflation": [1, 0, 0], "price level rise": [0.85, 0.5, 0]})
    r = ConceptRegistry(embedder=emb, judge=AsyncJudge(True))
    first = r.resolve("Inflation")  # no judge needed: registry empty
    second = asyncio.run(r.aresolve("Price level rise"))
    assert second.via == "judge" and second.concept_id == first.concept_id


def test_sync_resolve_refuses_async_judge() -> None:
    emb = FakeEmbedder({"inflation": [1, 0, 0], "price level rise": [0.85, 0.5, 0]})
    r = ConceptRegistry(embedder=emb, judge=AsyncJudge(True))
    r.resolve("Inflation")
    with pytest.raises(TypeError):
        r.resolve("Price level rise")

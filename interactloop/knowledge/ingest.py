"""Ingest: Source → passages → Extractor → canonical concepts in the graph."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from interactloop.knowledge.checks import CheckItem
from interactloop.knowledge.graph import Concept, ConceptGraph, CycleError
from interactloop.knowledge.registry import ConceptRegistry
from interactloop.knowledge.sources.base import Extraction, Extractor, Passage, Source


@dataclass
class IngestReport:
    passages: list[Passage] = field(default_factory=list)
    added: list[str] = field(default_factory=list)  # new canonical IDs
    merged: list[str] = field(default_factory=list)  # matched existing concepts
    rejected_concepts: list[tuple[str, str]] = field(default_factory=list)  # (name, reason)
    rejected_edges: list[tuple[str, str, str]] = field(default_factory=list)  # (a, b, reason)
    checks: list[CheckItem] = field(default_factory=list)
    rejected_checks: list[tuple[str, str]] = field(default_factory=list)  # (question, reason)


async def apply_extraction(
    extraction: Extraction,
    registry: ConceptRegistry,
    graph: ConceptGraph,
    known_passages: set[str],
    provisional: bool = False,
    report: IngestReport | None = None,
) -> IngestReport:
    """Resolve names to canonical IDs, add concepts, then prerequisite edges.

    Concepts citing no known passage are dropped — ungrounded claims never
    enter the map.
    """
    report = report or IngestReport()
    name_to_id: dict[str, str] = {}

    for ec in extraction.concepts:
        grounded = [p for p in ec.passage_ids if p in known_passages]
        if not grounded:
            report.rejected_concepts.append((ec.name, "no grounding passage"))
            continue
        res = await registry.aresolve(ec.name, ec.summary)
        name_to_id[ec.name] = res.concept_id
        (report.added if res.created else report.merged).append(res.concept_id)
        graph.add(
            Concept(
                res.concept_id,
                ec.name,
                ec.summary,
                ec.shape,
                set(grounded),
                provisional=provisional,
            )
        )
        for chk in ec.checks:
            if chk.passage_id not in grounded:
                report.rejected_checks.append((chk.question, "passage not grounding this concept"))
                continue
            digest = hashlib.sha1(chk.question.encode()).hexdigest()[:8]
            report.checks.append(
                CheckItem(
                    f"{res.concept_id}:{digest}",
                    res.concept_id,
                    chk.question,
                    tuple(chk.options),
                    chk.answer,
                    chk.explanation,
                    chk.passage_id,
                )
            )

    for ec in extraction.concepts:
        cid = name_to_id.get(ec.name)
        if cid is None:
            continue
        for req_name in ec.requires:
            req_id = name_to_id.get(req_name) or registry.lookup(req_name)
            if req_id is None or req_id not in graph:
                report.rejected_edges.append((cid, req_name, "prerequisite not in graph"))
                continue
            try:
                graph.add_prerequisite(cid, req_id)
            except CycleError as exc:
                report.rejected_edges.append((cid, req_id, str(exc)))
    return report


async def ingest(
    source: Source,
    extractor: Extractor,
    registry: ConceptRegistry,
    graph: ConceptGraph,
) -> IngestReport:
    passages = await source.passages()
    report = IngestReport(passages=passages)
    extraction = await extractor.extract(passages)
    return await apply_extraction(
        extraction, registry, graph, {p.id for p in passages}, report=report
    )

"""SQLite persistence for the knowledge side: passages, concept graph, registry.

Snapshot-style save/load: the graph and registry are small enough to hold in
memory and write back whole. Swap for write-through when that stops being true.
"""

from __future__ import annotations

import json
import sqlite3

from interactloop.knowledge.checks import CheckItem
from interactloop.knowledge.graph import Concept, ConceptGraph
from interactloop.knowledge.registry import ConceptRegistry, RegistryEntry
from interactloop.knowledge.shapes import KnowledgeShape
from interactloop.knowledge.sources.base import Passage

_SCHEMA = """
CREATE TABLE IF NOT EXISTS passages (
    id TEXT PRIMARY KEY, source_id TEXT NOT NULL, text TEXT NOT NULL, locator TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS concepts (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, summary TEXT NOT NULL,
    shape TEXT NOT NULL, provisional INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS concept_passages (
    concept_id TEXT NOT NULL, passage_id TEXT NOT NULL, PRIMARY KEY (concept_id, passage_id)
);
CREATE TABLE IF NOT EXISTS prerequisites (
    concept_id TEXT NOT NULL, requires_id TEXT NOT NULL, PRIMARY KEY (concept_id, requires_id)
);
CREATE TABLE IF NOT EXISTS registry (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, summary TEXT NOT NULL, vector_json TEXT
);
CREATE TABLE IF NOT EXISTS registry_aliases (
    alias TEXT PRIMARY KEY, concept_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY, concept_id TEXT NOT NULL, question TEXT NOT NULL,
    options_json TEXT NOT NULL, answer INTEGER NOT NULL, explanation TEXT NOT NULL,
    passage_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS checks_concept ON checks (concept_id);
"""


class KnowledgeStore:
    def __init__(self, path: str = ":memory:") -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)

    # ── passages (append/upsert) ──────────────────────────────────────────────

    def save_passages(self, passages: list[Passage]) -> None:
        with self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO passages VALUES (?, ?, ?, ?)",
                [(p.id, p.source_id, p.text, p.locator) for p in passages],
            )

    def passage(self, passage_id: str) -> Passage | None:
        row = self._conn.execute(
            "SELECT id, source_id, text, locator FROM passages WHERE id = ?", (passage_id,)
        ).fetchone()
        return Passage(*row) if row else None

    def passage_ids(self) -> set[str]:
        return {r[0] for r in self._conn.execute("SELECT id FROM passages")}

    # ── checks (upsert) ───────────────────────────────────────────────────────

    def save_checks(self, checks: list[CheckItem]) -> None:
        with self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO checks VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        c.id,
                        c.concept_id,
                        c.question,
                        json.dumps(list(c.options)),
                        c.answer,
                        c.explanation,
                        c.passage_id,
                    )
                    for c in checks
                ],
            )

    def checks_for(self, concept_id: str) -> list[CheckItem]:
        rows = self._conn.execute(
            "SELECT id, concept_id, question, options_json, answer, explanation, passage_id "
            "FROM checks WHERE concept_id = ? ORDER BY id",
            (concept_id,),
        ).fetchall()
        return [CheckItem(i, c, q, tuple(json.loads(o)), a, e, p) for i, c, q, o, a, e, p in rows]

    def check(self, check_id: str) -> CheckItem | None:
        row = self._conn.execute(
            "SELECT id, concept_id, question, options_json, answer, explanation, passage_id "
            "FROM checks WHERE id = ?",
            (check_id,),
        ).fetchone()
        if row is None:
            return None
        i, c, q, o, a, e, p = row
        return CheckItem(i, c, q, tuple(json.loads(o)), a, e, p)

    # ── graph (snapshot) ──────────────────────────────────────────────────────

    def save_graph(self, graph: ConceptGraph) -> None:
        concepts = graph.concepts()
        with self._conn:
            for table in ("concepts", "concept_passages", "prerequisites"):
                self._conn.execute(f"DELETE FROM {table}")
            self._conn.executemany(
                "INSERT INTO concepts VALUES (?, ?, ?, ?, ?)",
                [(c.id, c.name, c.summary, c.shape.value, int(c.provisional)) for c in concepts],
            )
            self._conn.executemany(
                "INSERT INTO concept_passages VALUES (?, ?)",
                [(c.id, pid) for c in concepts for pid in c.passage_ids],
            )
            self._conn.executemany(
                "INSERT INTO prerequisites VALUES (?, ?)",
                [(c.id, req) for c in concepts for req in graph.prerequisites(c.id)],
            )

    def load_graph(self) -> ConceptGraph:
        graph = ConceptGraph()
        grounding: dict[str, set[str]] = {}
        for cid, pid in self._conn.execute("SELECT concept_id, passage_id FROM concept_passages"):
            grounding.setdefault(cid, set()).add(pid)
        for cid, name, summary, shape, provisional in self._conn.execute(
            "SELECT id, name, summary, shape, provisional FROM concepts"
        ):
            graph.add(
                Concept(
                    cid,
                    name,
                    summary,
                    KnowledgeShape(shape),
                    grounding.get(cid, set()),
                    bool(provisional),
                )
            )
        for cid, req in self._conn.execute("SELECT concept_id, requires_id FROM prerequisites"):
            graph.add_prerequisite(cid, req)
        return graph

    # ── registry (snapshot) ───────────────────────────────────────────────────

    def save_registry(self, registry: ConceptRegistry) -> None:
        entries = registry.entries()
        with self._conn:
            self._conn.execute("DELETE FROM registry")
            self._conn.execute("DELETE FROM registry_aliases")
            self._conn.executemany(
                "INSERT INTO registry VALUES (?, ?, ?, ?)",
                [
                    (e.id, e.name, e.summary, json.dumps(e.vector) if e.vector else None)
                    for e in entries
                ],
            )
            self._conn.executemany(
                "INSERT INTO registry_aliases VALUES (?, ?)",
                [(alias, e.id) for e in entries for alias in e.aliases],
            )

    def load_registry_into(self, registry: ConceptRegistry) -> ConceptRegistry:
        """Fill a registry configured with its own embedder/judge/thresholds."""
        aliases: dict[str, set[str]] = {}
        for alias, cid in self._conn.execute("SELECT alias, concept_id FROM registry_aliases"):
            aliases.setdefault(cid, set()).add(alias)
        registry.load_entries(
            [
                RegistryEntry(
                    cid, name, summary, aliases.get(cid, set()), json.loads(vec) if vec else None
                )
                for cid, name, summary, vec in self._conn.execute(
                    "SELECT id, name, summary, vector_json FROM registry"
                )
            ]
        )
        return registry

    def close(self) -> None:
        self._conn.close()

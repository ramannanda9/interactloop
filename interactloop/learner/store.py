"""SQLite persistence: append-only evidence log + materialized belief table.

The log is the source of truth. The belief table is a cache that
``LearnerModel.rebuild`` can regenerate from the log at any time.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from interactloop.learner.beliefs import Belief
from interactloop.learner.events import EvidenceEvent, EvidenceKind

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    TEXT UNIQUE NOT NULL,
    learner_id  TEXT NOT NULL,
    concept_id  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    outcome     REAL NOT NULL,
    weight      REAL,
    ts          REAL NOT NULL,
    meta_json   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_learner ON events (learner_id, seq);

CREATE TABLE IF NOT EXISTS beliefs (
    learner_id        TEXT NOT NULL,
    concept_id        TEXT NOT NULL,
    alpha             REAL NOT NULL,
    beta              REAL NOT NULL,
    half_life_h       REAL NOT NULL,
    last_evidence_ts  REAL,
    n_events          INTEGER NOT NULL,
    PRIMARY KEY (learner_id, concept_id)
);
"""


class LearnerStore:
    def __init__(self, path: str = ":memory:") -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.executescript(_SCHEMA)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._conn:
            yield self._conn

    # ── writes ────────────────────────────────────────────────────────────────

    def append(self, event: EvidenceEvent, belief: Belief) -> None:
        """Write the event and its resulting belief atomically."""
        with self._tx() as c:
            c.execute(
                "INSERT INTO events (event_id, learner_id, concept_id, kind, outcome, weight, ts,"
                " meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event.event_id,
                    event.learner_id,
                    event.concept_id,
                    event.kind.value,
                    event.outcome,
                    event.weight,
                    event.ts,
                    json.dumps(event.meta),
                ),
            )
            self._upsert_belief(c, event.learner_id, event.concept_id, belief)

    def replace_beliefs(
        self, learner_id: str | None, beliefs: dict[tuple[str, str], Belief]
    ) -> None:
        """Swap the materialized table (for one learner or everyone) after a replay."""
        with self._tx() as c:
            if learner_id is None:
                c.execute("DELETE FROM beliefs")
            else:
                c.execute("DELETE FROM beliefs WHERE learner_id = ?", (learner_id,))
            for (lid, cid), b in beliefs.items():
                self._upsert_belief(c, lid, cid, b)

    @staticmethod
    def _upsert_belief(c: sqlite3.Connection, learner_id: str, concept_id: str, b: Belief) -> None:
        c.execute(
            "INSERT INTO beliefs VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (learner_id, concept_id) DO UPDATE SET alpha=excluded.alpha, "
            "beta=excluded.beta, half_life_h=excluded.half_life_h, "
            "last_evidence_ts=excluded.last_evidence_ts, n_events=excluded.n_events",
            (
                learner_id,
                concept_id,
                b.alpha,
                b.beta,
                b.half_life_h,
                b.last_evidence_ts,
                b.n_events,
            ),
        )

    # ── reads ─────────────────────────────────────────────────────────────────

    def belief(self, learner_id: str, concept_id: str) -> Belief | None:
        row = self._conn.execute(
            "SELECT alpha, beta, half_life_h, last_evidence_ts, n_events FROM beliefs "
            "WHERE learner_id = ? AND concept_id = ?",
            (learner_id, concept_id),
        ).fetchone()
        return Belief(*row) if row else None

    def beliefs(self, learner_id: str) -> dict[str, Belief]:
        rows = self._conn.execute(
            "SELECT concept_id, alpha, beta, half_life_h, last_evidence_ts, n_events "
            "FROM beliefs WHERE learner_id = ?",
            (learner_id,),
        ).fetchall()
        return {r[0]: Belief(*r[1:]) for r in rows}

    def events(self, learner_id: str | None = None) -> Iterator[EvidenceEvent]:
        """Events in append order — the replay input."""
        sql = (
            "SELECT event_id, learner_id, concept_id, kind, outcome, weight, ts, meta_json "
            "FROM events"
        )
        args: tuple = ()
        if learner_id is not None:
            sql += " WHERE learner_id = ?"
            args = (learner_id,)
        for eid, lid, cid, kind, outcome, weight, ts, meta in self._conn.execute(
            sql + " ORDER BY seq", args
        ):
            yield EvidenceEvent(
                learner_id=lid,
                concept_id=cid,
                kind=EvidenceKind(kind),
                outcome=outcome,
                weight=weight,
                ts=ts,
                event_id=eid,
                meta=json.loads(meta),
            )

    def close(self) -> None:
        self._conn.close()

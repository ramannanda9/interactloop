"""Memory across conversations: what ideas this person has met before, and where.

Two layers, in the same SQLite file as the threads:

- **Episodic** (`memory_events`): what happened. One row per concept an answer explained,
  or an item the person opened, with its thread, its place in the thread and the time.
  Append-only, and never put into a prompt as is.
- **Semantic** (derived when asked): per concept, how often it came up, when last, in
  which conversation, and whether the person went deeper. Only events of threads that
  still exist count, so deleting a conversation forgets what it taught at once (and
  restoring it brings that back); its rows are purged with it.

Concepts get one ID across topics through the registry (knowledge/registry.py): an exact
name or a known alias first, then the embedder's nearest concept. A close match merges; a
middling one goes to a small model ("same concept?") once, and its answer becomes an
alias. Without an embedder only exact names and aliases merge.

What it claims is only what happened ("explained on 3 Dec, in 'Mortgage math'"), never
that the person knows something: there are no quizzes, so we can't know that.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from interactloop.knowledge.registry import ConceptRegistry, RegistryEntry, cosine, normalize

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Tuning:
    """Cutoffs for one embedding model: each model scores on its own scale.

    auto_merge / ask_judge: one concept against another ("name: summary", no instruction).
    Only a very close match merges on its own; the middle goes to the judge.
    related: a question against a concept (the question with `query_prompt`), for FAMILIAR.
    group: concepts in one topic, for the overview (average similarity); None: no topics.
    """

    auto_merge: float
    ask_judge: float
    related: float
    query_prompt: str | None = None
    group: float | None = None


# Measured on hand-written sets (38 concept pairs; 16 questions against 5 concepts).
TUNING = {
    # Same idea 0.66-0.92, related-but-different 0.42-0.85, unrelated <= 0.52. Questions: the
    # right concept on top 11/11, real matches 0.42-0.69, unrelated questions <= 0.44.
    "Qwen/Qwen3-Embedding-0.6B": Tuning(
        auto_merge=0.90,
        ask_judge=0.55,
        related=0.45,
        query_prompt="Instruct: Given a question, find ideas it builds on or relates to\nQuery: ",
        # 70 real ideas: 0.6 gave 7 topics (MoE, attention, chip exports, Landlock, …) and
        # 18 on their own; 0.5 put 40 into one, 0.65 split MoE and attention apart.
        group=0.60,
    ),
    # Same idea 0.52-0.84, related 0.20-0.62, unrelated <= 0.27. Questions: right concept on
    # top 9/11, real matches 0.10-0.49 ("rule of 72" vs compound interest: 0.13), unrelated
    # questions <= 0.08. Small and fast, but misses the leaps.
    "all-MiniLM-L6-v2": Tuning(auto_merge=0.85, ask_judge=0.45, related=0.20),
}
EMBEDDER = "Qwen/Qwen3-Embedding-0.6B"  # local, ~1.2 GB; ~40 ms a text on a laptop CPU
UNTUNED = Tuning(auto_merge=0.95, ask_judge=0.50, related=0.50)  # any other model: careful
MAX_FAMILIAR = 5
MAX_FOUND = 8  # ideas a search returns
MAX_AKA = 8  # other names kept per idea
MAX_CONCEPTS = 4  # per answer

# What an event says. The first three: the answer explained it (because they asked, went
# deeper into an item, or asked what a phrase meant). "opened": they tapped an item.
EXPLAINED = ("asked", "deeper", "explain")
INTEREST = ("deeper", "explain", "opened")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_concepts (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, summary TEXT NOT NULL, vector TEXT, model TEXT
);
CREATE TABLE IF NOT EXISTS memory_aliases (
    alias TEXT PRIMARY KEY, concept_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    thread_id TEXT NOT NULL,
    path TEXT NOT NULL,
    concept_id TEXT NOT NULL,
    kind TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS memory_events_concept ON memory_events (concept_id);
CREATE INDEX IF NOT EXISTS memory_events_thread ON memory_events (thread_id);
"""


class Memory:
    def __init__(
        self,
        path: str | Path,
        embedder: Any = None,
        judge: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.executescript(_SCHEMA)
        have = {row[1] for row in self._db.execute("PRAGMA table_info(memory_concepts)")}
        if "model" not in have:
            self._db.execute("ALTER TABLE memory_concepts ADD COLUMN model TEXT")
        if "aka" not in have:  # other names to find it by (a JSON list): never to merge on
            self._db.execute("ALTER TABLE memory_concepts ADD COLUMN aka TEXT")
        if "topic" not in have:  # the broad subject the answer put it under: set once
            self._db.execute("ALTER TABLE memory_concepts ADD COLUMN topic TEXT")
        # Threads live in the same file (ThreadStore); a bare test database has none.
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS threads ("
            " id TEXT PRIMARY KEY, title TEXT NOT NULL, state TEXT NOT NULL, updated REAL NOT NULL,"
            " renamed INTEGER NOT NULL DEFAULT 0, deleted REAL)"
        )
        self._db.commit()
        self.embedder = embedder
        # Vectors are only comparable within one model: each is stored with its model's name.
        self.model = getattr(embedder, "model_name", None) if embedder is not None else None
        self.tuning = TUNING.get(self.model or "", UNTUNED)
        self.registry = ConceptRegistry(
            embedder=embedder,
            judge=judge,
            auto_merge=self.tuning.auto_merge,
            ask=self.tuning.ask_judge,
        )
        self._now = clock
        self._purge()
        self._load()

    # ── writing ───────────────────────────────────────────────────────────────

    async def record(
        self, thread_id: str, path: str, kind: str, concepts: list[dict[str, str]]
    ) -> list[str]:
        """The concepts an answer explained. → their IDs."""
        self.purge()  # first forget what threads deleted since taught
        ids: list[str] = []
        for c in concepts[:MAX_CONCEPTS]:
            res = await self.registry.aresolve(c["name"], c.get("summary", ""))
            entry = self.registry.get(res.concept_id)
            self._save(entry)
            # The name it came as (when merged into another) and its other names, to find
            # it by in a search. Kept apart from the registry's aliases: a loose "other
            # name" must never merge two ideas.
            self._add_aka(entry.id, entry.name, [c["name"], *_names(c.get("aka"))])
            topic = c.get("topic")
            if isinstance(topic, str) and 0 < len(topic.strip()) <= 60:
                # Kept once set, so an idea's topic doesn't move between visits.
                self._db.execute(
                    "UPDATE memory_concepts SET topic = ? WHERE id = ? AND topic IS NULL",
                    (topic.strip(), entry.id),
                )
                self._db.commit()
            if res.concept_id not in ids:
                ids.append(res.concept_id)
        self._events(thread_id, path, kind, ids)
        return ids

    async def opened(self, thread_id: str, path: str, label: str, detail: str = "") -> str | None:
        """An item the person tapped open: interest in a concept already known by that name
        (or very close to it). Never creates one."""
        cid = await self.registry.alookup(label, detail)
        if cid is not None:
            self._events(thread_id, path, "opened", [cid])
        return cid

    def _events(self, thread_id: str, path: str, kind: str, ids: list[str]) -> None:
        now = self._now()
        self._db.executemany(
            "INSERT INTO memory_events (ts, thread_id, path, concept_id, kind)"
            " VALUES (?, ?, ?, ?, ?)",
            [(now, thread_id, path, cid, kind) for cid in ids],
        )
        self._db.commit()

    def _save(self, entry: RegistryEntry) -> None:
        self._db.execute(
            "INSERT INTO memory_concepts (id, name, summary, vector, model) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET vector = excluded.vector, model = excluded.model"
            " WHERE excluded.vector IS NOT NULL",
            (
                entry.id,
                entry.name,
                entry.summary,
                json.dumps(entry.vector) if entry.vector else None,
                self.model if entry.vector else None,
            ),
        )
        self._db.executemany(
            "INSERT OR IGNORE INTO memory_aliases (alias, concept_id) VALUES (?, ?)",
            [(a, entry.id) for a in entry.aliases],
        )
        self._db.commit()

    def _add_aka(self, concept_id: str, name: str, names: list[str]) -> None:
        row = self._db.execute(
            "SELECT aka FROM memory_concepts WHERE id = ?", (concept_id,)
        ).fetchone()
        have = json.loads(row[0]) if row and row[0] else []
        seen = {normalize(n) for n in [name, *have]}
        for n in names:
            if normalize(n) and normalize(n) not in seen:
                seen.add(normalize(n))
                have.append(n)
        self._db.execute(
            "UPDATE memory_concepts SET aka = ? WHERE id = ?",
            (json.dumps(have[:MAX_AKA], ensure_ascii=False), concept_id),
        )
        self._db.commit()

    # ── reading ───────────────────────────────────────────────────────────────

    async def familiar(self, text: str, thread_id: str) -> list[dict[str, Any]]:
        """Concepts met in *other* conversations that bear on `text`, closest first: what
        the answer may build on. Empty when nothing matches."""
        hits = await self._related(text, self.known(exclude=thread_id))
        return [
            {**_brief(k), "link": {**k["places"][-1], "id": k["id"]}} for k in hits[:MAX_FAMILIAR]
        ]

    async def search(self, text: str) -> list[dict[str, Any]]:
        """Where ideas matching `text` came up, for finding a conversation again: ideas
        whose name contains it first, then ideas close in meaning. One hit per idea and
        conversation, newest first within an idea."""
        return [
            {"id": k["id"], "concept": k["name"], **place}
            for k in await self.matching(text)
            for place in k["places"][::-1]
        ]

    async def matching(self, text: str) -> list[dict[str, Any]]:
        """Ideas a search means: those whose name or other name ("aka": "MoE" for "Mixture
        of experts") contains it, latest first; then those close in meaning."""
        known = self.known()
        named = self.named(text, known)
        if not named and not normalize(text):
            return []
        seen = {k["id"] for k in named}
        near = [k for k in await self._related(text, known) if k["id"] not in seen]
        return (named + near)[:MAX_FOUND]

    def named(self, text: str, known: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Ideas whose name or other name contains `text`, latest first."""
        q = normalize(text)
        if not q:
            return []
        known = self.known() if known is None else known
        named = [k for k in known if any(q in normalize(n) for n in [k["name"], *k["aka"]])]
        return sorted(named, key=lambda k: -k["last"])

    async def _related(self, text: str, known: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Concepts bearing on `text`, closest first: by meaning with an embedder,
        otherwise those named in it."""
        if not known or not text.strip():
            return []
        if self.embedder is not None and any(k["vector"] for k in known):
            query = await _embed_query(self.embedder, text)
            scored = [(cosine(query, k["vector"]), k) for k in known if k["vector"]]
            return [k for s, k in sorted(scored, key=lambda p: -p[0]) if s >= self.tuning.related]
        words = f" {normalize(text)} "
        return [k for k in known if f" {normalize(k['name'])} " in words]

    def known(self, exclude: str | None = None) -> list[dict[str, Any]]:
        """Per concept, from the events of threads that still exist (not deleted).
        `places`: where it came up, one per conversation (its latest spot), oldest first."""
        rows = self._db.execute(
            "SELECT c.id, c.name, c.summary, c.vector, c.model, c.aka, c.topic, e.kind, e.ts,"
            " t.title, t.id, e.path"
            " FROM memory_events e"
            " JOIN memory_concepts c ON c.id = e.concept_id"
            " JOIN threads t ON t.id = e.thread_id AND t.deleted IS NULL"
            " WHERE t.id != ? ORDER BY e.ts",
            (exclude or "",),
        ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for cid, name, summary, vector, model, aka, topic, kind, ts, title, tid, path in rows:
            k = out.setdefault(
                cid,
                {
                    "id": cid,
                    "name": name,
                    "aka": json.loads(aka) if aka else [],
                    "topic": topic,
                    "summary": summary,
                    "vector": json.loads(vector) if vector and model == self.model else None,
                    "explained": 0,
                    "interest": 0,
                    "places": {},
                },
            )
            k["explained"] += kind in EXPLAINED
            k["interest"] += kind in INTEREST
            k["last"], k["last_in"] = ts, title
            k["places"].pop(tid, None)  # re-insert: the latest spot, in order of time
            k["places"][tid] = {"thread": tid, "title": title, "path": path, "last": ts}
        for k in out.values():
            k["places"] = list(k["places"].values())
        return list(out.values())

    def trail(self, concept_id: str) -> dict[str, Any] | None:
        """Every place an idea came up, newest first, across conversations that still
        exist: one step per place (an answer or item), with each kind of thing that
        happened there (explained, opened, went deeper). None for an unknown idea."""
        row = self._db.execute(
            "SELECT name, summary FROM memory_concepts WHERE id = ?", (concept_id,)
        ).fetchone()
        if row is None:
            return None
        return {
            "id": concept_id,
            "concept": row[0],
            "summary": row[1],
            "steps": self.steps([concept_id]),
        }

    def steps(self, concept_ids: list[str]) -> list[dict[str, Any]]:
        """Each place (an answer or item) where any of these ideas came up, newest first,
        in conversations that still exist: what happened there (`kinds`) and which of the
        ideas (`ideas`: id, name and summary)."""
        if not concept_ids:
            return []
        marks = ",".join("?" * len(concept_ids))
        rows = self._db.execute(
            "SELECT e.ts, e.kind, e.path, t.id, t.title, c.id, c.name, c.summary"
            " FROM memory_events e"
            " JOIN threads t ON t.id = e.thread_id AND t.deleted IS NULL"
            " JOIN memory_concepts c ON c.id = e.concept_id"
            f" WHERE e.concept_id IN ({marks}) ORDER BY e.ts, e.seq",
            concept_ids,
        ).fetchall()
        steps: dict[tuple[str, str], dict[str, Any]] = {}
        for ts, kind, path, tid, title, cid, name, summary in rows:
            step = steps.setdefault(
                (tid, path),
                {
                    "thread": tid,
                    "title": title,
                    "path": path,
                    "at": ts,
                    "last": ts,
                    "kinds": [],
                    "ideas": [],
                },
            )
            step["last"] = ts
            if kind not in step["kinds"]:
                step["kinds"].append(kind)
            if all(i["id"] != cid for i in step["ideas"]):
                step["ideas"].append({"id": cid, "concept": name, "summary": summary})
        return sorted(steps.values(), key=lambda s: s["at"], reverse=True)

    def overview(self) -> list[dict[str, Any]]:
        """Every idea, in topics, newest first. A topic is the subject the answers put its
        ideas under ("topic", named by it); an idea without one joins the topic it is
        closest to, or else groups with others close in meaning (named after the one that
        came up in the most places). All on this machine. Its ideas go explored further
        (opened, gone deeper into, explained on request) first, then newest first. An idea
        close to no other is a topic of its own. Each with how many places and
        conversations, and when last."""
        spots: dict[str, set[tuple[str, str]]] = {}
        for cid, tid, path in self._db.execute(
            "SELECT DISTINCT e.concept_id, e.thread_id, e.path FROM memory_events e"
            " JOIN threads t ON t.id = e.thread_id AND t.deleted IS NULL"
        ):
            spots.setdefault(cid, set()).add((tid, path))
        known = self.known()
        ideas = [
            {
                "id": k["id"],
                "concept": k["name"],
                "summary": k["summary"],
                "places": len(spots.get(k["id"], ())),
                "conversations": len(k["places"]),
                "last": k["last"],
                "explored": k["interest"] > 0,
            }
            for k in known
        ]
        topics = []
        for label, members in by_topic(known, self.tuning.group):
            rows = sorted(
                (ideas[i] for i in members), key=lambda i: (not i["explored"], -i["last"])
            )
            where = set().union(*(spots.get(i["id"], set()) for i in rows))
            topics.append(
                {
                    "name": label or max(rows, key=lambda i: (i["places"], i["last"]))["concept"],
                    "ideas": rows,
                    "places": len(where),
                    "conversations": len({tid for tid, _ in where}),
                    "last": max(i["last"] for i in rows),
                    "explored": any(i["explored"] for i in rows),
                }
            )
        return sorted(topics, key=lambda t: -t["last"])

    def topic_names(self, limit: int = 40) -> list[str]:
        """The topics in use, most recent first: for answers to put new ideas under."""
        out: dict[str, str] = {}
        for k in sorted(self.known(), key=lambda k: -k["last"]):
            if k["topic"]:
                out.setdefault(normalize(k["topic"]), k["topic"])
        return list(out.values())[:limit]

    def first_seen(self) -> dict[str, float]:
        """When each conversation first explained or opened a remembered idea."""
        rows = self._db.execute("SELECT thread_id, MIN(ts) FROM memory_events GROUP BY thread_id")
        return dict(rows.fetchall())

    def forget(self, concept_id: str) -> bool:
        """Forget one idea everywhere: its events, its name and its aliases."""
        with self._db:
            cur = self._db.execute("DELETE FROM memory_concepts WHERE id = ?", (concept_id,))
            self._db.execute("DELETE FROM memory_events WHERE concept_id = ?", (concept_id,))
            self._db.execute("DELETE FROM memory_aliases WHERE concept_id = ?", (concept_id,))
        self._load()
        return cur.rowcount == 1

    # ── forgetting ────────────────────────────────────────────────────────────

    def _purge(self) -> None:
        """Events of threads that are gone (deleted and past undo), and concepts nothing
        refers to any more."""
        with self._db:
            self._db.execute(
                "DELETE FROM memory_events WHERE thread_id NOT IN (SELECT id FROM threads)"
            )
            self._db.execute(
                "DELETE FROM memory_concepts"
                " WHERE id NOT IN (SELECT DISTINCT concept_id FROM memory_events)"
            )
            self._db.execute(
                "DELETE FROM memory_aliases WHERE concept_id NOT IN (SELECT id FROM memory_concepts)"
            )

    def purge(self) -> None:
        """Forget what purged threads taught, and reload the registry without it."""
        self._purge()
        self._load()

    def _load(self) -> None:
        aliases: dict[str, set[str]] = {}
        for alias, cid in self._db.execute("SELECT alias, concept_id FROM memory_aliases"):
            aliases.setdefault(cid, set()).add(alias)
        entries = [
            RegistryEntry(
                cid,
                name,
                summary,
                aliases.get(cid, {normalize(name)}),
                json.loads(vector) if vector and model == self.model else None,
            )
            for cid, name, summary, vector, model in self._db.execute(
                "SELECT id, name, summary, vector, model FROM memory_concepts"
            )
        ]
        self.registry.load_entries(entries)

    async def warm(self) -> None:
        """Load the embedding model ahead of the first question, and embed concepts saved
        without a vector of this model (another model was used before, or none)."""
        if self.embedder is None:
            return
        try:
            await self.embedder.embed(["warm up"])
            await self.reembed()
        except Exception:  # it will be tried (and logged) again when used
            log.warning("couldn't load the embedding model", exc_info=True)

    async def reembed(self) -> int:
        """Vectors for concepts that have none from this model. → how many."""
        missing = [e for e in self.registry.entries() if e.vector is None]
        if not missing or self.embedder is None:
            return 0
        vectors = await self.embedder.embed([f"{e.name}: {e.summary}" for e in missing])
        for entry, vector in zip(missing, vectors):
            entry.vector = list(vector)
            self._save(entry)
        return len(missing)

    def close(self) -> None:
        self._db.close()


class LLMJudge:
    """ "Same concept?" for a middling match, on the small model. A failed call says no:
    two entries for one idea is a smaller harm than one entry for two."""

    def __init__(self, llm: Any, meter: Any = None) -> None:
        self._llm, self._meter = llm, meter

    async def same(self, a_name: str, a_summary: str, b_name: str, b_summary: str) -> bool:
        from interactloop.llm.json_call import JUDGE_TOKENS, complete_json
        from interactloop.llm.prompts import JUDGE_SYSTEM

        user = json.dumps(
            {"A": f"{a_name}: {a_summary}", "B": f"{b_name}: {b_summary}"}, ensure_ascii=False
        )
        try:
            data = await complete_json(
                self._llm,
                system=JUDGE_SYSTEM,
                user=user,
                source="interactloop.memory.judge",
                validate=lambda d: d,
                meter=self._meter,
                max_tokens=JUDGE_TOKENS,
            )
        except Exception as exc:  # noqa: BLE001 — a failed judge means "different"
            log.info("concept judge failed: %r", exc)
            return False
        return data.get("same") is True


def load_embedder(model: str = EMBEDDER) -> Any:
    """agent-harness's local embedder, or None when it (or sentence-transformers) isn't
    installed: then concepts merge by exact name and alias only."""
    import importlib.util

    try:
        if importlib.util.find_spec("sentence_transformers") is None:
            return None
        from memory.embedders import LocalEmbedder  # agent-harness >= 0.16
    except ImportError:
        return None
    tuning = TUNING.get(model)
    if tuning is None:
        log.warning(
            "embedder %s isn't tuned here: matching across conversations is cautious", model
        )
    return LocalEmbedder(model, query_prompt=tuning.query_prompt if tuning else None)


async def _embed_query(embedder: Any, text: str) -> list[float]:
    query = getattr(embedder, "embed_query", None)
    out = await (query([text]) if query is not None else embedder.embed([text]))
    return list(out[0])


def _brief(k: dict[str, Any]) -> dict[str, Any]:
    """What the answer is told about one concept."""
    out: dict[str, Any] = {
        "concept": k["name"],
        "last": time.strftime("%d %b %Y", time.localtime(k["last"])),
        "in": k["last_in"],
        "times": k["explained"] or 1,
    }
    if len(k["places"]) > 1:
        out["conversations"] = len(k["places"])
    if k["interest"]:
        out["explored"] = True  # opened it, went deeper, or asked about it
    return out


def _names(value: Any) -> list[str]:
    """Other names a reply gave an idea: short strings only."""
    if not isinstance(value, list):
        return []
    return [v.strip() for v in value if isinstance(v, str) and 0 < len(v.strip()) <= 60]


def group(vectors: list[list[float] | None], cutoff: float | None) -> list[list[int]]:
    """Indexes of `vectors` in groups whose members are, on average, at least `cutoff`
    alike (cosine; average linkage). An index with no vector, or no cutoff, stands alone.
    numpy does the arithmetic: present wherever an embedder made the vectors."""
    alone = [[i] for i, v in enumerate(vectors) if not v]
    have = [i for i, v in enumerate(vectors) if v]
    if cutoff is None or len(have) < 2:
        return [[i] for i in range(len(vectors))]
    try:
        import numpy as np
    except ImportError:
        return [[i] for i in range(len(vectors))]
    x = np.array([vectors[i] for i in have], dtype=float)
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    sim = x @ x.T
    np.fill_diagonal(sim, -np.inf)
    members = [[i] for i in have]
    while True:
        a, b = np.unravel_index(int(np.argmax(sim)), sim.shape)
        if sim[a, b] < cutoff:
            break
        na, nb = len(members[a]), len(members[b])
        merged = (na * sim[a] + nb * sim[b]) / (na + nb)  # average linkage
        sim[a], sim[:, a] = merged, merged
        sim[b], sim[:, b] = -np.inf, -np.inf
        sim[a, a] = -np.inf
        members[a] += members[b]
        members[b] = []
    return [m for m in members if m] + alone


def by_topic(
    known: list[dict[str, Any]], cutoff: float | None
) -> list[tuple[str | None, list[int]]]:
    """Indexes of `known` in topics: (label, members). Ideas with the same topic label
    (normalized) are one topic under that label. One without a label joins the labeled
    topic it is closest to on average, at `cutoff` or more; the rest group by meaning
    among themselves (label None)."""
    labeled: dict[str, list[int]] = {}
    names: dict[str, str] = {}
    loose: list[int] = []
    for i, k in enumerate(known):
        key = normalize(k.get("topic") or "")
        if key:
            labeled.setdefault(key, []).append(i)
            names.setdefault(key, k["topic"])
        else:
            loose.append(i)
    vec = [k["vector"] for k in known]
    if cutoff is not None and labeled and any(vec[i] for i in loose):
        loose = _attach(vec, labeled, loose, cutoff)
    out: list[tuple[str | None, list[int]]] = [(names[k], m) for k, m in labeled.items()]
    for members in group([vec[i] for i in loose], cutoff):
        out.append((None, [loose[j] for j in members]))
    return out


def _attach(
    vec: list[list[float] | None], labeled: dict[str, list[int]], loose: list[int], cutoff: float
) -> list[int]:
    """Put each loose index into the labeled topic its vector is closest to on average,
    at `cutoff` or more (in place). → the ones that fit none."""
    try:
        import numpy as np
    except ImportError:
        return loose
    unit = {i: np.asarray(v, dtype=float) / np.linalg.norm(v) for i, v in enumerate(vec) if v}
    centres = {
        key: np.array([unit[i] for i in members if i in unit])
        for key, members in labeled.items()
        if any(i in unit for i in members)
    }
    still: list[int] = []
    for i in loose:
        scores = (
            {key: float((m @ unit[i]).mean()) for key, m in centres.items()} if i in unit else {}
        )
        best = max(scores, key=scores.__getitem__, default=None)
        if best is not None and scores[best] >= cutoff:
            labeled[best].append(i)
        else:
            still.append(i)
    return still

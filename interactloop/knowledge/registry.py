"""Global concept registry — one canonical ID per concept across every topic.

"Exponential growth" learned in a finance session must be the same node when it
shows up in epidemiology, or mastery can't carry across topics.

Resolution, cheapest first:
  1. exact match on a normalized name or alias
  2. embedding similarity ≥ auto_merge  → same concept
  3. similarity in [ask, auto_merge)    → ask a judge (LLM) whether they're the same
  4. otherwise                          → mint a new canonical ID
"""

from __future__ import annotations

import inspect
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


class Embedder(Protocol):
    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class SameConceptJudge(Protocol):
    """Sync or async: `same` may return a bool or an awaitable bool (LLM-backed)."""

    def same(self, a_name: str, a_summary: str, b_name: str, b_summary: str) -> Any: ...


def normalize(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def slugify(name: str) -> str:
    return normalize(name).replace(" ", "-") or "concept"


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


@dataclass
class RegistryEntry:
    id: str
    name: str
    summary: str
    aliases: set[str] = field(default_factory=set)
    vector: list[float] | None = None


@dataclass(frozen=True)
class Resolution:
    concept_id: str
    created: bool
    via: str  # "alias" | "embedding" | "judge" | "new"


class ConceptRegistry:
    def __init__(
        self,
        embedder: Embedder | None = None,
        judge: SameConceptJudge | None = None,
        auto_merge: float = 0.92,
        ask: float = 0.80,
    ) -> None:
        if not 0.0 <= ask <= auto_merge <= 1.0:
            raise ValueError("need 0 <= ask <= auto_merge <= 1")
        self._embedder = embedder
        self._judge = judge
        self._auto_merge = auto_merge
        self._ask = ask
        self._entries: dict[str, RegistryEntry] = {}
        self._alias_index: dict[str, str] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, concept_id: str) -> RegistryEntry:
        return self._entries[concept_id]

    def entries(self) -> list[RegistryEntry]:
        return list(self._entries.values())

    def load_entries(self, entries: list[RegistryEntry]) -> None:
        """Restore persisted entries (replaces current contents)."""
        self._entries = {e.id: e for e in entries}
        self._alias_index = {alias: e.id for e in entries for alias in e.aliases}

    def lookup(self, name: str, summary: str = "") -> str | None:
        """Find an existing canonical ID without minting a new one."""
        key = normalize(name)
        if key in self._alias_index:
            return self._alias_index[key]
        match = self._nearest(self._embed(f"{name}: {summary}"))
        if match is not None and match[1] >= self._auto_merge:
            return match[0].id
        return None

    def names(self) -> list[str]:
        """Canonical names — handed to extractors so they reuse existing concepts."""
        return sorted(e.name for e in self._entries.values())

    def resolve(self, name: str, summary: str = "") -> Resolution:
        """Sync resolution; the judge (if consulted) must return a plain bool."""
        key, vector, candidate = self._prepare(name, summary)
        if isinstance(candidate, Resolution):
            return candidate
        if candidate is not None:
            verdict = self._judge.same(name, summary, candidate.name, candidate.summary)
            if inspect.isawaitable(verdict):
                verdict.close()  # type: ignore[union-attr]
                raise TypeError("async judge configured — use `await registry.aresolve(...)`")
            if verdict:
                return self._link(candidate, key, via="judge")
        return self._create(name, summary, key, vector)

    async def aresolve(self, name: str, summary: str = "") -> Resolution:
        """Async resolution — awaits an LLM-backed judge."""
        key, vector, candidate = self._prepare(name, summary)
        if isinstance(candidate, Resolution):
            return candidate
        if candidate is not None:
            verdict = self._judge.same(name, summary, candidate.name, candidate.summary)
            if inspect.isawaitable(verdict):
                verdict = await verdict
            if verdict:
                return self._link(candidate, key, via="judge")
        return self._create(name, summary, key, vector)

    def _prepare(
        self, name: str, summary: str
    ) -> tuple[str, list[float] | None, Resolution | RegistryEntry | None]:
        """Cheap steps shared by both paths. Returns a Resolution when settled,
        or the entry that needs a judge's verdict, or None (→ create)."""
        key = normalize(name)
        if key in self._alias_index:
            return key, None, Resolution(self._alias_index[key], created=False, via="alias")
        vector = self._embed(f"{name}: {summary}")
        match = self._nearest(vector)
        if match is None:
            return key, vector, None
        entry, sim = match
        if sim >= self._auto_merge:
            return key, vector, self._link(entry, key, via="embedding")
        if sim >= self._ask and self._judge is not None:
            return key, vector, entry
        return key, vector, None

    # ── internals ─────────────────────────────────────────────────────────────

    def _embed(self, text: str) -> list[float] | None:
        return self._embedder.embed([text])[0] if self._embedder else None

    def _nearest(self, vector: list[float] | None) -> tuple[RegistryEntry, float] | None:
        if vector is None:
            return None
        scored = [(e, cosine(vector, e.vector)) for e in self._entries.values() if e.vector]
        return max(scored, key=lambda pair: pair[1], default=None)

    def _link(self, entry: RegistryEntry, alias_key: str, via: str) -> Resolution:
        entry.aliases.add(alias_key)
        self._alias_index[alias_key] = entry.id
        return Resolution(entry.id, created=False, via=via)

    def _create(self, name: str, summary: str, key: str, vector: list[float] | None) -> Resolution:
        base = slugify(name)
        cid, n = base, 2
        while cid in self._entries:
            cid, n = f"{base}-{n}", n + 1
        self._entries[cid] = RegistryEntry(cid, name, summary, {key}, vector)
        self._alias_index[key] = cid
        return Resolution(cid, created=True, via="new")

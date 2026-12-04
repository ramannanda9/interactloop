"""The search agent: looks things up for an answer on a small, cheap model.

It runs before the answer, in a fixed and bounded loop rather than an open-ended agent:

1. read the links pasted into the question;
2. plan: does this need a search, for what, and which source fits each query;
3. search (free sources first, paid ones as fallback, results cached);
4. digest: pull out the facts that answer the question, each with the numbers of the
   sources it came from, and say what's still missing;
5. if something is missing and the search budget allows, one more round of 3 and 4.

The answering model then gets the digest (short facts with [n]) and the source list instead
of raw snippets and page text, so the expensive model reads far less. Every number in the
digest is checked against the sources actually gathered; if the digest fails, the answer
gets the raw results instead, as before.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from interactloop.llm.json_call import UsageMeter, parse_json_text
from interactloop.llm.prompts import DECIDE_SEARCH_SYSTEM, DIGEST_SYSTEM
from interactloop.search import WebSearch, links_in, read_page
from interactloop.settings import SearchConfig

log = logging.getLogger(__name__)

SOURCE = "interactloop.search"
MAX_RESULTS = 10  # numbered results kept per round
MAX_SOURCES_TOTAL = 16
MAX_FINDINGS = 12
MAX_FACT = 300


@dataclass
class Gathered:
    """What the search agent found for one question."""

    sources: list[dict[str, str]] = field(default_factory=list)  # numbered by position + 1
    findings: list[dict[str, Any]] | None = None  # [{"fact", "from": [n, ...]}]; None: no digest
    missing: str = ""
    notes: list[str] = field(default_factory=list)  # sources that failed, links not read
    searches: list[str] = field(default_factory=list)
    failed: set[str] = field(default_factory=set)  # sources that failed this turn
    folder_notes: str = ""  # the files agent's own summary of what it found

    def payload(self) -> dict[str, Any]:
        """What the answering model is given."""
        out: dict[str, Any] = {}
        if self.sources:
            keep = (  # "content": a local file's excerpt, always given whole
                ("url", "title", "date", "content")
                if self.findings is not None
                else ("url", "title", "date", "snippet", "content")
            )
            out["SOURCES"] = [
                {"n": i + 1, **{k: s[k] for k in keep if s.get(k)}}
                for i, s in enumerate(self.sources)
            ]
        if self.findings is not None:
            out["FINDINGS"] = self.findings
            if self.missing:
                out["NOT_FOUND"] = self.missing
        if self.notes:
            out["SOURCE_NOTES"] = self.notes
        if self.folder_notes:
            out["FOLDER_NOTES"] = self.folder_notes
        return out

    def then(self, other: Gathered) -> Gathered:
        """This, followed by `other`: its sources numbered after ours, its findings' "from"
        moved along with them."""
        shift = len(self.sources)
        findings = self.findings
        if other.findings is not None:
            moved = [{**f, "from": [n + shift for n in f["from"]]} for f in other.findings]
            findings = (findings or []) + moved
        return Gathered(
            sources=self.sources + other.sources,
            findings=findings,
            missing=other.missing or self.missing,
            notes=sorted(set(self.notes) | set(other.notes)),
            searches=self.searches + other.searches,
            failed=self.failed | other.failed,
            folder_notes=self.folder_notes or other.folder_notes,
        )


class SearchAgent:
    def __init__(
        self,
        llm: Any,
        searcher: WebSearch | None,
        config: SearchConfig,
        fetcher: Any = None,
        meter: UsageMeter | None = None,
    ) -> None:
        self._llm = llm
        self.searcher = searcher
        self.config = config
        self._fetcher = fetcher
        self.meter = meter or UsageMeter()

    async def run(self, payload: dict[str, Any], search: bool) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("status", text)* then exactly one ("done", Gathered).
        `search=False`: only pasted links are read (the answer's model searches itself)."""
        got = Gathered()
        if self.config.fetch:
            for url in links_in(_asked(payload)):
                yield "status", f"Reading {_host(url)}…"
                try:
                    got.sources.append({**await read_page(url, self._fetcher), "read": "yes"})
                except Exception as exc:  # noqa: BLE001 — a page we can't read is a note
                    log.info("could not read %s: %r", url, exc)
                    got.notes.append(f"couldn't read {_host(url)}")

        budget = self.config.max_searches
        if search and self.searcher is not None:
            plan = (await self._plan(payload))[:budget]
            if plan:
                yield "status", _searching(plan)
                await self._search(plan, got)
                budget -= len(plan)

        if not got.sources:
            yield "done", got
            return
        yield "status", f"Reading {_count(got.sources)}…"
        more = await self._digest(payload, got)
        # Never the same query twice, nor a source that just failed (it'd fail again).
        more = [(q, w) for q, w in more if q not in got.searches and w not in got.failed]
        if more and budget > 0 and self.searcher is not None:
            plan = more[:budget]
            yield "status", _searching(plan, again=True)
            before = len(got.sources)
            await self._search(plan, got)
            if len(got.sources) > before:
                yield "status", f"Reading {_count(got.sources[before:])}…"
                await self._digest(payload, got)
        yield "done", got

    async def _search(self, plan: list[tuple[str, str | None]], got: Gathered) -> None:
        assert self.searcher is not None
        got.searches += [q for q, _ in plan]
        results, failed = await self.searcher.search(plan)
        got.failed |= {note.split(" ", 1)[0] for note in failed}  # "<name> failed|timed out"
        known = {s["url"] for s in got.sources}
        room = MAX_SOURCES_TOTAL - len(got.sources)
        got.sources += [r for r in results if r["url"] not in known][: min(MAX_RESULTS, room)]
        got.notes = sorted(set(got.notes) | set(failed))

    async def _plan(self, payload: dict[str, Any]) -> list[tuple[str, str | None]]:
        """Does answering need a search, for what, and where? [] on any doubt."""
        assert self.searcher is not None
        brief = _brief(payload)
        brief["SOURCES"] = self.searcher.choices()
        data = await self._call(
            DECIDE_SEARCH_SYSTEM.replace("{max}", str(self.config.max_searches)), brief, 300
        )
        return _plan_from(data.get("search") if data else None, brief["SOURCES"])

    async def _digest(self, payload: dict[str, Any], got: Gathered) -> list[tuple[str, str | None]]:
        """Facts that answer the question, with their source numbers. Sets got.findings
        (left None if the digest fails, so the answer reads raw results). Returns follow-up
        searches the digest asked for."""
        brief = _brief(payload)
        brief["SOURCES"] = [
            {"n": i + 1, **{k: s[k] for k in ("title", "url", "date", "snippet") if s.get(k)}}
            for i, s in enumerate(got.sources)
        ]
        if self.searcher is not None:
            brief["CAN_SEARCH"] = self.searcher.choices()
        data = await self._call(DIGEST_SYSTEM, brief, 1500)
        if not data:
            return []
        total = len(got.sources)
        findings = []
        for f in data.get("findings") or []:
            if not isinstance(f, dict):
                continue
            fact = re.sub(r"\s+", " ", str(f.get("fact") or "")).strip()[:MAX_FACT]
            nums = sorted(
                {int(n) for n in f.get("from") or [] if _is_num(n) and 1 <= int(n) <= total}
            )
            if fact and nums:  # a fact with no real source is dropped
                findings.append({"fact": fact, "from": nums})
        got.findings = findings[:MAX_FINDINGS]
        got.missing = str(data.get("missing") or "").strip()[:300]
        return _plan_from(data.get("search_more"), brief.get("CAN_SEARCH") or [])

    async def _call(self, system: str, brief: dict[str, Any], max_tokens: int) -> dict | None:
        try:
            res = await self._llm.complete(
                system,
                [{"role": "user", "content": json.dumps(brief, ensure_ascii=False)}],
                source=SOURCE,
                max_tokens=max_tokens,
            )
            self.meter.add(SOURCE, getattr(self._llm, "last_usage", None))
            data = parse_json_text(res["text"] if isinstance(res, dict) else str(res))
        except Exception as exc:  # noqa: BLE001 — a failed step means less help, not a failed turn
            log.info("search agent step failed: %r", exc)
            return None
        return data if isinstance(data, dict) else None


def _brief(payload: dict[str, Any]) -> dict[str, Any]:
    brief: dict[str, Any] = {k: payload[k] for k in ("TODAY", "QUESTION") if k in payload}
    if "DEEPER" in payload:
        deeper = payload["DEEPER"]
        brief["ABOUT"] = {k: deeper.get(k) for k in ("item", "detail", "question")}
    brief["CONVERSATION"] = [
        {"asked": t.get("asked", ""), "answered": str(t.get("answered", ""))[:300]}
        for t in payload.get("CONVERSATION", [])[-3:]
    ]
    return brief


def _plan_from(raw: Any, choices: list[dict[str, str]]) -> list[tuple[str, str | None]]:
    if not isinstance(raw, list):
        return []
    names = {c["name"] for c in choices}
    plan: dict[str, str | None] = {}
    for item in raw:
        if isinstance(item, dict):
            q, where = item.get("q") or item.get("query"), item.get("source")
        else:
            q, where = item, None
        q = re.sub(r"\s+", " ", str(q or "")).strip()[:200]
        if q and q not in plan:
            plan[q] = str(where) if where in names else None
    return list(plan.items())


def _searching(plan: list[tuple[str, str | None]], again: bool = False) -> str:
    """ "Searching news for “x”, the web for “y”…" — where each query is going."""
    parts = [f"{'the web' if where in (None, 'web') else where} for “{q}”" for q, where in plan]
    return f"Searching {'again: ' if again else ''}{', '.join(parts)}…"


def _count(sources: list[dict[str, str]]) -> str:
    n = len(sources)
    return "the page" if n == 1 and sources[0].get("read") else f"{n} result{'s' * (n != 1)}"


def _is_num(value: Any) -> bool:
    return isinstance(value, int) or (isinstance(value, str) and value.isdigit())


def _asked(payload: dict[str, Any]) -> str:
    """What the person typed this turn: a question, or a question about an item."""
    return str(payload.get("QUESTION") or (payload.get("DEEPER") or {}).get("question") or "")


def _host(url: str) -> str:
    return (urlparse(url).hostname or url).removeprefix("www.")

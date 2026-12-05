"""The search agent: looks things up for an answer on a small, cheap model.

It runs before the answer, in a fixed and bounded loop rather than an open-ended agent:

1. read the links pasted into the question (or, going deeper into an item, the pages it
   cites: the first answer only saw their search snippets);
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

import asyncio
import importlib.util
import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urldefrag, urlparse

from interactloop.llm.json_call import UsageMeter, parse_json_text
from interactloop.llm.prompts import DECIDE_SEARCH_SYSTEM, DIGEST_SYSTEM
from interactloop.llm.research_agent import PageReader, ResearchAgent, Trail
from interactloop.search import (
    MAX_PAGES,
    BrowserReader,
    WebSearch,
    check_public,
    links_in,
    read_page,
)
from interactloop.settings import SearchConfig

log = logging.getLogger(__name__)

SOURCE = "interactloop.search"
MAX_RESULTS = 10  # numbered results kept per round
MAX_SOURCES_TOTAL = 16
MAX_FINDINGS = 12
MAX_FACT = 300
FIRST_PAGE_WAIT = 6.0  # seconds a first answer waits for pages
DEEPER_TRIES = 4  # results tried when going deeper, to find MAX_PAGES readable ones
MIN_PAGE_TEXT = 600  # less than this, and a page was mostly not an article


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
    research_notes: str = ""  # the research agent's own summary of what it found

    def payload(self) -> dict[str, Any]:
        """What the answering model is given."""
        out: dict[str, Any] = {}
        if self.sources:
            # "content" (a page read, a file excerpt, a command's output) is given whole;
            # a snippet only when there are no findings, and never next to its page's text.
            keep = ("url", "title", "date", "content")
            if self.findings is None:
                keep += ("snippet",)
            out["SOURCES"] = [
                {"n": i + 1, **{k: s[k] for k in keep if s.get(k)}}
                for i, s in enumerate(self.sources)
            ]
            for given, s in zip(out["SOURCES"], self.sources):
                if s.get("content"):
                    given.pop("snippet", None)
        if self.findings is not None:
            out["FINDINGS"] = self.findings
            if self.missing:
                out["NOT_FOUND"] = self.missing
        if self.notes:
            out["SOURCE_NOTES"] = self.notes
        if self.folder_notes:
            out["FOLDER_NOTES"] = self.folder_notes
        if self.research_notes:
            out["RESEARCH_NOTES"] = self.research_notes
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
            research_notes=self.research_notes or other.research_notes,
        )


class SearchAgent:
    def __init__(
        self,
        llm: Any,
        searcher: WebSearch | None,
        config: SearchConfig,
        fetcher: Any = None,
        meter: UsageMeter | None = None,
        browser: BrowserReader | None = None,
    ) -> None:
        self._llm = llm
        self.searcher = searcher
        self.config = config
        self._fetcher = fetcher
        self.meter = meter or UsageMeter()
        # The research agent's reader. A fetcher given here is a stand-in (tests), so its
        # made-up hosts aren't looked up; the real one checks every link itself.
        self.reader = PageReader(fetcher, browser, check=check_public if fetcher is None else _any)

    async def run(self, payload: dict[str, Any], search: bool) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("status", text)* then exactly one ("done", Gathered).
        `search=False`: only pasted links are read (the answer's model searches itself)."""
        got = Gathered()
        opened = 0  # pages read that had something to read
        if self.config.fetch:
            for url in _to_read(payload):
                yield "status", f"Reading {_host(url)}…"
                page = await self._open(url, got)
                if page is not None:
                    got.sources.append({**page, "read": "yes"})
                    opened += _has_text(page)

        budget = self.config.max_searches
        explored = False
        if search and self.searcher is not None:
            plan, explore = await self._plan(payload)
            plan = plan[:budget]
            if explore and _can_explore():
                # Data, a table, a figure at its source: search and follow links.
                async for kind, value in self._explore(payload, got, plan, budget):
                    if kind == "status":
                        yield kind, value
                    else:
                        budget = value
                explored = True
            elif plan:
                yield "status", _searching(plan)
                await self._search(plan, got)
                budget -= len(plan)

        # Snippets name things but rarely explain them: open the top results until
        # MAX_PAGES pages with real text are read (a video or index page has little, and
        # doesn't count). Going deeper, one at a time, to be sure of two good pages; for
        # a first answer, at once and briefly, so it stays quick.
        want = MAX_PAGES - opened
        candidates = [s for s in got.sources if "content" not in s]
        if want > 0 and candidates and self.config.fetch and not explored:
            if "DEEPER" in payload:
                for result in candidates[:DEEPER_TRIES]:
                    if opened >= MAX_PAGES:
                        break
                    yield "status", f"Reading {_host(result['url'])}…"
                    page = await self._open(result["url"], got)
                    if page is not None and _has_text(page):
                        result["content"] = page["content"]
                        opened += 1
            else:
                tries = candidates[: want + 1]
                yield "status", "Reading " + ", ".join(_host(r["url"]) for r in tries) + "…"
                pages = await asyncio.gather(
                    *(self._open(r["url"], got, quiet=True, wait=FIRST_PAGE_WAIT) for r in tries)
                )
                for result, page in zip(tries, pages):
                    if page is not None and _has_text(page) and opened < MAX_PAGES:
                        result["content"] = page["content"]
                        opened += 1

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

    async def _explore(
        self, payload: dict[str, Any], got: Gathered, plan: list, budget: int
    ) -> AsyncIterator[tuple[str, Any]]:
        """The research agent, from what's gathered so far. Yields ("status", text)*, then
        ("budget", searches left)."""
        seen = {_norm(s["url"]) for s in got.sources}
        for s in got.sources:  # pages already read: their links may be followed
            seen |= {_norm(lk["url"]) for lk in s.get("links") or []}
        seen |= {_norm(u) for u in _to_read(payload)}
        trail = Trail(sources=got.sources, seen=seen, searches_left=budget)
        brief = _brief(payload)
        brief["SOURCES"] = self.searcher.choices() if self.searcher else []
        brief["START"] = [{"q": q, "source": w or "web"} for q, w in plan]
        if got.sources:
            brief["READ"] = [
                {"n": i, "title": s["title"], "url": s["url"]} for i, s in enumerate(got.sources, 1)
            ]
        agent = ResearchAgent(self._llm, self.searcher, self.reader, self.meter)
        async for kind, value in agent.run(brief, trail):
            if kind == "status":
                yield kind, value
            else:
                got.research_notes = value
        got.searches += trail.searches
        got.notes = sorted(set(got.notes) | set(trail.notes))
        got.failed |= trail.failed
        yield "budget", trail.searches_left

    async def _open(
        self, url: str, got: Gathered, quiet: bool = False, wait: float | None = None
    ) -> dict[str, str] | None:
        """The page, its text also as "content" (given to the answer whole, not only as
        digested facts), or None with a note (`quiet`: without one, since the snippet
        still stands and nobody asked for that page)."""
        try:
            page = await asyncio.wait_for(read_page(url, self._fetcher), wait)
        except Exception as exc:  # noqa: BLE001 — a page we can't read is a note
            log.info("could not read %s: %r", url, exc)
            if not quiet:
                got.notes.append(f"couldn't read {_host(url)}")
            return None
        return {**page, "content": page.get("snippet") or ""}

    async def _search(self, plan: list[tuple[str, str | None]], got: Gathered) -> None:
        assert self.searcher is not None
        got.searches += [q for q, _ in plan]
        results, failed = await self.searcher.search(plan)
        got.failed |= {note.split(" ", 1)[0] for note in failed}  # "<name> failed|timed out"
        known = {s["url"] for s in got.sources}
        new = []
        for r in results:  # the same page from two queries or sources: once
            if r["url"] not in known:
                known.add(r["url"])
                new.append(r)
        room = MAX_SOURCES_TOTAL - len(got.sources)
        got.sources += new[: min(MAX_RESULTS, room)]
        got.notes = sorted(set(got.notes) | set(failed))

    async def _plan(self, payload: dict[str, Any]) -> tuple[list[tuple[str, str | None]], bool]:
        """Does answering need a search, for what, and where ([] on any doubt); and does it
        need links followed (explore)?"""
        assert self.searcher is not None
        brief = _brief(payload)
        brief["SOURCES"] = self.searcher.choices()
        data = await self._call(
            DECIDE_SEARCH_SYSTEM.replace("{max}", str(self.config.max_searches)), brief, 300
        )
        plan = _plan_from(data.get("search") if data else None, brief["SOURCES"])
        return plan, bool(data and data.get("explore") is True)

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


async def _any(url: str) -> None:
    """No check: for a stand-in fetcher."""


def _norm(url: str) -> str:
    return urldefrag(str(url).strip())[0]


def _can_explore() -> bool:
    """The research agent runs on agent-harness's agent loop."""
    try:
        return importlib.util.find_spec("agents.base") is not None
    except ModuleNotFoundError:
        return False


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


def _has_text(page: dict[str, str]) -> bool:
    return len(page.get("content") or "") >= MIN_PAGE_TEXT


def _to_read(payload: dict[str, Any]) -> list[str]:
    """Links pasted into the question, then the pages an item being gone deeper into
    cites (its first answer had only their snippets): MAX_PAGES at most."""
    links = links_in(_asked(payload))
    cited = (payload.get("DEEPER") or {}).get("read") or []
    links += [u for u in cited if isinstance(u, str) and u not in links]
    return links[:MAX_PAGES]


def _asked(payload: dict[str, Any]) -> str:
    """What the person typed this turn: a question, or a question about an item."""
    return str(payload.get("QUESTION") or (payload.get("DEEPER") or {}).get("question") or "")


def _host(url: str) -> str:
    return (urlparse(url).hostname or url).removeprefix("www.")

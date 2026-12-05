"""The lookup agent: decides what a question needs from the web, and gets it.

An agent-harness `BaseAgent` (the ReAct loop: think, act, observe) with two harness tools:

- search: the configured sources (MCP servers through the harness's MCP client, or the
  built-in keyless ones), within the search budget, results cached;
- read: a page's text and the links on it. Tables keep their header and newest rows.

It does what a person would: search, open a result, see the "View all data" or "Download
CSV" link, follow it. A question that needs nothing from the web is finished in one step.

It only opens links it has seen: in search results, on pages it read, or in the question.
So it can't be talked into a made-up address, and `check_public` keeps it off this machine
and the local network. A page built by JavaScript is read by the configured browser, if
there is one. What it read becomes numbered sources for the answer, as with the pipeline.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urldefrag, urlparse

from interactloop.llm.json_call import UsageMeter
from interactloop.llm.prompts import RESEARCH_SYSTEM
from interactloop.search import (
    MAX_SNIPPET,
    BrowserReader,
    WebSearch,
    check_public,
    read_page,
)

log = logging.getLogger(__name__)

SOURCE = "interactloop.research"
MAX_STEPS = 8  # model calls
MAX_READS = 4  # pages opened
MAX_RESULTS_TOTAL = 16
WALL_TIME = 75.0
SHOWN_TEXT = 4500  # of a page, in what the agent sees (the answer gets the page as read)
SHOWN_LINKS = 25
THIN_PAGE = 400  # less text than this from a download: JavaScript builds the page


class PageReader:
    """Downloads a page; when that comes back nearly empty (or fails) and a browser is
    configured, reads it in the browser instead. Every link is checked to be public first."""

    def __init__(
        self,
        fetcher: Any = None,
        browser: BrowserReader | None = None,
        check: Callable[[str], Awaitable[None]] = check_public,
    ) -> None:
        self.fetcher, self.browser, self._check = fetcher, browser, check

    async def read(self, url: str) -> dict[str, Any]:
        await self._check(url)
        try:
            page: dict[str, Any] | None = await read_page(url, self.fetcher)
        except Exception as exc:
            if self.browser is None:
                raise
            log.info("download of %s failed (%r); trying the browser", url, exc)
            page = None
        thin = page is None or (not page.get("table") and len(page["snippet"]) < THIN_PAGE)
        if thin and self.browser is not None:
            shown = await self.browser.read(url)
            if page is None or len(shown["snippet"]) > len(page["snippet"]):
                page = {**shown, "browser": "yes"}
        assert page is not None
        return page


@dataclass
class Trail:
    """What one look found, and what it may still do."""

    sources: list[dict[str, Any]]  # shared with the Gathered it fills
    seen: set[str]  # links it may open
    searches: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    failed: set[str] = field(default_factory=set)
    searches_left: int = 2
    reads: int = 0


def _norm(url: str) -> str:
    return urldefrag(str(url).strip())[0]


class SearchTool:
    name = "search"

    def __init__(self, searcher: WebSearch, trail: Trail) -> None:
        self.searcher, self.trail = searcher, trail
        self.names = {c["name"] for c in searcher.choices()}

    async def execute(self, query: str = "", source: str = "", **_: Any) -> str:
        q = re.sub(r"\s+", " ", str(query or "")).strip()[:200]
        if not q:
            return "error: give a query"
        if self.trail.searches_left <= 0:
            return "not searched: the search budget is used up; read what you found, or finish"
        if q in self.trail.searches:
            return "already searched that; read a result instead"
        self.trail.searches_left -= 1
        self.trail.searches.append(q)
        where = source if source in self.names else None
        results, failed = await self.searcher.search([(q, where)])
        self.trail.failed |= {note.split(" ", 1)[0] for note in failed}
        self.trail.notes = sorted(set(self.trail.notes) | set(failed))
        known = {_norm(s["url"]) for s in self.trail.sources}
        lines = []
        for r in results:
            url = _norm(r["url"])
            self.trail.seen.add(url)
            if url in known:
                n = next(i for i, s in enumerate(self.trail.sources, 1) if _norm(s["url"]) == url)
            elif len(self.trail.sources) < MAX_RESULTS_TOTAL:
                self.trail.sources.append(r)
                known.add(url)
                n = len(self.trail.sources)
            else:
                continue
            snippet = str(r.get("snippet") or "")[:MAX_SNIPPET]
            lines.append(f"[{n}] {r.get('title') or url}  {url}\n    {snippet}")
        return "\n".join(lines) or ("no results" + (f" ({'; '.join(failed)})" if failed else ""))


class ReadTool:
    name = "read"

    def __init__(self, reader: PageReader, trail: Trail) -> None:
        self.reader, self.trail = reader, trail

    async def execute(self, url: str = "", **_: Any) -> str:
        url = _norm(url)
        if not url:
            return "error: give a url"
        if url not in self.trail.seen:
            return (
                "not opened: only links from search results, from pages you read, or from "
                "the question can be opened"
            )
        for i, s in enumerate(self.trail.sources, 1):
            if _norm(s["url"]) == url and s.get("content"):
                return f"already read as [{i}]"
        if self.trail.reads >= MAX_READS:
            return "not opened: enough pages have been read; finish now"
        self.trail.reads += 1
        try:
            page = await self.reader.read(url)
        except Exception as exc:  # noqa: BLE001 — a page it can't read is a note, not a failure
            host = urlparse(url).hostname or url
            self.trail.notes.append(f"couldn't read {host}")
            return f"error: couldn't read it ({exc})"
        links = page.get("links") or []
        self.trail.seen |= {_norm(lk["url"]) for lk in links}
        self.trail.seen.add(_norm(page["url"]))
        content = page["snippet"]
        entry = {
            "url": page["url"],
            "title": page.get("title") or page["url"],
            "snippet": content[:MAX_SNIPPET],
            "content": content,
            "read": "yes",  # it chose to open this: always listed with the answer
        }
        n = next((i for i, s in enumerate(self.trail.sources, 1) if _norm(s["url"]) == url), None)
        if n is None:
            self.trail.sources.append(entry)
            n = len(self.trail.sources)
        else:
            self.trail.sources[n - 1] = {**self.trail.sources[n - 1], **entry}
        shown = content if len(content) <= SHOWN_TEXT else content[:SHOWN_TEXT] + "\n…(cut)"
        listed = "\n".join(f"- {lk['text']}  {lk['url']}" for lk in links[:SHOWN_LINKS])
        kind = " (a table: header and newest rows)" if page.get("table") else ""
        return f"[{n}] {entry['title']}  {page['url']}{kind}\n{shown}" + (
            f"\nLinks on this page:\n{listed}" if listed else ""
        )


class ResearchAgent:
    def __init__(
        self,
        llm: Any,
        searcher: WebSearch | None,
        reader: PageReader,
        meter: UsageMeter | None = None,
    ) -> None:
        self._llm = llm
        self.searcher = searcher
        self.reader = reader
        self.meter = meter or UsageMeter()

    async def run(self, brief: dict[str, Any], trail: Trail) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("status", text)* as it goes, then one ("done", {"notes", "ok"}): its own
        summary of what it found, and whether it finished (not: it failed, or ran out of
        steps or time). Everything it found is in `trail`."""
        agent = self._agent(trail)
        queue: asyncio.Queue = asyncio.Queue()

        async def pump() -> None:
            try:
                async for event in agent.run_stream(json.dumps(brief, ensure_ascii=False)):
                    queue.put_nowait(event)
            except Exception as exc:  # noqa: BLE001 — less found, not a failed turn
                log.info("research agent failed: %r", exc)
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(pump())  # so Stop (closing this generator) cancels it
        notes, said, ok = "", "", False
        try:
            while (event := await queue.get()) is not None:
                kind = getattr(event.type, "value", event.type)
                if kind == "thought":
                    self.meter.add(SOURCE, getattr(self._llm, "last_usage", None))
                elif kind == "action":
                    saying = _saying(event.payload["tool"], event.payload["args"], self.searcher)
                    if saying and saying != said:
                        yield "status", saying
                        said = saying
                elif kind == "task_done":
                    notes = str(event.payload.get("answer") or "").strip()
                    ok = True
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        yield "done", {"notes": notes[:1500], "ok": ok}

    def _agent(self, trail: Trail) -> Any:
        from agents.base import AgentConfig, BaseAgent
        from harness.runtime import BudgetGuard, GuardrailConfig, Tracer
        from memory.manager import MemoryManager
        from memory.stores import InMemoryEpisodicStore, InMemorySemanticStore

        tools: dict[str, Any] = {"read": ReadTool(self.reader, trail)}
        if self.searcher is not None:
            tools["search"] = SearchTool(self.searcher, trail)
        config = AgentConfig(
            agent_id="research",
            role="looks things up on the web by searching and following links",
            system_prompt=RESEARCH_SYSTEM.replace("{max_reads}", str(MAX_READS)),
            allowed_tools=list(tools),
            max_steps=MAX_STEPS,
            memory_context_enabled=False,
            confidence_from_llm=False,
            working_memory_max_tokens=40_000,
            max_observation_chars=SHOWN_TEXT + 3000,
        )
        memory = MemoryManager(
            semantic_store=InMemorySemanticStore(),
            episodic_store=InMemoryEpisodicStore(),
            llm=self._llm,
        )
        return BaseAgent(
            config=config,
            tools=tools,
            memory=memory,
            tracer=Tracer(),
            guard=BudgetGuard(GuardrailConfig(max_wall_time_seconds=WALL_TIME)),
            llm=self._llm,
            checkpoint_store=None,
        )


def _saying(tool: str, args: dict[str, Any], searcher: WebSearch | None) -> str:
    if tool == "search":
        q = str(args.get("query") or "").strip()
        names = {c["name"] for c in searcher.choices()} if searcher else set()
        where = args.get("source") if args.get("source") in names else "the web"
        return f"Searching {where} for “{q}”…" if q else ""
    if tool == "read":
        host = (urlparse(str(args.get("url") or "")).hostname or "").removeprefix("www.")
        return f"Reading {host}…" if host else ""
    return ""

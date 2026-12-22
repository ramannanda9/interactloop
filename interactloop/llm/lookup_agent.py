"""The lookup agent: decides what a question needs, from the web and the project folder.

One agent-harness `BaseAgent` (the ReAct loop: think, act, observe). Its harness tools are
the ones that are on for this turn:

- the web: `search` (the configured sources: MCP servers through the harness's MCP client,
  or the built-in keyless ones; within the search budget, results cached), `read_page`
  (a page's text, its links and its captioned figures; tables keep their header and newest
  rows) and `look_at_image` (a figure from a page, shown to the model with a question: what
  a diagram says that the page's text doesn't);
- the folder: `grep`, `glob` and `read_file`, read-only, inside the folder, skipping private
  files (see interactloop.files). It never runs commands: when one would help it says so,
  and the answer can suggest it for the person to run with `! command`;
- their earlier conversations: `recall` (interactloop.recall), with the memory on: what was
  asked and answered there, by what it was about and when.

It does what a person would: grep for a name and read around it; search, open a result, see
the "Download CSV" link, follow it; find a version in the folder, then search for it. A
question that needs nothing is finished in one step.

It only opens web links it has seen (in results, on pages it read, or in the question), and
`check_public` keeps it off this machine and the local network. A page built by JavaScript
is read by the configured browser, if there is one. Everything it read becomes numbered
sources for the answer, in the order read.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urldefrag, urlparse

from interactloop.files import MAX_READ_LINES, FileError, LocalFiles
from interactloop.llm.json_call import UsageMeter
from interactloop.llm.prompts import lookup_system
from interactloop.search import (
    MAX_SNIPPET,
    BrowserReader,
    WebSearch,
    check_public,
    excerpt,
    fetch_image,
    read_page,
)

log = logging.getLogger(__name__)

SOURCE = "interactloop.lookup"
MAX_STEPS = 10  # model calls
WALL_TIME = 120.0  # the whole look
# The web
MAX_READS = 4  # pages opened
MAX_LOOKS = 2  # images looked at
LOOK_TOKENS = 4000  # thinking and what it says about one image (LOOK_SYSTEM: 200 words)
MAX_RESULTS_TOTAL = 16  # or every search's results, when more searches are allowed
SHOWN_TEXT = 8000  # of a page, in what the agent sees (the answer gets the page as read)
SHOWN_LINKS = 25
THIN_PAGE = 400  # less text than this from a download: JavaScript builds the page
# Earlier conversations
MAX_RECALLS = 2
# The folder
MAX_EXCERPTS = 8
MAX_EXCERPT_CHARS = 8_000  # one read, as given to the models
MAX_TOTAL_CHARS = 32_000  # everything read, together
MAX_RESULT_CHARS = 3_000  # a grep or glob result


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

    async def read(self, url: str, focus: str = "") -> dict[str, Any]:
        """`focus`: what's being looked for, so a long page keeps the parts about it."""
        await self._check(url)
        try:
            page: dict[str, Any] | None = await read_page(url, self.fetcher, focus)
        except Exception as exc:
            if self.browser is None:
                raise
            log.info("download of %s failed (%r); trying the browser", url, exc)
            page = None
        thin = page is None or (not page.get("table") and len(page["snippet"]) < THIN_PAGE)
        if thin and self.browser is not None:
            shown = await self.browser.read(url, focus=focus)
            if page is None or len(shown["snippet"]) > len(page["snippet"]):
                page = {**shown, "browser": "yes"}
        assert page is not None
        return page

    async def image(self, url: str) -> tuple[bytes, str]:
        """An image's bytes and type, checked like a page (a stand-in fetcher in tests)."""
        await self._check(url)
        return await fetch_image(url, self.fetcher)


@dataclass
class Trail:
    """What one look found, and what it may still do."""

    sources: list[dict[str, Any]]  # shared with the Gathered it fills
    seen: set[str] = field(default_factory=set)  # web links it may open
    searches: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    failed: set[str] = field(default_factory=set)
    searches_left: int = 2
    max_results: int = MAX_RESULTS_TOTAL
    reads: int = 0
    looks: int = 0
    images: dict[str, str] = field(default_factory=dict)  # figures seen: url -> caption
    question: str = ""  # what a long page is cut around, unless read_page says what it's after
    recalls: int = 0

    def files_full(self) -> bool:
        excerpts = [s for s in self.sources if "path" in s]
        chars = sum(len(s["content"]) for s in excerpts)
        return len(excerpts) >= MAX_EXCERPTS or chars >= MAX_TOTAL_CHARS

    def number(self, url: str) -> int | None:
        return next(
            (i for i, s in enumerate(self.sources, 1) if _norm(s.get("url", "")) == url), None
        )


def _norm(url: str) -> str:
    return urldefrag(str(url).strip())[0]


# ── the web ───────────────────────────────────────────────────────────────────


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
        lines = []
        for r in results:
            url = _norm(r["url"])
            self.trail.seen.add(url)
            n = self.trail.number(url)
            if n is None:
                if len(self.trail.sources) >= self.trail.max_results:
                    continue
                self.trail.sources.append(r)
                n = len(self.trail.sources)
            snippet = str(r.get("snippet") or "")[:MAX_SNIPPET]
            when = f" ({r['date']})" if r.get("date") else ""
            lines.append(f"[{n}] {r.get('title') or url}{when}  {url}\n    {snippet}")
        return "\n".join(lines) or ("no results" + (f" ({'; '.join(failed)})" if failed else ""))


class ReadPageTool:
    name = "read_page"

    def __init__(self, reader: PageReader, trail: Trail) -> None:
        self.reader, self.trail = reader, trail

    async def execute(self, url: str = "", look_for: str = "", **_: Any) -> str:
        url = _norm(url)
        if not url:
            return "error: give a url"
        if url not in self.trail.seen:
            return (
                "not opened: only links from search results, from pages you read, or from "
                "the question can be opened"
            )
        n = self.trail.number(url)
        if n is not None and self.trail.sources[n - 1].get("content"):
            return f"already read as [{n}]"
        if self.trail.reads >= MAX_READS:
            return "not opened: enough pages have been read; finish now"
        self.trail.reads += 1
        focus = f"{str(look_for or '')[:200]} {self.trail.question}".strip()
        try:
            page = await self.reader.read(url, focus)
        except Exception as exc:  # noqa: BLE001 — a page it can't read is a note, not a failure
            self.trail.notes.append(f"couldn't read {urlparse(url).hostname or url}")
            return f"error: couldn't read it ({exc})"
        links = page.get("links") or []
        images = page.get("images") or []
        self.trail.seen |= {_norm(lk["url"]) for lk in links}
        for im in images:
            self.trail.images.setdefault(_norm(im["url"]), im["text"])
        self.trail.seen.add(_norm(page["url"]))
        content = page["snippet"]
        entry = {
            "url": page["url"],
            "title": page.get("title") or page["url"],
            "snippet": content[:MAX_SNIPPET],
            "content": content,
            "read": "yes",  # it chose to open this: always listed with the answer
        }
        if n is None:
            self.trail.sources.append(entry)
            n = len(self.trail.sources)
        else:
            self.trail.sources[n - 1] = {**self.trail.sources[n - 1], **entry}
        # The agent sees the parts about what it's after; the answer gets the whole page.
        shown = excerpt(content, focus, SHOWN_TEXT)
        listed = "\n".join(f"- {lk['text']}  {lk['url']}" for lk in links[:SHOWN_LINKS])
        figures = "\n".join(f"- {im['text']}  {im['url']}" for im in images)
        kind = " (a table: header and newest rows)" if page.get("table") else ""
        return (
            f"[{n}] {entry['title']}  {page['url']}{kind}\n{shown}"
            + (f"\nLinks on this page:\n{listed}" if listed else "")
            + (
                f"\nFigures on this page (look_at_image can see them):\n{figures}"
                if figures
                else ""
            )
        )


LOOK_SYSTEM = """You are shown one image from a web page, with what someone wants to know.
Describe what the image shows that bears on it: labels, boxes and arrows, numbers, axes,
the order things happen in. Say only what is in the image; if it doesn't show what's asked,
say so. Plain text, no preamble, at most 200 words."""


class LookImageTool:
    """Shows a figure from a page to the model and returns what it sees: a diagram's boxes
    and arrows, a chart's numbers. Only figures listed on pages it read; MAX_LOOKS a turn."""

    name = "look_at_image"

    def __init__(self, reader: PageReader, trail: Trail, llm: Any, meter: UsageMeter) -> None:
        self.reader, self.trail, self.llm, self.meter = reader, trail, llm, meter

    async def execute(self, url: str = "", question: str = "", **_: Any) -> str:
        from harness.llm.content import image_part, text_part

        url = _norm(url)
        if url not in self.trail.images:
            return "not looked at: only figures listed on pages you read can be looked at"
        n = self.trail.number(url)
        if n is not None:
            return f"already looked at as [{n}]"
        if self.trail.looks >= MAX_LOOKS:
            return "not looked at: enough images for one answer; finish now"
        self.trail.looks += 1
        caption = self.trail.images[url]
        ask = str(question or "").strip()[:300] or self.trail.question or "What does it show?"
        try:
            data, kind = await self.reader.image(url)
            content = [
                text_part(f"Caption: {caption}\nWanted: {ask}"),
                image_part(data, kind),
            ]
            res = await self.llm.complete(
                LOOK_SYSTEM,
                [{"role": "user", "content": content}],
                source=SOURCE,
                max_tokens=LOOK_TOKENS,
            )
            self.meter.add(SOURCE, getattr(self.llm, "last_usage", None))
        except Exception as exc:  # noqa: BLE001 — an image it can't see is a note
            host = urlparse(url).hostname or url
            self.trail.notes.append(f"couldn't look at an image on {host}")
            return f"error: couldn't look at it ({exc})"
        seen = (res.get("text") if isinstance(res, dict) else str(res) or "").strip()
        self.trail.sources.append(
            {
                "url": url,
                "title": f"Figure: {caption}"[:160],
                "snippet": seen[:MAX_SNIPPET],
                "content": f"(what the image shows, as described by the model)\n{seen}",
                "read": "yes",
            }
        )
        return f"[{len(self.trail.sources)}] Figure: {caption}\n{seen}"


# ── earlier conversations ─────────────────────────────────────────────────────


class RecallTool:
    """Searches earlier conversations: the agent says what about and when, and the places
    found go to the answer as sources (no link: `place` opens them in the app). The agent
    gets a line per place, not their text: it has nothing to interpret in them."""

    name = "recall"

    def __init__(self, recall: Any, trail: Trail) -> None:
        self.recall, self.trail = recall, trail

    async def execute(self, about: str = "", since: str = "", until: str = "", **_: Any) -> str:
        start, end = _date(since), _date(until, next_day=True)
        about = str(about or "").strip()
        if not about and start is None and end is None:
            return "error: give what it was about, or dates (since/until), or both"
        if self.trail.recalls >= MAX_RECALLS:
            return "not recalled: enough for one answer; finish now"
        self.trail.recalls += 1
        try:
            places = await self.recall.find(about, start, end)
        except Exception as exc:  # noqa: BLE001 — nothing recalled is a note, not a failure
            log.warning("recall failed: %r", exc)
            return f"error: couldn't recall ({exc})"
        lines = []
        for p in places:
            key = (p["place"]["thread"], p["place"]["path"])
            n = next(
                (
                    i
                    for i, s in enumerate(self.trail.sources, 1)
                    if s.get("place") and (s["place"]["thread"], s["place"]["path"]) == key
                ),
                None,
            )
            if n is None:
                self.trail.sources.append(
                    {"url": "", "title": p["title"], "content": p["content"], "place": p["place"]}
                )
                n = len(self.trail.sources)
            lines.append(f"[{n}] {p['title']}" + (f": {p['gist']}" if p.get("gist") else ""))
        if not lines:
            return "nothing found in their earlier conversations"
        return (
            "Found (what was said there goes to the reply with these numbers; there's"
            " nothing more to read):\n" + "\n".join(lines)
        )


def _date(value: Any, next_day: bool = False) -> float | None:
    """ "2026-12-03" → that day's local midnight in unix seconds (the next day's, for an
    inclusive end), or None."""
    try:
        t = time.strptime(str(value or "").strip()[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return time.mktime(t) + (86400 if next_day else 0)


# ── the folder ────────────────────────────────────────────────────────────────


class GrepTool:
    name = "grep"

    def __init__(self, files: LocalFiles) -> None:
        self.files = files

    async def execute(self, pattern: str = "", within: str = "", **_: Any) -> str:
        if not pattern.strip():
            return "error: give a pattern"
        hits = self.files.grep(pattern, within or None)
        text = "\n".join(f"{p}:{n}: {line}" for p, n, line in hits)
        return _cap(text, MAX_RESULT_CHARS) or "no matches"


class GlobTool:
    name = "glob"

    def __init__(self, files: LocalFiles) -> None:
        self.files = files

    async def execute(self, pattern: str = "*", **_: Any) -> str:
        return _cap("\n".join(self.files.glob(pattern)), MAX_RESULT_CHARS) or "no files match"


class ReadFileTool:
    name = "read_file"

    def __init__(self, files: LocalFiles, trail: Trail) -> None:
        self.files, self.trail = files, trail

    async def execute(self, path: str = "", start: Any = 1, end: Any = None, **_: Any) -> str:
        if self.trail.files_full():
            return "not read: enough has been read for one answer; finish now"
        try:
            ex = self.files.read(path, _int(start, 1), _int(end, None))
        except FileError as exc:
            return f"error: {exc}"
        for i, s in enumerate(self.trail.sources, 1):
            if s.get("path") == ex.path and s["start"] <= ex.start and ex.end <= s["end"]:
                return f"already read as [{i}]"
        lines = f"{ex.start}-{ex.end}" if ex.end > ex.start else str(ex.start)
        self.trail.sources.append(
            {
                "url": f"/api/file?path={quote(ex.path)}#L{ex.start}",
                "title": f"{ex.path}:{lines}",
                "content": _cap(ex.text, MAX_EXCERPT_CHARS),
                "path": ex.path,  # these three only for spotting a re-read
                "start": ex.start,
                "end": ex.end,
            }
        )
        more = f" (the file has {ex.total} lines)" if ex.end < ex.total else ""
        return f"[{len(self.trail.sources)}] {ex.path}:{lines}{more}\n{ex.text}"


# ── the agent ─────────────────────────────────────────────────────────────────


class LookupAgent:
    def __init__(
        self,
        llm: Any,
        searcher: WebSearch | None = None,
        reader: PageReader | None = None,
        files: LocalFiles | None = None,
        meter: UsageMeter | None = None,
        recall: Any = None,
    ) -> None:
        self._llm = llm
        self.searcher = searcher  # None: no web tools
        self.reader = reader
        self.files = files  # None: no folder tools
        self.meter = meter or UsageMeter()
        self.recall = recall  # interactloop.recall.Recall; None: no recall tool

    async def run(self, brief: dict[str, Any], trail: Trail) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("status", text)* as it goes, then one ("done", {"notes", "ok", "looked"}):
        its own summary of what it found, whether it finished (not: it failed, or ran out of
        steps or time), and whether it used any tool. What it found is in `trail`."""
        agent = self._agent(trail)
        queue: asyncio.Queue = asyncio.Queue()

        async def pump() -> None:
            try:
                async for event in agent.run_stream(json.dumps(brief, ensure_ascii=False)):
                    queue.put_nowait(event)
            except Exception as exc:  # noqa: BLE001 — less found, not a failed turn
                log.info("lookup agent failed: %r", exc)
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(pump())  # so Stop (closing this generator) cancels it
        notes, said, ok, looked = "", "", False, False
        try:
            while (event := await queue.get()) is not None:
                kind = getattr(event.type, "value", event.type)
                if kind == "thought":
                    self.meter.add(SOURCE, getattr(self._llm, "last_usage", None))
                elif kind == "action":
                    looked = True
                    saying = self._saying(event.payload["tool"], event.payload["args"])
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
        yield "done", {"notes": notes[:1500], "ok": ok, "looked": looked}

    def _agent(self, trail: Trail) -> Any:
        from agents.base import AgentConfig, BaseAgent
        from harness.runtime import BudgetGuard, GuardrailConfig, Tracer
        from memory.manager import MemoryManager
        from memory.stores import InMemoryEpisodicStore, InMemorySemanticStore

        tools: dict[str, Any] = {}
        if self.searcher is not None and self.reader is not None:
            tools["search"] = SearchTool(self.searcher, trail)
            tools["read_page"] = ReadPageTool(self.reader, trail)
            tools["look_at_image"] = LookImageTool(self.reader, trail, self._llm, self.meter)
        if self.files is not None:
            tools["grep"] = GrepTool(self.files)
            tools["glob"] = GlobTool(self.files)
            tools["read_file"] = ReadFileTool(self.files, trail)
        if self.recall is not None:
            tools["recall"] = RecallTool(self.recall, trail)
        config = AgentConfig(
            agent_id="lookup",
            role="looks things up on the web and in the project folder",
            system_prompt=lookup_system(
                web="search" in tools,
                files="grep" in tools,
                recall="recall" in tools,
                max_reads=MAX_READS,
                max_lines=MAX_READ_LINES,
            ),
            allowed_tools=list(tools),
            max_steps=MAX_STEPS,
            memory_context_enabled=False,
            confidence_from_llm=False,
            working_memory_max_tokens=40_000,
            max_observation_chars=max(MAX_EXCERPT_CHARS, SHOWN_TEXT) + 3000,  # + links, figures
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
            checkpoint_store=None,  # nothing about your files is written to disk
        )

    def _saying(self, tool: str, args: dict[str, Any]) -> str:
        """What the page shows while it works."""
        folder = self.files.name if self.files else ""
        if tool == "search":
            q = str(args.get("query") or "").strip()
            names = {c["name"] for c in self.searcher.choices()} if self.searcher else set()
            where = args.get("source") if args.get("source") in names else "the web"
            return f"Searching {where} for “{q}”…" if q else ""
        if tool == "read_page":
            host = (urlparse(str(args.get("url") or "")).hostname or "").removeprefix("www.")
            return f"Reading {host}…" if host else ""
        if tool == "look_at_image":
            host = (urlparse(str(args.get("url") or "")).hostname or "").removeprefix("www.")
            return f"Looking at a figure from {host}…" if host else "Looking at a figure…"
        if tool == "grep":
            pattern = str(args.get("pattern") or "").strip()
            return f"Searching {folder} for “{pattern}”…" if pattern else ""
        if tool == "read_file":
            return f"Reading {args.get('path', '')}…"
        if tool == "glob":
            return f"Listing {args.get('pattern', '')} in {folder}…"
        if tool == "recall":
            about = str(args.get("about") or "").strip()
            return (
                f"Looking back for “{about}”…"
                if about
                else "Looking back at earlier conversations…"
            )
        return ""


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\n…(cut)"


def _int(value: Any, default: Any) -> Any:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

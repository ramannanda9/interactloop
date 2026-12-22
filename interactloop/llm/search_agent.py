"""The lookup step: gathers what an answer needs before the answer is written.

1. Links pasted into the question are read (and, going deeper into an item, the pages it
   cites: the first answer only saw their search snippets). No decision needed: read them.
2. One agent-harness agent (lookup_agent.py) takes the question and decides for itself what
   it needs, with the tools that are on: the web (search the configured sources, read pages
   and follow their links) when it's on and sources are configured, and the project folder
   (grep, glob, read files) when it's open. A question that needs nothing is finished in one
   step. It runs on a small, cheap model when there is one.

The answering model then gets what was read as numbered sources, plus the agent's notes. If
the agent fails, the answer is told the lookup failed: never that there's no web access.
"""

from __future__ import annotations

import importlib.util
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urldefrag, urlparse

from interactloop.files import LocalFiles
from interactloop.llm.json_call import UsageMeter
from interactloop.llm.lookup_agent import MAX_RESULTS_TOTAL, LookupAgent, PageReader, Trail
from interactloop.search import (
    MAX_PAGES,
    PER_QUERY,
    BrowserReader,
    WebSearch,
    check_public,
    links_in,
)
from interactloop.settings import SearchConfig

log = logging.getLogger(__name__)

LOOKUP_FAILED = "the lookup step failed this time (nothing was looked up)"


@dataclass
class Gathered:
    """What the lookup step found for one question."""

    sources: list[dict[str, str]] = field(default_factory=list)  # numbered by position + 1
    notes: list[str] = field(default_factory=list)  # sources that failed, links not read
    searches: list[str] = field(default_factory=list)
    failed: set[str] = field(default_factory=set)  # sources that failed this turn
    lookup_notes: str = ""  # the lookup agent's own summary of what it found

    def payload(self) -> dict[str, Any]:
        """What the answering model is given."""
        out: dict[str, Any] = {}
        if self.sources:
            # "content" (a page read, a file excerpt, a command's output) is given whole;
            # a snippet never next to its page's text.
            keep = ("url", "title", "date", "snippet", "content")
            out["SOURCES"] = [
                {"n": i + 1, **{k: s[k] for k in keep if s.get(k)}}
                for i, s in enumerate(self.sources)
            ]
            for given, s in zip(out["SOURCES"], self.sources):
                if s.get("content"):
                    given.pop("snippet", None)
        if self.notes:
            out["SOURCE_NOTES"] = self.notes
        if self.lookup_notes:
            out["LOOKUP_NOTES"] = self.lookup_notes
        return out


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
        # The agent's reader. A fetcher given here is a stand-in (tests), so its made-up
        # hosts aren't looked up; the real one checks every link itself.
        reader_fetch = fetcher if config.fetch else _NoFetch()
        self.reader = PageReader(
            reader_fetch,
            browser if config.fetch else None,
            check=check_public if fetcher is None else _any,
        )

    async def run(
        self,
        payload: dict[str, Any],
        search: bool,
        web: bool = True,
        files: LocalFiles | None = None,
        recall: Any = None,
    ) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("status", text)* then exactly one ("done", Gathered).
        `web=False`: nothing leaves the machine. `search=False`: no web tools (the answer's
        model searches itself); pasted links are still read. `files`: the open folder.
        `recall`: their earlier conversations (interactloop.recall.Recall)."""
        got = Gathered()
        search = search and web and self.searcher is not None
        if web and self.config.fetch:
            for url in _to_read(payload):
                yield "status", f"Reading {_host(url)}…"
                page = await self._open(url, got, _focus(payload))
                if page is not None:
                    got.sources.append({**page, "read": "yes"})
        question = str(payload.get("QUESTION") or "")
        if search or files is not None:  # the agent looks; it may recall too
            if not has_harness():
                got.notes.append("looking things up needs agent-harness, which isn't installed")
            else:
                async for status in self._look(payload, got, search, files, recall):
                    yield "status", status
        elif recall is not None and recall.asked_for(question):
            # Only earlier conversations: read here, no model call (interactloop.recall).
            yield "status", "Looking back at your earlier conversations…"
            await self._recall(recall, question, got)
        yield "done", got

    async def _recall(self, recall: Any, question: str, got: Gathered) -> None:
        """Places in earlier conversations the question refers back to, as sources."""
        try:
            places = await recall.from_question(question)
        except Exception as exc:  # noqa: BLE001 — nothing recalled is a note, not a failure
            log.warning("recall failed: %r", exc)
            places = []
        for p in places:
            got.sources.append(
                {"url": "", "title": p["title"], "content": p["content"], "place": p["place"]}
            )
        if not places:
            got.notes.append("nothing in their earlier conversations matched")

    async def _look(
        self,
        payload: dict[str, Any],
        got: Gathered,
        search: bool,
        files: LocalFiles | None,
        recall: Any = None,
    ) -> AsyncIterator[str]:
        """The agent: looks as it sees fit, filling `got`."""
        seen = {_norm(u) for u in _to_read(payload)}
        earlier = [p for p in payload.get("PAGES_SEEN") or [] if isinstance(p, dict)]
        seen |= {_norm(p["url"]) for p in earlier if p.get("url")}
        for s in got.sources:  # pages already read: their links may be followed
            seen.add(_norm(s["url"]))
            seen |= {_norm(lk["url"]) for lk in s.get("links") or []}
        trail = Trail(
            sources=got.sources,
            seen=seen,
            searches_left=self.config.max_searches,
            max_results=max(MAX_RESULTS_TOTAL, self.config.max_searches * PER_QUERY),
            reads=0,
            question=_focus(payload),
        )
        for s in got.sources:  # figures on pages given in the question can be looked at
            for im in s.get("images") or []:
                trail.images.setdefault(_norm(im["url"]), im["text"])
        brief = _brief(payload)
        if search and self.searcher is not None:
            brief["SOURCES"] = self.searcher.choices()
        if earlier and search:
            brief["EARLIER"] = earlier
        if got.sources:
            brief["READ"] = [
                {"n": i, "title": s["title"], "url": s["url"]}
                | ({"figures": s["images"]} if s.get("images") else {})
                for i, s in enumerate(got.sources, 1)
            ]
        if files is not None:
            brief["FOLDER"] = {"name": files.name, "files": files.overview()}
        agent = LookupAgent(
            self._llm,
            self.searcher if search else None,
            self.reader if search else None,
            files,
            self.meter,
            recall=recall,
        )
        result: dict[str, Any] = {}
        async for kind, value in agent.run(brief, trail):
            if kind == "status":
                yield value
            else:
                result = value
        # Its notes, when it looked at something (it used a tool, or was given pages to
        # read): not a "nothing needed" from a question it answered without looking.
        if result.get("looked") or "READ" in brief:
            got.lookup_notes = result.get("notes", "")
        got.searches += trail.searches
        got.notes = sorted(set(got.notes) | set(trail.notes))
        got.failed |= trail.failed
        if not result.get("ok"):
            got.notes.append(LOOKUP_FAILED)
        for s in got.sources:  # only for spotting a re-read
            for key in ("path", "start", "end", "links", "images"):
                s.pop(key, None)

    async def _open(self, url: str, got: Gathered, focus: str = "") -> dict[str, Any] | None:
        """The page, its text also as "content" (given to the answer whole), or None with
        a note."""
        try:
            page = await self.reader.read(url, focus)
        except Exception as exc:  # noqa: BLE001 — a page we can't read is a note
            log.info("could not read %s: %r", url, exc)
            got.notes.append(f"couldn't read {_host(url)}")
            return None
        return {**page, "content": page.get("snippet") or ""}


def has_harness() -> bool:
    """The agent runs on agent-harness's agent loop."""
    try:
        return importlib.util.find_spec("agents.base") is not None
    except ModuleNotFoundError:
        return False


def _focus(payload: dict[str, Any]) -> str:
    """What this look is after, in the person's words: the question, and when going deeper
    the item and its question. A long page is cut around these words."""
    deeper = payload.get("DEEPER") or {}
    parts = [payload.get("QUESTION"), deeper.get("item"), deeper.get("question")]
    return " ".join(str(p) for p in parts if p)[:400]


def _brief(payload: dict[str, Any]) -> dict[str, Any]:
    brief: dict[str, Any] = {k: payload[k] for k in ("TODAY", "QUESTION") if k in payload}
    if "DEEPER" in payload:
        deeper = payload["DEEPER"]
        brief["ABOUT"] = {k: deeper.get(k) for k in ("item", "detail", "question")}
    turns = payload.get("CONVERSATION", [])
    # The first question too: it names the topic that "ok, plot it" three turns later doesn't.
    kept = turns[-3:] if len(turns) <= 3 else [turns[0], *turns[-3:]]
    brief["CONVERSATION"] = [
        {"asked": t.get("asked", ""), "answered": str(t.get("answered", ""))[:300]} for t in kept
    ]
    return brief


class _NoFetch:
    async def execute(self, url: str, timeout_seconds: float = 0, **_: Any) -> Any:
        raise RuntimeError("reading pages is off in settings (search.fetch = false)")


async def _any(url: str) -> None:
    """No check: for a stand-in fetcher."""


def _norm(url: str) -> str:
    return urldefrag(str(url).strip())[0]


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

"""One turn: text that streams, then (optionally) a validated view and code.

The model writes the text first and the JSON after a marker, so the text can be shown
token by token while the rest is still being written. The JSON is checked against the
catalog in `interactloop.views`; if it fails, one repair call asks for just the
corrected JSON (the text already on screen is kept). No JSON at all is a plain answer.

Looking things up, before or while answering (each step reported as a "status" so the
page can say what's happening during the pause):

- Links pasted into the question are read (agent-harness HTTPFetch) and given to the model.
- A model with its own search tool (agent-harness >= 0.15 reports its events) searches
  inside the answer call; the answer keeps the sources its text cited.
- Any other model, when search sources are configured, gets one small call that decides
  whether to search and for what; the results are numbered for the answer, which cites
  them as [n]. Only numbers that exist become sources, so links are never invented.

All of it is off for a conversation whose web toggle is off.

Started inside a folder, the files agent (same small model) first looks through that folder
when the question is about it, and the answer cites the excerpts it read as [n]. A message
that starts with "!" is a command the person runs there: its output is shown first, then
explained, citing it as [1]. The model never runs commands; it can only suggest them
("commands"), for the person to run. All of that is off when the folder toggle is off.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any

from interactloop.files import LocalFiles
from interactloop.llm.json_call import LLMOutputError, UsageMeter, complete_json, parse_json_text
from interactloop.llm.prompts import (
    FAMILIAR_RULES,
    FOLDER_RULES,
    LOOKUP_RULES,
    RESPOND_SYSTEM,
    SEARCH_RULES,
    SOURCES_RULES,
    VIEW_MARKER,
)
from interactloop.llm.search_agent import Gathered, SearchAgent
from interactloop.search import BrowserReader, WebSearch
from interactloop.settings import SearchConfig
from interactloop.views import ViewError, clean_say, validate_answer

log = logging.getLogger(__name__)

SOURCE = "interactloop.respond"
MAX_SOURCES = 8
_CITE = re.compile(r"\[(\d{1,2})\]")
WEB_SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search"}  # + max_uses
_DONE = object()
FALLBACK_SAY = "Here's how it looks."
# JSON starting a line: a model that skipped the marker. Braces inside prose are fine.
_JSON_START = re.compile(r"(?:^|\n)\s*\{")


class HarnessResponder:
    def __init__(
        self,
        llm: Any,
        meter: UsageMeter | None = None,
        max_tokens: int = 16_000,  # thinking counts toward it
        web_search: bool = True,
        search: WebSearch | None = None,
        config: SearchConfig | None = None,
        fetcher: Any = None,
        search_llm: Any = None,
        files: LocalFiles | None = None,
        browser: Any = None,
    ) -> None:
        self._llm = llm
        self._max_tokens = max_tokens
        self.meter = meter or UsageMeter()
        self.config = config or (search.config if search else SearchConfig())
        allowed = web_search and self.config.enabled
        self.searcher = search if allowed and search and search.sources else None
        # The model's own search tool, only when its events (and so its sources) are visible,
        # and only when no sources are configured: configured ones are the person's choice
        # (usually cheaper), and go through the search agent on a small model.
        self.builtin = (
            allowed
            and self.searcher is None
            and self.config.builtin
            and bool(getattr(llm, "SERVER_TOOL_EVENTS", False))
        )
        self.fetch = self.config.fetch
        if self.searcher is not None:
            self.searcher.meter = self.meter
        # A browser for pages JavaScript builds: the one given, or the configured one.
        if browser is None and allowed and self.config.browser is not None:
            browser = BrowserReader(self.config.browser)
        self.browser = browser
        self.agent = SearchAgent(
            search_llm or llm,
            self.searcher,
            self.config,
            fetcher,
            meter=self.meter,
            browser=browser,
        )
        self.search_model = getattr(search_llm, "model", None)
        self.files = files

    @property
    def web_search(self) -> bool:
        return self.builtin or self.searcher is not None

    def describe(self) -> dict[str, Any]:
        """What the page shows about looking things up."""
        return {
            "builtin": self.builtin,
            "sources": self.searcher.names if self.searcher else [],
            "fetch": self.fetch,
            "folder": self.files.name if self.files else None,
        }

    def search_label(self) -> str | None:
        return self.search_model

    async def respond(
        self, payload: dict[str, Any], web: bool = True, files: bool = True, recall: Any = None
    ) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("status", text)*, ("output", ran)? and ("say", text_delta)* as they
        happen, then exactly one ("answer", {say, view?, code?, followups, commands?, output?,
        sources?, searches?}).
        `web=False` (the conversation's web toggle is off): nothing is fetched or searched.
        `files=False` (its folder toggle is off): no local file is read, no command run.
        payload["COMMAND"]: a command the person typed with "!"; it runs first, and the
        answer explains its output (nothing else is looked up).
        `recall` (interactloop.recall.Recall, with the memory on): the agent may look back at
        earlier conversations. It runs for that alone only when the question refers back."""
        folder = files and self.files is not None
        command = str(payload.get("COMMAND") or "")
        builtin = web and self.builtin and not command
        got, ran = Gathered(), None
        if command:
            if not folder:
                raise ValueError("commands run in the project folder, and it's off here")
            yield "status", f"Running `{command}`…"
            ran = await self.files.run(command)  # type: ignore[union-attr]
            yield "output", ran.as_dict()
            status = f"\n(exit {ran.exit})" if ran.exit not in (0, None) else ""
            got.sources.append(
                {
                    "url": "",
                    "title": f"$ {command}"[:160],
                    "content": (ran.output or "(no output)") + status,
                    "read": "yes",  # always listed: it's what they asked about
                }
            )
        elif (
            folder
            or (web and (self.fetch or self.searcher is not None))
            or (recall is not None and recall.asked_for(str(payload.get("QUESTION") or "")))
        ):
            # One agent, with the tools that are on: the web, the folder, earlier
            # conversations.
            async for kind, value in self.agent.run(
                payload,
                search=not builtin,
                web=web,
                files=self.files if folder else None,
                recall=recall,
            ):
                if kind == "status":
                    yield "status", value
                else:
                    got = value
        numbered = got.sources
        searches = list(got.searches)
        payload = {**payload, **got.payload()}
        payload.pop("PAGES_SEEN", None)  # the lookup's: the answer has its own SOURCES
        system = RESPOND_SYSTEM + (SEARCH_RULES if builtin else "")
        if web and not builtin and not command and (self.fetch or self.searcher is not None):
            system += LOOKUP_RULES
        system += SOURCES_RULES if numbered else ""
        system += FOLDER_RULES if folder else ""
        system += FAMILIAR_RULES if payload.get("FAMILIAR") else ""

        user = json.dumps(payload, ensure_ascii=False)
        buf, emitted, marker = "", 0, -1
        cited: dict[str, str] = {}  # built-in search: url -> title, in citation order
        async for kind, value in self._stream(user, system, tools=builtin):
            if kind == "event":
                if value["type"] == "tool_use" and value.get("name") == "web_search":
                    query = str((value.get("input") or {}).get("query") or "").strip()
                    if query:
                        searches.append(query)
                        self.meter.search("built-in")
                        yield "status", f"Searching the web for “{query}”…"
                elif value["type"] == "citation" and value["url"] not in cited:
                    cited[value["url"]] = value.get("title") or ""
                continue
            delta = value
            buf += delta
            if marker >= 0:
                continue
            marker = buf.find(VIEW_MARKER)
            if _looks_like_json(buf):  # model skipped the line; nothing to stream
                continue
            # Never emit a prefix of the marker (hold back len(marker)-1 chars), and stop
            # at JSON starting a line, so a model that skipped the marker doesn't leak its
            # view into the streamed text.
            end = marker if marker >= 0 else max(emitted, len(buf) - len(VIEW_MARKER) + 1)
            brace = _JSON_START.search(buf)
            if brace:
                end = min(end, brace.start())
            if end > emitted:
                yield "say", buf[emitted:end]
                emitted = end

        if marker >= 0:
            say_text, view_text = buf[:marker], buf[marker + len(VIEW_MARKER) :]
        else:
            say_text, view_text = _split_without_marker(buf)
        if say_text.strip() and not _looks_like_json(buf):
            if emitted < len(say_text):
                yield "say", say_text[emitted:]
            say = clean_say(say_text)
        else:  # nothing was streamed: send the line (or a stand-in) in one piece
            say = clean_say(say_text) if say_text.strip() else FALLBACK_SAY
            yield "say", say

        if not view_text.strip():  # just text: a plain answer
            answer: dict[str, Any] = {"followups": []}
        else:
            try:
                answer = validate_answer(parse_json_text(view_text))
            except (LLMOutputError, ViewError) as exc:
                answer = await self._repair(user, view_text, exc)

        found: dict[str, Any] = {}
        if any(s.get("place") for s in numbered):
            found["recalled"] = True  # it retold earlier conversations: see Conversation.run
        if numbered:
            say, found["sources"] = _numbered_sources(say, answer, numbered)
        elif cited:
            found["sources"] = [
                {"url": u, "title": (t or u)[:160]} for u, t in list(cited.items())[:MAX_SOURCES]
            ]
        if not found.get("sources"):
            found.pop("sources", None)
        if searches:
            found["searches"] = searches
        if not folder:  # nowhere to run them
            answer.pop("commands", None)
        if ran is not None:
            found["output"] = ran.as_dict()
        yield "answer", {"say": say, **answer, **found}

    async def _stream(self, user: str, system: str, tools: bool) -> AsyncIterator[tuple[str, Any]]:
        """("text", delta) and ("event", server_tool_event) in arrival order. With the
        model's own search, its stream runs in a task so an event (a search starting)
        reaches the page during the pause that follows it, not when the next text arrives."""
        if not tools:
            async for delta in self._text_stream(user, system):
                yield "text", delta
            return
        queue: asyncio.Queue = asyncio.Queue()

        async def pump() -> None:
            try:
                async for delta in self._text_stream(
                    user,
                    system,
                    tools=[{**WEB_SEARCH_TOOL, "max_uses": self.config.max_searches}],
                    on_event=lambda e: queue.put_nowait(("event", e)),
                ):
                    queue.put_nowait(("text", delta))
                queue.put_nowait((_DONE, None))
            except Exception as exc:  # noqa: BLE001 — re-raised on the reading side
                queue.put_nowait((_DONE, exc))

        task = asyncio.create_task(pump())
        try:
            while True:
                kind, value = await queue.get()
                if kind is _DONE:
                    if value is not None:
                        raise value
                    return
                yield kind, value
        finally:
            if not task.done():  # Stop pressed: cancel the model call too
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    async def _text_stream(self, user: str, system: str, **tool_kwargs: Any) -> AsyncIterator[str]:
        messages = [{"role": "user", "content": user}]
        stream = getattr(self._llm, "stream_complete", None)
        if stream is None:  # adapter without streaming: one big delta
            res = await self._llm.complete(
                system, messages, source=SOURCE, max_tokens=self._max_tokens
            )
            self.meter.add(SOURCE, getattr(self._llm, "last_usage", None))
            yield res["text"] if isinstance(res, dict) else str(res)
            return
        async for delta in stream(
            system, messages, source=SOURCE, max_tokens=self._max_tokens, **tool_kwargs
        ):
            yield delta
        self.meter.add(SOURCE, getattr(self._llm, "last_usage", None))

    async def _repair(self, user: str, bad: str, error: Exception) -> dict[str, Any]:
        prompt = (
            f"{user}\n\nYour JSON after the marker was rejected: {error}\n"
            f"Rejected JSON: {bad.strip()[:4000]}\n"
            "Reply with ONLY the corrected JSON object (same keys: view and/or code, "
            "followups, concepts), no text before it."
        )
        return await complete_json(
            self._llm,
            system=RESPOND_SYSTEM,
            user=prompt,
            source=f"{SOURCE}.repair",
            validate=validate_answer,
            meter=self.meter,
            max_tokens=self._max_tokens,
        )


def _looks_like_json(buf: str) -> bool:
    """A reply that opens with JSON (or a fenced block) skipped the text. A single backtick
    is inline code in the text ("`m` is the row count"), not JSON."""
    return buf.lstrip().startswith(("{", "```"))


def _split_without_marker(buf: str) -> tuple[str, str]:
    """No marker: either a bare JSON object (maybe with a "say" key) or prose + JSON."""
    match = _JSON_START.search(buf)
    if match is None:
        return buf, ""
    start = buf.index("{", match.start())
    if _looks_like_json(buf):
        try:
            data = parse_json_text(buf)
        except LLMOutputError:
            return "", buf
        return str(data.get("say", "")), buf
    return buf[:start], buf[start:]


def _numbered_sources(
    say: str, answer: dict[str, Any], numbered: list[dict[str, str]]
) -> tuple[str, list[dict[str, Any]]]:
    """Sources = numbers the answer cites that exist, plus pages the person asked us to read.
    A number that doesn't exist is dropped from the text instead of shown. An earlier
    conversation keeps its `place`, so the page opens it there."""
    total = len(numbered)
    say = re.sub(
        r" ?\[(\d{1,2})\]", lambda m: m.group(0) if 1 <= int(m.group(1)) <= total else "", say
    )
    elsewhere = json.dumps({k: answer.get(k) for k in ("view", "code")}, ensure_ascii=False)
    cited = {int(n) for n in _CITE.findall(say + elsewhere) if 1 <= int(n) <= total}
    keep = sorted(cited | {i + 1 for i, r in enumerate(numbered) if r.get("read")})
    return say, [
        {"n": n, "url": numbered[n - 1]["url"], "title": numbered[n - 1]["title"][:160]}
        | ({"place": numbered[n - 1]["place"]} if numbered[n - 1].get("place") else {})
        for n in keep
    ]

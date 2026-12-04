"""The files agent: looks through the local folder for an answer, on agent-harness.

It is a harness `BaseAgent` (the ReAct loop: think, act, observe) with three read-only tools:
grep, glob and read. They stay inside the folder and skip private files (see
interactloop.files). It never runs commands: when one would help, it says so, and the answer
can suggest it for the person to run themselves with `! command`.

The excerpts it read become numbered sources, so the answer can quote and cite them. Nothing
is digested: for code, the lines are the facts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from interactloop.files import MAX_READ_LINES, FileError, LocalFiles
from interactloop.llm.json_call import UsageMeter
from interactloop.llm.prompts import FILES_SYSTEM
from interactloop.llm.search_agent import Gathered, _brief

log = logging.getLogger(__name__)

SOURCE = "interactloop.files"
MAX_STEPS = 6  # model calls
MAX_EXCERPTS = 8
MAX_EXCERPT_CHARS = 8_000  # one read, as given to the models
MAX_TOTAL_CHARS = 32_000  # everything read, together
MAX_RESULT_CHARS = 3_000  # a grep or glob result
WALL_TIME = 120.0  # the whole look


@dataclass
class Found:
    """The excerpts read in one look, in order."""

    sources: list[dict[str, Any]] = field(default_factory=list)

    def full(self) -> bool:
        chars = sum(len(s["content"]) for s in self.sources)
        return len(self.sources) >= MAX_EXCERPTS or chars >= MAX_TOTAL_CHARS


# ── the tools (agent-harness duck-typed tools: a name and async execute) ──────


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


class ReadTool:
    name = "read"

    def __init__(self, files: LocalFiles, found: Found) -> None:
        self.files, self.found = files, found

    async def execute(self, path: str = "", start: Any = 1, end: Any = None, **_: Any) -> str:
        if self.found.full():
            return "not read: enough has been read for one answer; finish now"
        try:
            ex = self.files.read(path, _int(start, 1), _int(end, None))
        except FileError as exc:
            return f"error: {exc}"
        for i, s in enumerate(self.found.sources, 1):
            if s["path"] == ex.path and s["start"] <= ex.start and ex.end <= s["end"]:
                return f"already read as [{i}]"
        lines = f"{ex.start}-{ex.end}" if ex.end > ex.start else str(ex.start)
        self.found.sources.append(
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
        return f"[{len(self.found.sources)}] {ex.path}:{lines}{more}\n{ex.text}"


# ── the agent ─────────────────────────────────────────────────────────────────


class FilesAgent:
    def __init__(self, llm: Any, files: LocalFiles, meter: UsageMeter | None = None) -> None:
        self._llm = llm
        self.files = files
        self.meter = meter or UsageMeter()

    async def run(self, payload: dict[str, Any]) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("status", text)* as it looks, then one ("done", Gathered)."""
        found = Found()
        agent = self._agent(found)
        brief = _brief(payload)
        brief["FOLDER"] = {"name": self.files.name, "files": self.files.overview()}
        queue: asyncio.Queue = asyncio.Queue()

        async def pump() -> None:
            try:
                async for event in agent.run_stream(json.dumps(brief, ensure_ascii=False)):
                    queue.put_nowait(event)
            except Exception as exc:  # noqa: BLE001 — less help, not a failed turn
                log.info("files agent failed: %r", exc)
            finally:
                queue.put_nowait(None)

        # The agent runs in a task so Stop (closing this generator) cancels it promptly.
        task = asyncio.create_task(pump())
        notes, looked, said = "", False, ""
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
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

        got = Gathered(
            sources=[{k: s[k] for k in ("url", "title", "content")} for s in found.sources]
        )
        if looked and notes:
            got.folder_notes = notes[:1500]
        yield "done", got

    def _agent(self, found: Found) -> Any:
        from agents.base import AgentConfig, BaseAgent
        from harness.runtime import BudgetGuard, GuardrailConfig, Tracer
        from memory.manager import MemoryManager
        from memory.stores import InMemoryEpisodicStore, InMemorySemanticStore

        tools = {
            "grep": GrepTool(self.files),
            "glob": GlobTool(self.files),
            "read": ReadTool(self.files, found),
        }
        config = AgentConfig(
            agent_id="files",
            role="looks through the local project folder",
            system_prompt=FILES_SYSTEM.replace("{max_lines}", str(MAX_READ_LINES)),
            allowed_tools=list(tools),
            max_steps=MAX_STEPS,
            memory_context_enabled=False,
            confidence_from_llm=False,
            working_memory_max_tokens=40_000,
            max_observation_chars=MAX_EXCERPT_CHARS + 200,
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
        name = self.files.name
        if tool == "grep":
            pattern = str(args.get("pattern") or "").strip()
            return f"Searching {name} for “{pattern}”…" if pattern else ""
        if tool == "read":
            return f"Reading {args.get('path', '')}…"
        if tool == "glob":
            return f"Listing {args.get('pattern', '')} in {name}…"
        return f"Looking through {name}…"


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\n…(cut)"


def _int(value: Any, default: Any) -> Any:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

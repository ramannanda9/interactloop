"""The files agent: looks through the local folder for an answer, on agent-harness.

It is a harness `BaseAgent` (the ReAct loop: think, act, observe) with four tools:

- grep, glob, read: look at the folder. Read-only, confined to it, private files skipped
  (see interactloop.files). These run without asking.
- shell: anything else (git history, running the tests they asked about). Every call is a
  harness HITL gate: the page shows the exact command and waits for the person to allow
  it, allow that command word for the session, refuse it, or say what to do instead.

What it read (excerpts) and ran (command output) become numbered sources, so the answer can
quote and cite them. Nothing is digested: for code, the lines are the facts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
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
MAX_EXCERPT_CHARS = 8_000  # one read or command output, as given to the models
MAX_TOTAL_CHARS = 32_000  # everything read, together
MAX_RESULT_CHARS = 3_000  # a grep or glob result
SHELL_TIMEOUT = 30.0
APPROVAL_TIMEOUT = 600.0  # unanswered for this long: refused
WALL_TIME = 900.0  # the whole look, not counting time spent waiting for approval


# ── what the tools found ──────────────────────────────────────────────────────


@dataclass
class Found:
    """Sources gathered in one look, in order: excerpts read and commands run."""

    sources: list[dict[str, Any]] = field(default_factory=list)

    @property
    def chars(self) -> int:
        return sum(len(s["content"]) for s in self.sources)

    def full(self) -> bool:
        return len(self.sources) >= MAX_EXCERPTS or self.chars >= MAX_TOTAL_CHARS

    def add(self, source: dict[str, Any]) -> int:
        self.sources.append(source)
        return len(self.sources)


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
            if s.get("path") == ex.path and s["start"] <= ex.start and ex.end <= s["end"]:
                return f"already read as [{i}]"
        lines = f"{ex.start}-{ex.end}" if ex.end > ex.start else str(ex.start)
        n = self.found.add(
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
        return f"[{n}] {ex.path}:{lines}{more}\n{ex.text}"


class ShellTool:
    """Runs a command in the folder. Only ever after the person allowed it (HITL)."""

    name = "shell"

    def __init__(self, files: LocalFiles, found: Found) -> None:
        self.files, self.found = files, found

    async def execute(self, cmd: str = "", **_: Any) -> str:
        if not cmd.strip():
            return "error: give a command"
        proc = await asyncio.create_subprocess_shell(
            cmd,
            cwd=self.files.root,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "GIT_PAGER": "cat", "PAGER": "cat", "TERM": "dumb"},
            start_new_session=True,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), SHELL_TIMEOUT)
        except asyncio.TimeoutError:
            await _kill(proc)
            return f"error: `{cmd}` took over {SHELL_TIMEOUT:.0f}s and was stopped"
        except asyncio.CancelledError:  # Stop pressed: the command stops too
            await _kill(proc)
            raise
        text = _cap(out.decode("utf-8", "replace").rstrip(), MAX_EXCERPT_CHARS)
        status = "" if proc.returncode == 0 else f" (exit {proc.returncode})"
        n = self.found.add({"url": "", "title": f"$ {cmd}"[:160], "content": text or "(no output)"})
        return f"[{n}] $ {cmd}{status}\n{text or '(no output)'}"


# ── approvals: the page answers what the harness's HITL gate asks ─────────────


class Approvals:
    """Gated tool calls waiting for the person. One per id; answered from the page."""

    def __init__(self) -> None:
        self._waiting: dict[str, asyncio.Future] = {}

    def open(self, approval_id: str) -> asyncio.Future:
        fut = asyncio.get_running_loop().create_future()
        self._waiting[approval_id] = fut
        return fut

    def close(self, approval_id: str) -> None:
        self._waiting.pop(approval_id, None)

    def answer(self, approval_id: str, decision: str, text: str = "") -> bool:
        """decision: "once" | "session" | "no" | "instead" (with text). False if nothing
        is waiting under that id (already answered, timed out, or stopped)."""
        from harness.hitl import ApprovalResponse

        fut = self._waiting.get(approval_id)
        if fut is None or fut.done():
            return False
        text = " ".join(text.split())[:500]
        if decision == "instead" and text:
            resp = ApprovalResponse(approval_id, approved=True, correction=text)
        elif decision in ("once", "session"):
            resp = ApprovalResponse(approval_id, approved=True, session_allow=decision == "session")
        else:
            resp = ApprovalResponse(approval_id, approved=False)
        fut.set_result(resp)
        return True


# ── the agent ─────────────────────────────────────────────────────────────────


class FilesAgent:
    def __init__(
        self,
        llm: Any,
        files: LocalFiles,
        meter: UsageMeter | None = None,
        approvals: Approvals | None = None,
    ) -> None:
        self._llm = llm
        self.files = files
        self.meter = meter or UsageMeter()
        self.approvals = approvals or Approvals()

    async def run(self, payload: dict[str, Any]) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("status", text)*, ("approval", request | None)* (a command waiting for
        the person, then None once answered), and one ("done", Gathered)."""
        found = Found()
        queue: asyncio.Queue = asyncio.Queue()
        agent = self._agent(found, queue)
        brief = _brief(payload)
        brief["FOLDER"] = {"name": self.files.name, "files": self.files.overview()}

        async def pump() -> None:
            try:
                async for event in agent.run_stream(json.dumps(brief, ensure_ascii=False)):
                    queue.put_nowait(("event", event))
            except Exception as exc:  # noqa: BLE001 — less help, not a failed turn
                log.info("files agent failed: %r", exc)
            finally:
                queue.put_nowait(("end", None))

        task = asyncio.create_task(pump())
        notes, looked, said = "", False, ""
        try:
            while True:
                kind, value = await queue.get()
                if kind == "end":
                    break
                if kind == "approval":
                    yield "approval", value
                    continue
                etype = getattr(value.type, "value", value.type)
                if etype == "thought":
                    self.meter.add(SOURCE, getattr(self._llm, "last_usage", None))
                elif etype == "action":
                    looked = True
                    saying = self._saying(value.payload["tool"], value.payload["args"])
                    if saying != said:
                        yield "status", saying
                        said = saying
                elif etype == "task_done":
                    notes = str(value.payload.get("answer") or "").strip()
        finally:
            if not task.done():  # Stop pressed: stop looking too
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

        got = Gathered(sources=[_public(s) for s in found.sources])
        if looked and notes:
            got.folder_notes = notes[:1500]
        yield "done", got

    def _agent(self, found: Found, queue: asyncio.Queue) -> Any:
        from agents.base import AgentConfig, BaseAgent
        from harness.hitl import ApprovalResponse
        from harness.runtime import BudgetGuard, GuardrailConfig, Tracer
        from memory.manager import MemoryManager
        from memory.stores import InMemoryEpisodicStore, InMemorySemanticStore

        approvals = self.approvals

        async def approver(req: Any) -> Any:
            fut = approvals.open(req.approval_id)
            queue.put_nowait(("approval", _asking(req, self.files.name)))
            try:
                return await asyncio.wait_for(fut, APPROVAL_TIMEOUT)
            except asyncio.TimeoutError:
                return ApprovalResponse(req.approval_id, approved=False)
            finally:
                approvals.close(req.approval_id)
                queue.put_nowait(("approval", None))

        tools = {
            "grep": GrepTool(self.files),
            "glob": GlobTool(self.files),
            "read": ReadTool(self.files, found),
            "shell": ShellTool(self.files, found),
        }
        config = AgentConfig(
            agent_id="files",
            role="looks through the local project folder",
            system_prompt=FILES_SYSTEM.replace("{max_lines}", str(MAX_READ_LINES)),
            allowed_tools=list(tools),
            hitl_tools=["shell"],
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
            approver=approver,
        )

    def _saying(self, tool: str, args: dict[str, Any]) -> str:
        name = self.files.name
        if tool == "grep":
            return f"Searching {name} for “{args.get('pattern', '')}”…"
        if tool == "read":
            return f"Reading {args.get('path', '')}…"
        if tool == "glob":
            return f"Listing {args.get('pattern', '')} in {name}…"
        if tool == "shell":
            return f"Asking to run `{args.get('cmd', '')}`…"
        return f"Looking through {name}…"


def _asking(req: Any, folder: str) -> dict[str, Any]:
    """What the page shows for a command waiting for approval."""
    from harness.tool_policy import command_word, shell_command

    cmd = shell_command(req.args or {})
    # "word": what allowing it for the session covers; empty for a compound command
    # (chained, piped, redirected), which the harness only ever allows exactly as written.
    word = command_word(cmd) or ""
    return {"id": req.approval_id, "tool": req.tool, "cmd": cmd, "word": word, "folder": folder}


async def _kill(proc: asyncio.subprocess.Process) -> None:
    """The command and anything it started (it runs in its own process group)."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, 9)
    await proc.wait()


def _public(source: dict[str, Any]) -> dict[str, str]:
    return {k: source[k] for k in ("url", "title", "content")}


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\n…(cut)"


def _int(value: Any, default: Any) -> Any:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

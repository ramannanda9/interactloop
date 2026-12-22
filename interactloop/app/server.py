"""Localhost HTTP layer. One AG-UI endpoint for runs; thread reads, rename, delete/restore.

The page is the React app in web/, built into ./static (npm run build in web/)."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import time
from importlib import resources
from urllib.parse import urlparse

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from interactloop.conversation import Conversation, describe_place
from interactloop.explored import topic as topic_steps
from interactloop.files import FileError

log = logging.getLogger(__name__)

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class Rename(BaseModel):
    title: str


def create_app(convo: Conversation, llm_label: str | None = None, clock=time.time) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Load the embedding model now, not on the first question (a few seconds).
        warm = asyncio.create_task(convo.memory.warm()) if convo.memory is not None else None
        yield
        if warm is not None and not warm.done():
            warm.cancel()
        for name in ("searcher", "browser"):  # MCP servers are child processes
            child = getattr(convo.responder, name, None)
            if child is not None:
                await child.close()

    app = FastAPI(title="interactloop", docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def only_this_machine(request: Request, call_next):
        """Everything here (your conversations, your files, and commands typed with "!")
        is for pages served by this server, on this machine. A page elsewhere can still make
        the browser send a request to 127.0.0.1, so: the Host must name this machine (a
        page that points its own domain at 127.0.0.1, DNS rebinding, is refused), and a
        request that changes anything must not come from another site's page (Origin)."""
        if request.url.hostname not in LOCAL_HOSTS:
            return PlainTextResponse("only from this machine", status_code=403)
        origin = request.headers.get("origin")
        changes = request.method not in ("GET", "HEAD")
        if changes and origin is not None and urlparse(origin).hostname not in LOCAL_HOSTS:
            return PlainTextResponse("not from another site", status_code=403)
        return await call_next(request)

    # One person, one SQLite file: one run at a time. Routes are async so every store
    # access happens on the event loop thread.
    lock = asyncio.Lock()
    encoder = EventEncoder()
    static = resources.files("interactloop.app").joinpath("static")
    app.mount("/assets", StaticFiles(directory=str(static.joinpath("assets"))), name="assets")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return static.joinpath("index.html").read_text()

    @app.get("/api/info")
    async def info() -> dict:
        return {
            "llm": llm_label,
            "can_answer": convo.responder is not None,
            "web_search": bool(getattr(convo.responder, "web_search", False)),
            "web": _describe(convo.responder),
            "memory": convo.memory is not None,
        }

    @app.get("/api/usage")
    async def usage() -> dict:
        """Since the server started: model calls and tokens, searches per source."""
        meter = getattr(convo.responder, "meter", None)
        return meter.snapshot() if meter is not None else {}

    @app.get("/api/file", response_class=HTMLResponse)
    async def file(path: str) -> str:
        """A file the answer cited, with line numbers (#L12 jumps to line 12). Only files
        the files agent could read."""
        files = getattr(convo.responder, "files", None)
        if files is None:
            raise HTTPException(404, "no folder is open")
        try:
            rel, lines = files.whole(path)
        except FileError as exc:
            raise HTTPException(404, str(exc)) from None
        return _file_page(rel, lines)

    @app.get("/api/threads")
    async def threads(q: str = "", limit: int = 50) -> list[dict]:
        """The latest `limit`; with `q`, of every conversation whose title contains it."""
        return convo.store.list(clock(), max(1, limit), q[:200])

    @app.get("/api/threads/{thread_id}")
    async def thread(thread_id: str) -> dict:
        return convo.store.get(thread_id)

    @app.patch("/api/threads/{thread_id}")
    async def rename(thread_id: str, body: Rename) -> dict:
        if not convo.store.rename(thread_id, body.title):
            raise HTTPException(404, "no such conversation, or an empty title")
        return {"ok": True}

    @app.delete("/api/threads/{thread_id}")
    async def delete(thread_id: str) -> dict:
        async with lock:  # never mid-run
            if not convo.store.delete(thread_id, clock()):
                raise HTTPException(404, "no such conversation")
        return {"ok": True}

    @app.post("/api/threads/{thread_id}/restore")
    async def restore(thread_id: str) -> dict:
        if not convo.store.restore(thread_id, clock()):
            raise HTTPException(404, "too late to restore")
        return {"ok": True}

    @app.get("/api/memory/search")
    async def search_memory(q: str = "") -> list[dict]:
        """Where ideas matching `q` came up, by name or meaning: to find a conversation."""
        if convo.memory is None or not q.strip():
            return []
        try:
            return await convo.memory.search(q[:200])
        except Exception as exc:  # noqa: BLE001 — the embedder failing leaves title search
            log.warning("memory search failed: %r", exc)
            return []

    def described(steps: list[dict]) -> list[dict]:
        """Each step with what was asked at its place (conversation.describe_place)."""
        states: dict[str, dict] = {}
        for step in steps:
            state = states.setdefault(step["thread"], convo.store.get(step["thread"]))
            step.update(describe_place(state, step["path"]))
        return steps

    @app.get("/api/memory/ideas")
    async def ideas() -> list[dict]:
        """Every idea remembered, in topics: the broad view of what was explored."""
        return convo.memory.overview() if convo.memory is not None else []

    @app.get("/api/memory/topic")
    async def topic(q: str = "", ids: str = "") -> dict:
        """Where `q` was explored: each place an idea matching it was explained, opened or
        gone deeper into, with the sentence there about it and where that sentence is.
        With `ids` (comma-separated) instead: where those ideas were, as one topic."""
        wanted = {i for i in ids.split(",") if i}
        if convo.memory is None or not (q.strip() or wanted):
            return {"query": q, "ideas": [], "steps": []}
        if wanted:
            ideas = [k for k in convo.memory.known() if k["id"] in wanted]
            q = ""
        else:
            try:
                ideas = await convo.memory.matching(q[:200])
            except Exception as exc:  # noqa: BLE001 — the embedder failing leaves name matches
                log.warning("topic search failed: %r", exc)
                ideas = convo.memory.named(q)
            q = q.strip()[:200]
        found = topic_steps(
            convo.store,
            convo.memory.steps([k["id"] for k in ideas]),
            q,
            [n for k in ideas for n in [k["name"], *k["aka"]]],
            convo.memory.first_seen(),
        )
        return {
            "query": q,
            "ideas": [{"id": k["id"], "concept": k["name"], "aka": k["aka"]} for k in ideas],
            "steps": described(found),
        }

    @app.get("/api/memory/{concept_id}/trail")
    async def trail(concept_id: str) -> dict:
        """Where one idea came up over time, each place with what was asked there."""
        found = convo.memory.trail(concept_id) if convo.memory is not None else None
        if found is None:
            raise HTTPException(404, "nothing remembered by that id")
        described(found["steps"])
        return found

    @app.delete("/api/memory/{concept_id}")
    async def forget(concept_id: str) -> dict:
        async with lock:  # never mid-run
            if convo.memory is None or not convo.memory.forget(concept_id):
                raise HTTPException(404, "nothing remembered by that id")
        return {"ok": True}

    @app.post("/api/agent")
    async def agent(inp: RunAgentInput) -> StreamingResponse:
        async def events():
            async with lock:
                async for event in convo.run(inp):
                    yield encoder.encode(event)

        return StreamingResponse(
            events(),
            media_type=encoder.get_content_type(),
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


def _describe(responder) -> dict:
    """What looking things up can do: {builtin, sources, fetch}; all off without an LLM."""
    if responder is None or not hasattr(responder, "describe"):
        return {"builtin": False, "sources": [], "fetch": False, "folder": None}
    return responder.describe()


def _file_page(rel: str, lines: list[str]) -> str:
    rows = "".join(
        f'<tr id="L{i}"><td class="n">{i}</td><td><pre>{html.escape(line)}</pre></td></tr>'
        for i, line in enumerate(lines, 1)
    )
    return f"""<!doctype html><meta charset="utf-8"><title>{html.escape(rel)}</title>
<style>body{{margin:0;font:13px/1.5 ui-monospace,Menlo,monospace;background:#fbfaf8;color:#222}}
h1{{font-size:14px;margin:0;padding:10px 16px;border-bottom:1px solid #e4e0da;position:sticky;
top:0;background:#fbfaf8}}table{{border-collapse:collapse}}pre{{margin:0;white-space:pre-wrap}}
td.n{{color:#999;text-align:right;padding:0 12px 0 16px;user-select:none;vertical-align:top}}
tr:target{{background:#fff3c4}}@media(prefers-color-scheme:dark){{body,h1{{background:#1c1b1a;
color:#ddd}}h1{{border-color:#333}}tr:target{{background:#4a4020}}}}</style>
<h1>{html.escape(rel)}</h1><table>{rows}</table>"""

"""Localhost HTTP layer. One AG-UI endpoint for runs; thread reads, rename, delete/restore.

The page is the React app in web/, built into ./static (npm run build in web/)."""

from __future__ import annotations

import asyncio
import contextlib
import time
from importlib import resources

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from interactloop.conversation import Conversation


class Rename(BaseModel):
    title: str


def create_app(convo: Conversation, llm_label: str | None = None, clock=time.time) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        searcher = getattr(convo.responder, "searcher", None)
        if searcher is not None:  # MCP search servers are child processes
            await searcher.close()

    app = FastAPI(title="interactloop", docs_url=None, redoc_url=None, lifespan=lifespan)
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
        }

    @app.get("/api/usage")
    async def usage() -> dict:
        """Since the server started: model calls and tokens, searches per source."""
        meter = getattr(convo.responder, "meter", None)
        return meter.snapshot() if meter is not None else {}

    @app.get("/api/threads")
    async def threads() -> list[dict]:
        return convo.store.list(clock())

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
        return {"builtin": False, "sources": [], "fetch": False}
    return responder.describe()

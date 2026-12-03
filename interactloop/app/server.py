"""Localhost HTTP layer. One AG-UI endpoint for runs; two reads for reloading threads.

The page is the React app in web/, built into ./static (npm run build in web/)."""

from __future__ import annotations

import asyncio
from importlib import resources

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from interactloop.conversation import Conversation


def create_app(convo: Conversation, llm_label: str | None = None) -> FastAPI:
    app = FastAPI(title="interactloop", docs_url=None, redoc_url=None)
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
        return {"llm": llm_label, "can_answer": convo.responder is not None}

    @app.get("/api/threads")
    async def threads() -> list[dict]:
        return convo.store.list()

    @app.get("/api/threads/{thread_id}")
    async def thread(thread_id: str) -> dict:
        return convo.store.get(thread_id)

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

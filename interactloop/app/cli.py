"""`interactloop serve` — run the local app on 127.0.0.1.

interactloop serve                          # auto-detect an LLM via agent-harness
interactloop serve --provider claude-code   # subscription OAuth
interactloop serve --provider none          # no LLM (UI only; runs report the missing LLM)
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from interactloop.conversation import Conversation, ThreadStore

DEFAULT_HOME = Path(os.environ.get("INTERACTLOOP_HOME", Path.home() / ".interactloop"))


def build_conversation(
    provider: str, model: str | None, db: str | None, web_search: bool = True
) -> tuple[Conversation, str | None]:
    responder, label = None, None
    if provider != "none":
        from interactloop.llm import HarnessResponder, ProviderError, build_llm

        try:
            llm, label = build_llm(provider, model)
            responder = HarnessResponder(llm, web_search=web_search)
        except ProviderError as exc:
            if provider != "auto":
                sys.exit(f"error: {exc}")
            print(f"note: {exc}\n      Running without an LLM.", file=sys.stderr)

    if db is None:
        DEFAULT_HOME.mkdir(parents=True, exist_ok=True)
        db = str(DEFAULT_HOME / "interactloop.db")
    return Conversation(ThreadStore(db), responder), label


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="interactloop")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the local app")
    serve.add_argument(
        "--provider",
        default="auto",
        help="auto | anthropic | openai | claude-code | openai-codex | none",
    )
    serve.add_argument("--model", default=None)
    serve.add_argument("--db", default=None, help="workspace file (default ~/.interactloop)")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument(
        "--no-web-search",
        dest="web_search",
        action="store_false",
        help="never search the web (on by default where the LLM supports it)",
    )
    args = parser.parse_args(argv)

    import uvicorn

    from interactloop.app.server import create_app

    convo, label = build_conversation(args.provider, args.model, args.db, args.web_search)
    web = getattr(convo.responder, "web_search", False)
    print(
        f"interactloop → http://127.0.0.1:{args.port}  (LLM: {label or 'none'}"
        f"{', web search on' if web else ''})"
    )
    uvicorn.run(create_app(convo, label), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

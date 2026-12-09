"""`interactloop serve` — run the local app on 127.0.0.1.

interactloop serve                          # auto-detect an LLM via agent-harness
interactloop serve --provider claude-code   # subscription OAuth
interactloop serve --provider none          # no LLM (UI only; runs report the missing LLM)
interactloop serve --search-source news     # only this configured search source
interactloop serve --no-web-search          # never fetch or search anything
interactloop serve --root ~/dev/project     # look at this folder (default: where you start it)
interactloop serve --no-files               # never read local files

Search sources and defaults live in ~/.interactloop/config.toml (see interactloop.settings).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from interactloop.conversation import Conversation, ThreadStore
from interactloop.files import usable_root
from interactloop.llm.providers import PROVIDERS
from interactloop.memory import EMBEDDER, LLMJudge, Memory, load_embedder
from interactloop.settings import ConfigError, SearchConfig, load_config

DEFAULT_HOME = Path(os.environ.get("INTERACTLOOP_HOME", Path.home() / ".interactloop"))


def build_conversation(
    provider: str,
    model: str | None,
    db: str | None,
    web_search: bool = True,
    config: SearchConfig | None = None,
    root: Path | None = None,
    embedder: str | None = EMBEDDER,
) -> tuple[Conversation, str | None]:
    """`root`: the folder the lookup agent may look through (None: no local files).
    `embedder`: the model that matches ideas across conversations ("names": exact names
    only; None: no memory across conversations)."""
    responder, label, memory = None, None, None
    config = config or SearchConfig()
    if not web_search:
        config.mode, config.fetch = "off", False
    if provider != "none":
        from interactloop.files import LocalFiles
        from interactloop.llm import HarnessResponder, ProviderError, build_llm
        from interactloop.search import SearchCache, WebSearch

        try:
            llm, label = build_llm(provider, model)
            search = None
            if config.enabled and config.sources:
                db = db or _default_db()
                ttl = config.cache_minutes * 60
                search = WebSearch(config, cache=SearchCache(db, ttl) if ttl else None)
            helpers = config.enabled or root is not None
            small = search_model(config.model, label, build_llm) if helpers else None
            responder = HarnessResponder(
                llm,
                search=search,
                config=config,
                search_llm=small[0] if small else None,
                files=LocalFiles(root) if root else None,
            )
            responder.search_model = small[1] if small else None
            if embedder is not None:
                memory = Memory(
                    db or _default_db(),
                    embedder=None if embedder == "names" else load_embedder(embedder),
                    judge=LLMJudge(small[0] if small else llm, responder.meter),
                )
                if embedder != "names" and memory.embedder is None:
                    print(
                        "note: memory across conversations matches exact names only;"
                        ' pip install -e ".[memory]" to match ideas by meaning',
                        file=sys.stderr,
                    )
        except ProviderError as exc:
            if provider != "auto":
                sys.exit(f"error: {exc}")
            print(f"note: {exc}\n      Running without an LLM.", file=sys.stderr)

    return Conversation(ThreadStore(db or _default_db()), responder, memory=memory), label


def _default_db() -> str:
    DEFAULT_HOME.mkdir(parents=True, exist_ok=True)
    return str(DEFAULT_HOME / "interactloop.db")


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
        "--config",
        default=str(DEFAULT_HOME / "config.toml"),
        help="settings file (default ~/.interactloop/config.toml; fine if missing)",
    )
    serve.add_argument(
        "--search-source",
        action="append",
        default=None,
        metavar="NAME",
        help="use only this configured search source (repeatable)",
    )
    serve.add_argument(
        "--no-web-search",
        dest="web_search",
        action="store_false",
        help="never search the web or read links",
    )
    serve.add_argument(
        "--root",
        default=None,
        metavar="FOLDER",
        help="the folder answers may look through (default: the one you start in)",
    )
    serve.add_argument(
        "--no-files", dest="files", action="store_false", help="never read local files"
    )
    serve.add_argument(
        "--embedder",
        default=EMBEDDER,
        metavar="MODEL",
        help="sentence-transformers model that matches ideas across conversations"
        f" (default {EMBEDDER}; 'names': exact names only)",
    )
    serve.add_argument(
        "--no-memory",
        dest="memory",
        action="store_false",
        help="don't use or keep what earlier conversations covered",
    )
    args = parser.parse_args(argv)

    import uvicorn

    from interactloop.app.server import create_app

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        sys.exit(f"error: {exc}")
    if args.search_source:
        known = {s.name for s in config.sources}
        unknown = [n for n in args.search_source if n not in known]
        if unknown:
            sys.exit(
                f"error: no search source named {', '.join(unknown)} in {args.config}"
                f" (configured: {', '.join(sorted(known)) or 'none'})"
            )
        config.sources = [s for s in config.sources if s.name in args.search_source]
    for warning in config.warnings:
        print(f"note: {warning}", file=sys.stderr)

    root = None
    if args.files:
        root, why = usable_root(args.root or Path.cwd(), explicit=args.root is not None)
        if root is None and args.root:
            sys.exit(f"error: --root: {why}")
        if root is None:
            print(f"note: no local files ({why}); use --root FOLDER to pick one", file=sys.stderr)
    convo, label = build_conversation(
        args.provider,
        args.model,
        args.db,
        args.web_search,
        config,
        root,
        embedder=args.embedder if args.memory else None,
    )
    print(
        f"interactloop → http://127.0.0.1:{args.port}  (LLM: {label or 'none'};"
        f" {describe_web(convo)})"
    )
    uvicorn.run(create_app(convo, label), host="127.0.0.1", port=args.port, log_level="warning")


# Small models we know to be good enough for planning searches and reading results.
SMALL_MODELS = {"anthropic": "claude-haiku-5-5", "claude-code": "claude-haiku-5-5"}


def search_model(spec: str, answer_label: str, build_llm) -> tuple[object, str] | None:
    """The search agent's (LLM, label), or None to use the answer's. `answer_label` is
    "provider:model" for the answering LLM."""
    provider, _, answer_model = answer_label.partition(":")
    if spec == "same":
        return None
    if spec == "auto":
        small = SMALL_MODELS.get(provider)
        if small is None or small == answer_model:
            return None
        spec = small
    if ":" in spec and spec.split(":", 1)[0] in PROVIDERS:
        provider, _, model = spec.partition(":")
    else:
        model = spec
    if model == answer_model and provider == answer_label.partition(":")[0]:
        return None
    return build_llm(provider, model)


def describe_web(convo: Conversation) -> str:
    r = convo.responder
    if r is None or not hasattr(r, "describe"):
        return "no web"
    d = r.describe()
    parts = (["built-in search"] if d["builtin"] else []) + d["sources"]
    search = f"search: {' + '.join(parts)}" if parts else "no web search"
    if d["sources"] and getattr(r, "search_model", None):
        search += f" (agent: {r.search_model})"
    search += ", reads links" if d["fetch"] else ""
    search += (
        " (and a browser for pages built by JavaScript)" if getattr(r, "browser", None) else ""
    )
    search += f"; files: {d['folder']}" if d.get("folder") else ""
    memory = convo.memory
    if memory is not None:
        how = getattr(memory.embedder, "model_name", None)
        search += f"; remembers across conversations ({how or 'by name'})"
    return search


if __name__ == "__main__":
    main()

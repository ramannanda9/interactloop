"""Looking things up for any model: settings, sources, page reading, the lookup agent,
grounded citations, and the per-conversation web toggle."""

from __future__ import annotations

import asyncio
import importlib.util
import json

import pytest

from interactloop.app.cli import build_conversation, describe_web
from interactloop.conversation import Conversation
from interactloop.llm import HarnessResponder
from interactloop.search import (
    SearchCache,
    WebSearch,
    html_to_text,
    links_in,
    parse_results,
    pick_search_tool,
    query_argument,
    read_page,
)
from interactloop.settings import ConfigError, SearchConfig, load_config, parse_search
from tests.test_loop import (
    STEPS,
    SearchingLLM,
    StreamingLLM,
    collect,
    deltas,
    reply,
    run_input,
    store,  # noqa: F401 — fixture
)

# ── settings ─────────────────────────────────────────────────────────────────


def test_no_file_means_defaults_and_no_third_party_source(tmp_path) -> None:
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.enabled and cfg.builtin and cfg.fetch and cfg.sources == []


def test_sources_parse_and_keys_come_from_the_environment(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("BRAVE_API_KEY", "k-123")
    path = tmp_path / "config.toml"
    path.write_text(
        """
[search]
max_searches = 2
builtin = false

[[search.sources]]
name = "brave"
mcp = "npx -y @brave/brave-search-mcp-server --transport stdio"
env = { BRAVE_API_KEY = "$BRAVE_API_KEY" }

[[search.sources]]
name = "remote"
mcp = "https://mcp.example.com/"
tool = "web_search"

[[search.sources]]
name = "news"
kind = "gdelt"
"""
    )
    cfg = load_config(path)
    assert cfg.max_searches == 2 and cfg.builtin is False
    brave, remote, news = cfg.sources
    assert brave.command == ["npx", "-y", "@brave/brave-search-mcp-server", "--transport", "stdio"]
    assert brave.env == {"BRAVE_API_KEY": "k-123"}
    assert remote.url == "https://mcp.example.com/" and remote.tool == "web_search"
    assert news.kind == "gdelt"


def test_keys_expand_inside_headers_and_commands(monkeypatch) -> None:
    monkeypatch.setenv("LINKUP_API_KEY", "lk-1")
    cfg = parse_search(
        {
            "sources": [
                {
                    "name": "linkup",
                    "mcp": "https://mcp.linkup.so/mcp",
                    "headers": {"Authorization": "Bearer $LINKUP_API_KEY"},
                    "tool": "linkup-search",
                },
                {"name": "local", "mcp": "npx -y linkup-mcp-server apiKey=${LINKUP_API_KEY}"},
            ]
        }
    )
    remote, local = cfg.sources
    assert remote.headers == {"Authorization": "Bearer lk-1"} and remote.tool == "linkup-search"
    assert local.command == ["npx", "-y", "linkup-mcp-server", "apiKey=lk-1"]


def test_a_source_whose_key_is_unset_is_skipped_with_a_note(monkeypatch) -> None:
    monkeypatch.delenv("NOPE_KEY", raising=False)
    cfg = parse_search({"sources": [{"name": "x", "mcp": "srv", "env": {"K": "$NOPE_KEY"}}]})
    assert cfg.sources == [] and "$NOPE_KEY not set" in cfg.warnings[0]


@pytest.mark.parametrize(
    "raw, message",
    [
        ({"mode": "sometimes"}, "search.mode"),
        ({"max_searches": 0}, "max_searches"),
        ({"sources": [{"mcp": "x"}]}, "short name"),
        ({"sources": [{"name": "a"}]}, "set `mcp`"),
        ({"sources": [{"name": "a", "kind": "google"}]}, "kind must be"),
        (
            {"sources": [{"name": "a", "kind": "gdelt"}, {"name": "a", "kind": "wikipedia"}]},
            "twice",
        ),
    ],
)
def test_bad_settings_say_what_to_fix(raw, message) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_search(raw)


def test_no_web_search_flag_turns_everything_off(tmp_path) -> None:
    from interactloop.llm import build_llm  # noqa: F401 — provider "none" skips it

    convo, _ = build_conversation("none", None, str(tmp_path / "x.db"), web_search=False)
    assert describe_web(convo) == "no web"


# ── what MCP search tools return ─────────────────────────────────────────────


def test_results_parse_from_the_shapes_servers_use() -> None:
    brave_like = {
        "web": {
            "results": [
                {"url": "https://a.example", "title": "A", "description": "<b>x</b> y", "age": "2d"}
            ]
        }
    }
    assert parse_results(brave_like) == [
        {"url": "https://a.example", "title": "A", "snippet": "x y", "date": "2d"}
    ]
    plain_list = [{"link": "https://b.example", "name": "B", "snippet": "s"}]
    assert parse_results(json.dumps(plain_list))[0]["url"] == "https://b.example"
    text = "Title: C\nURL: https://c.example/page\nDescription: about C\n\nTitle: D\nURL: https://d.example"
    got = parse_results(text)
    assert [r["url"] for r in got] == ["https://c.example/page", "https://d.example"]
    assert got[0]["title"] == "C" and got[0]["snippet"] == "about C"
    parts = [{"type": "text", "content": json.dumps(plain_list)}]  # MCP content parts
    assert parse_results(parts)[0]["title"] == "B"
    assert parse_results([{"url": "javascript:alert(1)", "title": "no"}]) == []


class _Tool:
    def __init__(self, name, schema=None):
        self.name, self.input_schema = name, schema or {}


def test_the_search_tool_and_its_query_argument_are_found() -> None:
    tools = [_Tool("image_search"), _Tool("fetch"), _Tool("brave_web_search")]
    assert pick_search_tool(tools, None).name == "brave_web_search"
    assert pick_search_tool(tools, "fetch").name == "fetch"
    with pytest.raises(RuntimeError, match="set `tool`"):
        pick_search_tool([_Tool("fetch")], None)
    assert query_argument({"properties": {"q": {"type": "string"}}}) == "q"
    schema = {"properties": {"terms": {"type": "string"}}, "required": ["terms"]}
    assert query_argument(schema) == "terms"


# ── the search service ───────────────────────────────────────────────────────


class FakeSource:
    def __init__(self, name, results=None, fail=False, slow=False):
        self.name, self.results, self.fail, self.slow = name, results or {}, fail, slow
        self.queries: list[str] = []

    async def search(self, query, limit):
        self.queries.append(query)
        if self.slow:
            await asyncio.sleep(10)
        if self.fail:
            raise RuntimeError("down")
        return self.results.get(query, [])[:limit]

    async def close(self):
        pass


def _r(n: int) -> dict:
    return {"url": f"https://n{n}.example", "title": f"Result {n}", "snippet": f"fact {n}"}


def test_sources_run_together_dedupe_and_failures_become_notes(monkeypatch) -> None:
    from interactloop import search

    monkeypatch.setattr(search, "SOURCE_TIMEOUT", 0.05)
    good = FakeSource("good", {"q1": [_r(1), _r(2)], "q2": [_r(2), _r(3)]})
    web = WebSearch(
        SearchConfig(), [good, FakeSource("bad", fail=True), FakeSource("slow", slow=True)]
    )
    results, notes = asyncio.run(web.search(["q1", "q2"]))
    assert [r["url"] for r in results] == [
        "https://n1.example",
        "https://n2.example",
        "https://n3.example",
    ]
    assert notes == ["bad failed", "slow timed out"]


# ── reading pages ────────────────────────────────────────────────────────────


class FakeFetch:
    def __init__(self, pages: dict[str, dict]):
        self.pages, self.urls = pages, []

    async def execute(self, url, timeout_seconds=None, raw=False):
        self.urls.append(url)
        return self.pages.get(url, {"error": "connection refused"})


ARTICLE = """<!doctype html><html><head><title>Rates held</title><style>p{}</style></head>
<body><nav>Home | News</nav><article><h1>Rates held</h1><p>The bank held rates at 5%.</p>
<script>track()</script><p>Next meeting &amp; vote in March.</p></article></body></html>"""


def test_pages_become_text_without_scripts_or_navigation() -> None:
    title, text = html_to_text(ARTICLE)
    assert title == "Rates held"
    assert text == "Rates held\nThe bank held rates at 5%.\nNext meeting & vote in March."
    page = asyncio.run(
        read_page(
            "https://bank.example/a",
            FakeFetch(
                {
                    "https://bank.example/a": {
                        "status": 200,
                        "content_type": "text/html",
                        "body": ARTICLE,
                    }
                }
            ),
        )
    )
    assert page["title"] == "Rates held" and "held rates at 5%" in page["snippet"]


def test_only_http_links_are_read_and_bad_responses_raise() -> None:
    assert links_in("see https://a.example/x, and (https://b.example/y). file:///etc/passwd") == [
        "https://a.example/x",
        "https://b.example/y",
    ]
    with pytest.raises(ValueError):
        asyncio.run(read_page("file:///etc/passwd", FakeFetch({})))
    pdf = {"https://p.example": {"status": 200, "content_type": "application/pdf", "body": "%PDF"}}
    with pytest.raises(RuntimeError, match="not a text page"):
        asyncio.run(read_page("https://p.example", FakeFetch(pdf)))
    gone = {"https://g.example": {"status": 404, "content_type": "text/html", "body": ""}}
    with pytest.raises(RuntimeError, match="404"):
        asyncio.run(read_page("https://g.example", FakeFetch(gone)))


# ── the responder: any model, grounded sources ───────────────────────────────


def _generic(llm, source, **kw) -> HarnessResponder:
    cfg = kw.pop("config", SearchConfig())
    kw.setdefault("fetcher", FakeFetch({}))  # pages are opened: never the real network
    return HarnessResponder(llm, search=WebSearch(cfg, [source]), config=cfg, **kw)


def test_an_unreadable_link_is_a_note(store) -> None:  # noqa: F811
    llm = StreamingLLM(reply("I couldn't open that page.", {"followups": []}))
    convo = Conversation(store, HarnessResponder(llm, fetcher=FakeFetch({})))
    collect(convo, run_input(message="What does https://down.example say?"))
    payload = json.loads(llm.calls[0]["messages"][0]["content"])
    assert payload["SOURCE_NOTES"] == ["couldn't read down.example"] and "SOURCES" not in payload


def test_the_web_toggle_off_means_nothing_leaves_the_machine(store) -> None:  # noqa: F811
    source, fetch = FakeSource("news"), FakeFetch({})
    llm = StreamingLLM(reply("From memory: rates were 5%.", {"followups": []}))
    responder = _generic(llm, source, fetcher=fetch)
    collect(
        Conversation(store, responder),
        run_input(message="Latest at https://bank.example/a ?", web=False),
    )
    assert source.queries == [] and fetch.urls == []
    assert len(llm.calls) == 1  # no decide call either

    builtin = SearchingLLM()
    collect(Conversation(store, HarnessResponder(builtin)), run_input(thread="t2", web=False))
    assert "tools" not in builtin.calls[0]["kwargs"]


def test_cached_results_are_reused_until_they_expire(tmp_path) -> None:
    now = [1000.0]
    cache = SearchCache(str(tmp_path / "c.db"), ttl_seconds=3600, clock=lambda: now[0])
    paid = FakeSource("linkup", {"rates": [_r(1)]})
    web = WebSearch(SearchConfig(), [paid, FakeSource("down", fail=True)], cache=cache)

    first, notes = asyncio.run(web.search(["rates"]))
    assert notes == ["down failed"]
    again, _ = asyncio.run(web.search(["  Rates "]))  # same query, different spacing/case
    assert first == again == [_r(1)]
    assert paid.queries == ["rates"]  # the second search didn't reach the source

    asyncio.run(web.search(["nothing here"]))  # no results: not cached, asked again next time
    asyncio.run(web.search(["nothing here"]))
    assert paid.queries.count("nothing here") == 2

    now[0] += 3601  # an hour later the results are stale: ask the source again
    asyncio.run(web.search(["rates"]))
    assert paid.queries.count("rates") == 2
    cache.close()


def test_the_cache_shares_the_app_database(tmp_path) -> None:
    db = str(tmp_path / "app.db")
    cache = SearchCache(db, ttl_seconds=60)
    cache.put("linkup", "q", [_r(1)])
    convo_store_tables = {
        r[0] for r in cache._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert "search_cache" in convo_store_tables
    assert SearchCache(db, ttl_seconds=60).get("linkup", "Q") == [_r(1)]
    assert parse_search({"cache_minutes": 0}).cache_minutes == 0
    with pytest.raises(ConfigError, match="cache_minutes"):
        parse_search({"cache_minutes": -1})


# ── free sources first, paid as fallback ─────────────────────────────────────


def _tiered():
    news = FakeSource("news", {"india election": [_r(1)]})
    wiki = FakeSource("wikipedia", {"Lok Sabha": [_r(2)]})
    paid = FakeSource("linkup", {"india election": [_r(8)], "obscure thing": [_r(9)]})
    news.about, wiki.about = "news", "background"
    paid.fallback = True
    return news, wiki, paid


def test_queries_go_to_the_free_source_picked_and_paid_only_as_fallback() -> None:
    news, wiki, paid = _tiered()
    web = WebSearch(SearchConfig(), [news, wiki, paid])
    assert [c["name"] for c in web.choices()] == ["news", "wikipedia", "web"]

    results, _ = asyncio.run(web.search([("india election", "news"), ("Lok Sabha", "wikipedia")]))
    assert [r["url"] for r in results] == ["https://n1.example", "https://n2.example"]
    assert paid.queries == []  # the free sources answered

    results, _ = asyncio.run(web.search([("Rajya Sabha", "wikipedia")]))  # found nothing free
    assert paid.queries == ["Rajya Sabha"] and results == []

    results, _ = asyncio.run(web.search([("obscure thing", "web")]))  # no free source fits
    assert [r["url"] for r in results] == ["https://n9.example"]
    assert news.queries == ["india election"] and wiki.queries == ["Lok Sabha", "Rajya Sabha"]


def test_a_failed_free_source_falls_back_and_unrouted_queries_try_every_free_source() -> None:
    news, wiki, paid = _tiered()
    news.fail = True
    web = WebSearch(SearchConfig(), [news, wiki, paid])
    results, notes = asyncio.run(web.search([("india election", "news")]))
    assert [r["url"] for r in results] == ["https://n8.example"] and notes == ["news failed"]

    news.fail = False
    asyncio.run(web.search(["Lok Sabha"]))  # no route given: all free sources, not the paid one
    assert news.queries[-1] == "Lok Sabha" and wiki.queries[-1] == "Lok Sabha"
    assert paid.queries == ["india election"]

    only_free = WebSearch(SearchConfig(), [news, wiki])  # no fallback: "web" uses the free ones
    assert [c["name"] for c in only_free.choices()] == ["news", "wikipedia"]
    asyncio.run(only_free.search([("anything", "web")]))
    assert news.queries[-1] == wiki.queries[-1] == "anything"


def test_free_sources_parse_their_apis(monkeypatch) -> None:
    from interactloop import search

    async def fake_json(url, params):
        if "algolia" in url:
            return {
                "hits": [
                    {
                        "title": "Show HN: X",
                        "url": None,
                        "objectID": "42",
                        "points": 9,
                        "num_comments": 3,
                        "created_at": "2026-12-01T10:00:00Z",
                    }
                ]
            }
        return {
            "items": [
                {
                    "title": "Why does &quot;x&quot; fail?",
                    "link": "https://stackoverflow.com/q/1",
                    "is_answered": True,
                    "score": 5,
                    "tags": ["python"],
                    "creation_date": 0,
                }
            ]
        }

    async def fake_text(url, params):
        return """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>http://arxiv.org/abs/2612.00001v1</id><title>Attention
          Again</title><summary> We study it. </summary><published>2026-12-01T00:00:00Z</published>
        </entry></feed>"""

    monkeypatch.setattr(search, "_get_json", fake_json)
    monkeypatch.setattr(search, "_get_text", fake_text)
    hn = asyncio.run(search.HackerNewsSearch().search("x", 5))[0]
    assert hn["url"] == "https://news.ycombinator.com/item?id=42" and hn["date"] == "2026-12-01"
    so = asyncio.run(search.StackExchangeSearch().search("x", 5))[0]
    assert so["title"] == 'Why does "x" fail?' and "answered" in so["snippet"]
    paper = asyncio.run(search.ArxivSearch().search("attention", 5))[0]
    assert paper["title"] == "Attention Again" and paper["snippet"] == "We study it."


def test_built_sources_know_what_they_are_for() -> None:
    from interactloop.search import build_source

    cfg = parse_search(
        {
            "sources": [
                {"name": "code", "kind": "stackexchange"},
                {"name": "paid", "mcp": "https://x.example/mcp", "when": "fallback"},
            ]
        }
    )
    code, paid = (build_source(s) for s in cfg.sources)
    assert "programming" in code.about and not code.fallback
    assert paid.fallback and paid.about == "general web search"
    with pytest.raises(ConfigError, match="when must be"):
        parse_search({"sources": [{"name": "a", "kind": "arxiv", "when": "sometimes"}]})


# ── the lookup agent: decides, searches and reads, on its own (small) model ─────


# The agents run on agent-harness (>= 0.15, for the approver hook). CI installs only
# the dev extra until that release is on PyPI; these tests run wherever the harness is.
needs_harness = pytest.mark.skipif(
    importlib.util.find_spec("harness") is None, reason="agent-harness not installed"
)


class ReactLLM:
    """An agent's model: one queued ReAct step per call; records what it saw."""

    def __init__(self, *steps) -> None:
        self.steps = [s if isinstance(s, str) else json.dumps(s) for s in steps]
        self.calls: list[list[dict]] = []
        self.systems: list[str] = []  # the system prompt of each run (its first call)
        self.last_usage = {"tokens_in": 100, "tokens_out": 20}

    async def complete(self, system, messages, **kwargs):
        if sum(m["role"] == "assistant" for m in messages) == 0:
            self.systems.append(system)
        self.calls.append(messages)
        return {"text": self.steps.pop(0)}

    def task(self, call: int = 0) -> dict:
        return json.loads(next(m for m in self.calls[call] if m["role"] == "user")["content"])

    def seen(self, call: int) -> str:
        """Everything after the task in that call: the observations so far."""
        return "\n".join(str(m["content"]) for m in self.calls[call][1:])


def act(tool: str, **args) -> dict:
    return {"thought": "look", "action": tool, "args": args}


def acts(*pairs) -> dict:
    return {"thought": "look", "actions": [{"tool": t, "args": a} for t, a in pairs]}


def finish(answer: str) -> dict:
    return {"thought": "done", "action": "finish", "answer": answer, "confidence": 0.9}


def _agent(answer_llm, agent_llm, sources, **kw) -> HarnessResponder:
    cfg = kw.pop("config", SearchConfig())
    kw.setdefault("fetcher", FakeFetch({}))  # pages are opened: never the real network
    return HarnessResponder(
        answer_llm, search=WebSearch(cfg, sources), config=cfg, search_llm=agent_llm, **kw
    )


def test_configured_sources_win_over_the_models_own_search(store) -> None:  # noqa: F811
    source = FakeSource("news")
    with_sources = _agent(SearchingLLM(), ReactLLM(), [source])
    assert with_sources.builtin is False
    assert with_sources.describe() == {
        "builtin": False,
        "sources": ["news"],
        "fetch": True,
        "folder": None,
    }
    alone = HarnessResponder(SearchingLLM())  # nothing configured: its own search
    assert alone.builtin is True and alone.describe()["sources"] == []
    collect(Conversation(store, alone), run_input(message="India news?"))


def test_the_search_model_is_any_provider_or_the_answers_own() -> None:
    from interactloop.app.cli import search_model

    built: list[tuple[str, str]] = []

    def fake_build(provider, model):
        built.append((provider, model))
        return f"{provider}/{model}", f"{provider}:{model}"

    assert search_model("auto", "claude-code:claude-sonnet-5-6", fake_build) == (
        "claude-code/claude-haiku-5-5",
        "claude-code:claude-haiku-5-5",
    )
    assert search_model("auto", "openai:gpt-6.1-sol", fake_build) is None  # no guess: same model
    assert search_model("auto", "anthropic:claude-haiku-5-5", fake_build) is None  # already small
    assert search_model("same", "anthropic:claude-sonnet-5-6", fake_build) is None
    assert search_model("mini-1", "openai:gpt-6.1-sol", fake_build) == (
        "openai/mini-1",
        "openai:mini-1",
    )
    assert search_model("anthropic:claude-haiku-5-5", "openai:gpt-6.1-sol", fake_build) == (
        "anthropic/claude-haiku-5-5",
        "anthropic:claude-haiku-5-5",
    )


@needs_harness
def test_searches_are_counted_per_source_and_cache_hits_are_free(tmp_path, store) -> None:  # noqa: F811
    from fastapi.testclient import TestClient

    from interactloop.app.server import create_app

    paid = FakeSource("linkup", {"q": [_r(1)]})
    cache = SearchCache(str(tmp_path / "c.db"), ttl_seconds=3600)
    cfg = SearchConfig()
    responder = HarnessResponder(
        StreamingLLM(reply("A [1].", {"followups": []}), reply("B [1].", {"followups": []})),
        search=WebSearch(cfg, [paid], cache=cache),
        config=cfg,
        search_llm=ReactLLM(
            act("search", query="q"), finish("A [1]."), act("search", query="q"), finish("B [1].")
        ),
    )
    convo = Conversation(store, responder)
    collect(convo, run_input(thread="a"))
    collect(convo, run_input(thread="b"))  # same search: from the cache
    usage = (
        TestClient(create_app(convo, "fake:model"), base_url="http://127.0.0.1")
        .get("/api/usage")
        .json()
    )
    assert usage["searches"] == {"linkup": 1} and usage["cached"] == 1
    assert usage["calls"] >= 4  # the lookup agent's steps, on its own model
    assert paid.queries == ["q"]
    assert SearchConfig().max_searches == 5


@needs_harness
def test_going_deeper_on_a_finding_reads_its_article(store) -> None:  # noqa: F811
    news = {"followups": [], "view": {"type": "roundup", "sections": [
        {"title": "India", "items": [{"label": "Parliament opens", "detail": "Day one."}]},
        {"title": "US", "items": [{"label": "Senate blocks bill", "detail": "By 56-42 [1]."}]},
    ]}}  # fmt: skip
    source = FakeSource("news", {"q": [_r(1)]})
    url = _r(1)["url"]
    fetch = FakeFetch({url: "<html><body><p>The whole article.</p></body></html>"})
    agent = ReactLLM(act("search", query="q", source="news"), finish("[1] has it"), finish(""))
    answer = StreamingLLM(reply("A quiet day.", news), reply("More.", {"followups": []}))
    convo = Conversation(store, _agent(answer, agent, [source], fetcher=fetch))
    collect(convo, run_input(message="News?"))
    path = "/turns/0/view/sections/1/items/0"
    collect(convo, run_input(action="deeper", path=path, opened=[path]))
    assert fetch.urls == [url]
    state = store.get("t1")
    assert state["opened"] == [path]
    assert state["turns"][0]["view"]["sections"][1]["items"][0]["more"][0]["say"] == "More."
    given = json.loads(answer.calls[1]["messages"][0]["content"])
    assert given["DEEPER"]["inside"]["sections"][0] == {
        "title": "India", "items": ["Parliament opens"]
    }  # fmt: skip


def test_going_deeper_with_the_web_off_reads_nothing(store) -> None:  # noqa: F811
    first = {"followups": [], "view": {"type": "cards", "items": [
        {"label": "Court case", "detail": "Justices heard a gun case [1]."},
        {"label": "Other", "detail": "Something else."},
    ]}}  # fmt: skip
    fetch = FakeFetch({})
    answer = StreamingLLM(reply("A case [1].", first), reply("More.", {"followups": []}))
    convo = Conversation(store, HarnessResponder(answer, fetcher=fetch, search_llm=ReactLLM()))
    collect(convo, run_input(message="News?", web=False))
    collect(convo, run_input(action="deeper", path="/turns/0/view/items/1", web=False))
    collect(convo, run_input(action="deeper", path="/turns/0/view/items/0", web=False))
    assert fetch.urls == []


@needs_harness
def test_the_answer_knows_a_search_step_ran_before_it(store) -> None:  # noqa: F811
    """With search sources, the answer model has no search tool of its own: it must not say
    it has no web access (it searched, or chose not to), only what wasn't found."""
    agent = ReactLLM(finish(""))
    answer = StreamingLLM(reply("I couldn't find those figures.", {"followups": []}))
    collect(
        Conversation(store, _agent(answer, agent, [FakeSource("news")])),
        run_input(message="Can you check FRED for this?"),
    )
    assert "Never say you have no web access" in answer.calls[0]["system"]

    off = StreamingLLM(reply("Here.", {"followups": []}))
    collect(
        Conversation(store, _agent(off, ReactLLM(), [FakeSource("news")])),
        run_input(thread="t2", message="Check FRED?", web=False),
    )
    assert "Looking things up" not in off.calls[0]["system"]  # the web is off: it can't

    own = SearchingLLM()  # the model's own search tool: its own rules
    collect(Conversation(store, HarnessResponder(own)), run_input(thread="t3", message="News?"))
    assert "Looking things up" not in own.calls[0]["system"]


@needs_harness
def test_a_question_that_needs_nothing_is_answered_without_a_lookup(store) -> None:  # noqa: F811
    source = FakeSource("news")
    agent = ReactLLM(finish(""))
    answer = StreamingLLM(reply("A vaccine trains memory cells.", STEPS))
    collect(Conversation(store, _agent(answer, agent, [source])), run_input())
    assert source.queries == [] and len(agent.calls) == 1
    task = agent.task(0)
    assert task["QUESTION"] == "How do vaccines work?" and task["SOURCES"][0]["name"] == "news"
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert not {"SOURCES", "SOURCE_NOTES", "LOOKUP_NOTES"} & set(given)


STORY = "<html><title>Bill</title><body><p>" + "Parliament passed the bill on Tuesday. " * 30


@needs_harness
def test_the_agent_searches_reads_and_hands_the_answer_what_it_found(store) -> None:  # noqa: F811
    page = {"status": 200, "content_type": "text/html", "body": STORY + "</p></body></html>"}
    fetch = FakeFetch({"https://n2.example": page})
    source = FakeSource("news", {"india news this week": [_r(1), _r(2), _r(3)]})
    agent = ReactLLM(
        act("search", query="india news this week", source="news"),
        act("read_page", url="https://n2.example"),
        finish("Parliament passed the bill on Tuesday [2]."),
    )
    answer = StreamingLLM(reply("The bill passed [2]. Rains eased [3] [9].", {"followups": []}))
    convo = Conversation(store, _agent(answer, agent, [source], fetcher=fetch))
    events = collect(convo, run_input(message="What's happening in India this week?"))

    assert "[1] Result 1  https://n1.example\n    fact 1" in agent.seen(1)
    assert "Parliament passed the bill on Tuesday." in agent.seen(2)
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert given["LOOKUP_NOTES"] == "Parliament passed the bill on Tuesday [2]."
    by_n = {s["n"]: s for s in given["SOURCES"]}
    assert "Parliament passed the bill" in by_n[2]["content"] and "snippet" not in by_n[2]
    assert by_n[1]["snippet"] == "fact 1" and "content" not in by_n[1]
    assert "SOURCE_NOTES" not in given
    statuses = [d["value"] for d in deltas(events) if d["path"].endswith("/status")]
    assert statuses == ["Searching news for “india news this week”…", "Reading n2.example…"]
    turn = store.get("t1")["turns"][0]
    assert turn["say"] == "The bill passed [2]. Rains eased [3]."  # no source 9: dropped
    assert [s["n"] for s in turn["sources"]] == [2, 3]
    assert turn["searches"] == ["india news this week"] and "status" not in turn


@needs_harness
def test_if_the_agent_fails_the_answer_is_told_the_lookup_failed(store) -> None:  # noqa: F811
    """Never a silent "no search": the answer says the lookup failed, not that it has no
    web access."""
    from interactloop.llm.search_agent import LOOKUP_FAILED

    source = FakeSource("news")
    agent = ReactLLM(*["sorry, no JSON today"] * 12)
    answer = StreamingLLM(reply("The lookup failed just now.", {"followups": []}))
    events = collect(
        Conversation(store, _agent(answer, agent, [source])), run_input(message="Latest rates?")
    )
    assert events[-1].type.value == "RUN_FINISHED"
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert LOOKUP_FAILED in given["SOURCE_NOTES"]
    assert "Never say you have no web access" in answer.calls[0]["system"]


@needs_harness
def test_searches_stop_at_the_budget_and_never_repeat(store) -> None:  # noqa: F811
    news = FakeSource("news", {"a": [_r(1)], "b": [_r(2)]})
    agent = ReactLLM(
        act("search", query="a", source="news"),
        act("search", query="a", source="news"),
        act("search", query="b", source="news"),
        act("search", query="c", source="news"),
        finish("Found [1] and [2]."),
    )
    answer = StreamingLLM(reply("Both [1] [2].", {"followups": []}))
    cfg = SearchConfig(max_searches=2)
    collect(Conversation(store, _agent(answer, agent, [news], config=cfg)), run_input())
    assert news.queries == ["a", "b"]
    assert "already searched that" in agent.seen(2)
    assert "search budget is used up" in agent.seen(4)


@needs_harness
def test_the_lookup_sees_how_old_a_result_is(store) -> None:  # noqa: F811
    news = FakeSource("news", {"q": [{**_r(1), "date": "2026-12-08"}, _r(2)]})
    agent = ReactLLM(act("search", query="q", source="news"), finish("ok"))
    answer = StreamingLLM(reply("Here.", {"followups": []}))
    collect(Conversation(store, _agent(answer, agent, [news])), run_input())
    assert "[1] Result 1 (2026-12-08)  https://n1.example" in agent.seen(1)
    assert "[2] Result 2  https://n2.example" in agent.seen(1)


@needs_harness
def test_every_allowed_search_keeps_its_results(store) -> None:  # noqa: F811
    """News from five places: the last one's results aren't dropped for lack of room."""
    places = ["india", "usa", "uk", "japan", "brazil"]
    found = {q: [_r(10 * i + k) for k in range(5)] for i, q in enumerate(places)}
    agent = ReactLLM(*(act("search", query=q, source="news") for q in places), finish("ok"))
    answer = StreamingLLM(reply("All five.", {"followups": []}))
    convo = Conversation(store, _agent(answer, agent, [FakeSource("news", found)]))
    collect(convo, run_input())
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert len(given["SOURCES"]) == 25


@needs_harness
def test_a_failed_source_is_told_to_the_model_not_the_person_as_an_error(store) -> None:  # noqa: F811
    agent = ReactLLM(act("search", query="x", source="news"), finish("The news search failed."))
    answer = StreamingLLM(reply("Couldn't check today's news.", {"followups": []}))
    convo = Conversation(store, _agent(answer, agent, [FakeSource("news", fail=True)]))
    events = collect(convo, run_input())
    assert events[-1].type.value == "RUN_FINISHED"
    assert "news failed" in agent.seen(1)
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert given["SOURCE_NOTES"] == ["news failed"]
    assert "sources" not in store.get("t1")["turns"][0]


def test_pasted_links_are_read_and_always_listed(store) -> None:  # noqa: F811
    page = {"status": 200, "content_type": "text/html", "body": ARTICLE}
    fetch = FakeFetch({"https://bank.example/a": page})
    answer = StreamingLLM(reply("They held at 5%.", {"followups": []}))
    events = collect(
        Conversation(store, HarnessResponder(answer, fetcher=fetch)),
        run_input(message="Summarize https://bank.example/a"),
    )
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert "The bank held rates at 5%." in given["SOURCES"][0]["content"]
    assert "snippet" not in given["SOURCES"][0]
    assert [d["value"] for d in deltas(events) if d["path"].endswith("/status")] == [
        "Reading bank.example…"
    ]
    turn = store.get("t1")["turns"][0]  # cited or not, a page you linked is listed
    assert turn["sources"] == [{"n": 1, "url": "https://bank.example/a", "title": "Rates held"}]


@needs_harness
def test_a_pasted_page_is_read_first_and_its_links_can_be_followed(store) -> None:  # noqa: F811
    body = '<html><title>Rates held</title><body><p>Held at 5%.</p><a href="/rates.csv">CSV</a>'
    fetch = FakeFetch(
        {
            "https://bank.example/a": {"status": 200, "content_type": "text/html", "body": body},
            "https://bank.example/rates.csv": {
                "status": 200,
                "content_type": "text/csv",
                "body": "date,rate\n2026-10-01,5.25\n2026-11-01,5.00\n",
            },
        }
    )
    agent = ReactLLM(act("read_page", url="https://bank.example/rates.csv"), finish("5.00% [2]."))
    answer = StreamingLLM(reply("Cut to 5% [2].", {"followups": []}))
    collect(
        Conversation(store, _agent(answer, agent, [FakeSource("news")], fetcher=fetch)),
        run_input(message="What does https://bank.example/a say about the rate path?"),
    )
    assert agent.task(0)["READ"] == [
        {"n": 1, "title": "Rates held", "url": "https://bank.example/a"}
    ]
    assert fetch.urls == ["https://bank.example/a", "https://bank.example/rates.csv"]
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert given["SOURCES"][1]["content"].endswith("2026-11-01,5.00")


@needs_harness
def test_going_deeper_reads_the_articles_the_item_cites(store) -> None:  # noqa: F811
    """The first answer saw search snippets; going deeper into an item opens the pages it
    cites first, then the agent can do more."""
    source = FakeSource("news", {"news today": [_r(1), _r(2), _r(3)]})
    first = {"followups": [], "view": {"type": "cards", "items": [
        {"label": "Court case", "detail": "Justices heard a gun case [3], said [1]."},
        {"label": "Other", "detail": "Something else [2]."},
    ]}}  # fmt: skip
    page = {"status": 200, "content_type": "text/html", "body": ARTICLE}
    fetch = FakeFetch({"https://n3.example": page, "https://n1.example": page})
    agent = ReactLLM(
        act("search", query="news today", source="news"),
        finish("A gun case [3]."),
        finish("The case was about rates [1]."),  # deeper: the cited pages are read already
    )
    answer = StreamingLLM(
        reply("Today: a court case [3].", first),
        reply("The case was about rates [1].", {"followups": []}),
    )
    convo = Conversation(store, _agent(answer, agent, [source], fetcher=fetch))
    collect(convo, run_input(message="What's in the news?"))
    assert fetch.urls == []  # snippets were enough for the first answer

    events = collect(convo, run_input(action="deeper", path="/turns/0/view/items/0"))
    assert fetch.urls == ["https://n3.example", "https://n1.example"]  # in the order cited
    statuses = [d["value"] for d in deltas(events) if d["path"].endswith("/status")]
    assert statuses[:2] == ["Reading n3.example…", "Reading n1.example…"]
    task = agent.task(2)
    assert "Court case" in json.dumps(task["ABOUT"])
    assert [r["url"] for r in task["READ"]] == ["https://n3.example", "https://n1.example"]
    given = json.loads(answer.calls[1]["messages"][0]["content"])
    assert given["LOOKUP_NOTES"] == "The case was about rates [1]."
    more = store.get("t1")["turns"][0]["view"]["items"][0]["more"][0]
    assert more["sources"][0]["url"] == "https://n3.example"


@needs_harness
def test_follow_ups_know_the_topic_and_what_earlier_citations_meant(store) -> None:  # noqa: F811
    source = FakeSource("news", {"jobs report": [_r(1), _r(2)]})
    asks = ["Unemployment rate?", "Where's that from?", "Can you check?", "Fetch it", "Plot it"]
    agent = ReactLLM(
        act("search", query="jobs report", source="news"),
        finish("Rate fell to 4.0% [2]."),
        *[finish("")] * (len(asks) - 1),
    )
    answer = StreamingLLM(
        reply("The rate fell to 4.0% [2].", {"followups": []}),
        *[reply("Sure.", {"followups": []}) for _ in asks[1:]],
    )
    convo = Conversation(store, _agent(answer, agent, [source]))
    for ask in asks:
        collect(convo, run_input(message=ask))
    earlier = json.loads(answer.calls[1]["messages"][0]["content"])["CONVERSATION"][0]
    assert earlier["answered"] == "The rate fell to 4.0% [2]."
    assert earlier["cited"] == {"2": "Result 2"}
    # Five turns in, the agent still sees the first question: "Plot it" names no topic.
    asked = [t["asked"] for t in agent.task(len(agent.calls) - 1)["CONVERSATION"]]
    assert (
        asked
        == ["Unemployment rate?", "Where's that from?", "Can you check?", "Fetch it"][:1]
        + asks[1:4]
    )

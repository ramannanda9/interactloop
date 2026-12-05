"""Looking things up for any model: settings, sources, page reading, the decide step,
grounded citations, and the per-conversation web toggle."""

from __future__ import annotations

import asyncio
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

    async def execute(self, url, timeout_seconds=None):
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


def test_no_search_when_the_model_says_so_or_the_decision_is_garbled(store) -> None:  # noqa: F811
    source = FakeSource("news")
    llm = StreamingLLM(
        '{"search": []}',
        reply("A vaccine trains memory cells.", STEPS),
        "not json at all",
        reply("Still fine.", {"followups": []}),
    )
    convo = Conversation(store, _generic(llm, source))
    collect(convo, run_input())
    collect(convo, run_input(thread="t2", message="Latest rates?"))
    assert source.queries == []
    assert "SOURCES" not in json.loads(llm.calls[-1]["messages"][0]["content"])
    assert store.get("t2")["turns"][0]["say"] == "Still fine."


def test_queries_are_capped_and_deduplicated(store) -> None:  # noqa: F811
    source = FakeSource("news")
    llm = StreamingLLM(
        '{"search": ["a", "a", " b ", "c", "d"]}', reply("Nothing found.", {"followups": []})
    )
    cfg = SearchConfig(max_searches=2)
    collect(Conversation(store, _generic(llm, source, config=cfg)), run_input())
    assert source.queries == ["a", "b"]
    assert "at most 2" in llm.calls[0]["system"]


def test_a_failed_source_is_told_to_the_model_not_the_person_as_an_error(store) -> None:  # noqa: F811
    llm = StreamingLLM(
        '{"search": ["x"]}', reply("Couldn't check today's news.", {"followups": []})
    )
    events = collect(Conversation(store, _generic(llm, FakeSource("news", fail=True))), run_input())
    assert events[-1].type.value == "RUN_FINISHED"
    assert json.loads(llm.calls[1]["messages"][0]["content"])["SOURCE_NOTES"] == ["news failed"]
    assert "sources" not in store.get("t1")["turns"][0]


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


# ── the search agent: plans, searches and reads on its own (small) model ─────


class AgentLLM:
    """The search agent's model: answers plan/digest calls from a queue, never streams."""

    def __init__(self, *replies) -> None:
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls: list[dict] = []

    async def complete(self, system, messages, **kwargs):
        self.calls.append({"system": system, "brief": json.loads(messages[0]["content"])})
        return {"text": self.replies.pop(0)}


def _agent(answer_llm, agent_llm, sources, **kw) -> HarnessResponder:
    cfg = kw.pop("config", SearchConfig())
    kw.setdefault("fetcher", FakeFetch({}))  # pages are opened: never the real network
    return HarnessResponder(
        answer_llm, search=WebSearch(cfg, sources), config=cfg, search_llm=agent_llm, **kw
    )


def test_the_agent_searches_reads_and_hands_the_answer_a_digest(store) -> None:  # noqa: F811
    source = FakeSource("news", {"india news this week": [_r(1), _r(2), _r(3)]})
    agent = AgentLLM(
        {"search": [{"q": "india news this week", "source": "news"}]},
        {
            "findings": [
                {"fact": "Parliament passed the bill on Tuesday.", "from": [2]},
                {"fact": "Invented.", "from": [9]},  # no source 9: dropped
                {"fact": "Rains eased.", "from": ["3", 2]},
            ],
            "missing": "No word on the budget.",
        },
    )
    answer = StreamingLLM(reply("The bill passed [2]. Rains eased [3] [9].", {"followups": []}))
    convo = Conversation(store, _agent(answer, agent, [source]), clock=lambda: 1_764_720_000.0)
    events = collect(convo, run_input(message="What's happening in India this week?"))

    assert [c["brief"]["QUESTION"] for c in agent.calls] == [
        "What's happening in India this week?"
    ] * 2
    assert "SOURCES" in agent.calls[1]["brief"] and agent.calls[1]["brief"]["SOURCES"][0]["snippet"]
    assert len(answer.calls) == 1  # the answering model only answers
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert given["FINDINGS"] == [
        {"fact": "Parliament passed the bill on Tuesday.", "from": [2]},
        {"fact": "Rains eased.", "from": [2, 3]},
    ]
    assert given["NOT_FOUND"] == "No word on the budget."
    assert all("snippet" not in s for s in given["SOURCES"])  # the answer reads the digest
    assert "FINDINGS" in answer.calls[0]["system"]

    statuses = [d["value"] for d in deltas(events) if d["path"].endswith("/status")]
    assert statuses == [
        "Searching news for “india news this week”…",
        "Reading n1.example, n2.example, n3.example…",  # opened at once; none loads here
        "Reading 3 results…",
    ]
    turn = store.get("t1")["turns"][0]
    assert turn["say"] == "The bill passed [2]. Rains eased [3]."
    assert [s["n"] for s in turn["sources"]] == [2, 3]
    assert turn["searches"] == ["india news this week"] and "status" not in turn


def test_the_agent_searches_once_more_for_what_is_missing(store) -> None:  # noqa: F811
    news = FakeSource("news", {"election": [_r(1)], "turnout figures": [_r(2)]})
    agent = AgentLLM(
        {"search": [{"q": "election", "source": "news"}]},
        {
            "findings": [{"fact": "Voting began.", "from": [1]}],
            "missing": "turnout",
            "search_more": [{"q": "turnout figures", "source": "news"}, {"q": "x"}, {"q": "y"}],
        },
        {
            "findings": [
                {"fact": "Voting began.", "from": [1]},
                {"fact": "Turnout 60%.", "from": [2]},
            ]
        },
    )
    answer = StreamingLLM(reply("Voting began [1]; turnout was 60% [2].", {"followups": []}))
    cfg = SearchConfig(max_searches=2)  # one used by the plan, one left for the second round
    events = collect(Conversation(store, _agent(answer, agent, [news], config=cfg)), run_input())
    assert news.queries == ["election", "turnout figures"]
    statuses = [d["value"] for d in deltas(events) if d["path"].endswith("/status")]
    assert statuses[3] == "Searching again: news for “turnout figures”…"
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert [f["from"] for f in given["FINDINGS"]] == [[1], [2]]
    assert store.get("t1")["turns"][0]["searches"] == ["election", "turnout figures"]


def test_if_the_digest_fails_the_answer_reads_the_raw_results(store) -> None:  # noqa: F811
    source = FakeSource("news", {"q": [_r(1)]})
    agent = AgentLLM({"search": ["q"]}, "sorry, no JSON today")
    answer = StreamingLLM(reply("Found it [1].", {"followups": []}))
    collect(Conversation(store, _agent(answer, agent, [source])), run_input())
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert "FINDINGS" not in given and given["SOURCES"][0]["snippet"] == "fact 1"
    assert store.get("t1")["turns"][0]["sources"][0]["url"] == "https://n1.example"


def test_pasted_links_are_read_digested_and_always_listed(store) -> None:  # noqa: F811
    page = {"status": 200, "content_type": "text/html", "body": ARTICLE}
    fetch = FakeFetch({"https://bank.example/a": page})
    agent = AgentLLM({"findings": [{"fact": "The bank held rates at 5%.", "from": [1]}]})
    answer = StreamingLLM(reply("They held at 5%.", {"followups": []}))
    responder = HarnessResponder(answer, fetcher=fetch, search_llm=agent)
    events = collect(
        Conversation(store, responder), run_input(message="Summarize https://bank.example/a")
    )

    assert agent.calls[0]["brief"]["SOURCES"][0]["title"] == "Rates held"
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert given["FINDINGS"][0]["fact"] == "The bank held rates at 5%."
    assert "snippet" not in given["SOURCES"][0]  # the page text went to the agent, not here
    assert [d["value"] for d in deltas(events) if d["path"].endswith("/status")] == [
        "Reading bank.example…",
        "Reading the page…",
    ]
    turn = store.get("t1")["turns"][0]  # cited or not, a page you linked is listed
    assert turn["sources"] == [{"n": 1, "url": "https://bank.example/a", "title": "Rates held"}]


def test_configured_sources_win_over_the_models_own_search(store) -> None:  # noqa: F811
    source = FakeSource("news")
    with_sources = _agent(SearchingLLM(), AgentLLM({"search": []}), [source])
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

    assert search_model("auto", "claude-code:claude-sonnet-5-5", fake_build) == (
        "claude-code/claude-haiku-5-5",
        "claude-code:claude-haiku-5-5",
    )
    assert search_model("auto", "openai:gpt-6.1-sol", fake_build) is None  # no guess: same model
    assert search_model("auto", "anthropic:claude-haiku-5-5", fake_build) is None  # already small
    assert search_model("same", "anthropic:claude-sonnet-5-5", fake_build) is None
    assert search_model("mini-1", "openai:gpt-6.1-sol", fake_build) == (
        "openai/mini-1",
        "openai:mini-1",
    )
    assert search_model("anthropic:claude-haiku-5-5", "openai:gpt-6.1-sol", fake_build) == (
        "anthropic/claude-haiku-5-5",
        "anthropic:claude-haiku-5-5",
    )


def test_a_second_round_never_repeats_a_query_or_a_source_that_failed(store) -> None:  # noqa: F811
    news, wiki = FakeSource("news", fail=True), FakeSource("wikipedia", {"Webb": [_r(1)]})
    agent = AgentLLM(
        {"search": [{"q": "Webb news", "source": "news"}, {"q": "Webb", "source": "wikipedia"}]},
        {
            "findings": [{"fact": "Launched 2021.", "from": [1]}],
            "search_more": [
                {"q": "Webb news", "source": "wikipedia"},  # same query again
                {"q": "Webb December", "source": "news"},
            ],
        },  # the source that failed
    )
    answer = StreamingLLM(reply("Launched in 2021 [1].", {"followups": []}))
    collect(Conversation(store, _agent(answer, agent, [news, wiki])), run_input())
    assert news.queries == ["Webb news"] and wiki.queries == ["Webb"]
    assert len(agent.calls) == 2  # no second round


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
        search_llm=AgentLLM({"search": ["q"]}, "no digest", {"search": ["q"]}, "no digest"),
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
    assert usage["calls"] >= 4  # plan + digest per answer, on the search agent's model
    assert paid.queries == ["q"]
    assert SearchConfig().max_searches == 2


def test_going_deeper_reads_the_articles_the_item_cites(store) -> None:  # noqa: F811
    """The first answer saw search snippets ("the snippet doesn't say which case"); going
    deeper into an item opens the pages it cites, so the details are there."""
    source = FakeSource("news", {"news today": [_r(1), _r(2), _r(3)]})
    first = {"followups": [], "view": {"type": "cards", "items": [
        {"label": "Court case", "detail": "Justices heard a gun case [3], said [1]."},
        {"label": "Other", "detail": "Something else [2]."},
    ]}}  # fmt: skip
    page = {"status": 200, "content_type": "text/html", "body": ARTICLE}
    fetch = FakeFetch({"https://n3.example": page, "https://n1.example": page})
    agent = AgentLLM(
        {"search": [{"q": "news today", "source": "news"}]},
        {"findings": [{"fact": "Gun case heard.", "from": [3]}]},
        {"search": []},
        {"findings": [{"fact": "The bank held rates at 5%.", "from": [1]}]},
    )
    answer = StreamingLLM(
        reply("Today: a court case [3].", first),
        reply("The case was about rates [1].", {"followups": []}),
    )
    convo = Conversation(store, _agent(answer, agent, [source], fetcher=fetch))
    collect(convo, run_input(message="What's in the news?"))
    # A first answer opens the top results at once (two wanted, one spare); this fake
    # result page is too short to count, so their snippets stand.
    assert sorted(fetch.urls) == ["https://n1.example", "https://n2.example", "https://n3.example"]
    fetch.urls.clear()

    path = "/turns/0/view/items/0"
    events = collect(convo, run_input(action="deeper", path=path))
    assert fetch.urls == ["https://n3.example", "https://n1.example"]  # in the order cited
    statuses = [d["value"] for d in deltas(events) if d["path"].endswith("/status")]
    assert statuses[:2] == ["Reading n3.example…", "Reading n1.example…"]
    given = json.loads(answer.calls[1]["messages"][0]["content"])
    assert given["FINDINGS"][0]["fact"] == "The bank held rates at 5%."
    more = store.get("t1")["turns"][0]["view"]["items"][0]["more"][0]
    assert more["sources"][0]["url"] == "https://n3.example"


def test_going_deeper_with_the_web_off_reads_nothing(store) -> None:  # noqa: F811
    first = {"followups": [], "view": {"type": "cards", "items": [
        {"label": "Court case", "detail": "Justices heard a gun case [1]."},
        {"label": "Other", "detail": "Something else."},
    ]}}  # fmt: skip
    fetch = FakeFetch({})
    answer = StreamingLLM(reply("A case [1].", first), reply("More.", {"followups": []}))
    convo = Conversation(store, HarnessResponder(answer, fetcher=fetch, search_llm=AgentLLM()))
    collect(convo, run_input(message="News?", web=False))
    collect(convo, run_input(action="deeper", path="/turns/0/view/items/1", web=False))
    collect(convo, run_input(action="deeper", path="/turns/0/view/items/0", web=False))
    assert fetch.urls == []


def test_going_deeper_opens_the_top_results_skipping_pages_without_text(store) -> None:  # noqa: F811
    """The item's own source is a video page (no article in it), so the search results
    are opened until two pages with real text are read; the answer gets their text whole."""
    story = "<html><title>Outage</title><body><p>" + "A router upgrade failed. " * 40
    long_page = {"status": 200, "content_type": "text/html", "body": story + "</p></body>"}
    video = {"status": 200, "content_type": "text/html", "body": ARTICLE}  # a few words
    fetch = FakeFetch(
        {
            "https://n9.example": video,
            "https://n1.example": long_page,
            "https://n3.example": long_page,
        }
    )  # n2 fails to load
    source = FakeSource("news", {"faa outage cause": [_r(1), _r(2), _r(3), _r(4)]})
    first = {"followups": [], "view": {"type": "cards", "items": [
        {"label": "FAA outage", "detail": "A contractor was blamed [1]."},
        {"label": "Other", "detail": "Else."},
    ]}}  # fmt: skip
    agent = AgentLLM(
        {"search": []},
        {"search": [{"q": "faa outage cause", "source": "news"}]},
        {"findings": [{"fact": "A router upgrade failed.", "from": [2]}]},
    )
    answer = StreamingLLM(reply("Outage [1].", first), reply("Router [2].", {"followups": []}))
    convo = Conversation(store, _agent(answer, agent, [source], fetcher=fetch))
    collect(convo, run_input(message="FAA?"))
    state = store.get("t1")
    state["turns"][0]["sources"] = [{"n": 1, "url": "https://n9.example", "title": "Video"}]
    store.put("t1", state, 0.0)  # the item's [1] is a video page

    collect(convo, run_input(action="deeper", path="/turns/0/view/items/0"))
    assert fetch.urls == [
        "https://n9.example",  # cited by the item: little text, doesn't count
        "https://n1.example",
        "https://n2.example",  # fails: a note, try the next
        "https://n3.example",
    ]
    given = json.loads(answer.calls[1]["messages"][0]["content"])
    by_url = {s["url"]: s for s in given["SOURCES"]}
    assert by_url["https://n1.example"]["content"].startswith("A router upgrade failed.")
    assert "A router upgrade failed." in by_url["https://n3.example"]["content"]
    assert "content" not in by_url["https://n4.example"]  # two pages were enough
    assert "couldn't read n2.example" in given["SOURCE_NOTES"]
    assert "read in full" in answer.calls[1]["system"]


def test_a_first_answer_opens_the_top_results_and_drops_repeats(store) -> None:  # noqa: F811
    story = "<html><title>Loops</title><body><p>" + "Looped layers share weights. " * 40
    long_page = {"status": 200, "content_type": "text/html", "body": story + "</p></body>"}
    fetch = FakeFetch({"https://n2.example": long_page, "https://n3.example": long_page})
    twice = [_r(1), _r(2), _r(2), _r(3), _r(4)]  # n2 found twice
    source = FakeSource("news", {"transformer advances": twice})
    agent = AgentLLM(
        {"search": [{"q": "transformer advances", "source": "news"}]},
        {"findings": [{"fact": "Looped layers share weights.", "from": [2]}]},
    )
    answer = StreamingLLM(reply("Looped models [2].", {"followups": []}))
    collect(
        Conversation(store, _agent(answer, agent, [source], fetcher=fetch)),
        run_input(message="Recent transformer advances?"),
    )
    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert [s["url"] for s in given["SOURCES"]] == [f"https://n{i}.example" for i in (1, 2, 3, 4)]
    assert sorted(fetch.urls) == ["https://n1.example", "https://n2.example", "https://n3.example"]
    has_text = [s["url"] for s in given["SOURCES"] if "content" in s]
    assert has_text == ["https://n2.example", "https://n3.example"]
    assert "SOURCE_NOTES" not in given  # n1 didn't load: its snippet stands, nothing to say
    assert "Never talk about the sources themselves" in answer.calls[0]["system"]


def test_the_answer_knows_a_search_step_ran_before_it(store) -> None:  # noqa: F811
    """With search sources, the answer model has no search tool of its own: it must not say
    it has no web access (it searched, or chose not to), only what wasn't found."""
    agent = AgentLLM({"search": []})
    answer = StreamingLLM(reply("I couldn't find those figures.", {"followups": []}))
    collect(
        Conversation(store, _agent(answer, agent, [FakeSource("news")])),
        run_input(message="Can you check FRED for this?"),
    )
    assert "Never say you have no web access" in answer.calls[0]["system"]

    off = StreamingLLM(reply("Here.", {"followups": []}))
    collect(
        Conversation(store, _agent(off, AgentLLM(), [FakeSource("news")])),
        run_input(thread="t2", message="Check FRED?", web=False),
    )
    assert "Looking things up" not in off.calls[0]["system"]  # the web is off: it can't

    own = SearchingLLM()  # the model's own search tool: its own rules
    collect(Conversation(store, HarnessResponder(own)), run_input(thread="t3", message="News?"))
    assert "Looking things up" not in own.calls[0]["system"]


def test_follow_ups_know_what_earlier_citations_meant(store) -> None:  # noqa: F811
    source = FakeSource("news", {"jobs report": [_r(1), _r(2)]})
    agent = AgentLLM(
        {"search": [{"q": "jobs report", "source": "news"}]},
        {"findings": [{"fact": "Rate fell to 4.0%.", "from": [2]}]},
        {"search": []},
    )
    answer = StreamingLLM(
        reply("The rate fell to 4.0% [2].", {"followups": []}),
        reply("It's from that report.", {"followups": []}),
    )
    convo = Conversation(store, _agent(answer, agent, [source]))
    collect(convo, run_input(message="Unemployment rate?"))
    collect(convo, run_input(message="Where's that from?"))
    earlier = json.loads(answer.calls[1]["messages"][0]["content"])["CONVERSATION"][0]
    assert earlier["answered"] == "The rate fell to 4.0% [2]."
    assert earlier["cited"] == {"2": "Result 2"}

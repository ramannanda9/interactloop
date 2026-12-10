"""Reading pages for data, and the lookup agent following links to it."""

from __future__ import annotations

import asyncio
import json

import pytest

from interactloop.conversation import Conversation
from interactloop.llm import HarnessResponder
from interactloop.search import (
    BlockedURL,
    WebSearch,
    check_public,
    excerpt,
    head_and_tail,
    html_links,
    html_to_text,
    read_page,
    snapshot_page,
    table_tail,
)
from interactloop.settings import ConfigError, SearchConfig, parse_search
from tests.test_loop import (
    StreamingLLM,
    collect,
    deltas,
    reply,
    run_input,
    store,  # noqa: F401 — fixture
)
from tests.test_search import FakeFetch, FakeSource, ReactLLM, act, finish, needs_harness

# ── the reader ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8765/api/threads",
        "http://localhost/",
        "http://192.168.1.1/admin",
        "http://10.0.0.5/",
        "http://169.254.169.254/latest/meta-data",  # cloud metadata
        "http://[::1]/",
        "http://printer.local/",
        "http://router.lan/",
        "file:///etc/passwd",
        "ftp://example.com/x",
    ],
)
def test_links_to_this_machine_or_the_local_network_are_never_opened(url) -> None:
    with pytest.raises(BlockedURL):
        asyncio.run(check_public(url))
    with pytest.raises(BlockedURL):
        asyncio.run(read_page(url))  # the real fetcher checks before it fetches


def test_a_public_address_passes() -> None:
    asyncio.run(check_public("http://93.184.215.14/"))  # a literal public IP: no lookup


def test_a_table_keeps_its_header_and_newest_rows() -> None:
    rows = [f"19{40 + i // 12:02d}-{i % 12 + 1:02d}-01,{30000 + i}" for i in range(1000)]
    csv = "observation_date,PAYEMS\n" + "\n".join(rows) + "\n2026-11-01,159209\n"
    text = table_tail(csv, 400)
    lines = text.split("\n")
    assert lines[0] == "observation_date,PAYEMS"
    assert lines[1].startswith("…(") and "earlier rows not shown" in lines[1]
    assert lines[-1] == "2026-11-01,159209" and len(text) <= 400
    page = {"status": 200, "content_type": "application/csv; charset=utf-8", "body": csv}
    url = "https://data.example/graph/fredgraph.csv?id=PAYEMS"
    got = asyncio.run(read_page(url, FakeFetch({url: page})))
    assert got["table"] == "yes" and got["snippet"].endswith("2026-11-01,159209")
    assert got["title"] == "fredgraph.csv?id=PAYEMS (data) · data.example"


def test_a_long_page_keeps_its_start_and_end() -> None:
    text = "Title\n" + "\n".join(f"row {i}" for i in range(3000))
    out = head_and_tail(text, 600)
    assert out.startswith("Title\nrow 0") and out.endswith("row 2999")
    assert "…(middle of the page not shown)…" in out and len(out) <= 600


def _model_card() -> str:
    filler = "\n".join(
        f"Benchmark {i}: the model scores well on task {i} in our evals." for i in range(120)
    )
    usage = "\n".join(
        f"pip install step {i} then run the server with flag {i}." for i in range(120)
    )
    arch = (
        "Model architecture\n"
        "Hidden size 2048, 40 layers. Each decoder block is 3 Gated DeltaNet layers then one"
        " sparse attention layer, every layer followed by a mixture-of-experts feed-forward.\n"
        "The n-gram table is added to the hidden state at layer 2."
    )
    return f"Qwen4-35B-A3B\nA mixture-of-experts model.\n{filler}\n{arch}\n{usage}"


def test_a_long_page_keeps_the_part_about_what_is_looked_for() -> None:
    text = _model_card()
    out = excerpt(text, "qwen4 architecture: hidden size, layers, n-gram table", 1500)
    assert out.startswith("Qwen4-35B-A3B\nA mixture-of-experts model.")
    assert "Hidden size 2048, 40 layers" in out and "added to the hidden state at layer 2" in out
    assert "\n…\n" in out and len(out) <= 1500
    # the fixed cut loses it: that section sits in the middle of the card
    assert "Hidden size 2048" not in head_and_tail(text, 1500)


def test_without_a_focus_or_a_match_a_long_page_keeps_its_start_and_end() -> None:
    text = _model_card()
    assert excerpt(text, "", 1500) == head_and_tail(text, 1500)
    assert excerpt(text, "the and what how", 1500) == head_and_tail(text, 1500)
    assert excerpt(text, "zebra migration", 1500) == head_and_tail(text, 1500)
    assert excerpt("short page", "architecture") == "short page"


def test_a_page_without_line_breaks_is_still_cut_around_the_focus() -> None:
    text = (
        " ".join(["filler words about nothing much"] * 300)
        + " the indexer scores keys "
        + " ".join(["more filler text here"] * 300)
    )
    out = excerpt(text, "indexer", 1200)
    assert "the indexer scores keys" in out and len(out) <= 1200


def test_table_rows_read_as_one_line_and_pre_keeps_its_breaks() -> None:
    page = """<html><body><table><tr><th>Date</th><th>Value</th></tr>
    <tr><td>
      2026-11-01
    </td><td>159209</td></tr></table><pre>a
b</pre><p>one
two</p></body></html>"""
    _, text = html_to_text(page)
    assert text.split("\n") == ["Date | Value", "2026-11-01 | 159209", "a", "b", "one two"]


def test_links_are_absolute_once_each_with_data_links_first() -> None:
    page = """<a href="/about">About</a> <a href="#top">Top</a> <a href="mailto:x@y">Mail</a>
    <a href="data/PAYEMS">View All</a> <a href="https://other.example/">Other</a>
    <a href="/about">About again</a> <a href="/dl"><img alt="Download CSV"></a>
    <a href="https://data.example/series/PAYEMS">this page</a>"""
    links = html_links(page, "https://data.example/series/PAYEMS")
    assert links == [
        {"text": "View All", "url": "https://data.example/series/data/PAYEMS"},
        {"text": "Download CSV", "url": "https://data.example/dl"},
        {"text": "About", "url": "https://data.example/about"},
        {"text": "Other", "url": "https://other.example/"},
    ]


SNAPSHOT = """### Page
- Page URL: https://app.example/dashboard
- Page Title: Jobs dashboard
### Snapshot
```yaml
- generic [ref=e1]:
  - banner [ref=e2]:
    - link "Home" [ref=e3] [cursor=pointer]:
      - /url: /
  - heading "Payrolls" [level=1] [ref=e4]
  - generic [ref=e5]: "Nov 2026: 159,209"
  - text: Thousands of persons
  - link "Export CSV" [ref=e6] [cursor=pointer]:
    - /url: /export.csv
  - img "chart" [ref=e7]
```"""


def test_a_browser_snapshot_becomes_text_and_links() -> None:
    page = snapshot_page(SNAPSHOT, "https://app.example/dashboard")
    assert page["title"] == "Jobs dashboard"
    assert page["snippet"].split("\n") == [
        "Home",
        "Payrolls",
        "Nov 2026: 159,209",
        "Thousands of persons",
        "Export CSV",
    ]
    assert page["links"] == [
        {"text": "Export CSV", "url": "https://app.example/export.csv"},
        {"text": "Home", "url": "https://app.example/"},
    ]


def test_the_browser_is_configured_like_a_source() -> None:
    cfg = parse_search({"browser": {"mcp": "npx @playwright/mcp --headless --isolated"}})
    assert cfg.browser is not None and cfg.browser.command == [
        "npx",
        "@playwright/mcp",
        "--headless",
        "--isolated",
    ]
    assert parse_search({}).browser is None
    with pytest.raises(ConfigError, match="search.browser needs `mcp`"):
        parse_search({"browser": {"command": "x"}})


# ── the lookup agent ────────────────────────────────────────────────────────

SERIES_PAGE = """<html><head><title>Payrolls (PAYEMS)</title></head><body>
<p>All employees, total nonfarm. Latest: Nov 2026: 159,209.</p>
<a href="/data/PAYEMS.csv">Download CSV</a> <a href="/about">About</a></body></html>"""
CSV = "observation_date,PAYEMS\n2026-09-01,159071\n2026-10-01,159215\n2026-11-01,159209\n"


def _pages() -> FakeFetch:
    return FakeFetch(
        {
            "https://n1.example": {"status": 200, "content_type": "text/html", "body": SERIES_PAGE},
            "https://n1.example/data/PAYEMS.csv": {
                "status": 200,
                "content_type": "text/csv",
                "body": CSV,
            },
        }
    )


def _research(agent_llm, answer, fetch, **kw):
    source = FakeSource("news", {"payrolls data": [{"url": "https://n1.example", "title":
             "Payrolls (PAYEMS)", "snippet": "monthly series"}]})  # fmt: skip
    cfg = SearchConfig()
    return HarnessResponder(
        answer,
        search=WebSearch(cfg, [source]),
        config=cfg,
        search_llm=agent_llm,
        fetcher=fetch,
        **kw,
    )


@needs_harness
def test_data_questions_follow_links_to_the_numbers(store) -> None:  # noqa: F811
    agent = ReactLLM(
        act("search", query="payrolls data", source="news"),
        act("read_page", url="https://n1.example"),
        act("read_page", url="https://n1.example/data/PAYEMS.csv"),
        finish("Payrolls were 159,209K in Nov 2026, down 6K from Oct [2]."),
    )
    answer = StreamingLLM(reply("Down 6K in November [2].", {"followups": []}))
    fetch = _pages()
    events = collect(
        Conversation(store, _research(agent, answer, fetch)),
        run_input(message="Chart the monthly payrolls from FRED"),
    )
    assert fetch.urls == ["https://n1.example", "https://n1.example/data/PAYEMS.csv"]
    statuses = [d["value"] for d in deltas(events) if d["path"].endswith("/status")]
    assert statuses == [
        "Searching news for “payrolls data”…",
        "Reading n1.example…",  # the page, then its CSV: one status for the same host
    ]
    seen = agent.seen(2)  # what the agent saw before its third step: the page and its links
    assert "Download CSV  https://n1.example/data/PAYEMS.csv" in seen
    assert "(a table: header and newest rows)" in agent.seen(3)

    given = json.loads(answer.calls[0]["messages"][0]["content"])
    assert given["LOOKUP_NOTES"].startswith("Payrolls were 159,209K")
    data = given["SOURCES"][1]
    assert data["title"] == "PAYEMS.csv (data) · n1.example"
    assert data["content"].endswith("2026-11-01,159209")
    turn = store.get("t1")["turns"][0]  # pages it chose to open are listed
    assert [s["url"] for s in turn["sources"]] == [
        "https://n1.example",
        "https://n1.example/data/PAYEMS.csv",
    ]
    assert turn["searches"] == ["payrolls data"]


@needs_harness
def test_it_only_opens_links_it_was_shown(store) -> None:  # noqa: F811
    agent = ReactLLM(
        act("read_page", url="https://n1.example/data/PAYEMS.csv"),  # not seen yet: refused
        act("read_page", url="http://127.0.0.1:8765/api/threads"),  # never
        finish("Couldn't get it."),
    )
    fetch = _pages()
    collect(
        Conversation(store, _research(agent, StreamingLLM(), fetch)),
        run_input(message="Get the payroll series"),
    )
    assert fetch.urls == []
    assert "not opened: only links from search results" in agent.seen(1)
    assert "not opened: only links from search results" in agent.seen(2)


class FakeBrowser:
    def __init__(self) -> None:
        self.urls: list[str] = []

    async def read(self, url, focus=""):
        self.urls.append(url)
        return snapshot_page(SNAPSHOT, url)

    async def close(self) -> None:
        pass


@needs_harness
def test_a_page_built_by_javascript_is_read_in_the_browser(store) -> None:  # noqa: F811
    shell = "<html><head><title>App</title></head><body><div id=root></div></body></html>"
    fetch = FakeFetch(
        {"https://n1.example": {"status": 200, "content_type": "text/html", "body": shell}}
    )
    browser = FakeBrowser()
    agent = ReactLLM(
        act("search", query="payrolls data", source="news"),
        act("read_page", url="https://n1.example"),
        finish("The dashboard says Nov 2026: 159,209 [1]."),
    )
    answer = StreamingLLM(reply("159,209 [1].", {"followups": []}))
    collect(
        Conversation(store, _research(agent, answer, fetch, browser=browser)),
        run_input(message="Latest payrolls from the dashboard"),
    )
    assert fetch.urls == ["https://n1.example"] and browser.urls == ["https://n1.example"]
    assert "Nov 2026: 159,209" in agent.seen(2)
    assert "Export CSV  https://app.example/export.csv" in agent.seen(2)


def test_read_page_cuts_a_long_page_around_what_the_agent_and_the_question_ask_for() -> None:
    from interactloop.llm.lookup_agent import ReadPageTool, Trail
    from interactloop.llm.search_agent import _focus

    class Reader:
        focus = None

        async def read(self, url, focus=""):
            Reader.focus = focus
            return {"url": url, "title": "Qwen4", "snippet": "text"}

    q = _focus({"QUESTION": "go read the page", "DEEPER": {"item": "Layer input", "question": "q"}})
    assert q == "go read the page Layer input q"
    trail = Trail(sources=[], seen={"https://hf.example/qwen4"}, question=q)
    tool = ReadPageTool(Reader(), trail)
    asyncio.run(tool.execute(url="https://hf.example/qwen4", look_for="architecture diagram"))
    assert Reader.focus == "architecture diagram go read the page Layer input q"


def test_pages_cited_anywhere_in_the_conversation_can_be_opened_again() -> None:
    from interactloop.conversation import _pages_seen

    card = {"n": 1, "url": "https://hf.example/Qwen/Qwen4", "title": "Qwen4 card"}
    gguf = {"n": 1, "url": "https://hf.example/gguf", "title": "GGUF"}
    state = {
        "turns": [
            {"ask": "explain qwen4", "sources": [card]},
            {
                "ask": "draw it",
                "view": {"items": [{"label": "x", "more": [{"sources": [gguf, card]}]}]},
            },
            {"ask": "!ls", "sources": [{"n": 1, "url": "", "title": "$ ls"}]},
        ]
    }
    # newest last, each once, only web links
    assert _pages_seen(state) == [
        {"title": "GGUF", "url": "https://hf.example/gguf"},
        {"title": "Qwen4 card", "url": "https://hf.example/Qwen/Qwen4"},
    ]
    assert _pages_seen({"turns": []}) == []


@needs_harness
def test_a_page_an_earlier_answer_used_can_be_opened_again_without_searching(store) -> None:  # noqa: F811
    agent = ReactLLM(
        act("search", query="payrolls data", source="news"),
        act("read_page", url="https://n1.example"),
        finish("Found the series page [1]."),
        # next turn: "go read that page again" opens it straight from EARLIER
        act("read_page", url="https://n1.example", look_for="latest value"),
        finish("Latest is 159,209 [1]."),
    )
    answer = StreamingLLM(reply("Here [1].", {}), reply("159,209 [1].", {}))
    fetch = _pages()
    convo = Conversation(store, _research(agent, answer, fetch))
    collect(convo, run_input(message="Find the payrolls series"))
    collect(convo, run_input(message="go read that FRED page again, what's the latest?"))
    assert fetch.urls == ["https://n1.example", "https://n1.example"]
    brief = json.loads(agent.calls[3][-1]["content"])
    assert brief["EARLIER"] == [{"title": "Payrolls (PAYEMS)", "url": "https://n1.example"}]
    given = json.loads(answer.calls[1]["messages"][0]["content"])
    assert "PAGES_SEEN" not in given and "EARLIER" not in given


def test_a_figure_shows_as_its_caption_and_icons_are_left_out() -> None:
    page = (
        "<html><body><p>Architecture</p>"
        '<img src="/a.png" alt="Qwen4-35B-A3B architecture showing sparse attention and experts">'
        '<img src="/logo.png" alt="logo"><img src="/x.jpg" alt="df6207c0a57faf07">'
        '<img src="/y.png"><img src="/m.png" alt="Pedro Cuenca&#39;s avatar"></body></html>'
    )
    _, text = html_to_text(page)
    assert text == (
        "Architecture\n[image: Qwen4-35B-A3B architecture showing sparse attention and experts]"
    )
    snap = '```yaml\n- img "Diagram of the decoder block and its experts"\n- img "icon"\n```'
    assert snapshot_page(snap, "https://x.example")["snippet"] == (
        "[image: Diagram of the decoder block and its experts]"
    )

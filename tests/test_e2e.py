"""The real page in headless Chrome against a scripted LLM: every interaction, end to end.

Skipped unless Playwright and Chrome are available (pip install playwright).
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from functools import partial

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

import uvicorn

from interactloop.app.server import create_app
from interactloop.conversation import Conversation, ThreadStore
from interactloop.llm import HarnessResponder
from interactloop.llm.prompts import VIEW_MARKER

STEPS = {
    "type": "steps",
    "title": "How a vaccine works",
    "items": [
        {
            "label": "Antigen shown",
            "detail": "A harmless piece is shown.",
            "code": "x = 1\nprint(x)",
            "lang": "python",
        },
        {"label": "Memory forms", "detail": "B and T cells remember it."},
    ],
}
CHART = {
    "type": "chart",
    "kind": "line",
    "x_label": "Year",
    "y_label": "°C",
    "series": [{"name": "Anomaly", "points": [[1900, -0.1], [1950, 0.0], [2000, 0.4]]}],
    "notes": [{"x": 2000, "label": "Recent", "detail": "Warmest years."}],
}
WHATIF = {
    "type": "whatif",
    "params": [{"name": "rate", "label": "Rate", "min": 0, "max": 10, "value": 5, "unit": "%"}],
    "formula": "100 * (1 + rate/100)",
    "output": {"label": "Balance", "unit": "$"},
}
HANDSHAKE = {
    "type": "diagram",
    "kind": "sequence",
    "title": "TCP handshake",
    "nodes": [
        {"id": "client", "label": "Client", "detail": "Opens."},
        {"id": "server", "label": "Server", "detail": "Listens."},
    ],
    "edges": [
        {"from": "client", "to": "server", "label": "SYN", "detail": "Here is my number x."},
        {"from": "server", "to": "client", "label": "SYN-ACK", "detail": "Got x; mine is y."},
        {"from": "client", "to": "server", "label": "ACK", "detail": "Got y."},
    ],
}
FLOW = {
    "type": "diagram",
    "kind": "flow",
    "nodes": [
        {"id": "start", "label": "Request", "detail": "Comes in."},
        {"id": "end", "label": 'Cache "hot" [L1]', "detail": "Checked first: \\(O(1)\\)."},
    ],
    "edges": [{"from": "start", "to": "end", "label": "look up"}],
}
PIPELINE = {
    **FLOW,
    "walk": [
        {"at": "start", "note": "A request arrives."},
        {"at": "end", "note": "The cache answers."},
    ],
}


def _n(label, children=None):
    return {
        "label": label,
        "detail": f"About {label}.",
        **({"children": children} if children else {}),
    }


MAP = {
    "type": "tree",
    "root": "Transformer",
    "items": [
        _n("Attention", [_n("Q, K, V"), _n("Multi-head")]),
        _n("Feed-forward", [_n("Mixture of experts")]),
        _n("Embeddings", [_n("Tokens"), _n("Position (RoPE)")]),
        _n("Normalization"),
    ],
}
SCATTER = {
    "type": "scatter",
    "x_label": "Parameters",
    "y_label": "Score",
    "x_log": True,
    "trend": True,
    "points": [
        {**_n("Tiny"), "x": 1e9, "y": 48},
        {**_n("Small"), "x": 8e9, "y": 61},
        {**_n("Mid"), "x": 7e10, "y": 72},
        {**_n("Large"), "x": 4e11, "y": 84},
    ],
}
SHARE = {
    "type": "share",
    "unit": "$B",
    "bars": [
        {
            "label": "FY2025",
            "total": "$6.8T",
            "parts": [
                {**_n("Social Security"), "value": 1460},
                {**_n("Medicare"), "value": 980},
                {**_n("Defense"), "value": 900},
                {**_n("Interest"), "value": 880},
                {**_n("Other"), "value": 2580},
            ],
        }
    ],
}
NEWS = {
    "type": "roundup",
    "sections": [
        {
            "title": "India",
            "items": [
                {
                    "label": "Parliament's winter session opens with a protest over tribal rights",
                    "detail": "It may delay three GST bills [1].",
                    "when": "21 Dec",
                },
                {"label": "SpiceJet cancels every flight to 31 December", "detail": "No pay."},
            ],
        },
        {"title": "US", "items": [{"label": "Senate blocks defense bill", "detail": "56-42."}]},
    ],
}
CARDS = {"type": "cards", "items": [{"label": "B cells", "detail": "Make antibodies."}]}


class FakeLLM:
    """Answers by what the payload asks for; streams slowly enough to see the caret.
    Reports server-tool events like agent-harness >= 0.15, and searches for "news"."""

    SERVER_TOOL_EVENTS = True

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    async def stream_complete(self, system, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        self.payloads.append(payload)
        q = str(payload.get("QUESTION", "")).lower()
        emit = kwargs.get("on_event")
        if "news" in q and emit:
            emit({"type": "tool_use", "name": "web_search", "input": {"query": "india news today"}})
            await asyncio.sleep(0.6)  # the search runs: the page says what it's looking up
            emit({"type": "citation", "url": "https://www.example.com/a", "title": "Bill passes"})
            emit({"type": "citation", "url": "https://news.example.org/b", "title": "Vote count"})
            text = f"The bill passed both houses.\n{VIEW_MARKER}\n{{}}"
            for i in range(0, len(text), 12):
                await asyncio.sleep(0.005)
                yield text[i : i + 12]
            return
        if "SOURCES" in payload:  # a page the person linked was read
            text = f"The bank held rates at 5% [1], and nothing else [7].\n{VIEW_MARKER}\n{{}}"
            if "headlines" in q:
                text = f"A tense day.\n{VIEW_MARKER}\n{json.dumps({'view': NEWS})}"
            for i in range(0, len(text), 12):
                await asyncio.sleep(0.005)
                yield text[i : i + 12]
            return
        if "DEEPER" in payload:
            asked = payload["DEEPER"].get("question")
            say = f"About {payload['DEEPER']['item']}: " + (asked or "one level deeper") + "."
            view, follow = CARDS, ["Nested follow-up?"]
        elif "using x" in q:  # a correction: text only, plus a fix to the earlier code
            fix = {"code": "x = 1\nx += 1\nprint(x)", "lang": "python"}
            fix["fixes"] = "/turns/0/view/items/0"
            text = f"Right, **`x` never** changed.\n\nNow it *does*.\n- `x` is 1\n- so is **y**\n{VIEW_MARKER}\n{json.dumps(fix)}"
            for i in range(0, len(text), 12):
                await asyncio.sleep(0.005)
                yield text[i : i + 12]
            return
        elif "handshake" in q:
            say = "Three messages: scores scale as \\(\\sqrt{d_k}\\), so divide.\n\n\\[ x^2 \\]"
            view, follow = HANDSHAKE, []
        elif "pipeline" in q:
            say, view, follow = "It runs in two steps.", PIPELINE, []
        elif "cache" in q:
            say, view, follow = "Requests hit the cache first.", FLOW, []
        elif "temperature" in q:
            say, view, follow = "It warmed about a degree.", CHART, []
        elif "transformer" in q:
            say, view, follow = "A stack of blocks.", MAP, []
        elif "bigger models" in q:
            say, view, follow = "Mostly, yes.", SCATTER, []
        elif "budget" in q:
            say, view, follow = "Mostly benefits.", SHARE, []
        elif "invest" in q:
            say, view, follow = "Drag the rate.", WHATIF, []
        else:
            say, view, follow = "A vaccine trains memory cells.", STEPS, ["Top follow-up?"]
        text = f"{say}\n{VIEW_MARKER}\n{json.dumps({'view': view, 'followups': follow})}"
        pause = 0.05 if "slowly" in q else 0.005  # slow enough that Stop lands mid-answer anywhere
        for i in range(0, len(text), 12):
            await asyncio.sleep(pause)
            yield text[i : i + 12]


class FakeFetch:
    """Stands in for HTTP: one readable page, slowly enough to see "Reading …"."""

    async def execute(self, url, timeout_seconds=None):
        await asyncio.sleep(0.4)
        body = "<html><head><title>Rates held</title></head><body><p>Held at 5%.</p></body></html>"
        return {"status": 200, "content_type": "text/html", "body": body, "url": url}


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    store = ThreadStore(tmp_path_factory.mktemp("e2e") / "e2e.db")
    llm = FakeLLM()
    responder = HarnessResponder(llm, fetcher=FakeFetch())
    yield from _serve(Conversation(store, responder), llm)
    store.close()


def _serve(convo, llm):
    app = create_app(convo, "fake:model")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/", llm
    srv.should_exit = True
    t.join(5)


@pytest.fixture
def page(server):
    yield from _browse(server[0])


def _browse(url):
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chrome not available: {exc}")
        pg = browser.new_page(viewport={"width": 1100, "height": 1000})
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
        pg.goto(url)
        pg.evaluate("localStorage.clear()")
        pg.reload()
        yield pg
        browser.close()
        assert errors == []


def done(page) -> None:
    page.wait_for_function(
        "() => !document.querySelector('.caret') && !document.getElementById('input').disabled",
        timeout=15000,
    )


def ask(page, text: str) -> None:
    turns = page.locator(".turn-wrap").count()
    page.fill("#input", text)
    page.keyboard.press("Enter")
    # The new turn, not the caret: a fast answer can stream and finish before the caret
    # is ever seen.
    page.wait_for_function(f"() => document.querySelectorAll('.turn-wrap').length > {turns}")
    done(page)


def item(page, path: str):
    return page.locator(f'.item[data-path="{path}"]')


def test_full_interaction_loop(page, server) -> None:
    _, llm = server
    page.wait_for_selector(".hello")
    ask(page, "How do vaccines work?")
    assert page.locator(".say").first.inner_text() == "A vaccine trains memory cells."
    assert page.locator(".view-title").first.inner_text().lower() == "how a vaccine works"

    # Open an item: detail + code; collapse; reopen.
    first = item(page, "/turns/0/view/items/0")
    first.locator("> .head").click()
    assert "harmless piece" in first.inner_text()
    assert first.locator(".code pre").inner_text() == "x = 1\nprint(x)"
    first.locator("> .head").click()
    assert first.get_attribute("class") == "item"
    first.locator("> .head").click()

    # Go deeper with an empty box, then a typed question; both nest under the item.
    # Wait for each new entry, not the caret: a fast answer can stream and finish before
    # the caret is ever seen.
    more = first.locator("> .body > .more > .more-entry")
    first.locator("> .body > .itemask button").click()
    more.nth(0).wait_for()
    done(page)
    box = first.locator("> .body > .itemask input")
    box.fill("Why this one?")
    box.press("Enter")
    more.nth(1).wait_for()
    done(page)
    assert more.count() == 2
    assert more.nth(1).locator("> .ask").inner_text() == "Why this one?"
    assert llm.payloads[-1]["DEEPER"]["question"] == "Why this one?"
    assert llm.payloads[-1]["OPENED"] == ["Antigen shown"]

    # The nested follow-up chip asks about the same item, not a new turn.
    more.nth(1).locator(".followups .chipbtn").click()
    page.wait_for_selector(".caret")
    done(page)
    assert more.count() == 3 and page.locator(".turn-wrap").count() == 1

    # Collapse still works after answers exist, and shows the "asked" dot.
    first.locator("> .head").click()
    assert first.locator("> .head .dot").count() == 1

    # Select words → explain → a new turn about them.
    page.evaluate(
        """() => { const p = document.querySelector('.say'); const t = p.firstChild;
        const r = document.createRange(); r.setStart(t, 2); r.setEnd(t, 9);
        getSelection().removeAllRanges(); getSelection().addRange(r); }"""
    )
    page.click("#explain")
    page.wait_for_selector(".caret")
    done(page)
    assert page.locator(".turn-wrap").nth(1).locator("> .ask").inner_text() == (
        "What does “vaccine” mean here?"
    )

    # Chart (with a tappable note) and what-if sliders.
    ask(page, "How has temperature changed?")
    page.locator(".note").first.click()
    assert item(page, "/turns/2/view/notes/0").get_attribute("class") == "item open"
    page.locator(".linkbtn").last.click()
    assert page.locator("table.data td").first.inner_text() == "1900"
    ask(page, "What if I invest more?")
    assert page.locator(".out .big").last.inner_text() == "$105"
    slider = page.locator("input[type=range]").last
    slider.fill("10")
    assert page.locator(".out .big").last.inner_text() == "$110"

    # A correction is just text (paragraphs kept) and the fixed code, changed line marked.
    ask(page, "It isn't using x?")
    fix = page.locator(".turn-wrap").last
    assert fix.locator(".view").count() == 0
    assert fix.locator(".say .para").all_inner_texts() == [
        "Right, x never changed.",
        "Now it does.",
    ]
    say = page.locator(".turn-wrap").last.locator(".say")
    assert say.locator("strong").all_inner_texts() == ["x never", "y"]
    assert say.locator("ul > li").all_inner_texts() == ["x is 1", "so is y"]
    assert say.locator("strong code").count() == 1 and say.locator("em").inner_text() == "does"
    assert fix.locator(".fixnote").inner_text() == "Fixed “Antigen shown” · 1 line changed"
    assert fix.locator(".line.changed").all_inner_texts() == ["x += 1"]

    # Reload: the thread comes back, explored items open.
    page.reload()
    page.wait_for_selector(".turn-wrap")
    assert page.locator(".turn-wrap").count() == 5
    assert item(page, "/turns/0/view/items/0").get_attribute("class") == "item open"


def test_stop_drops_the_half_written_answer(page) -> None:
    page.fill("#input", "Slowly: how do vaccines work?")
    page.keyboard.press("Enter")
    page.wait_for_selector(".caret")
    page.click(".send.stop")
    page.wait_for_function("() => !document.querySelector('.caret')", timeout=5000)
    page.wait_for_function("() => !document.getElementById('input').disabled", timeout=5000)
    assert page.locator(".turn-wrap").count() == 0
    page.wait_for_timeout(2500)  # past when the answer would have finished: nothing saved
    page.reload()
    page.wait_for_selector(".hello")
    assert page.locator(".turn-wrap").count() == 0


def test_conversations_sidebar_fold_rename_delete_undo(page) -> None:
    page.click(".sidebar .newbtn")
    page.wait_for_selector(".hello")
    ask(page, "How do vaccines work?")
    side = page.locator(".sidebar li.on")
    page.wait_for_function(
        "() => document.querySelector('.sidebar li.on .open')?.textContent === 'How do vaccines work?'"
    )

    # Fold an answer down to one line, then back.
    turn = page.locator(".turn-wrap").first
    turn.hover()
    turn.locator("> .fold").click()
    assert turn.locator(".view").count() == 0
    assert turn.locator("> .folded-say").inner_text() == "A vaccine trains memory cells."
    turn.locator("> .folded-say").click()
    assert turn.locator(".view").count() == 1

    # Rename: Escape cancels, Enter saves, and the name survives a reload and a new turn.
    side.locator("button[title=Rename]").click()
    page.keyboard.type("Nope")
    page.keyboard.press("Escape")
    assert side.locator(".open").inner_text() == "How do vaccines work?"
    side.locator("button[title=Rename]").click()
    page.keyboard.type("Vaccines")
    page.keyboard.press("Enter")
    page.wait_for_function(
        "() => document.querySelector('.sidebar li.on .open')?.textContent === 'Vaccines'"
    )
    ask(page, "What if I invest more?")
    page.reload()
    page.wait_for_selector(".turn-wrap")
    assert page.locator(".sidebar li.on .open").inner_text() == "Vaccines"

    # Delete the open conversation: it goes, a fresh one opens; Undo brings it back.
    count = page.locator(".sidebar li").count()
    page.locator(".sidebar li.on button[title=Delete]").click()
    page.wait_for_selector(".toast")
    assert "Vaccines" in page.locator(".toast").inner_text()
    page.wait_for_selector(".hello")
    assert page.locator(".sidebar li").count() == count - 1
    page.click(".toast button")
    page.wait_for_selector(".turn-wrap")
    assert page.locator(".turn-wrap").count() == 2
    assert page.locator(".sidebar li.on .open").inner_text() == "Vaccines"
    assert page.locator(".toast").count() == 0


@pytest.fixture
def long_list(tmp_path):
    store = ThreadStore(tmp_path / "many.db")
    for i in range(170):
        store.put(f"old{i}", {"turns": [{"ask": f"Chat {i}"}], "opened": []}, now=1000.0 + i)
    yield from _serve(Conversation(store, HarnessResponder(FakeLLM())), None)
    store.close()


def test_older_conversations_load_on_scroll_and_search_finds_them_all(long_list) -> None:
    def rows(n: int) -> None:
        count = "document.querySelectorAll('.sidebar li .open').length"
        page.wait_for_function(f"{count} === {n}", timeout=5000)

    def to_end() -> None:
        page.evaluate("document.querySelector('.sidebar ul').scrollTo(0, 1e6)")

    for page in _browse(long_list[0]):
        rows(50)  # loaded as they're scrolled to, not all at once
        search = page.locator(".sidebar .search")
        search.fill("chat 0")  # the oldest: not loaded
        rows(1)
        page.locator(".sidebar button[title=Delete]").click()  # and can be deleted from there
        rows(0)
        page.locator(".toast button").click()
        rows(1)
        search.fill("chat")  # more matches than a page
        rows(50)
        to_end()
        rows(100)
        search.fill("")
        rows(50)
        page.locator(".sidebar button[title=Delete]").first.click()
        page.locator(".toast").wait_for()
        rows(50)  # the next one took its place
        for n in (100, 150, 169):
            to_end()
            rows(n)
        page.locator(".list-end").wait_for(state="detached")


def test_diagrams_are_tappable_and_math_renders(page) -> None:
    page.click(".sidebar .newbtn")
    ask(page, "How does the TCP handshake work?")
    page.wait_for_selector(".diagram .drawing svg")
    # Math: inline and display, as native MathML (no $ involved).
    assert page.locator(".say .math math").count() == 2
    assert page.locator(".say .math.display").count() == 1

    # Tapping a message in the drawing opens that message's item, and marks it.
    page.locator(".diagram .messageText").nth(1).click()
    edge = item(page, "/turns/0/view/edges/1")
    assert edge.get_attribute("class") == "item open"
    assert "mine is y" in edge.inner_text()
    assert page.locator(".diagram .messageText.picked").count() == 1
    edge.locator("> .head").click()  # and closes again
    assert page.locator(".diagram .messageText.picked").count() == 0

    # Ask about a message: it nests under that message, like any item.
    page.locator(".diagram .messageText").first.click()
    box = item(page, "/turns/0/view/edges/0").locator("> .body > .itemask input")
    box.fill("Why random?")
    box.press("Enter")
    page.wait_for_selector(".caret")
    done(page)
    assert item(page, "/turns/0/view/edges/0").locator(".more-entry").count() == 1

    # A flowchart whose node is literally called "end" and whose label has quotes/brackets.
    ask(page, "How does a cache work?")
    page.locator(".turn-wrap").nth(1).locator(".diagram .drawing svg").wait_for()
    assert 'Cache "hot" [L1]' in page.locator(".turn-wrap").nth(1).locator(".drawing").inner_text()
    page.locator(".turn-wrap").nth(1).locator(".drawing g.node").nth(1).click()
    node = item(page, "/turns/1/view/nodes/1")
    assert node.get_attribute("class") == "item open"
    assert node.locator(".detail .math math").count() == 1
    assert page.locator(".diagram .muted").count() == 0  # no drawing fell back to the list


def test_a_stepped_walk_never_pulls_the_page_back_to_it(page) -> None:
    page.click(".sidebar .newbtn")
    ask(page, "How does the pipeline run?")
    page.wait_for_selector(".diagram .drawing svg")
    page.click(".walk [aria-label='Next step']")
    page.wait_for_selector(".diagram .lit")
    for _ in range(3):  # enough below the diagram that it's off screen
        ask(page, "How does a cache work?")
    bottom = page.evaluate("""() => {
        const m = document.querySelector('main');
        m.scrollTop = m.scrollHeight;
        window.lowest = m.scrollTop;
        m.addEventListener('scroll', () => { window.lowest = Math.min(window.lowest, m.scrollTop); });
        return m.scrollTop;
    }""")
    assert bottom > 0
    ask(page, "How does a cache work?")  # every update re-renders the diagram above
    page.wait_for_timeout(800)  # a smooth scroll back up would have started by now
    assert page.evaluate("window.lowest") >= bottom - 2  # never moved up
    assert 0 <= page.locator(".turn-wrap").last.locator(".say").bounding_box()["y"] < 1000


def test_web_search_status_and_sources(page) -> None:
    page.click(".sidebar .newbtn")
    assert page.locator("#webToggle").get_attribute("aria-pressed") == "true"
    page.fill("#input", "What's the news in India today?")
    page.keyboard.press("Enter")
    status = page.locator(".searching")
    status.wait_for()
    assert status.inner_text() == "Searching the web for “india news today”…"
    done(page)
    assert page.locator(".searching").count() == 0
    chip = page.locator("#usage")
    page.wait_for_function("document.querySelector('#usage').textContent.endsWith('1 search')")
    assert "Searches: built-in 1" in chip.get_attribute("title")
    links = page.locator(".sources a")
    assert links.count() == 2
    assert links.first.get_attribute("href") == "https://www.example.com/a"
    assert links.first.get_attribute("rel") == "noopener noreferrer"
    assert links.first.locator(".host").inner_text() == "example.com"
    page.reload()
    page.locator(".sources a").first.wait_for()  # sources are saved with the answer


def test_a_pasted_link_is_read_and_cited(page) -> None:
    page.click(".sidebar .newbtn")
    page.fill("#input", "What does https://bank.example/rates say?")
    page.keyboard.press("Enter")
    status = page.locator(".searching")
    status.wait_for()
    assert status.inner_text() == "Reading bank.example…"
    done(page)
    say = page.locator(".turn-wrap").last.locator(".say")
    assert say.inner_text() == "The bank held rates at 5% 1, and nothing else."  # [7] doesn't exist
    cite = say.locator("a.cite")
    assert cite.count() == 1 and cite.get_attribute("href") == "https://bank.example/rates"
    assert cite.get_attribute("title") == "Rates held"
    source = page.locator(".sources a")
    assert source.count() == 1 and source.locator(".n").inner_text() == "1"


def test_news_is_headlines_that_open_in_place(page) -> None:
    page.click(".sidebar .newbtn")
    ask(page, "The headlines in https://bank.example/rates please")
    lead = item(page, "/turns/0/view/sections/0/items/0")
    second = item(page, "/turns/0/view/sections/0/items/1")
    # Closed, it already says what happened, where it was reported and when.
    assert lead.locator(".lbl").inner_text().endswith("over tribal rights")
    assert lead.locator(".byline").inner_text() == "bank.example · 21 Dec"
    assert second.locator(".byline").count() == 0  # cites nothing: no source is claimed
    assert page.locator(".roundup-title").all_inner_texts() == ["India", "US"]
    lead.locator("> .head").click()
    assert "delay three GST bills" in lead.locator(".detail").inner_text()
    lead.locator("> .body > .itemask input").fill("Which bills?")
    lead.locator("> .body > .itemask button").click()
    lead.locator(".more-entry").wait_for()
    done(page)
    assert page.locator(".turn-wrap").count() == 1  # answered under the story


def _fulfill(body, route) -> None:
    route.fulfill(json=body)


def test_a_roundup_names_file_sources_and_its_first_name_still_draws(page) -> None:
    """The view's first name, "stories", is in saved conversations."""
    page.click(".sidebar .newbtn")
    ask(page, "How do vaccines work?")
    source = {"n": 1, "url": "/api/file?path=src/a.py#L3", "title": "src/a.py:3-9"}
    for kind in ("roundup", "stories"):
        view = {"type": kind, "sections": NEWS["sections"]}
        saved = {"id": "x", "ask": "q", "say": "s", "view": view, "sources": [source]}
        page.route("**/api/threads/*", partial(_fulfill, {"turns": [saved], "opened": []}))
        page.reload()  # the conversation, as if it had been saved with this view
        page.locator(".roundup").wait_for()
        assert page.locator(".byline").first.inner_text() == "src/a.py:3-9 · 21 Dec"
        page.unroute("**/api/threads/*")


def test_web_off_for_a_conversation_searches_nothing(page, server) -> None:
    _, llm = server
    page.click(".sidebar .newbtn")
    toggle = page.locator("#webToggle")
    toggle.click()
    assert toggle.get_attribute("aria-pressed") == "false"
    before = len(llm.payloads)
    page.fill("#input", "Any news? https://bank.example/rates")
    page.keyboard.press("Enter")
    done(page)
    assert page.locator(".sources").count() == 0
    assert "SOURCES" not in llm.payloads[before]
    page.reload()  # remembered for this conversation
    assert page.locator("#webToggle").get_attribute("aria-pressed") == "false"
    page.click(".sidebar .newbtn")  # a new conversation starts with web on
    assert page.locator("#webToggle").get_attribute("aria-pressed") == "true"


# ── the local folder: reading files, and running commands with "!" ────────────


class FilesAgentLLM:
    """The files agent's model (agent-harness ReAct steps), by what the question asks."""

    def __init__(self) -> None:
        self.steps: dict[str, list[dict]] = {}

    async def complete(self, system, messages, **kwargs):
        task = json.loads(next(m for m in messages if m["role"] == "user")["content"])
        q = task["QUESTION"].lower()
        if not self.steps.get(q):  # a new question, or the same one asked again
            self.steps[q] = list(self._plan(q))
        return {"text": json.dumps(self.steps[q].pop(0))}

    @staticmethod
    def _plan(q: str):
        if "login" in q:
            yield {"thought": "", "action": "read_file", "args": {"path": "src/auth.py"}}
        yield {"thought": "", "action": "finish", "answer": "done", "confidence": 1}


class FilesAnswerLLM:
    async def stream_complete(self, system, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        sources = payload.get("SOURCES") or []
        say = f"From {sources[0]['title']} [1]." if sources else "Nothing was read."
        extra = (
            {"commands": ["git log -3 -- src/auth.py"]} if "login" in payload["QUESTION"] else {}
        )
        yield f"{say}\n{VIEW_MARKER}\n{json.dumps(extra)}"


@pytest.fixture(scope="module")
def files_server(tmp_path_factory):
    pytest.importorskip("harness", reason="the files agent runs on agent-harness")
    from interactloop.files import LocalFiles

    root = tmp_path_factory.mktemp("myproject")
    (root / "src").mkdir()
    (root / "src" / "auth.py").write_text("def login(user):\n    return check(user)\n")
    store = ThreadStore(tmp_path_factory.mktemp("e2e-files") / "e2e.db")
    responder = HarnessResponder(
        FilesAnswerLLM(), files=LocalFiles(root), search_llm=FilesAgentLLM()
    )
    yield from _serve(Conversation(store, responder), root)
    store.close()


@pytest.fixture
def files_page(files_server):
    yield from _browse(files_server[0])


def test_a_file_the_answer_read_is_cited_and_opens_at_its_lines(files_page, files_server) -> None:
    page, root = files_page, files_server[1]
    toggle = page.locator("#folderToggle")
    assert toggle.inner_text() == root.name and toggle.get_attribute("aria-pressed") == "true"
    assert f"! command runs it in {root.name}" in page.locator("#input").get_attribute(
        "placeholder"
    )
    page.fill("#input", "How does login work?")
    page.keyboard.press("Enter")
    say = page.locator(".turn-wrap").last.locator(".say")
    say.filter(has_text="From src/auth.py:1-2").wait_for()
    done(page)
    assert say.inner_text() == "From src/auth.py:1-2 1."
    source = page.locator(".sources a")
    assert source.locator(".host.file").inner_text() == "src/auth.py:1-2"
    with page.context.expect_page() as opened:
        source.click()
    viewer = opened.value
    viewer.wait_for_load_state()
    assert viewer.locator("#L1").inner_text().strip().endswith("def login(user):")


def test_a_suggested_command_goes_in_the_input_not_straight_to_running(files_page) -> None:
    page = files_page
    page.fill("#input", "How does login work?")
    page.keyboard.press("Enter")
    chip = page.locator(".commands .chipbtn.cmd")
    chip.wait_for()
    done(page)
    assert chip.inner_text() == "$ git log -3 -- src/auth.py"
    turns = page.locator(".turn-wrap").count()
    chip.click()
    box = page.locator("#input")
    page.wait_for_function("() => document.getElementById('input').value !== ''")
    assert box.input_value() == "! git log -3 -- src/auth.py"
    assert "command" in (box.get_attribute("class") or "")  # monospace: it's a command
    page.wait_for_timeout(200)
    assert page.locator(".turn-wrap").count() == turns  # nothing ran: Enter is yours


def test_bang_shows_the_output_then_explains_it(files_page) -> None:
    page = files_page
    page.fill("#input", "! printf 'one\\ntwo'")
    page.keyboard.press("Enter")
    term = page.locator(".turn-wrap").last.locator("figure.term")
    term.wait_for()
    assert term.locator("figcaption code").inner_text() == "$ printf 'one\\ntwo'"
    assert term.locator("pre").inner_text() == "one\ntwo"
    done(page)
    turn = page.locator(".turn-wrap").last
    assert "command" in (turn.locator(".ask").get_attribute("class") or "")
    say = turn.locator(".say")
    assert say.inner_text() == "From $ printf 'one\\ntwo' 1."
    cite = say.locator("a.cite")
    assert cite.get_attribute("href") == f"#{term.get_attribute('id')}"
    assert cite.get_attribute("target") is None  # jumps to the output, no new tab
    cite.click()
    assert page.evaluate("location.hash") == f"#{term.get_attribute('id')}"


def test_a_failing_command_shows_its_exit_code(files_page) -> None:
    page = files_page
    page.fill("#input", "! ls no-such-dir")
    page.keyboard.press("Enter")
    term = page.locator(".turn-wrap").last.locator("figure.term.failed")
    term.wait_for()
    assert term.locator(".exit").inner_text().startswith("exit ")
    done(page)


def test_folder_off_means_no_files_and_no_commands(files_page) -> None:
    page = files_page
    toggle = page.locator("#folderToggle")
    toggle.click()
    assert toggle.get_attribute("aria-pressed") == "false"
    assert "! command" not in page.locator("#input").get_attribute("placeholder")
    page.fill("#input", "How does login work?")
    page.keyboard.press("Enter")
    say = page.locator(".turn-wrap").last.locator(".say")
    say.filter(has_text="Nothing was read.").wait_for()  # answered at once: nothing looked at
    done(page)
    page.fill("#input", "! ls")
    page.keyboard.press("Enter")
    page.get_by_text("off for this conversation").wait_for()


# ── shapes: a tree as a map, scatter, share ──────────────────────────────────


def test_a_broad_tree_is_a_map_whose_nodes_open_in_place(page) -> None:
    ask(page, "How does a transformer work?")
    view = page.locator(".turn-wrap").last.locator(".view")
    nodes = view.locator(".mindmap .node")
    assert nodes.count() == 1 + 4 + 5  # the root, its items, their children
    assert view.locator(".rootnode text").text_content() == "Transformer"
    moe = view.locator('.mindmap .node[aria-label="Mixture of experts"]')
    moe.click()
    assert moe.get_attribute("aria-expanded") == "true"
    opened = view.locator(".mapopen .item.open")
    assert opened.locator(".detail").inner_text() == "About Mixture of experts."
    opened.get_by_role("button", name="Go deeper").click()
    opened.locator(".more .say").filter(has_text="About Mixture of experts").wait_for()
    done(page)
    path = opened.get_attribute("data-path")
    assert path.endswith("/view/items/1/children/0")
    view.get_by_role("button", name="List").click()  # the same tree as a list
    assert view.locator(".mindmap").count() == 0
    assert view.locator("ul.tree ul.tree > li > .item").count() == 5


def test_scatter_points_show_values_and_open_on_tap(page) -> None:
    ask(page, "Do bigger models score better?")
    view = page.locator(".turn-wrap").last.locator(".view")
    assert view.locator("circle.dot").count() == 4
    assert view.locator("line.trend").count() == 1
    assert "Parameters (log)" in view.locator("svg").text_content()
    box = view.locator("circle.dot").nth(2).bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    tip = view.locator(".tip")
    assert tip.locator("b").inner_text() == "Mid"
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    item = view.locator(".notes .item.open")
    assert item.locator(".lbl").inner_text() == "Mid"
    assert item.get_attribute("data-path").endswith("/view/points/2")
    view.get_by_role("button", name="Show as table").click()
    assert view.locator("table.data tbody tr").count() == 4


def test_share_segments_show_their_part_and_open_on_tap(page) -> None:
    ask(page, "Where does the federal budget go?")
    view = page.locator(".turn-wrap").last.locator(".view")
    segs = view.locator(".seg")
    assert segs.count() == 5
    assert segs.first.locator(".name").inner_text() == "Social Security"
    assert segs.first.locator(".pct").inner_text() == "21%"
    assert view.locator(".sharehead").inner_text().split() == ["FY2025", "$6.8T"]
    widths = [segs.nth(i).bounding_box()["width"] for i in range(5)]
    assert widths[4] > widths[0] > widths[3]  # sized by share
    segs.nth(1).click()
    item = view.locator(".notes .item.open")
    assert item.locator(".lbl").inner_text() == "Medicare"
    assert item.locator(".num").inner_text() == "14%"
    assert item.get_attribute("data-path").endswith("/view/bars/0/parts/1")


def test_the_map_shows_what_a_conversation_explored_and_jumps_there(page) -> None:
    ask(page, "How do vaccines work?")
    first = item(page, "/turns/0/view/items/0")
    first.locator("> .head").click()
    first.locator("> .body > .itemask button").click()  # go deeper, no question typed
    page.wait_for_selector(".caret")
    done(page)

    turn = page.locator(".turn-wrap").first  # fold it: the map still finds what's inside
    turn.hover()
    turn.locator("> .fold").click()
    assert turn.locator(".view").count() == 0

    page.get_by_role("button", name="Map").click()
    panel = page.locator("aside.explore")
    assert panel.locator("h2").inner_text() == "This conversation"
    assert panel.locator(".scopes").count() == 0  # no memory: no other conversations to map
    assert "1 question, 1 more about parts of the answers" in panel.inner_text()
    top = panel.locator(".qtree > li")
    assert top.locator("> .qnode .q").inner_text() == "How do vaccines work?"
    deeper = top.locator("> ol > li > .qnode")
    assert deeper.locator(".q").inner_text() == "Deeper into Antigen shown"

    deeper.click()  # unfolds the turn, opens the item, scrolls to the answer
    answer = page.locator('[data-path="/turns/0/view/items/0/more/0"]')
    answer.wait_for()
    page.wait_for_function(
        "() => document.querySelector('[data-path=\"/turns/0/view/items/0/more/0\"]')"
        "?.classList.contains('flash')"
    )
    page.keyboard.press("Escape")
    assert page.locator("aside.explore").count() == 0


class IdeaLLM:
    """Every answer explains compound interest; one that may build on it does."""

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    async def stream_complete(self, system, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        self.payloads.append(payload)
        items = [
            {"label": "Compound interest", "detail": "Interest earns interest."},
            {"label": "Time", "detail": "More years, more growth."},
        ]
        answer = {
            "view": {"type": "steps", "items": items},
            "concepts": [{"name": "compound interest", "summary": "interest on interest"}],
        }
        if payload.get("FAMILIAR"):
            answer["built_on"] = ["compound interest"]
        text = f"It grows on itself.\n{VIEW_MARKER}\n{json.dumps(answer)}"
        for i in range(0, len(text), 12):
            await asyncio.sleep(0.005)
            yield text[i : i + 12]


@pytest.fixture(scope="module")
def memory_server(tmp_path_factory):
    from interactloop.memory import Memory

    db = tmp_path_factory.mktemp("e2e-memory") / "e2e.db"
    store = ThreadStore(db)
    llm = IdeaLLM()
    convo = Conversation(store, HarnessResponder(llm), memory=Memory(db))
    yield from _serve(convo, llm)
    store.close()


def test_an_idea_shows_its_trail_across_conversations(memory_server) -> None:
    for pg in _browse(memory_server[0]):
        ask(pg, "What is compound interest?")
        first = item(pg, "/turns/0/view/items/0")
        first.locator("> .head").click()
        first.locator("> .body > .itemask button").click()  # go deeper, nothing typed
        pg.wait_for_selector(".caret")
        done(pg)
        pg.click(".sidebar .newbtn")
        pg.wait_for_selector(".hello")
        ask(pg, "How does compound interest affect loans?")
        chip = pg.locator(".builds-on .idea-chip")
        assert "compound interest" in chip.inner_text()

        # The map opens on this conversation's questions; "All ideas" spans them all,
        # one row each, with where and when it came up.
        pg.get_by_role("button", name="Map").click()
        panel = pg.locator("aside.explore")
        assert panel.locator("h2").inner_text() == "This conversation"
        assert panel.locator(".qtree > li > .qnode .q").all_inner_texts() == [
            "How does compound interest affect loans?"
        ]
        panel.get_by_role("button", name="All ideas").click()
        row = panel.locator(".ideas li").first
        row.wait_for()
        assert panel.locator(".ideas-head").all_inner_texts() == ["IDEAS"]  # no topics yet
        assert row.locator(".idea-name").inner_text() == "compound interest"
        assert row.locator(".meta").inner_text().startswith("4 places · 2 conversations · ")
        assert row.locator(".sum-text").inner_text() == "interest on interest"
        row.locator(".idea-row").click()  # its trail, and back to the ideas
        pg.wait_for_function(
            "() => document.querySelector('aside.explore h2')?.textContent === 'compound interest'"
        )
        panel.get_by_role("button", name="Back").click()
        row.wait_for()

        pg.keyboard.press("Escape")

        chip.hover()
        chip.get_by_role("button", name="Where “compound interest” came up over time").click()
        panel = pg.locator("aside.explore")
        assert panel.locator("h2").inner_text() == "compound interest"
        panel.locator(".trail li").nth(3).wait_for()
        assert "Interest on interest. Came up 4 times in 2 conversations" in panel.inner_text()
        steps = panel.locator(".trail li")  # newest first
        assert steps.nth(0).locator(".trail-thread").inner_text() == (
            "How does compound interest affect loans?"
        )
        got = [
            (
                steps.nth(i).locator(".q").inner_text(),
                steps.nth(i).locator(".meta").first.inner_text(),
            )
            for i in range(4)
        ]
        assert [q for q, _ in got] == [
            "How does compound interest affect loans?",
            "Deeper into Compound interest",
            "Compound interest",  # the item opened
            "What is compound interest?",
        ]
        assert [m.split(" · ")[0] for _, m in got] == [
            "explained",
            "went deeper",
            "opened",
            "explained",
        ]
        assert steps.nth(1).locator(".trail-thread").inner_text() == "What is compound interest?"

        steps.nth(3).locator(".qnode").click()  # opens the first conversation there
        pg.wait_for_function(
            "() => document.querySelector('.sidebar li.on .open')?.textContent"
            " === 'What is compound interest?'"
        )

        # A third conversation: the idea's row counts it.
        pg.keyboard.press("Escape")
        pg.click(".sidebar .newbtn")
        pg.wait_for_selector(".hello")
        ask(pg, "Why save early?")
        pg.get_by_role("button", name="Map").click()
        panel.get_by_role("button", name="All ideas").click()
        meta = panel.locator(".ideas li .meta").first
        pg.wait_for_function(
            "() => document.querySelector('aside.explore .ideas li .meta')?.textContent"
            ".startsWith('5 places · 3 conversations')"
        )
        assert meta.is_visible()

        # A search is a topic: every place a matching idea came up, across conversations.
        pg.fill(".sidebar .search", "interest")
        pg.get_by_role("button", name="See “interest” over time").click()
        panel = pg.locator("aside.explore")
        pg.wait_for_function(
            "() => document.querySelector('aside.explore h2')?.textContent === '“interest” over time'"
        )
        panel.locator(".trail li").nth(4).wait_for()
        assert "5 places in 3 conversations, 1 remembered idea." in panel.inner_text()
        first_step = panel.locator(".trail li").nth(4)  # the oldest, last
        assert first_step.locator("mark").first.inner_text().lower() == "compound interest"
        # The idea's summary is there too, marked as one, apart from what the answer said.
        assert first_step.locator(".step-sums .sum-tag").inner_text().lower() == "summary"
        assert first_step.locator(".step-sums .sum-text").inner_text() == "interest on interest"
        assert first_step.locator(".qnode .sum-text").count() == 0
        # It goes to what said it: the item inside the answer, opened and flashed.
        first_step.locator(".qnode").click()
        pg.wait_for_function(
            "() => { const el = document.querySelector('.item[data-path=\"/turns/0/view/items/0\"]');"
            " return el && el.classList.contains('open') && el.classList.contains('flash'); }"
        )
        assert panel.locator(".step-ideas").count() == 0  # one idea: not repeated on each step
        # Scrolled, nothing passes over the panel's title: the timeline's dots are
        # positioned, and the map's used to paint over it.
        pg.set_viewport_size({"width": 1100, "height": 420})
        assert panel.evaluate("el => el.scrollHeight > el.clientHeight + 100")
        for y in range(20, 200, 15):
            panel.evaluate(f"el => el.scrollTo(0, {y})")
            covered = panel.evaluate(
                """el => {
                    const head = el.querySelector('.explore-head');
                    const r = head.getBoundingClientRect();
                    const out = [];
                    for (let x = r.left + 2; x < r.right - 2; x += 6) {
                        const hit = document.elementFromPoint(x, r.top + r.height / 2);
                        if (!head.contains(hit)) out.push(hit && hit.className);
                    }
                    return out;
                }"""
            )
            assert covered == [], (y, covered)

        pg.fill(".sidebar .search", "")  # cleared: the ideas again
        pg.wait_for_function(
            "() => document.querySelector('aside.explore h2')?.textContent === 'What you\\'ve explored'"
        )


class RecallLLM:
    """Explains compound interest; asked what was said about it, cites the recalled place."""

    async def stream_complete(self, system, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        if payload.get("SOURCES"):
            say, answer = "On that day we went through interest on interest [1].", {}
        else:
            say = "It grows on itself."
            answer = {
                "concepts": [{"name": "compound interest", "summary": "interest on interest"}]
            }
        text = f"{say}\n{VIEW_MARKER}\n{json.dumps({'followups': [], **answer})}"
        for i in range(0, len(text), 12):
            await asyncio.sleep(0.005)
            yield text[i : i + 12]


@pytest.fixture(scope="module")
def recall_server(tmp_path_factory):
    from interactloop.memory import Memory

    db = tmp_path_factory.mktemp("e2e-recall") / "e2e.db"
    store = ThreadStore(db)
    responder = HarnessResponder(RecallLLM())  # recalled on this machine: no lookup model
    yield from _serve(Conversation(store, responder, memory=Memory(db)), None)
    store.close()


def test_a_recalled_conversation_opens_where_it_was_said(recall_server) -> None:
    for pg in _browse(recall_server[0]):
        hello = pg.locator(".hello .chipbtn.back")
        assert hello.count() == 0  # nothing earlier to look back at yet
        ask(pg, "What is compound interest?")
        pg.click(".sidebar .newbtn")
        pg.wait_for_selector(".hello")
        assert hello.inner_text() == "What did we talk about recently?"

        # The map's idea asks what was said about it, here; the answer looks back.
        pg.get_by_role("button", name="Map").click()
        pg.locator("aside.explore .idea-row").first.click()
        pg.get_by_role("button", name="Ask what we said about “compound interest”").click()
        done(pg)
        assert pg.locator(".turn-wrap .ask").first.inner_text() == (
            "What did we say about compound interest?"
        )
        source = pg.locator(".sources a.earlier")
        assert source.locator(".host").inner_text().startswith("What is compound interest? · ")
        pg.locator(".say a.cite").click()  # [1] in the text opens it, in the app
        pg.wait_for_function(
            "() => document.querySelector('.sidebar li.on .open')?.textContent"
            " === 'What is compound interest?'"
        )
        assert pg.locator(".turn-wrap").count() == 1

"""The real page in headless Chrome against a scripted LLM: every interaction, end to end.

Skipped unless Playwright and Chrome are available (pip install playwright).
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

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
CARDS = {"type": "cards", "items": [{"label": "B cells", "detail": "Make antibodies."}]}


class FakeLLM:
    """Answers by what the payload asks for; streams slowly enough to see the caret."""

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    async def stream_complete(self, system, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        self.payloads.append(payload)
        q = str(payload.get("QUESTION", "")).lower()
        if "deeper" in payload:
            asked = payload["DEEPER"].get("question")
            say = f"About {payload['DEEPER']['item']}: " + (asked or "one level deeper") + "."
            view, follow = CARDS, ["Nested follow-up?"]
        elif "using x" in q:  # a correction: text only, plus a fix to the earlier code
            fix = {"code": "x = 1\nx += 1\nprint(x)", "lang": "python"}
            fix["fixes"] = "/turns/0/view/items/0"
            text = f"Right, x never changed.\n\nNow it does.\n{VIEW_MARKER}\n{json.dumps(fix)}"
            for i in range(0, len(text), 12):
                await asyncio.sleep(0.005)
                yield text[i : i + 12]
            return
        elif "temperature" in q:
            say, view, follow = "It warmed about a degree.", CHART, []
        elif "invest" in q:
            say, view, follow = "Drag the rate.", WHATIF, []
        else:
            say, view, follow = "A vaccine trains memory cells.", STEPS, ["Top follow-up?"]
        text = f"{say}\n{VIEW_MARKER}\n{json.dumps({'view': view, 'followups': follow})}"
        for i in range(0, len(text), 12):
            await asyncio.sleep(0.005)
            yield text[i : i + 12]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    store = ThreadStore(tmp_path_factory.mktemp("e2e") / "e2e.db")
    llm = FakeLLM()
    app = create_app(Conversation(store, HarnessResponder(llm)), "fake:model")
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
    store.close()


@pytest.fixture
def page(server):
    url, _ = server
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
    page.fill("#input", text)
    page.keyboard.press("Enter")
    page.wait_for_selector(".caret")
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
    first.locator("> .body > .itemask button").click()
    page.wait_for_selector(".caret")
    done(page)
    box = first.locator("> .body > .itemask input")
    box.fill("Why this one?")
    box.press("Enter")
    page.wait_for_selector(".caret")
    done(page)
    more = first.locator("> .body > .more > .more-entry")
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
    assert fix.locator(".fixnote").inner_text() == "Fixed “Antigen shown” · 1 line changed"
    assert fix.locator(".line.changed").all_inner_texts() == ["x += 1\n"]

    # Reload: the thread comes back, explored items open.
    page.reload()
    page.wait_for_selector(".turn-wrap")
    assert page.locator(".turn-wrap").count() == 5
    assert item(page, "/turns/0/view/items/0").get_attribute("class") == "item open"


def test_stop_drops_the_half_written_answer(page) -> None:
    page.fill("#input", "How do vaccines work?")
    page.keyboard.press("Enter")
    page.wait_for_selector(".caret")
    page.click(".send.stop")
    page.wait_for_function("() => !document.querySelector('.caret')", timeout=5000)
    page.wait_for_function("() => !document.getElementById('input').disabled", timeout=5000)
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

"""The interaction loop end to end, with a scripted streaming LLM: AG-UI events,
streaming the line, expand-in-place, persistence, failures."""

from __future__ import annotations

import asyncio
import json

import pytest
from ag_ui.core import RunAgentInput, UserMessage
from fastapi.testclient import TestClient

from interactloop.app.server import create_app
from interactloop.conversation import Conversation, ThreadStore
from interactloop.llm import HarnessResponder
from interactloop.llm.prompts import VIEW_MARKER

STEPS = {
    "view": {
        "type": "steps",
        "items": [
            {"label": "Antigen shown", "detail": "The vaccine shows a harmless piece."},
            {"label": "Memory forms", "detail": "B and T cells remember it."},
        ],
    },
    "followups": ["How long does it last?"],
}
DEEPER = {
    "view": {
        "type": "cards",
        "items": [{"label": "B cells", "detail": "Make antibodies."}],
    },
    "followups": [],
}


def reply(say: str, answer: dict, marker: bool = True) -> str:
    return f"{say}\n{VIEW_MARKER}\n{json.dumps(answer)}" if marker else json.dumps(answer)


class StreamingLLM:
    """Streams each queued reply in small chunks; `complete` serves repair calls."""

    def __init__(self, *replies: str, chunk: int = 5) -> None:
        self.replies = list(replies)
        self.chunk = chunk
        self.calls: list[dict] = []
        self.last_usage = {"tokens_in": 10, "tokens_out": 5}

    async def stream_complete(self, system, messages, **kwargs):
        self.calls.append({"system": system, "messages": messages, "kwargs": kwargs})
        text = self.replies.pop(0)
        for i in range(0, len(text), self.chunk):
            yield text[i : i + self.chunk]

    async def complete(self, system, messages, **kwargs):
        self.calls.append({"system": system, "messages": messages, "kwargs": kwargs})
        return {"text": self.replies.pop(0)}


def run_input(thread="t1", message="How do vaccines work?", **props) -> RunAgentInput:
    return RunAgentInput(
        thread_id=thread,
        run_id=f"r{len(props)}{message[:3]}",
        state={},
        messages=[UserMessage(id="u1", role="user", content=message)],
        tools=[],
        context=[],
        forwarded_props=props,
    )


def collect(convo: Conversation, inp: RunAgentInput) -> list:
    async def go():
        return [e async for e in convo.run(inp)]

    return asyncio.run(go())


def types(events) -> list[str]:
    return [e.type.value for e in events]


def deltas(events) -> list[dict]:
    """JSON Patch ops as plain dicts, the way they go over the wire."""
    return [
        e.model_dump(mode="json", exclude_none=True)["delta"][0]
        for e in events
        if e.type.value == "STATE_DELTA"
    ]


@pytest.fixture
def store(tmp_path):
    s = ThreadStore(tmp_path / "t.db")
    yield s
    s.close()


def test_ask_streams_the_line_then_fills_the_view(store) -> None:
    llm = StreamingLLM(reply("A vaccine trains memory cells.", STEPS))
    events = collect(Conversation(store, HarnessResponder(llm), clock=lambda: 1.0), run_input())

    t = types(events)
    assert t[:4] == ["RUN_STARTED", "STATE_SNAPSHOT", "STATE_DELTA", "TEXT_MESSAGE_START"]
    assert t[-3:] == ["TEXT_MESSAGE_END", "STATE_DELTA", "RUN_FINISHED"]
    streamed = "".join(e.delta for e in events if e.type.value == "TEXT_MESSAGE_CONTENT")
    assert streamed.strip() == "A vaccine trains memory cells."
    assert VIEW_MARKER not in streamed and "{" not in streamed
    assert t.count("TEXT_MESSAGE_CONTENT") > 1  # actually streamed, not one blob

    pending, done = deltas(events)
    assert pending["op"] == "add" and pending["path"] == "/turns/0" and pending["value"]["pending"]
    assert done["op"] == "replace" and done["value"]["view"]["type"] == "steps"
    saved = store.get("t1")
    assert saved["turns"][0]["say"] == "A vaccine trains memory cells."
    assert saved["turns"][0]["ask"] == "How do vaccines work?"
    assert store.list(now=2.0)[0]["title"] == "How do vaccines work?"


def test_deeper_lands_inside_the_tapped_item_with_context(store) -> None:
    llm = StreamingLLM(
        reply("A vaccine trains memory cells.", STEPS),
        reply("Two kinds of cells keep the memory.", DEEPER),
    )
    convo = Conversation(store, HarnessResponder(llm))
    collect(convo, run_input())
    path = "/turns/0/view/items/1"
    events = collect(convo, run_input(action="deeper", path=path, opened=[path, "/bogus"]))

    assert types(events)[-1] == "RUN_FINISHED"
    payload = json.loads(llm.calls[1]["messages"][0]["content"])
    assert payload["DEEPER"]["item"] == "Memory forms"
    assert payload["DEEPER"]["inside"]["items"] == ["Antigen shown", "Memory forms"]
    assert payload["CONVERSATION"][0]["asked"] == "How do vaccines work?"
    assert payload["OPENED"] == ["Memory forms"]  # bogus path ignored

    saved = store.get("t1")
    assert saved["turns"][0]["view"]["items"][1]["more"][0]["view"]["type"] == "cards"
    assert "ask" not in saved["turns"][0]["view"]["items"][1]["more"][0]  # plain "go deeper"
    assert len(saved["turns"]) == 1  # depth grew in place, no new turn

    # The first question about an item creates its list; the patch says so.
    assert [d["op"] + " " + d["path"] for d in deltas(events)] == [
        f"add {path}/more",
        f"add {path}/more/0",
        f"replace {path}/more/0",
    ]

    # Going deeper inside the nested answer works too, and its "inside" is that view.
    llm.replies.append(reply("Antibodies tag germs.", DEEPER))
    nested = f"{path}/more/0/view/items/0"
    assert types(collect(convo, run_input(action="deeper", path=nested)))[-1] == "RUN_FINISHED"
    payload = json.loads(llm.calls[2]["messages"][0]["content"])
    assert payload["DEEPER"]["inside"]["items"] == ["B cells"]


def test_items_inside_panels_go_deeper_like_any_other(store) -> None:
    panels = {
        "view": {
            "type": "panels",
            "panels": [
                STEPS["view"],
                {"type": "cards", "items": [{"label": "Tip", "detail": "x"}]},
            ],
        }
    }
    llm = StreamingLLM(reply("Two views.", panels), reply("More on the tip.", DEEPER))
    convo = Conversation(store, HarnessResponder(llm))
    collect(convo, run_input())
    path = "/turns/0/view/panels/1/items/0"
    events = collect(convo, run_input(action="deeper", path=path, opened=[path]))
    assert types(events)[-1] == "RUN_FINISHED"
    payload = json.loads(llm.calls[1]["messages"][0]["content"])
    assert payload["DEEPER"]["item"] == "Tip"
    assert [p["type"] for p in payload["DEEPER"]["inside"]["panels"]] == ["steps", "cards"]
    assert payload["OPENED"] == ["Tip"]
    saved = store.get("t1")["turns"][0]["view"]["panels"][1]["items"][0]["more"][0]
    assert saved["say"] == "More on the tip."


def test_asking_about_an_item_appends_to_its_thread(store) -> None:
    llm = StreamingLLM(
        reply("A vaccine trains memory cells.", STEPS),
        reply("Two kinds of cells keep the memory.", DEEPER),
        reply("Years to decades, depending on the vaccine.", DEEPER),
    )
    convo = Conversation(store, HarnessResponder(llm))
    collect(convo, run_input())
    path = "/turns/0/view/items/1"
    collect(convo, run_input(action="deeper", path=path))
    events = collect(convo, run_input(action="deeper", path=path, question=" How  long? "))

    assert types(events)[-1] == "RUN_FINISHED"
    assert [d["path"] for d in deltas(events)] == [f"{path}/more/1", f"{path}/more/1"]
    payload = json.loads(llm.calls[2]["messages"][0]["content"])["DEEPER"]
    assert payload["question"] == "How long?"
    assert payload["already_answered_here"][0]["answered"] == "Two kinds of cells keep the memory."
    more = store.get("t1")["turns"][0]["view"]["items"][1]["more"]
    assert [m.get("ask") for m in more] == [None, "How long?"]


def test_failed_first_item_question_removes_the_list_it_created(store) -> None:
    bad = json.dumps({"view": {"type": "nope"}})
    llm = StreamingLLM(reply("Line.", STEPS), reply("x", {"view": {"type": "nope"}}), bad, bad)
    convo = Conversation(store, HarnessResponder(llm))
    collect(convo, run_input())
    path = "/turns/0/view/items/0"
    events = collect(convo, run_input(action="deeper", path=path, question="why?"))
    assert deltas(events)[-1] == {"op": "remove", "path": f"{path}/more"}
    assert "more" not in store.get("t1")["turns"][0]["view"]["items"][0]


@pytest.mark.parametrize(
    "path",
    ["/turns/0", "/turns/0/view", "/turns/9/view/items/0", "/turns/0/view/items/0/more/0", "/x"],
)
def test_deeper_rejects_non_items(store, path) -> None:
    llm = StreamingLLM(reply("Line.", STEPS))
    convo = Conversation(store, HarnessResponder(llm))
    collect(convo, run_input())
    events = collect(convo, run_input(action="deeper", path=path))
    assert events[-1].type.value == "RUN_ERROR"
    assert "STATE_DELTA" not in types(events)  # nothing was added, so nothing to undo


def test_explain_selection_becomes_a_turn(store) -> None:
    llm = StreamingLLM(reply("Line.", STEPS), reply("It means a protein marker.", DEEPER))
    convo = Conversation(store, HarnessResponder(llm))
    collect(convo, run_input())
    collect(convo, run_input(action="explain", text="antigen", path="/turns/0/view/items/0"))
    turns = store.get("t1")["turns"]
    assert turns[1]["ask"] == "What does “antigen” mean here?"
    payload = json.loads(llm.calls[1]["messages"][0]["content"])
    assert "How do vaccines work?" in payload["QUESTION"]


def test_bad_view_is_repaired_once_and_line_kept(store) -> None:
    bad = {"view": {"type": "steps", "items": []}}
    llm = StreamingLLM(reply("Line stays.", bad), json.dumps(STEPS))
    events = collect(Conversation(store, HarnessResponder(llm)), run_input())
    assert types(events)[-1] == "RUN_FINISHED"
    repair = llm.calls[1]["messages"][0]["content"]
    assert "rejected" in repair and "non-empty" in repair
    assert store.get("t1")["turns"][0]["say"] == "Line stays."


def test_model_that_skips_the_marker_still_works(store) -> None:
    llm = StreamingLLM(json.dumps({"say": "Short answer.", **STEPS}))
    events = collect(Conversation(store, HarnessResponder(llm)), run_input())
    streamed = "".join(e.delta for e in events if e.type.value == "TEXT_MESSAGE_CONTENT")
    assert streamed == "Short answer."
    assert store.get("t1")["turns"][0]["view"]["type"] == "steps"


def test_failure_removes_the_pending_slot_and_saves_nothing(store) -> None:
    bad = {"view": {"type": "nope"}}
    llm = StreamingLLM(reply("Line.", bad), json.dumps(bad), json.dumps(bad))
    events = collect(Conversation(store, HarnessResponder(llm)), run_input())
    assert deltas(events)[-1] == {"op": "remove", "path": "/turns/0"}
    assert events[-1].type.value == "RUN_ERROR"
    assert store.get("t1")["turns"] == []


def test_no_llm_reports_instead_of_crashing(store) -> None:
    events = collect(Conversation(store, None), run_input())
    assert types(events) == ["RUN_STARTED", "STATE_SNAPSHOT", "RUN_ERROR"]
    assert "No LLM" in events[-1].message


def test_http_endpoint_streams_ag_ui_sse(store) -> None:
    llm = StreamingLLM(reply("A vaccine trains memory cells.", STEPS))
    app = create_app(Conversation(store, HarnessResponder(llm)), "fake:model")
    client = TestClient(app, base_url="http://127.0.0.1")  # only this machine is served
    body = {
        "threadId": "web",
        "runId": "r1",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "How do vaccines work?"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    with client.stream("POST", "/api/agent", json=body) as res:
        assert res.headers["content-type"].startswith("text/event-stream")
        events = [json.loads(line[6:]) for line in res.iter_lines() if line.startswith("data: ")]
    assert events[0]["type"] == "RUN_STARTED" and events[-1]["type"] == "RUN_FINISHED"
    assert any(e["type"] == "TEXT_MESSAGE_CONTENT" and "messageId" in e for e in events)

    assert client.get("/api/info").json() == {
        "llm": "fake:model",
        "can_answer": True,
        "web_search": False,
        "web": {"builtin": False, "sources": [], "fetch": True, "folder": None},
        "memory": False,
    }
    assert client.get("/api/threads").json()[0]["id"] == "web"
    assert client.get("/api/threads/web").json()["turns"][0]["view"]["type"] == "steps"
    assert client.get("/api/threads/nope").json() == {"turns": [], "opened": []}
    page = client.get("/").text
    assert '<div id="root">' in page
    asset = page.split('src="')[1].split('"')[0]
    assert asset.startswith("/assets/") and client.get(asset).status_code == 200


CODE_STEPS = {
    "view": {
        "type": "steps",
        "items": [
            {
                "label": "Make the key",
                "detail": "A short secret list.",
                "code": "q, n, m = 97, 4, 8\ns = keygen(q, n)",
                "lang": "python",
            },
            {"label": "Publish", "detail": "Noisy equations."},
        ],
    },
    "followups": [],
}


def test_plain_text_answer_needs_no_view_and_no_repair(store) -> None:
    llm = StreamingLLM(
        "You're right, 8 isn't prime.\n\nLWE doesn't need a prime modulus {mostly}.\n" + VIEW_MARKER
    )
    events = collect(Conversation(store, HarnessResponder(llm)), run_input())
    streamed = "".join(e.delta for e in events if e.type.value == "TEXT_MESSAGE_CONTENT")
    assert "{mostly}" in streamed  # braces inside prose stream normally
    turn = store.get("t1")["turns"][0]
    assert (
        turn["say"] == "You're right, 8 isn't prime.\n\nLWE doesn't need a prime modulus {mostly}."
    )
    assert "view" not in turn and len(llm.calls) == 1


def test_model_sees_recent_code_and_a_fix_points_at_it(store) -> None:
    fixed = "q, n, m = 97, 4, 8\ns = keygen(q, n)\nA = rows(m, n)"
    llm = StreamingLLM(
        reply("Build it like this.", CODE_STEPS),
        reply(
            "Right: m was never used. It is the number of rows of A.",
            {"code": fixed, "lang": "python", "fixes": "/turns/0/view/items/0"},
        ),
        reply("Again.", {"code": fixed, "fixes": "/turns/0/view/items/1"}),  # no code there
    )
    convo = Conversation(store, HarnessResponder(llm))
    collect(convo, run_input())
    collect(convo, run_input(message="it isn't even using m"))
    payload = json.loads(llm.calls[1]["messages"][0]["content"])
    assert payload["CODE"] == [
        {
            "at": "/turns/0/view/items/0",
            "label": "Make the key",
            "code": "q, n, m = 97, 4, 8\ns = keygen(q, n)",
            "lang": "python",
        }
    ]
    turn = store.get("t1")["turns"][1]
    assert turn["code"] == fixed and turn["fixes"] == "/turns/0/view/items/0"
    assert "view" not in turn

    collect(convo, run_input(message="and again"))
    payload = json.loads(llm.calls[2]["messages"][0]["content"])
    assert payload["CODE"][0]["at"] == "/turns/1"  # newest first: the fix itself
    assert payload["CONVERSATION"][1]["code"] == "shown below the text (a fix)"
    assert "fixes" not in store.get("t1")["turns"][2]  # pointed at code that isn't there


def test_text_opening_with_inline_code_still_streams(store) -> None:
    llm = StreamingLLM(
        "`m` is the number of rows of A, and it sets how many equations you publish.\n"
        + VIEW_MARKER
    )
    events = collect(Conversation(store, HarnessResponder(llm)), run_input())
    assert types(events).count("TEXT_MESSAGE_CONTENT") > 1
    assert store.get("t1")["turns"][0]["say"].startswith("`m` is the number")


def test_threads_rename_delete_undo_and_purge(tmp_path) -> None:
    import sqlite3

    from interactloop.conversation import UNDO_SECONDS

    path = tmp_path / "old.db"  # a database from before rename/delete existed
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT NOT NULL, state TEXT NOT NULL,"
        " updated REAL NOT NULL)"
    )
    db.execute("INSERT INTO threads VALUES ('a', 'Old', '{\"turns\": [], \"opened\": []}', 1)")
    db.commit()
    db.close()

    store = ThreadStore(path)
    turn = {"id": "x", "ask": "How do vaccines work?", "say": "s", "followups": []}
    store.put("b", {"turns": [turn], "opened": []}, now=2.0)
    assert [t["id"] for t in store.list(now=3.0)] == ["b", "a"]

    assert store.rename("b", "  Vaccines \n basics ")
    store.put("b", {"turns": [turn, turn], "opened": []}, now=4.0)  # a new turn keeps the name
    assert store.list(now=5.0)[0]["title"] == "Vaccines basics"
    assert not store.rename("b", "   ") and not store.rename("nope", "x")

    assert store.delete("b", now=10.0)
    assert [t["id"] for t in store.list(now=11.0)] == ["a"]
    assert store.get("b") == {"turns": [], "opened": []} and not store.rename("b", "x")
    assert store.restore("b", now=12.0)
    assert store.get("b")["turns"][0]["ask"] == "How do vaccines work?"

    assert store.delete("b", now=20.0)
    assert not store.restore("b", now=21.0 + UNDO_SECONDS)  # purged: gone for real
    assert not store.delete("nope", now=30.0)
    store.close()


def test_http_rename_delete_restore(store) -> None:
    now = [100.0]
    llm = StreamingLLM(reply("A vaccine trains memory cells.", STEPS))
    client = TestClient(
        create_app(Conversation(store, HarnessResponder(llm)), "fake:model", clock=lambda: now[0]),
        base_url="http://127.0.0.1",
    )
    collect(Conversation(store, HarnessResponder(llm)), run_input("web"))
    assert client.patch("/api/threads/web", json={"title": "Vaccines"}).status_code == 200
    assert client.get("/api/threads").json()[0]["title"] == "Vaccines"
    assert client.delete("/api/threads/web").status_code == 200
    assert client.get("/api/threads").json() == []
    assert client.post("/api/threads/web/restore").status_code == 200
    assert client.get("/api/threads").json()[0]["id"] == "web"
    assert client.delete("/api/threads/web").status_code == 200
    now[0] += 3600
    assert client.post("/api/threads/web/restore").status_code == 404
    assert client.delete("/api/threads/web").status_code == 404


def test_diagram_nodes_and_sequence_messages_are_tappable(store) -> None:
    seq = {
        "view": {
            "type": "diagram",
            "kind": "sequence",
            "nodes": [
                {"id": "c", "label": "Client", "detail": "Starts."},
                {"id": "s", "label": "Server", "detail": "Answers."},
            ],
            "edges": [{"from": "c", "to": "s", "label": "SYN", "detail": "Hello."}],
        },
        "followups": [],
    }
    llm = StreamingLLM(reply("Three messages.", seq), reply("Random numbers.", DEEPER))
    convo = Conversation(store, HarnessResponder(llm))
    collect(convo, run_input())
    events = collect(convo, run_input(action="deeper", path="/turns/0/view/edges/0"))
    assert types(events)[-1] == "RUN_FINISHED"
    payload = json.loads(llm.calls[1]["messages"][0]["content"])
    assert payload["DEEPER"]["item"] == "SYN"
    assert payload["DEEPER"]["inside"]["messages"] == ["SYN"]
    assert store.get("t1")["turns"][0]["view"]["edges"][0]["more"][0]["say"] == "Random numbers."


class SearchingLLM:
    """Reports server-tool events like agent-harness >= 0.15: a search, a pause, cited text."""

    SERVER_TOOL_EVENTS = True

    def __init__(self, answer: dict | None = None) -> None:
        self.calls: list[dict] = []
        self.answer = answer
        self.cancelled = False

    async def stream_complete(self, system, messages, **kwargs):
        self.calls.append({"system": system, "messages": messages, "kwargs": kwargs})
        emit = kwargs.get("on_event")
        try:
            if emit:
                emit({"type": "tool_use", "name": "web_search", "input": {"query": "india news"}})
                await asyncio.sleep(0.05)  # the search runs
                emit({"type": "tool_result", "name": "web_search", "results": [{"url": "u"}]})
                emit(
                    {
                        "type": "citation",
                        "url": "https://a.example/1",
                        "title": "A",
                        "cited_text": "x",
                    }
                )
            yield "The bill passed. "
            if emit:
                emit(
                    {
                        "type": "citation",
                        "url": "https://a.example/1",
                        "title": "A",
                        "cited_text": "y",
                    }
                )
                emit(
                    {
                        "type": "citation",
                        "url": "https://b.example/2",
                        "title": "",
                        "cited_text": "z",
                    }
                )
            yield "Both houses voted.\n" + VIEW_MARKER + "\n"
            yield json.dumps(self.answer or {"followups": []})
            if emit:
                emit({"type": "stop", "reason": "end_turn"})
        except asyncio.CancelledError:
            self.cancelled = True
            raise


def test_web_search_shows_progress_then_keeps_cited_sources(store) -> None:
    llm = SearchingLLM()
    convo = Conversation(store, HarnessResponder(llm), clock=lambda: 1_764_720_000.0)
    events = collect(convo, run_input(message="What's happening in India today?"))

    call = llm.calls[0]
    assert call["kwargs"]["tools"] == [
        {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}
    ]
    assert "Web search:" in call["system"]
    assert json.loads(call["messages"][0]["content"])["TODAY"].endswith("2025")

    order = [
        "search"
        if e.type.value == "STATE_DELTA" and deltas([e])[0]["path"].endswith("/status")
        else e.type.value
        for e in events
    ]
    assert order.index("search") < order.index("TEXT_MESSAGE_CONTENT")  # shown during the pause
    assert deltas(events)[1] == {
        "op": "add",
        "path": "/turns/0/status",
        "value": "Searching the web for “india news”…",
    }

    turn = store.get("t1")["turns"][0]
    assert turn["sources"] == [
        {"url": "https://a.example/1", "title": "A"},
        {"url": "https://b.example/2", "title": "https://b.example/2"},
    ]
    assert turn["searches"] == ["india news"] and "status" not in turn


def test_web_search_is_off_without_events_or_when_disabled(store) -> None:
    plain = StreamingLLM(reply("A vaccine trains memory cells.", STEPS))
    assert HarnessResponder(plain).web_search is False  # can't show sources: never search
    llm = SearchingLLM()
    collect(Conversation(store, HarnessResponder(llm, web_search=False)), run_input())
    assert "tools" not in llm.calls[0]["kwargs"] and "Web search:" not in llm.calls[0]["system"]
    assert "sources" not in store.get("t1")["turns"][0]


def test_stopping_mid_search_cancels_the_model_call() -> None:
    llm = SearchingLLM()
    responder = HarnessResponder(llm)

    async def go():
        stream = responder.respond({"QUESTION": "news?"})
        assert await anext(stream) == ("status", "Searching the web for “india news”…")
        await stream.aclose()  # the client went away while the search ran
        await asyncio.sleep(0)

    asyncio.run(go())
    assert llm.cancelled


def test_the_latest_are_listed_and_a_title_search_covers_them_all(store) -> None:
    for i, title in enumerate(["Über Impfstoffe", *(f"Chat {n}" for n in range(1, 130))]):
        store.put(f"t{i}", {"turns": [{"ask": title}], "opened": []}, now=float(i))
    assert [t["title"] for t in store.list(now=200.0)][:2] == ["Chat 129", "Chat 128"]
    assert len(store.list(now=200.0)) == 50 and len(store.list(now=200.0, limit=100)) == 100
    assert [t["id"] for t in store.list(now=200.0, query=" über IMPF ")] == ["t0"]  # the oldest
    assert store.list(now=200.0, query="100%") == []  # no wildcards

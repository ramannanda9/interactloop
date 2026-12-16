"""Recall: "what did we say about X last week?" answered from earlier conversations."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from interactloop.conversation import Conversation, ThreadStore
from interactloop.files import LocalFiles
from interactloop.llm import HarnessResponder
from interactloop.llm.lookup_agent import RecallTool, Trail
from interactloop.memory import Memory
from interactloop.recall import Recall, refers_back, topic_of, window
from tests.test_loop import STEPS, StreamingLLM, collect, deltas, reply, run_input
from tests.test_search import ReactLLM, act, finish, needs_harness

DAY = 86400.0
T0 = time.mktime(time.strptime("2026-12-01 10:00", "%Y-%m-%d %H:%M"))  # local time
CONCEPT = [{"name": "compound interest", "summary": "interest earned on earlier interest"}]


@pytest.mark.parametrize(
    "question",
    [
        "What did we say about compound interest last week?",
        "remind me what you told me about MoE",
        "Recap what we covered yesterday",
        "that chart we looked at a few days ago",
        "What did I ask earlier about loans?",
    ],
)
def test_a_question_that_refers_back(question) -> None:
    assert refers_back(question)


@pytest.mark.parametrize(
    "question",
    ["What is compound interest?", "Can you explain MoE?", "How do we compute APR?", ""],
)
def test_a_question_that_does_not(question) -> None:
    assert not refers_back(question)


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _history(tmp_path):
    """Two earlier conversations a day apart, one about compound interest (remembered),
    one titled "Vaccines" (an idea the memory doesn't have); then the open one."""
    db = tmp_path / "t.db"
    store, mem, clock = ThreadStore(db), Memory(db), Clock(T0)
    first = {**STEPS, "concepts": CONCEPT}
    llm = StreamingLLM(
        reply("It's interest on interest.", first),
        reply("A vaccine trains the immune system.", STEPS),
    )
    convo = Conversation(store, HarnessResponder(llm), clock=clock, memory=mem)
    collect(convo, run_input(thread="money", message="What is compound interest?"))
    clock.t = T0 + 2 * DAY
    collect(convo, run_input(thread="shots", message="Vaccines"))
    clock.t = T0 + 9 * DAY
    return store, mem, clock


def test_recall_finds_what_an_earlier_conversation_said(tmp_path) -> None:
    store, mem, clock = _history(tmp_path)
    recall = Recall(store, mem, "now", clock)
    found = asyncio.run(recall.find("compound interest"))
    assert [p["place"] for p in found] == [
        {"thread": "money", "path": "/turns/0", "title": "What is compound interest?"}
    ]
    text = found[0]["content"]
    assert text.startswith("(from an earlier conversation of theirs: “What is compound interest?”")
    assert "Asked: What is compound interest?" in text
    assert "Answered: It's interest on interest." in text
    assert '"Antigen shown"' in text  # what it showed, as labels
    assert found[0]["title"] == "What is compound interest? · 1 Dec 2026"

    # Not in that window: nothing. The open conversation is never recalled.
    assert asyncio.run(recall.find("compound interest", since=T0 + DAY)) == []
    assert asyncio.run(Recall(store, mem, "money", clock).find("compound interest")) == []


def test_recall_by_title_and_by_dates_alone(tmp_path) -> None:
    store, mem, clock = _history(tmp_path)
    recall = Recall(store, mem, "now", clock)
    by_title = asyncio.run(recall.find("vaccines"))  # no remembered idea: the title has it
    assert [p["place"]["thread"] for p in by_title] == ["shots"]
    assert "Questions asked:\n- Vaccines" in by_title[0]["content"]

    # Only dates ("what did we talk about last week?"): each conversation then, newest first.
    both = asyncio.run(recall.find("", since=T0 - DAY, until=T0 + 3 * DAY))
    assert [p["place"]["thread"] for p in both] == ["shots", "money"]
    one = asyncio.run(recall.find("", since=T0 + DAY, until=T0 + 3 * DAY))
    assert [p["place"]["thread"] for p in one] == ["shots"]
    assert asyncio.run(recall.find("")) == []  # nothing to go by


def test_the_tool_numbers_places_once_and_stops_at_its_budget(tmp_path) -> None:
    store, mem, clock = _history(tmp_path)
    trail = Trail(sources=[])
    tool = RecallTool(Recall(store, mem, "now", clock), trail)
    out = asyncio.run(tool.execute(about="compound interest", until="2026-12-01"))
    # The agent gets a line per place; what was said goes to the answer, as the source.
    assert out.endswith(
        "\n[1] What is compound interest? · 1 Dec 2026: asked: What is compound interest?"
    )
    assert "Answered:" not in out
    assert "Answered: It's interest on interest." in trail.sources[0]["content"]
    assert trail.sources[0]["url"] == "" and trail.sources[0]["place"]["thread"] == "money"
    again = asyncio.run(tool.execute(about="compound interest"))
    assert "\n[1] " in again and len(trail.sources) == 1  # the same place: same number
    assert asyncio.run(tool.execute(about="x")).startswith("not recalled")
    assert asyncio.run(RecallTool(None, Trail(sources=[])).execute()).startswith("error")


def test_a_question_about_earlier_conversations_is_answered_from_them(tmp_path) -> None:
    store, mem, clock = _history(tmp_path)
    agent = ReactLLM()  # any call would fail: recalled without a model
    retold = {**STEPS, "concepts": [{**CONCEPT[0], "topic": "Personal finance"}]}
    answer = StreamingLLM(reply("On 1 Dec we went through interest on interest [1].", retold))
    convo = Conversation(store, HarnessResponder(answer, search_llm=agent), clock=clock, memory=mem)
    events = collect(
        convo, run_input(thread="now", message="What did we say about compound interest?")
    )
    assert agent.calls == []
    statuses = [d["value"] for d in deltas(events) if d["path"].endswith("/status")]
    assert statuses == ["Looking back at your earlier conversations…"]
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert len(answer.calls) == 1  # the answer is the only call
    assert sent["SOURCES"][0]["title"] == "What is compound interest? · 1 Dec 2026"
    assert "Answered: It's interest on interest." in sent["SOURCES"][0]["content"]
    assert "place" not in sent["SOURCES"][0] and "url" not in sent["SOURCES"][0]
    assert "earlier conversation of theirs" in answer.calls[0]["system"]
    turn = deltas(events)[-1]["value"]
    assert turn["sources"] == [
        {
            "n": 1,
            "url": "",
            "title": "What is compound interest? · 1 Dec 2026",
            "place": {"thread": "money", "path": "/turns/0", "title": "What is compound interest?"},
        }
    ]
    # A recap explored nothing: the idea it retold isn't recorded again, nor given a topic.
    assert store.get("now")["turns"][0]["recalled"] is True  # marked as a recap
    idea = mem.named("compound interest")[0]
    assert [s["thread"] for s in mem.steps([idea["id"]])] == ["money"]
    assert mem.topic_names() == []
    # And a later recall doesn't find the recap, though its title has the words.
    later = asyncio.run(Recall(store, mem, "later", clock).find("compound interest"))
    assert [p["place"]["thread"] for p in later] == ["money"]
    since = asyncio.run(Recall(store, mem, "later", clock).find("", since=T0 + 8 * DAY))
    assert since == []

    # Dates in the question, read here: nothing then, and the answer is told so.
    answer = StreamingLLM(reply("I couldn't find it.", STEPS))
    convo = Conversation(store, HarnessResponder(answer, search_llm=agent), clock=clock, memory=mem)
    collect(
        convo, run_input(thread="now", message="What did we say about compound interest yesterday?")
    )
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert "SOURCES" not in sent
    assert sent["SOURCE_NOTES"] == ["nothing in their earlier conversations matched"]


@needs_harness
def test_when_the_agent_looks_anyway_it_can_recall(tmp_path) -> None:
    store, mem, clock = _history(tmp_path)
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "README.md").write_text("# demo\n")
    agent = ReactLLM(
        act("recall", about="compound interest", since="2026-11-24", until="2026-12-06"),
        finish("They asked what compound interest is on 1 Dec [1]."),
    )
    answer = StreamingLLM(reply("On 1 Dec [1].", STEPS))
    responder = HarnessResponder(answer, search_llm=agent, files=LocalFiles(tmp_path / "proj"))
    events = collect(
        Conversation(store, responder, clock=clock, memory=mem),
        run_input(thread="now", message="What did we say about compound interest?"),
    )
    assert "Their earlier conversations here" in agent.systems[0]
    statuses = [d["value"] for d in deltas(events) if d["path"].endswith("/status")]
    assert statuses == ["Looking back for “compound interest”…"]
    assert "Answered:" not in agent.seen(1)  # it searched; it had nothing to read
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert "Answered: It's interest on interest." in sent["SOURCES"][0]["content"]
    turn = deltas(events)[-1]["value"]
    assert turn["sources"][0]["place"]["thread"] == "money"


NOW = time.mktime(time.strptime("2026-12-16 15:00", "%Y-%m-%d %H:%M"))  # a Wednesday


def _at(text: str) -> float:
    return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))


@pytest.mark.parametrize(
    "question, since, until",
    [
        ("What did we say about MoE last week?", "2026-12-07 00:00", "2026-12-14 00:00"),
        ("recap yesterday", "2026-12-15 00:00", "2026-12-16 00:00"),
        ("that chart 3 days ago", "2026-12-12 15:00", "2026-12-14 15:00"),
        ("in the past 2 weeks", "2026-12-02 15:00", None),
        ("what did we cover this week", "2026-12-14 00:00", None),
        ("last month", "2026-11-01 00:00", "2026-12-01 00:00"),
        ("the other day", "2026-12-09 15:00", "2026-12-16 00:00"),
        ("remind me about compound interest", None, None),
    ],
)
def test_dates_in_a_question_are_read_here(question, since, until) -> None:
    got = window(question, NOW)
    assert got == (since and _at(since), until and _at(until))


@pytest.mark.parametrize(
    "question, about",
    [
        ("What did we say about MoE routing last week?", "moe routing"),
        ("remind me what you told me about compound interest", "compound interest"),
        ("recap what we covered yesterday", ""),
        ("what did we talk about?", ""),
    ],
)
def test_what_a_question_is_about_leaves_out_the_asking(question, about) -> None:
    assert topic_of(question) == about


def test_nothing_is_looked_back_at_unless_asked_or_without_the_memory(tmp_path) -> None:
    store, mem, clock = _history(tmp_path)
    agent = ReactLLM()  # any call would fail: nothing queued
    answer = StreamingLLM(reply("Interest on interest.", STEPS), reply("Off.", STEPS))
    with_memory = Conversation(
        store, HarnessResponder(answer, search_llm=agent), clock=clock, memory=mem
    )
    collect(with_memory, run_input(thread="now", message="What is compound interest?"))
    no_memory = Conversation(store, HarnessResponder(answer, search_llm=agent), clock=clock)
    collect(no_memory, run_input(thread="now2", message="What did we say last week?"))
    assert agent.calls == []

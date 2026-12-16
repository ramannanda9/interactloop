"""Recall: "what did we say about X last week?" answered from earlier conversations."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from interactloop.conversation import Conversation, ThreadStore
from interactloop.llm import HarnessResponder
from interactloop.llm.lookup_agent import RecallTool, Trail
from interactloop.memory import Memory
from interactloop.recall import Recall, refers_back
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
    assert out.startswith("[1] What is compound interest? · 1 Dec 2026\n(from an earlier")
    assert trail.sources[0]["url"] == "" and trail.sources[0]["place"]["thread"] == "money"
    again = asyncio.run(tool.execute(about="compound interest"))
    assert again.startswith("[1] ") and len(trail.sources) == 1  # the same place: same number
    assert asyncio.run(tool.execute(about="x")).startswith("not recalled")
    assert asyncio.run(RecallTool(None, Trail(sources=[])).execute()).startswith("error")


@needs_harness
def test_a_question_about_earlier_conversations_is_answered_from_them(tmp_path) -> None:
    store, mem, clock = _history(tmp_path)
    agent = ReactLLM(
        act("recall", about="compound interest", since="2026-11-24", until="2026-12-06"),
        finish("They asked what compound interest is on 1 Dec [1]."),
    )
    answer = StreamingLLM(reply("On 1 Dec we went through interest on interest [1].", STEPS))
    convo = Conversation(store, HarnessResponder(answer, search_llm=agent), clock=clock, memory=mem)
    events = collect(
        convo, run_input(thread="now", message="What did we say about compound interest?")
    )
    assert "Their earlier conversations here" in agent.systems[0]
    statuses = [d["value"] for d in deltas(events) if d["path"].endswith("/status")]
    assert statuses == ["Looking back for “compound interest”…"]
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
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

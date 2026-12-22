"""Memory across conversations: concepts an answer explained, recalled in other threads."""

from __future__ import annotations

import asyncio
import json
import math
from typing import ClassVar

import pytest

from interactloop.conversation import UNDO_SECONDS, Conversation, ThreadStore
from interactloop.knowledge.registry import ConceptRegistry
from interactloop.llm import HarnessResponder
from interactloop.memory import Memory
from interactloop.views import validate_answer
from tests.test_loop import STEPS, StreamingLLM, collect, reply, run_input


def unit(deg: float) -> list[float]:
    return [math.cos(math.radians(deg)), math.sin(math.radians(deg))]


class FakeEmbedder:
    """Async like agent-harness's: a fixed angle per idea, so cosines are known.
    compounding is 10° from compound interest (0.98: merge), "interest on interest" 40°
    (0.77: ask), simple interest 55° (0.57: ask), vaccines 90° (0: unrelated)."""

    ANGLES: ClassVar[dict[str, int]] = {
        "compound interest": 0,
        "compounding": 10,
        "interest on interest": 40,
        "simple interest": 55,
        "grow my savings": 15,
        "vaccine": 90,
    }

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += texts
        out = []
        for t in texts:
            low = t.lower()
            # the longest known phrase in the text wins ("compound interest" over "interest")
            hits = sorted((k for k in self.ANGLES if k in low), key=len, reverse=True)
            out.append(unit(self.ANGLES[hits[0]] if hits else 180))
        return out


class FakeJudge:
    def __init__(self, same: bool) -> None:
        self.answer, self.asked = same, []

    async def same(self, a, a_sum, b, b_sum) -> bool:
        self.asked.append((a, b))
        return self.answer


def test_the_registry_awaits_an_async_embedder() -> None:
    reg = ConceptRegistry(embedder=FakeEmbedder(), auto_merge=0.85, ask=0.45)
    first = asyncio.run(reg.aresolve("compound interest", "interest on earlier interest"))
    close = asyncio.run(reg.aresolve("compounding", "gains earn gains"))
    assert first.created and (close.concept_id, close.via) == (first.concept_id, "embedding")
    assert asyncio.run(reg.alookup("Compounding")) == first.concept_id  # now an alias
    with pytest.raises(TypeError, match="async embedder"):
        reg.resolve("anything")


@pytest.mark.parametrize(("same", "via"), [(True, "judge"), (False, "new")])
def test_a_middling_match_is_judged_once(same, via) -> None:
    judge = FakeJudge(same)
    reg = ConceptRegistry(embedder=FakeEmbedder(), judge=judge, auto_merge=0.85, ask=0.45)
    first = asyncio.run(reg.aresolve("compound interest", ""))
    res = asyncio.run(reg.aresolve("interest on interest", ""))
    assert res.via == via and (res.concept_id == first.concept_id) is same
    assert asyncio.run(reg.aresolve("interest on interest", "")).via == "alias"
    assert len(judge.asked) == 1


@pytest.fixture
def db(tmp_path):
    return tmp_path / "t.db"


def _thread(store: ThreadStore, tid: str, title: str) -> None:
    store.put(tid, {"turns": [{"ask": title, "say": "", "id": tid}], "opened": []}, now=1.0)


def test_what_one_conversation_explained_is_familiar_in_another(db) -> None:
    store = ThreadStore(db)
    _thread(store, "a", "Mortgage math")
    mem = Memory(db, embedder=FakeEmbedder(), clock=lambda: 1_765_000_000.0)
    concepts = [{"name": "compound interest", "summary": "interest on earlier interest"}]
    asyncio.run(mem.record("a", "/turns/0", "asked", concepts))

    got = asyncio.run(mem.familiar("how do I grow my savings?", thread_id="b"))
    assert got == [
        {
            "concept": "compound interest",
            "last": got[0]["last"],
            "in": "Mortgage math",
            "times": 1,
            # where it came up, for a link; the conversation strips it before the prompt
            "link": {
                "id": got[0]["link"]["id"],
                "thread": "a",
                "title": "Mortgage math",
                "path": "/turns/0",
                "last": 1_765_000_000.0,
            },
        }
    ]
    assert asyncio.run(mem.familiar("how do I grow my savings?", thread_id="a")) == []
    assert asyncio.run(mem.familiar("how do vaccines work?", thread_id="b")) == []

    asyncio.run(mem.opened("a", "/turns/0/view/items/0", "Compound interest"))
    assert asyncio.run(mem.familiar("compounding", "b"))[0]["explored"] is True


def test_deleting_a_conversation_forgets_what_it_taught(db) -> None:
    store = ThreadStore(db)
    _thread(store, "a", "Mortgage math")
    mem = Memory(db, embedder=FakeEmbedder())
    asyncio.run(mem.record("a", "/turns/0", "asked", [{"name": "compound interest"}]))

    store.delete("a", now=100.0)  # hidden at once, restorable for a minute
    assert asyncio.run(mem.familiar("compounding", "b")) == []
    store.restore("a", now=101.0)
    assert len(asyncio.run(mem.familiar("compounding", "b"))) == 1

    store.delete("a", now=200.0)
    store.list(now=200.0 + UNDO_SECONDS + 1)  # purged
    mem.purge()
    assert mem.known() == [] and len(mem.registry) == 0
    assert Memory(db).known() == []  # and nothing comes back on restart


def test_without_an_embedder_concepts_match_by_name(db) -> None:
    store = ThreadStore(db)
    _thread(store, "a", "Mortgage math")
    mem = Memory(db)
    asyncio.run(mem.record("a", "/turns/0", "asked", [{"name": "Compound interest"}]))
    assert asyncio.run(mem.familiar("Is compound interest worth it?", "b"))[0]["concept"] == (
        "Compound interest"
    )
    assert asyncio.run(mem.familiar("how do I grow my savings?", "b")) == []


def test_answers_name_their_concepts_and_bad_ones_are_dropped() -> None:
    raw = [
        {"name": " compound  interest ", "summary": "x"},
        {"name": ""},
        "junk",
        {"name": "Compound Interest"},
        {"name": "APR"},
    ]
    got = validate_answer({"concepts": raw})
    assert got["concepts"] == [
        {"name": "compound interest", "summary": "x"},
        {"name": "APR", "summary": ""},
    ]
    assert "concepts" not in validate_answer({"concepts": "nope"})


CONCEPTS = [{"name": "compound interest", "summary": "interest earned on earlier interest"}]


def test_the_loop_remembers_and_the_next_conversation_builds_on_it(db) -> None:
    store = ThreadStore(db)
    mem = Memory(db, embedder=FakeEmbedder())
    first = {**STEPS, "concepts": CONCEPTS}
    llm = StreamingLLM(reply("It's interest on interest.", first), reply("Save early.", STEPS))
    convo = Conversation(store, HarnessResponder(llm), memory=mem)

    collect(convo, run_input(thread="a", message="What is compound interest?"))
    assert "concepts" not in store.get("a")["turns"][0]  # kept in memory, not the thread
    assert "FAMILIAR" not in json.loads(llm.calls[0]["messages"][0]["content"])

    events = collect(convo, run_input(thread="b", message="How do I grow my savings?"))
    assert events[-1].type.value == "RUN_FINISHED"
    given = json.loads(llm.calls[1]["messages"][0]["content"])
    assert given["FAMILIAR"][0]["concept"] == "compound interest"
    assert given["FAMILIAR"][0]["in"] == "What is compound interest?"
    assert "What they've seen before" in llm.calls[1]["system"]
    assert "TOPICS" not in given  # no idea had a topic


def test_ideas_go_under_the_topics_answers_give_them(db) -> None:
    store = ThreadStore(db)
    mem = Memory(db)
    moe = {
        "name": "MoE routing",
        "summary": "a router picks experts",
        "aka": ["top-k routing"],
        "topic": "Mixture of experts",
    }
    first = {**STEPS, "concepts": [moe]}
    llm = StreamingLLM(reply("Routers.", first), reply("Experts.", STEPS))
    convo = Conversation(store, HarnessResponder(llm), memory=mem)
    collect(convo, run_input(thread="a", message="How does MoE routing work?"))
    # The next answer is told the topics in use, to put its ideas under them.
    collect(convo, run_input(thread="b", message="What are experts?"))
    assert json.loads(llm.calls[1]["messages"][0]["content"])["TOPICS"] == ["Mixture of experts"]
    # Its other names came through the reply too: a search by one finds it.
    assert [k["name"] for k in mem.named("top-k")] == ["MoE routing"]
    # Set once: a later answer's topic for the same idea doesn't move it.
    asyncio.run(mem.record("b", "/turns/0", "asked", [{**moe, "topic": "Routing"}]))
    assert [k["topic"] for k in mem.known()] == ["Mixture of experts"]
    assert mem.topic_names() == ["Mixture of experts"]


def test_topics_come_from_labels_and_unlabeled_ideas_join_the_closest() -> None:
    from interactloop.memory import by_topic

    def idea(deg, topic=None):
        rad = math.radians(deg)
        return {"topic": topic, "vector": [math.cos(rad), math.sin(rad)]}

    known = [
        idea(0, "Mixture of experts"),
        idea(80, "mixture of  Experts"),  # the same label, however written: one topic
        idea(10),  # no label: joins the one it averages closest to (0.6 here)
        idea(170, "Sandboxing"),
        idea(260),  # close to no labeled topic, nor to the next: on its own
        idea(350, None),  # close to MoE's 0° idea alone, but not on average: by meaning
        {"topic": None, "vector": None},
    ]
    got = sorted(((label or "", sorted(m)) for label, m in by_topic(known, 0.55)))
    assert got == [
        ("", [4]),
        ("", [5]),
        ("", [6]),
        ("Mixture of experts", [0, 1, 2]),
        ("Sandboxing", [3]),
    ]
    assert sorted(m for _, m in by_topic(known, None)) == [[0, 1], [2], [3], [4], [5], [6]]


def test_memory_failing_never_fails_the_answer(db) -> None:
    class Broken(Memory):
        async def familiar(self, text, thread_id):
            raise RuntimeError("disk on fire")

        async def record(self, *a, **kw):
            raise RuntimeError("disk on fire")

        def topic_names(self, limit=40):
            raise RuntimeError("disk on fire")

    store = ThreadStore(db)
    llm = StreamingLLM(reply("Fine.", {**STEPS, "concepts": CONCEPTS}))
    events = collect(Conversation(store, HarnessResponder(llm), memory=Broken(db)), run_input())
    assert events[-1].type.value == "RUN_FINISHED"
    assert store.get("t1")["turns"][0]["say"] == "Fine."


def test_switching_models_re_embeds_what_was_saved(db) -> None:
    store = ThreadStore(db)
    _thread(store, "a", "Mortgage math")
    old = FakeEmbedder()
    old.model_name = "old-model"
    asyncio.run(Memory(db, embedder=old).record("a", "/turns/0", "asked", CONCEPTS))

    new = FakeEmbedder()
    new.model_name = "new-model"
    mem = Memory(db, embedder=new)
    assert all(e.vector is None for e in mem.registry.entries())  # not comparable
    asyncio.run(mem.warm())
    assert "compound interest: interest earned on earlier interest" in new.calls
    assert Memory(db, embedder=new).registry.entries()[0].vector is not None  # saved
    assert asyncio.run(mem.familiar("how do I grow my savings?", "b"))[0]["concept"] == (
        "compound interest"
    )


def test_each_model_has_its_own_cutoffs() -> None:
    from interactloop.memory import TUNING, UNTUNED, load_embedder

    qwen = TUNING["Qwen/Qwen3-Embedding-0.6B"]
    assert qwen.query_prompt and qwen.related > TUNING["all-MiniLM-L6-v2"].related
    e = FakeEmbedder()
    e.model_name = "Qwen/Qwen3-Embedding-0.6B"
    assert Memory(":memory:", embedder=e).tuning is qwen
    assert Memory(":memory:", embedder=FakeEmbedder()).tuning is UNTUNED
    local = load_embedder("Qwen/Qwen3-Embedding-0.6B")
    if local is not None:  # agent-harness with memory.embedders, and sentence-transformers
        assert local.query_prompt == qwen.query_prompt


def test_an_answer_links_the_earlier_ideas_it_built_on(db) -> None:
    store = ThreadStore(db)
    mem = Memory(db, embedder=FakeEmbedder())
    second = {**STEPS, "built_on": ["Compound interest", "made up"]}
    llm = StreamingLLM(
        reply("It's interest on interest.", {**STEPS, "concepts": CONCEPTS}),
        reply("Like compounding, save early.", second),
    )
    convo = Conversation(store, HarnessResponder(llm), memory=mem)
    collect(convo, run_input(thread="a", message="What is compound interest?"))
    collect(convo, run_input(thread="b", message="How do I grow my savings?"))

    given = json.loads(llm.calls[1]["messages"][0]["content"])
    assert "link" not in given["FAMILIAR"][0]  # links stay out of the prompt
    turn = store.get("b")["turns"][0]
    assert turn["builds_on"] == [  # only real ones, linked to where they came up
        {
            "concept": "Compound interest",
            "id": turn["builds_on"][0]["id"],  # so the link can forget it
            "thread": "a",
            "title": "What is compound interest?",
            "path": "/turns/0",
            "last": turn["builds_on"][0]["last"],
        }
    ]
    assert "built_on" not in turn


def test_the_page_finds_conversations_by_idea_and_can_forget_one(db) -> None:
    from fastapi.testclient import TestClient

    from interactloop.app.server import create_app

    store = ThreadStore(db)
    mem = Memory(db, embedder=FakeEmbedder())
    llm = StreamingLLM(reply("Interest on interest.", {**STEPS, "concepts": CONCEPTS}))
    convo = Conversation(store, HarnessResponder(llm), memory=mem)
    collect(convo, run_input(thread="a", message="What is compound interest?"))

    client = TestClient(create_app(convo, "fake:model"), base_url="http://127.0.0.1")
    assert client.get("/api/info").json()["memory"] is True

    def search(q):
        return client.get("/api/memory/search", params={"q": q}).json()

    [hit] = search("interest")  # by name
    assert hit == {
        "id": hit["id"],
        "concept": "compound interest",
        "thread": "a",
        "title": "What is compound interest?",
        "path": "/turns/0",
        "last": hit["last"],
    }
    assert search("grow my savings") == [hit]  # by meaning
    assert search("vaccines") == [] and search("  ") == []

    assert client.delete(f"/api/memory/{hit['id']}").json() == {"ok": True}
    assert search("interest") == []
    assert asyncio.run(mem.familiar("compounding", "b")) == []
    assert client.delete(f"/api/memory/{hit['id']}").status_code == 404


def test_search_puts_named_ideas_first_and_skips_deleted_conversations(db) -> None:
    store = ThreadStore(db)
    _thread(store, "a", "Mortgage math")
    _thread(store, "b", "Savings")
    mem = Memory(db, embedder=FakeEmbedder())
    asyncio.run(mem.record("a", "/turns/0", "asked", [{"name": "compounding"}]))
    asyncio.run(mem.record("b", "/turns/0/view/items/1", "deeper", [{"name": "simple interest"}]))
    found = asyncio.run(mem.search("simple interest"))
    # named first, then close in meaning (compounding is 45° away: 0.71)
    assert [(f["concept"], f["thread"]) for f in found] == [
        ("simple interest", "b"),
        ("compounding", "a"),
    ]
    store.delete("b", now=10.0)
    assert [f["concept"] for f in asyncio.run(mem.search("simple interest"))] == ["compounding"]


def test_an_idea_has_a_trail_of_every_place_it_came_up(db) -> None:
    from fastapi.testclient import TestClient

    from interactloop.app.server import create_app

    store = ThreadStore(db)
    ticks = iter(range(1_765_000_000, 1_765_000_100))
    clock = lambda: float(next(ticks))
    mem = Memory(db, embedder=FakeEmbedder(), clock=clock)
    with_concepts = {**STEPS, "concepts": CONCEPTS}
    items = [
        {"label": "Compound interest", "detail": "Interest earns interest."},
        {"label": "Time", "detail": "More years, more growth."},
    ]
    first = {"view": {"type": "steps", "items": items}, "concepts": CONCEPTS}
    llm = StreamingLLM(
        reply("Interest on interest.", first),
        reply("It doubles faster.", {"concepts": CONCEPTS}),
        reply("Rates compound too.", with_concepts),
    )
    convo = Conversation(store, HarnessResponder(llm), clock=clock, memory=mem)
    collect(convo, run_input(thread="a", message="What is compound interest?"))
    item = "/turns/0/view/items/0"
    collect(
        convo,
        run_input(
            thread="a",
            message="",
            action="deeper",
            path=item,
            question="Why does it speed up?",
            opened=[item],
        ),
    )
    collect(convo, run_input(thread="b", message="How do loans grow?"))

    # Every answer says when it was asked.
    a = store.get("a")
    assert a["turns"][0]["at"] < a["turns"][0]["view"]["items"][0]["more"][0]["at"]

    client = TestClient(create_app(convo, "fake:model"), base_url="http://127.0.0.1")
    [hit] = client.get("/api/memory/search", params={"q": "interest"}).json()[:1]
    trail = client.get(f"/api/memory/{hit['id']}/trail").json()
    assert trail["concept"] == "compound interest"
    steps = [(s["thread"], s["path"], s["kinds"], s["asked"], s["under"]) for s in trail["steps"]]
    assert steps == [  # newest first
        ("b", "/turns/0", ["asked"], "How do loans grow?", ""),
        ("a", f"{item}/more/0", ["deeper"], "Why does it speed up?", "Compound interest"),
        ("a", item, ["opened"], "Compound interest", ""),
        ("a", "/turns/0", ["asked"], "What is compound interest?", ""),
    ]
    assert [s["start"] for s in trail["steps"]] == ["How do loans grow?"] + [
        "What is compound interest?"
    ] * 3
    ats = [s["at"] for s in trail["steps"]]
    assert ats == sorted(ats, reverse=True)

    store.delete("b", now=clock())  # a deleted conversation leaves the trail at once
    assert [s["thread"] for s in client.get(f"/api/memory/{hit['id']}/trail").json()["steps"]] == [
        "a"
    ] * 3
    assert client.get("/api/memory/nope/trail").status_code == 404


def test_ideas_close_in_meaning_group_into_topics() -> None:
    from interactloop.memory import group

    def at(deg):  # a unit vector at an angle: cosines are known
        return [math.cos(math.radians(deg)), math.sin(math.radians(deg))]

    vectors = [at(0), at(10), None, at(90), at(100), at(45)]
    got = sorted(sorted(g) for g in group(vectors, 0.9))
    assert got == [[0, 1], [2], [3, 4], [5]]  # no vector: alone; 45° is close to neither
    # Average linkage: lower, 45° joins the pair it averages 0.76 with, not the other.
    assert sorted(sorted(g) for g in group(vectors, 0.6)) == [[0, 1, 5], [2], [3, 4]]
    assert group(vectors, None) == [[i] for i in range(6)]  # untuned model: no topics


def test_a_search_is_a_topic_over_time_across_its_ideas(db) -> None:
    from fastapi.testclient import TestClient

    from interactloop.app.server import create_app

    store = ThreadStore(db)
    ticks = iter(range(1_765_000_000, 1_765_000_100))
    mem = Memory(db, clock=lambda: float(next(ticks)))  # no embedder: names only

    def turn(tid, ask, say):
        return {"id": tid, "ask": ask, "say": say}

    threads = {
        "a": [turn("a0", "Savings", "Compound interest grows savings. Start early.")],
        "b": [
            turn("b0", "Loans", "APR and simple interest differ."),
            turn("b1", "And?", "Rates rise. It counts only the principal amount."),
        ],
        "c": [
            turn("c0", "Vaccines", "Antigens."),
            {  # said in an item, further down the answer
                **turn("c1", "Last?", "It wanes."),
                "view": {
                    "type": "steps",
                    "items": [
                        {"label": "Peak", "detail": "Weeks in."},
                        {"label": "Waning", "detail": "Unlike interest, it fades."},
                    ],
                },
            },
        ],
        "d": [turn("d0", "Budget", "Pay it first.\n\nCard interest is high.")],  # 2nd paragraph
        "e": [turn("e0", "Taxes", "Interest is taxed.")],  # says it, but explains no idea of it
    }
    simple = {"name": "simple interest", "summary": "interest on the principal only"}
    ideas = {  # what each conversation's answers explained, as they happened
        "a": [("/turns/0", "asked", [{"name": "compound interest"}])],
        "b": [
            ("/turns/0", "asked", [simple, {"name": "APR"}]),
            ("/turns/1", "asked", [simple]),  # its text never names it
        ],
        "c": [
            ("/turns/0", "asked", [{"name": "antigen"}]),
            ("/turns/1", "asked", [{"name": "compound interest"}]),
        ],
        "d": [("/turns/0", "asked", [{"name": "compound interest"}])],
        "e": [("/turns/0", "asked", [{"name": "income tax"}])],
    }
    for tid, turns in threads.items():  # one after another, on one clock
        store.put(tid, {"turns": turns, "opened": []}, now=float(next(ticks)))
        for path, kind, concepts in ideas[tid]:
            asyncio.run(mem.record(tid, path, kind, concepts))
    asyncio.run(mem.record("a", "/turns/0", "deeper", [{"name": "simple interest"}]))  # later

    client = TestClient(
        create_app(Conversation(store, None, memory=mem)), base_url="http://127.0.0.1"
    )
    got = client.get("/api/memory/topic", params={"q": "INTEREST"}).json()
    assert sorted(i["concept"] for i in got["ideas"]) == ["compound interest", "simple interest"]
    steps = [
        (s["thread"], s["path"], s["kinds"], sorted(i["concept"] for i in s["ideas"]), s["excerpt"])
        for s in got["steps"]
    ]
    # Newest first (the reverse of conversation, then place in it); each led by what it
    # said about the topic.
    assert steps[::-1] == [
        (
            "a",
            "/turns/0",
            ["asked", "deeper"],
            ["compound interest", "simple interest"],
            "Compound interest grows savings.",
        ),
        ("b", "/turns/0", ["asked"], ["simple interest"], "APR and simple interest differ."),
        # The sentence closest to the idea's summary, never the summary itself.
        ("b", "/turns/1", ["asked"], ["simple interest"], "It counts only the principal amount."),
        ("c", "/turns/1", ["asked"], ["compound interest"], "Unlike interest, it fades."),
        ("d", "/turns/0", ["asked"], ["compound interest"], "Card interest is high."),
    ]  # fmt: skip — and not "e": mentioning a word isn't exploring it
    assert [s["focus"] for s in got["steps"]][::-1] == [  # straight to what says it
        "/turns/0",
        "/turns/0",
        "/turns/1",
        "/turns/1/view/items/1",
        "/turns/0#p1",
    ]
    assert got["steps"][1]["asked"] == "Last?"
    assert client.get("/api/memory/topic", params={"q": " "}).json()["steps"] == []
    assert client.get("/api/memory/topic", params={"q": "zebra"}).json()["steps"] == []
    # Ideas match by name as you type, as the sidebar's search does.
    rest = client.get("/api/memory/topic", params={"q": "rest"}).json()["steps"]
    assert len(rest) == 5


def test_other_names_find_an_idea_but_never_merge_two(db) -> None:
    store = ThreadStore(db)
    store.put("a", {"turns": [], "opened": []}, now=1.0)
    mem = Memory(db)  # no embedder: names only
    moe = {"name": "Mixture of experts", "summary": "routing tokens to experts",
           "aka": ["MoE", "sparse experts", "mixture of experts", 7, ""]}  # fmt: skip
    (cid,) = asyncio.run(mem.record("a", "/turns/0", "asked", [moe]))
    found = asyncio.run(mem.matching("MOE"))
    assert [k["id"] for k in found] == [cid]
    assert found[0]["aka"] == ["MoE", "sparse experts"]  # not its own name, nor junk
    # Another idea named like one of its other names is its own idea: an other name is for
    # finding, not for deciding two ideas are the same.
    (other,) = asyncio.run(mem.record("a", "/turns/1", "asked", [{"name": "sparse experts"}]))
    assert other != cid


def test_a_name_merged_into_an_idea_finds_it(db) -> None:
    ThreadStore(db).put("a", {"turns": [], "opened": []}, now=1.0)
    mem = Memory(db, embedder=FakeEmbedder())
    (cid,) = asyncio.run(mem.record("a", "/turns/0", "asked", [{"name": "compound interest"}]))
    # 10° away: merged into it by meaning, so a search for the name it came as finds it.
    assert asyncio.run(mem.record("a", "/turns/1", "asked", [{"name": "compounding"}])) == [cid]
    assert [k["id"] for k in mem.named("compounding")] == [cid]


def test_a_step_never_shows_what_its_answer_did_not_say() -> None:
    from interactloop.explored import closest

    texts = [("Rates rise. Banks lend.", "#p0"), ("Only the principal counts here.", "#p1")]
    assert closest(texts, "simple interest: interest on the principal only") == (
        "Only the principal counts here.",
        "#p1",
    )
    assert closest(texts, "vaccines train antibodies") == ("", "")  # nothing close: nothing


def test_the_ideas_overview_is_topics_newest_first(db) -> None:
    import dataclasses

    from fastapi.testclient import TestClient

    from interactloop.app.server import create_app

    store = ThreadStore(db)
    for n, tid in enumerate("abc"):
        store.put(tid, {"turns": [], "opened": []}, now=float(n))
    ticks = iter(range(1_765_000_000, 1_765_000_100))
    mem = Memory(db, clock=lambda: float(next(ticks)))
    ci = {"name": "compound interest", "summary": "interest on interest"}
    asyncio.run(mem.record("a", "/turns/0", "asked", [ci, {"name": "APR"}]))
    asyncio.run(mem.record("a", "/turns/0/view/items/0/more/0", "deeper", [ci]))
    asyncio.run(mem.record("b", "/turns/0", "asked", [ci]))
    asyncio.run(mem.record("b", "/turns/0", "asked", [ci]))  # the same place again
    asyncio.run(mem.record("b", "/turns/1", "asked", [{"name": "rule of 72"}]))
    asyncio.run(mem.record("c", "/turns/0", "asked", [{"name": "antigen"}]))  # newest
    # Vectors as an embedder would have stored them (finance one way, vaccines another),
    # and a cutoff, as a tuned model has.
    angle = {"compound interest": 0, "APR": 20, "rule of 72": 10, "antigen": 90}
    for name, deg in angle.items():
        vec = [math.cos(math.radians(deg)), math.sin(math.radians(deg))]
        mem._db.execute(
            "UPDATE memory_concepts SET vector = ? WHERE name = ?", (json.dumps(vec), name)
        )
    mem._db.commit()
    mem.tuning = dataclasses.replace(mem.tuning, group=0.9)

    client = TestClient(
        create_app(Conversation(store, None, memory=mem)), base_url="http://127.0.0.1"
    )
    got = client.get("/api/memory/ideas").json()
    assert [(t["name"], [i["concept"] for i in t["ideas"]]) for t in got] == [
        ("antigen", ["antigen"]),  # newest first
        # Named for the idea in the most places; explored further first, then newest.
        ("compound interest", ["compound interest", "rule of 72", "APR"]),
    ]
    money = got[1]
    assert (money["places"], money["conversations"], money["explored"]) == (4, 2, True)
    assert [(i["places"], i["conversations"]) for i in money["ideas"]] == [(3, 2), (1, 1), (1, 1)]
    assert money["ideas"][0]["summary"] == "interest on interest"
    # A topic opens where its ideas were explored: by their ids, not by words.
    ids = [i["id"] for i in money["ideas"]]
    topic = client.get("/api/memory/topic", params={"ids": ",".join(ids)}).json()
    assert sorted(i["concept"] for i in topic["ideas"]) == [
        "APR",
        "compound interest",
        "rule of 72",
    ]
    assert topic["query"] == ""
    assert [
        (s["thread"], s["path"], [i["concept"] for i in s["ideas"]]) for s in topic["steps"]
    ] == [
        ("b", "/turns/1", ["rule of 72"]),  # newest first
        ("b", "/turns/0", ["compound interest"]),
        ("a", "/turns/0/view/items/0/more/0", ["compound interest"]),
        ("a", "/turns/0", ["compound interest", "APR"]),
    ]
    assert client.get("/api/memory/topic", params={"ids": ","}).json()["steps"] == []
    store.delete("b", now=2.0)  # a deleted conversation no longer counts
    money = client.get("/api/memory/ideas").json()[1]
    assert [i["concept"] for i in money["ideas"]] == ["compound interest", "APR"]
    assert (money["places"], money["conversations"]) == (2, 1)


def test_an_excerpt_from_a_list_is_the_item_without_its_marker() -> None:
    from interactloop.explored import excerpt, terms

    say = "Two costs:\n- rent is fixed\n2. compound interest grows"
    got = excerpt([(say, "#p0")], terms("compound interest", []))
    assert got == ("compound interest grows", "#p0")


def test_an_excerpt_never_cuts_math_in_half() -> None:
    from interactloop.explored import closest, excerpt, terms

    say = (
        "The formula is\n\\[ A = P(1 + r)^{t}. \\]\n"
        "After ten years \\( 1.05^{10} \\approx 1.63 \\), so compound interest wins. Done."
    )
    # A "." inside math doesn't end the sentence; the formula stays whole.
    got, _ = excerpt([(say, "#p0")], terms("compound interest", []))
    assert got == "After ten years \\( 1.05^{10} \\approx 1.63 \\), so compound interest wins."
    # Clipped around the mention, a formula at the edge is kept whole, not cut.
    long = "x " * 110 + "\\( a + b + c \\) and then compound interest " + "y " * 150
    got, _ = excerpt([(long, "")], terms("compound interest", []))
    assert got.count("\\(") == got.count("\\)") == 1
    assert got.startswith("…") and got.endswith("…")
    text = "w " * 115 + "\\( P(1+r)^t \\) is how compound interest grows"
    got, _ = closest([(text, "")], "compound interest grows")
    assert got.endswith("\\( P(1+r)^t \\)…")  # cut after the formula, not inside it

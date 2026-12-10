"""Figures on pages: listed with their captions, and looked at by the model."""

from __future__ import annotations

import asyncio

import pytest

from interactloop.conversation import Conversation
from interactloop.search import fetch_image, html_images, html_to_text, image_type
from tests.test_loop import StreamingLLM, collect, reply, run_input, store  # noqa: F401
from tests.test_research import _research
from tests.test_search import FakeFetch, ReactLLM, act, finish, needs_harness

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
ARCH = "Qwen4 architecture showing sparse attention and the n-gram table at layer 2"
BLOG = f"""<html><head><title>Qwen4 blog</title></head><body>
<p>Meet Qwen4.</p><img src="/img/avatar.png" alt="merve's avatar">
<img src="https://cdn.example/qwen4-arch.png" alt="{ARCH}">
<img src="https://cdn.example/qwen4-arch.png" alt="{ARCH}"><img src="data:image/png;base64,AA" alt="inline image here">
</body></html>"""


def test_a_pages_figures_are_listed_once_with_their_captions() -> None:
    assert html_images(BLOG, "https://blog.example/qwen4") == [
        {"text": ARCH, "url": "https://cdn.example/qwen4-arch.png"}
    ]


def test_an_image_is_recognized_by_its_bytes_not_its_header() -> None:
    assert image_type(PNG) == "image/png"
    assert image_type(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert image_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert image_type(b"<svg xmlns=...") is None


@pytest.mark.parametrize(
    ("got", "message"),
    [
        ({"status": 200, "body": b"<html>", "content_type": "image/png"}, "not a PNG"),
        ({"status": 200, "body": PNG, "truncated": True}, "over 5 MB"),
        ({"status": 404, "body": b""}, "HTTP 404"),
        ({"error": "example.com is on this machine or its network"}, "on this machine"),
    ],
)
def test_images_that_cant_be_shown_say_why(got, message) -> None:
    fetch = FakeFetch({"https://cdn.example/a.png": got})
    with pytest.raises(RuntimeError, match=message):
        asyncio.run(fetch_image("https://cdn.example/a.png", fetch))


def test_an_image_comes_back_as_bytes_and_type() -> None:
    fetch = FakeFetch({"https://cdn.example/a.png": {"status": 200, "body": PNG}})
    assert asyncio.run(fetch_image("https://cdn.example/a.png", fetch)) == (PNG, "image/png")


@needs_harness
def test_the_lookup_looks_at_a_figure_and_the_answer_cites_what_it_showed(store) -> None:  # noqa: F811
    agent = ReactLLM(
        act("look_at_image", url="https://cdn.example/nowhere.png"),  # not listed: refused
        act(
            "look_at_image",
            url="https://cdn.example/qwen4-arch.png",
            question="where does the n-gram table feed in?",
        ),
        "The n-gram lookup is added at layer 2 only, 8 rows per n-gram length.",  # the look
        finish("The figure shows the n-gram table added at layer 2 [2]."),
    )
    answer = StreamingLLM(reply("Layer 2 [2].", {}))
    fetch = FakeFetch(
        {
            "https://blog.example/qwen4": {
                "status": 200,
                "content_type": "text/html",
                "body": BLOG,
            },
            "https://cdn.example/qwen4-arch.png": {"status": 200, "body": PNG},
        }
    )
    collect(
        Conversation(store, _research(agent, answer, fetch)),
        run_input(
            message="read https://blog.example/qwen4 it has an image explaining the n-gram table"
        ),
    )
    # the page from the question was read first; the agent is told its figure
    read = agent.task(0)["READ"][0]
    assert read["figures"] == [{"text": ARCH, "url": "https://cdn.example/qwen4-arch.png"}]
    assert "only figures listed on pages you read" in agent.seen(1)
    # the model was shown the image itself, with the caption and the question
    look = agent.calls[2][0]["content"]
    assert look[0]["text"].startswith(f"Caption: {ARCH}\nWanted: where does the n-gram table")
    assert look[1]["type"] == "image" and look[1]["media_type"] == "image/png"
    # what it saw is a numbered source the answer gets
    import json

    given = json.loads(answer.calls[0]["messages"][0]["content"])
    figure = given["SOURCES"][1]
    assert figure["url"] == "https://cdn.example/qwen4-arch.png"
    assert figure["title"] == f"Figure: {ARCH}"
    assert "added at layer 2 only" in figure["content"]
    turn = store.get("t1")["turns"][0]
    assert [s["url"] for s in turn["sources"]][:2] == [
        "https://blog.example/qwen4",
        "https://cdn.example/qwen4-arch.png",
    ]


@needs_harness
def test_a_page_read_from_search_results_lists_its_figures(store) -> None:  # noqa: F811
    agent = ReactLLM(
        act("search", query="payrolls data", source="news"),
        act("read_page", url="https://n1.example"),
        finish("Found the figure."),
    )
    fetch = FakeFetch(
        {"https://n1.example": {"status": 200, "content_type": "text/html", "body": BLOG}}
    )
    collect(
        Conversation(store, _research(agent, StreamingLLM(reply("ok", {})), fetch)),
        run_input(message="Find the payrolls chart"),
    )
    seen = agent.seen(2)
    assert f"[image: {ARCH}]" in seen  # in the text, where it sits
    assert (
        "Figures on this page (look_at_image can see them):\n"
        f"- {ARCH}  https://cdn.example/qwen4-arch.png"
    ) in seen
    assert "avatar" not in seen


@needs_harness
def test_the_answer_gets_the_whole_page_and_the_agent_the_part_it_is_after(store) -> None:  # noqa: F811
    filler = "\n".join(
        f"<p>Benchmark {i}: strong results on task {i} in our evals.</p>" for i in range(180)
    )
    arch = "<p>The n-gram table is read at layer 2 and added through a gated residual.</p>"
    page = f"<html><body><h1>Qwen4</h1>{filler}{arch}{filler}</body></html>"
    agent = ReactLLM(
        act("search", query="payrolls data", source="news"),
        act("read_page", url="https://n1.example", look_for="n-gram table layer"),
        finish("Layer 2 [1]."),
    )
    answer = StreamingLLM(reply("Layer 2 [1].", {}))
    fetch = FakeFetch(
        {"https://n1.example": {"status": 200, "content_type": "text/html", "body": page}}
    )
    collect(
        Conversation(store, _research(agent, answer, fetch)),
        run_input(message="where is the qwen4 n-gram table read?"),
    )
    import json

    given = json.loads(answer.calls[0]["messages"][0]["content"])["SOURCES"][0]["content"]
    full = html_to_text(page)[1]
    assert 18_000 < len(full) <= 32_000 and given == full  # the whole page, as read
    seen = agent.seen(2)
    assert "added through a gated residual" in seen and len(seen) < 12_000

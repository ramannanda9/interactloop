"""Local files: what may be read, the files agent's loop, and citing what it read."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from interactloop.app.cli import describe_web
from interactloop.conversation import Conversation
from interactloop.files import FileError, LocalFiles, usable_root
from interactloop.llm import HarnessResponder
from interactloop.llm.search_agent import Gathered
from interactloop.search import WebSearch
from interactloop.settings import SearchConfig
from tests.test_loop import (
    StreamingLLM,
    collect,
    deltas,
    reply,
    run_input,
    store,  # noqa: F401 — fixture
)
from tests.test_search import AgentLLM, FakeSource, _r

# The files agent runs on agent-harness (>= 0.15, for the approver hook). CI installs only
# the dev extra until that release is on PyPI; these tests run wherever the harness is.
needs_harness = pytest.mark.skipif(
    importlib.util.find_spec("harness") is None, reason="agent-harness not installed"
)


def _project(root: Path, git: bool = False) -> Path:
    files = {
        "README.md": "# demo\nA tiny app.\n",
        "src/auth.py": "def login(user):\n    return check_password(user)\n\n"
        + "\n".join(f"# line {i}" for i in range(4, 400))
        + "\n",
        "src/app.py": "from src.auth import login\n",
        ".env": "SECRET=1\n",
        "keys/server.pem": "-----BEGIN-----\n",
        "CLAUDE.local.md": "private notes\n",
        "node_modules/x/index.js": "login()\n",
        "build/out.txt": "login\n",
        "logo.png": "\x00PNG",
        "ignored.log": "login\n",
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    if git:
        (root / ".gitignore").write_text("*.log\n")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root


@pytest.mark.parametrize("git", [False, True])
def test_only_project_files_are_listed(tmp_path, git) -> None:
    files = LocalFiles(_project(tmp_path, git))
    listed = files.files()
    assert {"README.md", "src/auth.py", "src/app.py", "logo.png"} <= set(listed)
    for private in (".env", "keys/server.pem", "CLAUDE.local.md", "node_modules/x/index.js"):
        assert private not in listed
    assert "build/out.txt" not in listed
    if git:  # .gitignore is honored inside a repo
        assert "ignored.log" not in listed


def test_grep_glob_and_read(tmp_path) -> None:
    files = LocalFiles(_project(tmp_path))
    hits = files.grep("LOGIN")
    assert ("src/auth.py", 1, "def login(user):") in hits
    assert all(p != "logo.png" for p, _, _ in hits)  # binary: skipped
    assert files.grep("login(", within="*.py")  # not a valid regex: plain text
    assert files.glob("*.py") == ["src/app.py", "src/auth.py"]
    assert files.glob("src/*") == ["src/app.py", "src/auth.py"]

    ex = files.read("src/auth.py")
    assert (ex.start, ex.end, ex.total) == (1, 200, 399)  # at most 200 lines
    assert files.read("./src/auth.py", 398, 900).text == "# line 398\n# line 399"


@pytest.mark.parametrize(
    "path", ["../outside.txt", "/etc/passwd", ".env", "keys/server.pem", "nope.py", "src/../.env"]
)
def test_nothing_outside_or_private_is_read(tmp_path, path) -> None:
    (tmp_path / "outside.txt").write_text("x")
    files = LocalFiles(_project(tmp_path / "proj"))
    with pytest.raises(FileError):
        files.read(path)


def test_a_symlink_out_of_the_folder_is_refused(tmp_path) -> None:
    (tmp_path / "secret.txt").write_text("x")
    root = _project(tmp_path / "proj")
    (root / "link.txt").symlink_to(tmp_path / "secret.txt")
    with pytest.raises(FileError):
        LocalFiles(root).read("link.txt")


def test_home_and_root_are_never_the_default(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "me")
    (tmp_path / "me" / "proj").mkdir(parents=True)
    assert usable_root(tmp_path / "me")[0] is None
    assert usable_root(tmp_path)[0] is None  # above home
    assert usable_root("/")[0] is None
    assert usable_root(tmp_path / "me" / "proj")[0] == (tmp_path / "me" / "proj").resolve()
    assert usable_root(tmp_path / "me", explicit=True)[0] is not None  # named with --root
    assert usable_root(tmp_path / "missing")[0] is None


# ── the files agent (an agent-harness ReAct agent) ────────────────────────────


class ReactLLM:
    """The files agent's model: one queued ReAct step per call; records what it saw."""

    def __init__(self, *steps) -> None:
        self.steps = [s if isinstance(s, str) else json.dumps(s) for s in steps]
        self.calls: list[list[dict]] = []
        self.last_usage = {"tokens_in": 100, "tokens_out": 20}

    async def complete(self, system, messages, **kwargs):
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


def _responder(answer, agent, root, **kw) -> HarnessResponder:
    return HarnessResponder(answer, files=LocalFiles(root), search_llm=agent, **kw)


def statuses(events) -> list[str]:
    return [d["value"] for d in deltas(events) if d["path"].endswith("/status")]


@needs_harness
def test_the_files_agent_looks_then_the_answer_cites_the_lines(store, tmp_path) -> None:  # noqa: F811
    root = _project(tmp_path)
    agent = ReactLLM(
        acts(("grep", {"pattern": "def login"}), ("read", {"path": "../../etc/passwd"})),
        act("read", path="src/auth.py", start=1, end=2),
        finish("`login` is in src/auth.py [1]."),
    )
    answer = StreamingLLM(reply("`login` checks the password [1] [5].", {"followups": []}))
    convo = Conversation(store, _responder(answer, agent, root))
    events = collect(convo, run_input(message="How does login work?"))

    task = agent.task()
    assert task["QUESTION"] == "How does login work?"
    assert task["FOLDER"]["name"] == root.name and "src/auth.py" in task["FOLDER"]["files"]
    assert "src/auth.py:1: def login(user):" in agent.seen(1)
    assert "outside" in agent.seen(1)  # ../../etc/passwd: refused, and told why
    assert statuses(events) == [
        f"Searching {root.name} for “def login”…",
        "Reading ../../etc/passwd…",
        "Reading src/auth.py…",
    ]
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert sent["SOURCES"] == [
        {
            "n": 1,
            "url": "/api/file?path=src/auth.py#L1",
            "title": "src/auth.py:1-2",
            "content": "def login(user):\n    return check_password(user)",
        }
    ]
    assert sent["FOLDER_NOTES"] == "`login` is in src/auth.py [1]."
    assert "excerpts of the person's own files" in answer.calls[0]["system"]
    turn = deltas(events)[-1]["value"]
    assert turn["say"] == "`login` checks the password [1]."  # [5] doesn't exist
    assert turn["sources"] == [
        {"n": 1, "url": "/api/file?path=src/auth.py#L1", "title": "src/auth.py:1-2"}
    ]


@needs_harness
def test_no_looking_when_the_question_isnt_about_the_folder(store, tmp_path) -> None:  # noqa: F811
    agent = ReactLLM(finish("not needed"))
    answer = StreamingLLM(reply("A mutex is a lock.", {"followups": []}))
    events = collect(
        Conversation(store, _responder(answer, agent, _project(tmp_path))),
        run_input(message="What's a mutex?"),
    )
    assert len(agent.calls) == 1
    assert statuses(events) == []
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert "SOURCES" not in sent and "FOLDER_NOTES" not in sent


def test_the_folder_toggle_off_reads_nothing(store, tmp_path) -> None:  # noqa: F811
    agent = ReactLLM()  # any call would fail: nothing queued
    answer = StreamingLLM(reply("Off.", {"followups": []}))
    collect(
        Conversation(store, _responder(answer, agent, _project(tmp_path))),
        run_input(message="How does login work?", files=False),
    )
    assert agent.calls == []


@needs_harness
def test_a_broken_agent_means_no_files_not_a_failed_answer(store, tmp_path) -> None:  # noqa: F811
    agent = ReactLLM("this is not json", "still not")
    answer = StreamingLLM(reply("From what I know.", {"followups": []}))
    events = collect(
        Conversation(store, _responder(answer, agent, _project(tmp_path))),
        run_input(message="How does login work?"),
    )
    assert deltas(events)[-1]["value"]["say"] == "From what I know."


@needs_harness
def test_reads_stop_at_the_budget(store, tmp_path) -> None:  # noqa: F811
    from interactloop.llm import files_agent

    root = _project(tmp_path)
    reads = [
        ("read", {"path": "src/auth.py", "start": i * 10 + 1, "end": i * 10 + 5}) for i in range(10)
    ]
    agent = ReactLLM(acts(*reads), finish("read a lot"))
    answer = StreamingLLM(reply("Ok.", {"followups": []}))
    collect(Conversation(store, _responder(answer, agent, root)), run_input(message="Read it all"))
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert len(sent["SOURCES"]) == files_agent.MAX_EXCERPTS
    assert "enough has been read" in agent.seen(1)


# ── "!": commands the person runs in the folder ───────────────────────────────


def _commands(answer, root) -> HarnessResponder:
    return HarnessResponder(answer, files=LocalFiles(root))


def errors(events) -> list[str]:
    return [e.message for e in events if e.type.value == "RUN_ERROR"]


def test_bang_runs_the_command_shows_its_output_then_explains(store, tmp_path) -> None:  # noqa: F811
    root = _project(tmp_path)
    answer = StreamingLLM(reply("It printed a greeting [1].", {"followups": []}))
    convo = Conversation(store, _commands(answer, root))
    events = collect(convo, run_input(message="! echo 'hello  there' from $PWD"))

    ops = deltas(events)
    status = next(d for d in ops if d["path"].endswith("/status"))
    assert status["value"] == "Running `echo 'hello  there' from $PWD`…"  # spaces kept
    output = next(d for d in ops if d["path"].endswith("/output"))
    expected = {
        "cmd": "echo 'hello  there' from $PWD",
        "text": f"hello  there from {root.resolve()}",  # ran in the folder
        "exit": 0,
        "cut": False,
    }
    assert output["value"] == expected
    first_text = next(i for i, e in enumerate(events) if e.type.value == "TEXT_MESSAGE_CONTENT")
    assert events.index(next(e for e in events if "output" in str(e))) < first_text

    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert sent["COMMAND"] == "echo 'hello  there' from $PWD"
    assert sent["QUESTION"].startswith("I ran `echo")
    assert sent["SOURCES"] == [
        {"n": 1, "title": "$ echo 'hello  there' from $PWD", "content": expected["text"]}
    ]
    assert "COMMAND, when present" in answer.calls[0]["system"]
    turn = store.get("t1")["turns"][0]
    assert turn["output"] == expected  # kept: it's still there after a reload
    assert turn["sources"] == [{"n": 1, "url": "", "title": "$ echo 'hello  there' from $PWD"}]


def test_a_failing_command_says_how_it_failed(store, tmp_path) -> None:  # noqa: F811
    answer = StreamingLLM(reply("No such file.", {"followups": []}))
    collect(
        Conversation(store, _commands(answer, _project(tmp_path))),
        run_input(message="! ls no-such-dir"),
    )
    out = store.get("t1")["turns"][0]["output"]
    assert out["exit"] != 0 and "no-such-dir" in out["text"]
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert sent["SOURCES"][0]["content"].endswith(f"(exit {out['exit']})")


def test_a_slow_command_is_stopped(tmp_path) -> None:
    import time

    files = LocalFiles(_project(tmp_path))
    t0 = time.monotonic()
    ran = asyncio.run(files.run("sleep 5; echo late", timeout=0.3))
    assert ran.exit is None and "stopped" in ran.output
    assert time.monotonic() - t0 < 2


def test_stop_stops_the_command_too(store, tmp_path) -> None:  # noqa: F811
    root = _project(tmp_path)
    convo = Conversation(store, _commands(StreamingLLM(), root))

    async def go():
        stream = convo.run(run_input(message="! sleep 1 && touch made.txt"))
        async for e in stream:
            if "Running" in str(e):
                break  # the page closed the stream: Stop
        await stream.aclose()
        await asyncio.sleep(1.5)

    asyncio.run(go())
    assert not (root / "made.txt").exists()


def test_bang_needs_the_folder(store, tmp_path) -> None:  # noqa: F811
    no_folder = Conversation(store, HarnessResponder(StreamingLLM()))
    assert "Start interactloop inside" in errors(collect(no_folder, run_input(message="! ls")))[0]
    convo = Conversation(store, _commands(StreamingLLM(), _project(tmp_path)))
    off = errors(collect(convo, run_input(thread="t2", message="! ls", files=False)))
    assert "off for this conversation" in off[0]
    empty = errors(collect(convo, run_input(thread="t3", message="!   ")))
    assert "Type a command" in empty[0]


def test_follow_ups_see_the_output(store, tmp_path) -> None:  # noqa: F811
    answer = StreamingLLM(
        reply("Two lines.", {"followups": []}), reply("The second.", {"followups": []})
    )
    convo = Conversation(store, _commands(answer, _project(tmp_path)))
    collect(convo, run_input(message="! printf 'a\\nb'"))
    collect(convo, run_input(message="Which line is last?", files=False))  # no files agent
    sent = json.loads(answer.calls[1]["messages"][0]["content"])
    assert sent["CONVERSATION"][-1]["output"] == "a\nb"


SUGGEST = {"followups": [], "commands": ["! git log -3", "$ git blame x.py", "rm\n-rf"]}


@needs_harness
def test_suggested_commands_are_kept_with_a_folder(store, tmp_path) -> None:  # noqa: F811
    answer = StreamingLLM(reply("History would help.", SUGGEST))
    agent = ReactLLM(finish("not needed"))
    collect(
        Conversation(store, _responder(answer, agent, _project(tmp_path))),
        run_input(message="Why is it like this?"),
    )
    # One line each, without a "!" or "$" in front: the chip adds "! " itself.
    assert store.get("t1")["turns"][0]["commands"] == ["git log -3", "git blame x.py"]


def test_no_suggested_commands_without_a_folder(store) -> None:  # noqa: F811
    answer = StreamingLLM(reply("History would help.", SUGGEST))
    collect(Conversation(store, HarnessResponder(answer)), run_input(message="Why?"))
    assert "commands" not in store.get("t1")["turns"][0]  # nowhere to run them
    assert "COMMAND, when present" not in answer.calls[0]["system"]


def test_gathered_then_shifts_the_second_ones_numbers() -> None:
    a = Gathered(sources=[{"url": "a"}], searches=["x"], folder_notes="n")
    b = Gathered(sources=[{"url": "b"}, {"url": "c"}], findings=[{"fact": "f", "from": [2]}])
    both = a.then(b)
    assert [s["url"] for s in both.sources] == ["a", "b", "c"]
    assert both.findings == [{"fact": "f", "from": [3]}]
    assert both.folder_notes == "n"
    assert a.then(Gathered()).findings is None


@needs_harness
def test_files_then_web_sources_are_numbered_in_order(store, tmp_path) -> None:  # noqa: F811
    source = FakeSource("news", {"auth library cve": [_r(1)]})
    files_llm = ReactLLM(act("read", path="README.md"), finish("README read [1]"))
    search_llm = AgentLLM(
        {"search": [{"q": "auth library cve", "source": "news"}]},
        {"findings": [{"fact": "A CVE was filed.", "from": [1]}]},  # web's own numbering
    )
    answer = StreamingLLM(reply("The app [1]; the CVE [2].", {"followups": []}))
    cfg = SearchConfig()
    responder = HarnessResponder(
        answer,
        search=WebSearch(cfg, [source]),
        config=cfg,
        search_llm=search_llm,
        files=LocalFiles(_project(tmp_path)),
    )
    responder.files_agent._llm = files_llm  # one model per agent, to script them apart
    collect(Conversation(store, responder), run_input(message="Is our auth library affected?"))
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert [s["n"] for s in sent["SOURCES"]] == [1, 2]
    assert sent["SOURCES"][0]["content"].startswith("# demo")  # code is never digested away
    assert sent["FINDINGS"] == [{"fact": "A CVE was filed.", "from": [2]}]


def test_startup_line_names_the_folder(tmp_path) -> None:
    responder = HarnessResponder(StreamingLLM(), files=LocalFiles(_project(tmp_path)))
    convo = Conversation(None, responder)  # type: ignore[arg-type]
    assert describe_web(convo).endswith(f"; files: {tmp_path.name}")
    assert responder.describe()["folder"] == tmp_path.name


# ── the file page ─────────────────────────────────────────────────────────────


def test_cited_files_open_only_from_this_machine(store, tmp_path) -> None:  # noqa: F811
    httpx = pytest.importorskip("httpx")
    from interactloop.app.server import create_app

    responder = HarnessResponder(StreamingLLM(), files=LocalFiles(_project(tmp_path)))
    app = create_app(Conversation(store, responder))

    async def get(host: str, path: str):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{host}") as c:
            return await c.get("/api/file", params={"path": path})

    import asyncio

    ok = asyncio.run(get("127.0.0.1:8765", "src/auth.py"))
    assert ok.status_code == 200
    assert '<tr id="L1">' in ok.text and "def login(user):" in ok.text
    assert asyncio.run(get("evil.example", "src/auth.py")).status_code == 403
    assert asyncio.run(get("localhost", ".env")).status_code == 404
    assert asyncio.run(get("localhost", "../x")).status_code == 404

    info = asyncio.run(_info(app, httpx))
    assert info["web"]["folder"] == tmp_path.name


async def _info(app, httpx):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as c:
        return (await c.get("/api/info")).json()


def test_only_this_machine_and_never_another_sites_page(store) -> None:  # noqa: F811
    """Commands typed with "!" run on this machine, so a page elsewhere must not be able to
    send one: not by pointing its own domain at 127.0.0.1 (Host), nor by posting from
    another site (Origin)."""
    httpx = pytest.importorskip("httpx")
    from interactloop.app.server import create_app

    app = create_app(Conversation(store, HarnessResponder(StreamingLLM())))

    async def call(method: str, host: str, **headers):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{host}") as c:
            body = {"title": "x"} if method == "PATCH" else None
            return (
                await c.request(method, "/api/threads/t1", json=body, headers=headers)
            ).status_code

    assert asyncio.run(call("GET", "127.0.0.1:8765")) == 200
    assert asyncio.run(call("GET", "localhost:8765")) == 200
    assert asyncio.run(call("GET", "evil.example:8765")) == 403  # DNS rebinding
    assert asyncio.run(call("PATCH", "127.0.0.1:8765", origin="http://evil.example")) == 403
    assert asyncio.run(call("PATCH", "127.0.0.1:8765", origin="http://127.0.0.1:8765")) == 404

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


# ── commands need the person's approval ───────────────────────────────────────


def _run_answering(convo, inp, decide):
    """Run, answering each approval request with decide(request) -> (decision, text)."""
    responder = convo.responder

    async def go():
        events, asked = [], []
        async for e in convo.run(inp):
            events.append(e)
            d = e.model_dump(mode="json", exclude_none=True)
            if d["type"] == "STATE_DELTA" and d["delta"][0]["path"].endswith("/approval"):
                req = d["delta"][0].get("value")
                if req:
                    asked.append(req)
                    decision, text = decide(req)
                    if decision is not None:
                        assert responder.approvals.answer(req["id"], decision, text)
        return events, asked

    return asyncio.run(go())


@pytest.fixture
def no_session_allows():
    from harness import hitl

    saved = set(hitl._session_allowed)
    hitl._session_allowed.clear()
    yield
    hitl._session_allowed.clear()
    hitl._session_allowed.update(saved)


def _shell_agent(cmd: str, *more) -> ReactLLM:
    return ReactLLM(act("shell", cmd=cmd), *more, finish("done"))


@needs_harness
def test_a_command_runs_only_once_allowed_and_its_output_is_a_source(
    store,  # noqa: F811
    tmp_path,
    no_session_allows,
) -> None:
    root = _project(tmp_path)
    agent = _shell_agent("echo hello from $PWD")
    answer = StreamingLLM(reply("It printed hello [1].", {"followups": []}))
    convo = Conversation(store, _responder(answer, agent, root))
    events, asked = _run_answering(convo, run_input(message="Run echo"), lambda r: ("once", ""))

    assert asked == [
        {
            "id": asked[0]["id"],
            "tool": "shell",
            "cmd": "echo hello from $PWD",
            "word": "echo",
            "folder": root.name,
        }
    ]
    paths = [(d["op"], d["path"]) for d in deltas(events)]
    assert ("remove", "/turns/0/approval") in paths  # the card goes once answered
    sent = json.loads(answer.calls[0]["messages"][0]["content"])
    assert sent["SOURCES"][0]["title"] == "$ echo hello from $PWD"
    assert sent["SOURCES"][0]["content"] == f"hello from {root.resolve()}"  # ran in the folder
    assert deltas(events)[-1]["value"]["sources"] == [
        {"n": 1, "url": "", "title": "$ echo hello from $PWD"}
    ]


@needs_harness
def test_a_refused_command_never_runs(store, tmp_path, no_session_allows) -> None:  # noqa: F811
    root = _project(tmp_path)
    agent = _shell_agent("touch made.txt")
    answer = StreamingLLM(reply("Not run.", {"followups": []}))
    convo = Conversation(store, _responder(answer, agent, root))
    _run_answering(convo, run_input(message="Make a file"), lambda r: ("no", ""))
    assert not (root / "made.txt").exists()
    assert "rejected by human" in agent.seen(1).lower()


@needs_harness
def test_do_this_instead_steers_the_agent(store, tmp_path, no_session_allows) -> None:  # noqa: F811
    root = _project(tmp_path)
    agent = _shell_agent("touch made.txt")
    answer = StreamingLLM(reply("Ok.", {"followups": []}))
    convo = Conversation(store, _responder(answer, agent, root))
    _run_answering(convo, run_input(message="x"), lambda r: ("instead", "just read the README"))
    assert not (root / "made.txt").exists()
    assert "just read the README" in agent.seen(1)


@needs_harness
def test_allowing_a_command_word_for_the_session(store, tmp_path, no_session_allows) -> None:  # noqa: F811
    root = _project(tmp_path)
    agent = ReactLLM(
        act("shell", cmd="echo one"),
        act("shell", cmd="echo two"),
        act("shell", cmd="ls"),
        finish("done"),
    )
    answer = StreamingLLM(reply("Ok.", {"followups": []}))
    convo = Conversation(store, _responder(answer, agent, root))
    _, asked = _run_answering(
        convo, run_input(message="x"), lambda r: ("session" if r["word"] == "echo" else "no", "")
    )
    assert [r["cmd"] for r in asked] == ["echo one", "ls"]  # "echo two" didn't ask again


@needs_harness
def test_a_compound_command_is_never_offered_for_the_session(
    store,  # noqa: F811
    tmp_path,
    no_session_allows,
) -> None:
    root = _project(tmp_path)
    agent = ReactLLM(
        act("shell", cmd="git log; touch made.txt"),
        act("shell", cmd="git status && touch made.txt"),
        finish("done"),
    )
    convo = Conversation(store, _responder(StreamingLLM(reply("Ok.", {})), agent, root))
    _, asked = _run_answering(convo, run_input(message="x"), lambda r: ("session", ""))
    assert [r["word"] for r in asked] == ["", ""]  # the page offers no session allow
    # Even "allowed for the session", the first compound command covered only itself:
    assert [r["cmd"] for r in asked] == ["git log; touch made.txt", "git status && touch made.txt"]


@needs_harness
def test_stop_while_waiting_for_approval_runs_nothing(store, tmp_path, no_session_allows) -> None:  # noqa: F811
    root = _project(tmp_path)
    agent = _shell_agent("touch made.txt")
    responder = _responder(StreamingLLM(), agent, root)
    convo = Conversation(store, responder)

    async def go():
        stream = convo.run(run_input(message="x"))
        async for e in stream:
            d = e.model_dump(mode="json", exclude_none=True)
            if d["type"] == "STATE_DELTA" and d["delta"][0]["path"].endswith("/approval"):
                break  # the page closed the stream: Stop
        await stream.aclose()
        await asyncio.sleep(0.05)
        return list(responder.approvals._waiting)

    assert asyncio.run(go()) == []  # nothing left waiting
    assert not (root / "made.txt").exists()


@needs_harness
def test_an_unknown_or_answered_approval_is_refused(tmp_path) -> None:
    from interactloop.llm.files_agent import Approvals

    approvals = Approvals()
    assert approvals.answer("nope", "once") is False

    async def go():
        fut = approvals.open("a1")
        assert approvals.answer("a1", "once") is True
        assert approvals.answer("a1", "once") is False  # only once
        return (await fut).approved

    assert asyncio.run(go()) is True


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

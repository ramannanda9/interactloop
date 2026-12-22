"""The interaction loop: ask → an answer (text, and a view when one helps) → poke at it →
it goes deeper in place.

Each run speaks AG-UI (https://docs.ag-ui.com): the thread's state is a JSON document
`{"turns": [...], "opened": [...]}`. A run sends a STATE_SNAPSHOT, a STATE_DELTA that
adds a pending slot, streams the spoken line as TEXT_MESSAGE_* events, then a
STATE_DELTA that fills the slot with the validated view. Questions about an item ("go deeper", or anything
typed in the item's own box) append to that item's `more` list
(`.../items/2/more/0`), so depth grows where it was asked. An answer can carry code; when
it corrects code shown earlier, `fixes` holds that code's path so the client can mark the
changed lines.

Threads persist in one local SQLite file. Nothing here knows about any one LLM: a
responder only has to yield ("say", delta)* then ("answer", {...}).
"""

from __future__ import annotations

import copy
import json
import logging
import re
import sqlite3
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Protocol

from ag_ui.core import (
    BaseEvent,
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)

log = logging.getLogger(__name__)

HISTORY_TURNS = 6
MAX_OUTPUT_IN_HISTORY = 1500  # of a "!" command's output, for follow-up questions
UNDO_SECONDS = 60  # a deleted thread can be restored this long, then it is purged
MAX_TITLE = 80
MAX_OPENED = 12
MAX_QUESTION = 2000
MAX_SELECTION = 300
MAX_ITEM_QUESTION = 500
CODE_TURNS = 2  # recent turns whose code the model sees in full
MAX_CODE_CONTEXT = 8000  # characters of earlier code per request

# A tappable item: one of the lists a view is made of, at any nesting depth.
_ITEM_PATH = re.compile(
    r"^/turns/\d+(?:/view|/(?:more|panels|sections|items|rows|children|notes|nodes|edges|points|bars|parts)"
    r"/\d+)*$"
)
_ITEM_LISTS = {"items", "rows", "children", "notes", "nodes", "edges", "points", "parts"}


class Responder(Protocol):
    def respond(
        self, payload: dict[str, Any], web: bool = True, files: bool = True, recall: Any = None
    ) -> AsyncIterator[tuple[str, Any]]: ...


class RunError(ValueError):
    """Bad input for a run (shown to the person, not a crash)."""


# ── storage ───────────────────────────────────────────────────────────────────


class ThreadStore:
    """Threads in one SQLite file. Titles come from the first question until renamed.
    Deleting hides a thread at once and purges it after UNDO_SECONDS (restore before then)."""

    def __init__(self, path: str | Path) -> None:
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        # Any case, any script: SQLite's own lower() only knows ASCII.
        self._db.create_function("fold", 1, str.casefold, deterministic=True)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS threads ("
            " id TEXT PRIMARY KEY, title TEXT NOT NULL, state TEXT NOT NULL, updated REAL NOT NULL)"
        )
        have = {row[1] for row in self._db.execute("PRAGMA table_info(threads)")}
        if "renamed" not in have:  # databases from before rename/delete
            self._db.execute("ALTER TABLE threads ADD COLUMN renamed INTEGER NOT NULL DEFAULT 0")
        if "deleted" not in have:
            self._db.execute("ALTER TABLE threads ADD COLUMN deleted REAL")
        self._db.commit()

    def get(self, thread_id: str) -> dict[str, Any]:
        row = self._db.execute(
            "SELECT state FROM threads WHERE id = ? AND deleted IS NULL", (thread_id,)
        ).fetchone()
        return json.loads(row[0]) if row else empty_state()

    def put(self, thread_id: str, state: dict[str, Any], now: float) -> None:
        title = state["turns"][0]["ask"][:MAX_TITLE] if state["turns"] else "New conversation"
        self._db.execute(
            "INSERT INTO threads (id, title, state, updated) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET"
            " title = CASE WHEN threads.renamed THEN threads.title ELSE excluded.title END,"
            " state = excluded.state, updated = excluded.updated",
            (thread_id, title, json.dumps(state), now),
        )
        self._db.commit()

    def list(self, now: float, limit: int = 50, query: str = "") -> list[dict[str, Any]]:
        """The latest conversations; with `query`, of all those whose title contains it."""
        self._purge(now)
        rows = self._db.execute(
            "SELECT id, title, updated FROM threads"
            " WHERE deleted IS NULL AND instr(fold(title), fold(?))"
            " ORDER BY updated DESC LIMIT ?",
            (query.strip(), limit),
        ).fetchall()
        return [{"id": i, "title": t, "updated": u} for i, t, u in rows]

    def rename(self, thread_id: str, title: str) -> bool:
        title = re.sub(r"\s+", " ", title).strip()[:MAX_TITLE]
        if not title:
            return False
        cur = self._db.execute(
            "UPDATE threads SET title = ?, renamed = 1 WHERE id = ? AND deleted IS NULL",
            (title, thread_id),
        )
        self._db.commit()
        return cur.rowcount == 1

    def delete(self, thread_id: str, now: float) -> bool:
        cur = self._db.execute(
            "UPDATE threads SET deleted = ? WHERE id = ? AND deleted IS NULL", (now, thread_id)
        )
        self._purge(now)
        return cur.rowcount == 1

    def restore(self, thread_id: str, now: float) -> bool:
        self._purge(now)
        cur = self._db.execute("UPDATE threads SET deleted = NULL WHERE id = ?", (thread_id,))
        self._db.commit()
        return cur.rowcount == 1

    def _purge(self, now: float) -> None:
        self._db.execute(
            "DELETE FROM threads WHERE deleted IS NOT NULL AND deleted < ?", (now - UNDO_SECONDS,)
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()


def empty_state() -> dict[str, Any]:
    return {"turns": [], "opened": []}


# ── the loop ──────────────────────────────────────────────────────────────────


class Conversation:
    def __init__(
        self, store: ThreadStore, responder: Responder | None, clock=time.time, memory: Any = None
    ) -> None:
        self.store = store
        self.responder = responder
        self._now = clock
        self.memory = memory  # interactloop.memory.Memory: ideas met in other conversations

    async def run(self, inp: RunAgentInput) -> AsyncIterator[BaseEvent]:
        """One AG-UI run. Always ends with RUN_FINISHED or RUN_ERROR."""
        thread_id, run_id = inp.thread_id, inp.run_id
        yield RunStartedEvent(type=EventType.RUN_STARTED, thread_id=thread_id, run_id=run_id)
        state = self.store.get(thread_id)
        yield StateSnapshotEvent(type=EventType.STATE_SNAPSHOT, snapshot=state)

        pending: str | None = None
        try:
            if self.responder is None:
                raise RunError(
                    "No LLM is configured. Restart with `interactloop serve --provider …`."
                )
            props = inp.forwarded_props if isinstance(inp.forwarded_props, dict) else {}
            tapped = _note_opened(state, props.get("opened"))
            slot, entry, payload = self._plan(state, inp, props)
            # Ideas from other conversations: the model sees what they were, the links to
            # where they came up stay here, for the ones the answer says it built on.
            familiar = await self._familiar(payload, thread_id)
            links = {f["concept"].lower(): f.pop("link") for f in familiar}
            if familiar:
                payload["FAMILIAR"] = familiar
            if topics := self._topics():
                payload["TOPICS"] = topics  # to put new ideas under, rather than new names

            parent = slot.rpartition("/")[0]
            if not _exists(state, parent):  # an item's first question creates its list
                _set(state, parent, [])
                yield _delta("add", parent, [])
                pending = parent
            yield _delta("add", slot, {**entry, "pending": True})
            pending = pending or slot
            message_id = f"msg-{run_id}"
            yield TextMessageStartEvent(
                type=EventType.TEXT_MESSAGE_START, message_id=message_id, role="assistant"
            )
            answer = None
            web = props.get("web") is not False  # the conversation's web toggle
            files = props.get("files") is not False  # and its folder toggle
            if payload.get("COMMAND") and not (files and getattr(self.responder, "files", None)):
                raise RunError(
                    "“!” runs a command in your project folder. Start interactloop inside"
                    " the project (or with --root), and turn the folder on."
                    if files
                    else "“!” runs a command in your project folder, which is off for this"
                    " conversation: turn it on with the folder button."
                )
            recall = None
            if self.memory is not None and not payload.get("COMMAND"):
                from interactloop.recall import Recall  # it reads threads through this module

                recall = Recall(self.store, self.memory, thread_id, self._now)
            async for kind, value in self.responder.respond(
                payload, web=web, files=files, recall=recall
            ):
                if kind == "say":
                    yield TextMessageContentEvent(
                        type=EventType.TEXT_MESSAGE_CONTENT, message_id=message_id, delta=value
                    )
                elif kind == "status":  # "Searching the web for …" on the pending slot
                    yield _delta("add", f"{slot}/status", value)
                elif kind == "output":  # what a "!" command printed, shown before the answer
                    yield _delta("add", f"{slot}/output", value)
                else:
                    answer = value
            yield TextMessageEndEvent(type=EventType.TEXT_MESSAGE_END, message_id=message_id)
            if answer is None:
                raise RunError("the model returned no answer")

            if answer.get("fixes") and not _has_code(state, answer["fixes"]):
                answer = {k: v for k, v in answer.items() if k != "fixes"}
            concepts = answer.pop("concepts", None) or []
            if answer.get("recalled"):
                # A recap retells earlier conversations: nothing was explored here, so
                # no idea is added or counted again (and none gets a topic from it). It
                # stays marked, so a later recall doesn't find the retelling.
                concepts = []
            built_on = [links[n.lower()] | {"concept": n} for n in answer.pop("built_on", None) or []
                        if n.lower() in links]  # fmt: skip
            if built_on:
                answer["builds_on"] = built_on
            done = {**entry, **answer}
            _set(state, slot, done)
            self.store.put(thread_id, state, self._now())
            pending = None
            yield _delta("replace", slot, done)
            yield RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id=thread_id, run_id=run_id)
        except Exception as exc:  # noqa: BLE001 — every failure must reach the client
            if pending is not None:
                yield _delta("remove", pending)
            yield RunErrorEvent(type=EventType.RUN_ERROR, message=_describe(exc))
            return
        # After the answer is on screen: what it explained and what they opened, for later
        # conversations. Never a reason for the run to fail.
        if self.memory is not None:
            action = str(props.get("action") or "ask")
            kind = {"deeper": "deeper", "explain": "explain"}.get(action, "asked")
            try:
                for path in tapped:
                    item = _item_at(state, path)
                    await self.memory.opened(thread_id, path, item["label"], item["detail"])
                if concepts:
                    await self.memory.record(thread_id, slot, kind, concepts)
            except Exception:
                log.warning("couldn't remember this turn", exc_info=True)

    def _topics(self) -> list[str]:
        """The topics ideas were put under so far; none when that fails."""
        if self.memory is None:
            return []
        try:
            return self.memory.topic_names()
        except Exception:  # memory is never a reason for the answer to fail
            log.warning("couldn't read the topics", exc_info=True)
            return []

    async def _familiar(self, payload: dict[str, Any], thread_id: str) -> list[dict[str, Any]]:
        """Ideas from other conversations this request bears on (none for a "!" command)."""
        if self.memory is None or payload.get("COMMAND"):
            return []
        deeper = payload.get("DEEPER") or {}
        text = str(payload.get("QUESTION") or "") or " ".join(
            str(deeper.get(k) or "") for k in ("item", "detail", "question")
        )
        try:
            return await self.memory.familiar(text, thread_id)
        except Exception:
            log.warning("couldn't look up earlier conversations", exc_info=True)
            return []

    # ── building the request ──────────────────────────────────────────────────

    def _plan(
        self, state: dict, inp: RunAgentInput, props: dict
    ) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """→ (JSON pointer of the new slot, what goes in it now, payload for the model)."""
        action = str(props.get("action") or "ask")
        context: dict[str, Any] = {
            "TODAY": time.strftime("%A, %d %B %Y", time.localtime(self._now())),
            "CONVERSATION": _history(state),
            "OPENED": [_label_at(state, p) for p in state["opened"] if _label_at(state, p)],
        }
        if pages := _pages_seen(state):
            context["PAGES_SEEN"] = pages  # for the lookup only: links it may open again
        first = str(props.get("path") or "") if action == "deeper" else ""
        if code := _code_context(state, first):
            context["CODE"] = code
        if action == "deeper":
            path = str(props.get("path") or "")
            item = _item_at(state, path)
            question = re.sub(r"\s+", " ", str(props.get("question") or "")).strip()
            question = question[:MAX_ITEM_QUESTION]
            turn = state["turns"][int(path.split("/")[2])]
            more = item.get("more") or []
            deeper: dict[str, Any] = {
                "item": item["label"],
                "detail": item["detail"],
                "inside": _outline(_resolve(state, path[: path.rindex("/view") + 5])),
                "original_question": turn["ask"],
                "already_answered_here": [_summary(m) for m in more],
            }
            if cited := _cited_links(state, path, item):
                deeper["read"] = cited  # the articles behind it: read them this time
            entry: dict[str, Any] = {"id": _id(), "say": "", "at": round(self._now(), 3)}
            if question:
                deeper["question"] = entry["ask"] = question
            return f"{path}/more/{len(more)}", entry, {**context, "DEEPER": deeper}

        if action == "explain":
            text = _clean(props.get("text"), MAX_SELECTION)
            path = str(props.get("path") or "")
            where = ""
            if path:
                turn = state["turns"][int(_item_or_turn(state, path).split("/")[2])]
                where = f" (in the answer to “{turn['ask']}”)"
            ask = f"What does “{text}” mean here?"
            payload = {**context, "QUESTION": ask + where}
        else:
            ask = _clean(_last_user_text(inp), MAX_QUESTION)
            payload = {**context, "QUESTION": ask}
            if ask.startswith("!"):  # a command to run in the folder, then explain
                # Exactly as typed: collapsing spaces would change `grep "a  b"`.
                command = _last_user_text(inp).strip()[1:].strip()[:MAX_QUESTION]
                if not command:
                    raise RunError("Type a command after “!”, like ! git log --oneline -5")
                payload["COMMAND"] = command
                payload["QUESTION"] = (
                    f"I ran `{command}` in my project folder. What does the output tell me?"
                )

        slot = f"/turns/{len(state['turns'])}"
        return slot, {"id": _id(), "ask": ask, "say": "", "at": round(self._now(), 3)}, payload


# ── state helpers ─────────────────────────────────────────────────────────────


def _delta(op: str, path: str, value: Any = None) -> StateDeltaEvent:
    patch: dict[str, Any] = {"op": op, "path": path}
    if op != "remove":
        patch["value"] = copy.deepcopy(value)
    return StateDeltaEvent(type=EventType.STATE_DELTA, delta=[patch])


def _exists(state: dict, path: str) -> bool:
    try:
        _resolve(state, path)
    except RunError:
        return False
    return True


def _resolve(state: dict, path: str) -> Any:
    node: Any = state
    for part in path.strip("/").split("/"):
        if isinstance(node, list):
            if not part.isdigit() or int(part) >= len(node):
                raise RunError(f"nothing at {path}")
            node = node[int(part)]
        elif isinstance(node, dict) and part in node:
            node = node[part]
        else:
            raise RunError(f"nothing at {path}")
    return node


def _set(state: dict, path: str, value: Any) -> None:
    parent_path, _, key = path.rpartition("/")
    parent = _resolve(state, parent_path) if parent_path else state
    if isinstance(parent, list):
        idx = int(key)
        if idx == len(parent):
            parent.append(value)
        else:
            parent[idx] = value
    else:
        parent[key] = value


def _item_at(state: dict, path: str) -> dict:
    if not _ITEM_PATH.match(path) or path.rsplit("/", 2)[-2] not in _ITEM_LISTS:
        raise RunError(f"not a tappable item: {path!r}")
    item = _resolve(state, path)
    if not isinstance(item, dict) or "label" not in item or "detail" not in item:
        raise RunError(f"not a tappable item: {path!r}")
    return item


_CITE = re.compile(r"\[(\d+)\]")


def _cited_links(state: dict, path: str, item: dict) -> list[str]:
    """Links of the web sources an item cites ([n] in its label or detail), in order. Its
    numbers belong to the nearest answer above it (the turn, or a "more" entry) that has
    sources. The first answer saw only search snippets; going deeper reads the pages."""
    parts = path.strip("/").split("/")
    sources: list[dict] = []
    for end in range(len(parts) - 1, 1, -1):
        node = _resolve(state, "/" + "/".join(parts[:end]))
        if isinstance(node, dict) and node.get("sources"):
            sources = node["sources"]
            break
    by_n = {s.get("n"): str(s.get("url") or "") for s in sources}
    links: list[str] = []
    for n in _CITE.findall(f"{item['label']} {item['detail']}"):
        url = by_n.get(int(n), "")
        if url.startswith(("http://", "https://")) and url not in links:
            links.append(url)
    return links


def _item_or_turn(state: dict, path: str) -> str:
    if re.fullmatch(r"/turns/\d+", path):
        _resolve(state, path)
        return path
    _item_at(state, path)
    return path


def describe_place(state: dict, path: str) -> dict[str, str]:
    """What happened at a place, in words, for a trail of where an idea came up:
    `asked`, the question (or, for an item opened, its label); `under`, the item a
    question was asked about; `start`, the conversation's question it all grew from.
    Empty strings for a place that no longer exists."""
    out = {"asked": "", "under": "", "start": ""}
    parts = path.strip("/").split("/")
    if len(parts) < 2 or parts[0] != "turns" or not parts[1].isdigit():
        return out
    try:
        out["start"] = str(_resolve(state, f"/turns/{parts[1]}").get("ask") or "")
        node = _resolve(state, path)
    except (RunError, AttributeError):
        return out
    if not isinstance(node, dict):
        return out
    if len(parts) >= 2 and parts[-2] == "more":  # a question asked about an item
        item = _resolve(state, path.rsplit("/", 2)[0])
        out["under"] = str(item.get("label") or "") if isinstance(item, dict) else ""
        out["asked"] = str(node.get("ask") or "")
    elif "label" in node:  # an item opened
        out["asked"] = str(node["label"])
    else:  # a turn
        out["asked"] = str(node.get("ask") or "")
    return out


def _label_at(state: dict, path: str) -> str | None:
    try:
        return _item_at(state, path)["label"]
    except RunError:
        return None


def _note_opened(state: dict, paths: Any) -> list[str]:
    """Items the person tapped open since the last run — the quiet signal of interest.
    → the ones new this time."""
    if not isinstance(paths, list):
        return []
    new: list[str] = []
    for p in paths:
        if isinstance(p, str) and p not in state["opened"] and _label_at(state, p):
            state["opened"].append(p)
            new.append(p)
    del state["opened"][:-MAX_OPENED]
    return new


MAX_PAGES_SEEN = 20


def _pages_seen(node: Any, found: dict[str, str] | None = None) -> list[dict[str, str]]:
    """Web pages that answers in this conversation cited, newest last: "read the Hugging
    Face page" can then open the one an earlier answer used instead of searching again."""
    top = found is None
    found = {} if found is None else found
    if isinstance(node, list):
        for child in node:
            _pages_seen(child, found)
    elif isinstance(node, dict):
        for src in node.get("sources") or []:
            url = str(src.get("url") or "") if isinstance(src, dict) else ""
            if url.startswith(("http://", "https://")):
                found.pop(url, None)
                found[url] = str(src.get("title") or url)[:120]
        for key, child in node.items():
            if key != "sources":
                _pages_seen(child, found)
    if not top:
        return []
    return [{"title": t, "url": u} for u, t in list(found.items())[-MAX_PAGES_SEEN:]]


def _history(state: dict) -> list[dict[str, Any]]:
    return [_summary(turn) for turn in state["turns"][-HISTORY_TURNS:]]


def _summary(answer: dict) -> dict[str, Any]:
    out: dict[str, Any] = {"answered": answer["say"]}
    if answer.get("ask"):
        out = {"asked": answer["ask"], **out}
    if answer.get("view"):
        out["showed"] = _outline(answer["view"])
    if answer.get("code"):
        out["code"] = "shown below the text" + (" (a fix)" if answer.get("fixes") else "")
    if answer.get("sources"):  # what its [n] meant: otherwise they read as made up
        out["cited"] = {str(src["n"]): src["title"] for src in answer["sources"] if src.get("n")}
    if answer.get("output"):  # a "!" command: follow-ups are usually about its output
        out["output"] = str(answer["output"].get("text") or "")[:MAX_OUTPUT_IN_HISTORY]
    return out


def _code_nodes(node: Any, path: str) -> list[tuple[str, dict]]:
    """Every answer or item under `path` that shows code, in reading order."""
    found: list[tuple[str, dict]] = []
    if isinstance(node, list):
        for i, child in enumerate(node):
            found += _code_nodes(child, f"{path}/{i}")
    elif isinstance(node, dict):
        if isinstance(node.get("code"), str):
            found.append((path, node))
        for key in ("view", "panels", "sections", "more", *_ITEM_LISTS):
            if key in node:
                found += _code_nodes(node[key], f"{path}/{key}")
    return found


def _code_context(state: dict, item_path: str = "") -> list[dict[str, Any]]:
    """Code shown recently, newest first, so the model can refer to it and fix it. The
    tapped item's turn always comes first: its code is what the question is about."""
    turns = list(range(len(state["turns"])))[-CODE_TURNS:][::-1]
    if item_path:
        here = int(item_path.split("/")[2])
        turns = [here, *(t for t in turns if t != here)]
    out, budget = [], MAX_CODE_CONTEXT
    for t in turns:
        nodes = _code_nodes(state["turns"][t], f"/turns/{t}")
        nodes.sort(key=lambda pn: pn[0] != item_path)
        for path, node in nodes:
            if len(node["code"]) > budget:
                continue
            budget -= len(node["code"])
            label = node.get("label") or node.get("ask") or node.get("say", "")[:60]
            entry = {"at": path, "label": label, "code": node["code"]}
            if node.get("lang"):
                entry["lang"] = node["lang"]
            out.append(entry)
    return out


def _has_code(state: dict, path: str) -> bool:
    if not path.startswith("/turns/"):
        return False
    try:
        node = _resolve(state, path)
    except RunError:
        return False
    return isinstance(node, dict) and isinstance(node.get("code"), str)


def _outline(view: dict) -> dict[str, Any]:
    """Labels only: enough for 'the second step' to mean something, cheap in tokens."""
    out: dict[str, Any] = {"type": view["type"]}
    if view.get("title"):
        out["title"] = view["title"]
    if view["type"] == "panels":
        out["panels"] = [_outline(p) for p in view["panels"]]
    for key in ("items", "rows", "notes", "points"):
        if view.get(key):
            out[key] = [it["label"] for it in view[key]]
    if view.get("sections"):  # a roundup
        out["sections"] = [
            {"title": s.get("title", ""), "items": [it["label"] for it in s["items"]]}
            for s in view["sections"]
        ]
    if view["type"] == "share":
        out["bars"] = [
            {"label": b["label"], "parts": [p["label"] for p in b["parts"]]} for b in view["bars"]
        ]
    if view["type"] == "compare":
        out["columns"] = view["columns"]
    if view["type"] == "chart":
        out["series"] = [s["name"] for s in view["series"]]
    if view["type"] == "diagram":
        out["kind"] = view["kind"]
        out["nodes"] = [n["label"] for n in view["nodes"]]
        if view.get("groups"):
            out["groups"] = [
                g["label"] + (f" x{g['repeat']}" if g.get("repeat") else "") for g in view["groups"]
            ]
        if view.get("walk"):
            out["walk"] = [st["note"] for st in view["walk"]]
        if view["kind"] == "sequence":
            out["messages"] = [e["label"] for e in view["edges"]]
    if view["type"] == "whatif":
        out["params"] = [p["label"] for p in view["params"]]
        out["output"] = view["output"]["label"]
    return out


def _last_user_text(inp: RunAgentInput) -> str:
    for msg in reversed(inp.messages or []):
        if getattr(msg, "role", None) == "user":
            content = msg.content
            if isinstance(content, list):  # multimodal parts: keep the text ones
                content = " ".join(getattr(p, "text", "") for p in content)
            return str(content or "")
    return ""


def _clean(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        raise RunError("say something")
    return text[:limit]


def _id() -> str:
    return uuid.uuid4().hex[:10]


def _describe(exc: Exception) -> str:
    from interactloop.llm.providers import auth_error_hint

    if isinstance(exc, RunError):
        return str(exc)
    hint = auth_error_hint(exc)
    if hint:
        return hint
    name = type(exc).__name__
    return f"{'The model’s answer could not be used' if name == 'LLMOutputError' else name}: {exc}"

"""Everything explored, across conversations: each conversation in the order it started,
and the links between them. A link is either an answer that built on an idea from an
earlier conversation (it names that idea and where it came up), or an idea two
conversations share (from the memory's events; one link from each conversation to the
next one the idea came up in, not every pair).
"""

from __future__ import annotations

from collections.abc import Iterator
from itertools import pairwise
from typing import Any

MAX_CONVERSATIONS = 200


def answers(state: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """(JSON pointer, answer) for every answer in a thread: its turns, and the answers
    asked about items inside them, however deep. Answers still streaming are skipped."""
    for i, turn in enumerate(state.get("turns") or []):
        if isinstance(turn, dict) and not turn.get("pending"):
            yield f"/turns/{i}", turn
            yield from _inside(turn.get("view"), f"/turns/{i}/view")


def _inside(value: Any, path: str) -> Iterator[tuple[str, dict[str, Any]]]:
    if isinstance(value, list):
        for i, v in enumerate(value):
            yield from _inside(v, f"{path}/{i}")
    elif isinstance(value, dict):
        for key, v in value.items():
            if key == "more" and isinstance(v, list) and isinstance(value.get("label"), str):
                for j, m in enumerate(v):
                    if isinstance(m, dict) and not m.get("pending"):
                        yield f"{path}/more/{j}", m
                        yield from _inside(m.get("view"), f"{path}/more/{j}/view")
            else:
                yield from _inside(v, f"{path}/{key}")


def explored(store: Any, memory: Any, now: float) -> dict[str, Any]:
    """→ {"conversations": [...oldest first], "links": [...]}."""
    threads = store.list(now, limit=MAX_CONVERSATIONS)
    ids = {t["id"] for t in threads}
    first_seen = memory.first_seen() if memory is not None else {}
    known = memory.concept_ids() if memory is not None else set()
    conversations: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    built: set[tuple[str, str, str]] = set()  # (from, to, idea): shared links skip these
    for t in threads:
        state = store.get(t["id"])
        times = [a["at"] for _, a in answers(state) if isinstance(a.get("at"), (int, float))]
        questions = sum(1 for _ in answers(state))
        started = min(
            times + ([first_seen[t["id"]]] if t["id"] in first_seen else []), default=None
        )
        conversations.append(
            {
                "thread": t["id"],
                "title": t["title"],
                "started": started if started is not None else t["updated"],
                "updated": t["updated"],
                "questions": questions,
            }
        )
        for path, answer in answers(state):
            for b in answer.get("builds_on") or []:
                src, cid = b.get("thread"), b.get("id")
                if (
                    src not in ids
                    or src == t["id"]
                    or (cid and memory is not None and cid not in known)
                ):
                    continue  # its conversation is gone, or the idea was forgotten
                links.append(
                    {
                        "kind": "built_on",
                        "from": src,
                        "from_path": b.get("path", "/turns/0"),
                        "to": t["id"],
                        "to_path": path,
                        "id": cid,
                        "concept": b.get("concept", ""),
                        "at": answer.get("at") or b.get("last"),
                    }
                )
                built.add((src, t["id"], (b.get("concept") or "").lower()))
    if memory is not None:
        for idea in memory.shared():
            places = [p for p in idea["places"] if p["thread"] in ids]
            for a, b in pairwise(places):
                if (a["thread"], b["thread"], idea["concept"].lower()) in built:
                    continue
                links.append(
                    {
                        "kind": "shared",
                        "from": a["thread"],
                        "from_path": a["path"],
                        "to": b["thread"],
                        "to_path": b["path"],
                        "id": idea["id"],
                        "concept": idea["concept"],
                        "at": b["at"],
                    }
                )
    conversations.sort(key=lambda c: (c["started"], c["updated"]))
    links.sort(key=lambda link: link["at"] or 0)
    return {"conversations": conversations, "links": links}

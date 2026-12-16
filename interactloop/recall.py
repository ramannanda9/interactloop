"""Recall: what earlier conversations said, for "what did we say about X last week?".

The lookup agent's `recall` tool asks this. It finds, in conversations other than the open
one:

- places where a remembered idea matching what it was about came up (by name, other name or
  meaning, as the memory finds them), each with what was asked there and what the answer
  said and showed;
- conversations whose title has those words, or, with no words, every conversation active
  in the dates given: each with the questions asked in it.

All of it is read from this machine (the threads and the memory); nothing leaves it except
what goes to the model, as any source does. Only with the memory on: without it nothing
is kept across conversations, and nothing is recalled.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

from interactloop.conversation import _outline, _resolve, describe_place
from interactloop.explored import answers
from interactloop.knowledge.registry import normalize

MAX_PLACES = 8  # in one recall
MAX_SAID = 1200  # characters of an answer's text
MAX_QUESTIONS = 12  # of a conversation, listed
MAX_THREADS = 200  # looked through for titles and dates

# A question that refers back to earlier conversations. Only then does the lookup agent run
# just to recall: otherwise recall rides along when it runs anyway (web or folder on).
_REFERS_BACK = re.compile(
    r"\b(?:"
    r"(?:we|you|i)\s+(?:have\s+|had\s+)?(?:talk(?:ed)?|discuss(?:ed)?|sa(?:id|y)|covered|went"
    r"\s+over|looked\s+at|explored|learn(?:ed|t)|mentioned|explained|showed|told|asked)"
    r"|did\s+(?:we|you|i)\b"
    r"|earlier|previous(?:ly)?|last\s+(?:week|time|month|year|night|conversation|chat)"
    r"|yesterday|the\s+other\s+day|(?:days?|weeks?|months?)\s+ago|remind\s+me|recap"
    r")\b",
    re.IGNORECASE,
)


def refers_back(text: str) -> bool:
    """Whether a question points back at earlier conversations ("what did we say…")."""
    return bool(_REFERS_BACK.search(text or ""))


def day(ts: float) -> str:
    """ "3 Dec 2026"."""
    t = time.localtime(ts)
    return f"{t.tm_mday} {time.strftime('%b %Y', t)}"


class Recall:
    """Finds places in conversations other than `thread_id`."""

    def __init__(
        self, store: Any, memory: Any, thread_id: str, clock: Callable[[], float] = time.time
    ) -> None:
        self.store, self.memory, self.thread_id, self._now = store, memory, thread_id, clock

    @staticmethod
    def asked_for(question: str) -> bool:
        """Whether the question refers back to earlier conversations: enough to look back
        when nothing else would be looked up."""
        return refers_back(question)

    async def find(
        self, about: str = "", since: float | None = None, until: float | None = None
    ) -> list[dict[str, Any]]:
        """Newest first, at most MAX_PLACES: each {"title", "content", "place": {thread,
        path, title}, "at"}. `since`/`until`: unix seconds (until exclusive)."""
        about = re.sub(r"\s+", " ", about or "").strip()[:200]

        def within(ts: float | None) -> bool:
            if ts is None:
                return since is None and until is None
            return (since is None or ts >= since) and (until is None or ts < until)

        found: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        states: dict[str, dict] = {}

        def state(tid: str) -> dict:
            if tid not in states:
                states[tid] = self.store.get(tid)
            return states[tid]

        if about:
            try:
                ideas = await self.memory.matching(about)
            except Exception:  # noqa: BLE001 — the embedder failing leaves name matches
                ideas = self.memory.named(about)
            for step in self.memory.steps([k["id"] for k in ideas]):
                tid, path = step["thread"], step["path"]
                if tid == self.thread_id or (tid, path) in seen:
                    continue
                place = _place(state(tid), tid, step["title"], path, step["at"])
                if place and within(place["at"]):
                    seen.add((tid, path))
                    place["ideas"] = [i["concept"] for i in step["ideas"]]
                    found.append(place)

        words = normalize(about)
        threads = {tid for tid, _ in seen}
        nothing_to_go_by = not words and since is None and until is None
        for t in [] if nothing_to_go_by else self.store.list(self._now(), limit=MAX_THREADS):
            tid = t["id"]
            if tid == self.thread_id or tid in threads:
                continue
            if words and words not in normalize(t["title"]):
                continue
            convo = _conversation(state(tid), tid, t["title"], t["updated"], within)
            if convo:
                found.append(convo)
        found.sort(key=lambda p: -p["at"])
        return found[:MAX_PLACES]


def _place(state: dict, tid: str, title: str, path: str, at: float) -> dict[str, Any] | None:
    """One place in a conversation: what was asked there, and what was said or shown."""
    asked = describe_place(state, path)
    try:
        node = _resolve(state, path)
    except Exception:  # noqa: BLE001 — gone since
        return None
    if not isinstance(node, dict):
        return None
    if isinstance(node.get("at"), (int, float)):  # when it was answered, as the page shows
        at = float(node["at"])
    lines = [f"(from an earlier conversation of theirs: “{title}”, {day(at)})"]
    if asked["start"] and asked["start"] != asked["asked"]:
        lines.append(f"The conversation began with: {asked['start']}")
    if "label" in node and "say" not in node:  # an item they opened
        lines.append(f"They opened “{node['label']}”: {str(node.get('detail') or '')[:MAX_SAID]}")
    else:
        if asked["under"]:
            lines.append(f"Asked about “{asked['under']}”: {asked['asked'] or 'go deeper'}")
        elif asked["asked"]:
            lines.append(f"Asked: {asked['asked']}")
        lines.append(f"Answered: {_cut(str(node.get('say') or ''), MAX_SAID)}")
        if isinstance(node.get("view"), dict):
            shown = json.dumps(_outline(node["view"]), ensure_ascii=False)
            lines.append(f"Showed: {_cut(shown, MAX_SAID)}")
    return {
        "title": f"{title} · {day(at)}",
        "content": "\n".join(lines),
        "place": {"thread": tid, "path": path, "title": title},
        "at": at,
    }


def _conversation(
    state: dict, tid: str, title: str, updated: float, within: Callable[[float | None], bool]
) -> dict[str, Any] | None:
    """A whole conversation, as the questions asked in it, if it was active `within`."""
    places = list(answers(state))
    times = [a["at"] for _, a in places if isinstance(a.get("at"), (int, float))]
    if not places or not (any(within(t) for t in times) or (not times and within(updated))):
        return None
    asked = [
        f"- {a['ask']}" for _, a in places if isinstance(a.get("ask"), str) and a["ask"].strip()
    ]
    first = places[0][1]
    at = max(times, default=updated)
    started = min(times, default=updated)
    when = day(started) if day(started) == day(at) else f"{day(started)} to {day(at)}"
    lines = [
        f"(an earlier conversation of theirs: “{title}”, {when})",
        "Questions asked:",
        *asked[:MAX_QUESTIONS],
        *([f"- …and {len(asked) - MAX_QUESTIONS} more"] if len(asked) > MAX_QUESTIONS else []),
        f"First answer: {_cut(str(first.get('say') or ''), MAX_SAID // 2)}",
    ]
    return {
        "title": f"{title} · {day(at)}",
        "content": "\n".join(lines),
        "place": {"thread": tid, "path": "/turns/0", "title": title},
        "at": at,
    }


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "…"

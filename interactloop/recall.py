"""Recall: what earlier conversations said, for "what did we say about X last week?".

A question that refers back ("what did we say about MoE last week?") is answered from
here without any model call: `from_question` reads the dates in it ("last week",
"yesterday", "3 days ago") and what it's about (the rest of the words) on this machine, and
the places found go to the answer as sources. When the lookup agent runs anyway (the web or
the folder is on), its `recall` tool asks `find` the same way. Either finds, in
conversations other than the open one:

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


# Times in a question, read here: they become the dates looked in, and aren't what it's about.
_NUM = r"(?:\d+|a|an|one|two|three|four|five|six|a\s+couple(?:\s+of)?|a\s+few)"
_WHEN = re.compile(
    r"\b(?:"
    r"(?:in\s+|over\s+|during\s+|from\s+)?(?:the\s+)?(?:last|past|this|previous)\s+(?:"
    + _NUM
    + r"\s+)?(?:days?|weeks?|months?|years?|morning|afternoon|evening)"
    r"|" + _NUM + r"\s+(?:days?|weeks?|months?)\s+ago"
    r"|yesterday|today|tonight|the\s+other\s+day|earlier(?:\s+today)?|recently|before"
    r")\b",
    re.IGNORECASE,
)
# Words that ask, rather than say what about: left out of what's searched for.
_FILLER = {
    "what",
    "which",
    "when",
    "where",
    "how",
    "why",
    "who",
    "did",
    "do",
    "does",
    "we",
    "you",
    "i",
    "me",
    "us",
    "our",
    "my",
    "your",
    "say",
    "said",
    "says",
    "talk",
    "talked",
    "talking",
    "about",
    "the",
    "a",
    "an",
    "of",
    "on",
    "in",
    "at",
    "to",
    "for",
    "and",
    "or",
    "with",
    "is",
    "was",
    "were",
    "be",
    "been",
    "it",
    "that",
    "this",
    "these",
    "those",
    "there",
    "remind",
    "recap",
    "tell",
    "told",
    "again",
    "discuss",
    "discussed",
    "cover",
    "covered",
    "go",
    "went",
    "over",
    "look",
    "looked",
    "explain",
    "explained",
    "show",
    "showed",
    "shown",
    "mention",
    "mentioned",
    "learn",
    "learned",
    "learnt",
    "ask",
    "asked",
    "have",
    "had",
    "has",
    "can",
    "could",
    "would",
    "please",
    "things",
    "thing",
    "stuff",
    "everything",
    "anything",
    "something",
    "so",
    "far",
    "back",
    "up",
    "just",
}
DAY = 86400.0


def refers_back(text: str) -> bool:
    """Whether a question points back at earlier conversations ("what did we say…")."""
    return bool(_REFERS_BACK.search(text or ""))


def topic_of(question: str) -> str:
    """What a question that refers back is about: its words without the times and the
    asking. "What did we say about MoE routing last week?" → "moe routing"."""
    text = _REFERS_BACK.sub(" ", _WHEN.sub(" ", question or ""))
    return " ".join(w for w in normalize(text).split() if w not in _FILLER)


def window(question: str, now: float) -> tuple[float | None, float | None]:
    """The dates a question means, as (since, until) in unix seconds (until exclusive),
    read here: "yesterday", "last week" (the week before this one, from Monday), "this
    month", "the past 3 days", "2 weeks ago", "the other day", "recently". (None, None)
    when it names none."""
    q = (question or "").lower()
    t = time.localtime(now)

    def midnight(days: int = 0, month: int = 0, mday: int | None = None) -> float:
        d = t.tm_mday if mday is None else mday
        return time.mktime((t.tm_year, t.tm_mon + month, d + days, 0, 0, 0, 0, 0, -1))

    def count(text: str) -> int:
        text = text.strip()
        words = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
        words |= {"six": 6, "a few": 3, "a couple": 2, "a couple of": 2}
        return int(text) if text.isdigit() else words.get(re.sub(r"\s+", " ", text), 1)

    unit = {"day": DAY, "week": 7 * DAY, "month": 30 * DAY, "year": 365 * DAY}
    if m := re.search(_NUM + r"\s+(day|week|month)s?\s+ago", q):
        n, u = count(m.group(0).rsplit(" ", 2)[0]), unit[m.group(1)]
        if "few" in m.group(0):
            return now - 7 * u, now - u
        return now - (n + 1) * u, now - max(n - 1, 0) * u
    if m := re.search(r"\b(?:last|past|previous)\s+(" + _NUM + r")\s+(day|week|month|year)s?", q):
        return now - count(m.group(1)) * unit[m.group(2)], None
    if "yesterday" in q:
        return midnight(-1), midnight()
    if re.search(r"\b(?:today|tonight|this\s+(?:morning|afternoon|evening))\b", q):
        return midnight(), None
    monday = midnight(-t.tm_wday)
    if re.search(r"\b(?:last|previous)\s+week\b", q):
        return monday - 7 * DAY, monday
    if re.search(r"\bpast\s+week\b", q):
        return now - 7 * DAY, None
    if re.search(r"\bthis\s+week\b", q):
        return monday, None
    if re.search(r"\b(?:last|previous)\s+month\b", q):
        return midnight(month=-1, mday=1), midnight(mday=1)
    if re.search(r"\b(?:this|past)\s+month\b", q):
        return midnight(mday=1) if "this" in q else now - 30 * DAY, None
    if re.search(r"\bthe\s+other\s+day\b", q):
        return now - 7 * DAY, midnight()
    if re.search(r"\brecently\b", q):
        return now - 14 * DAY, None
    if re.search(r"\b(?:last|previous)\s+year\b", q):
        return (
            time.mktime((t.tm_year - 1, 1, 1, 0, 0, 0, 0, 0, -1)),
            time.mktime((t.tm_year, 1, 1, 0, 0, 0, 0, 0, -1)),
        )
    if re.search(r"\bthis\s+year\b", q):
        return time.mktime((t.tm_year, 1, 1, 0, 0, 0, 0, 0, -1)), None
    return None, None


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

    async def from_question(self, question: str) -> list[dict[str, Any]]:
        """Places for a question that refers back, read without a model: its dates and what
        it's about from its own words. Neither ("what did we talk about?"): the past week."""
        since, until = window(question, self._now())
        about = topic_of(question)
        if not about and since is None and until is None:
            since = self._now() - 7 * DAY
        return await self.find(about, since, until)

    async def find(
        self, about: str = "", since: float | None = None, until: float | None = None
    ) -> list[dict[str, Any]]:
        """Newest first, at most MAX_PLACES: each {"title", "content", "gist" (a line on
        what was asked there), "place": {thread, path, title}, "at"}. `since`/`until`: unix
        seconds (until exclusive)."""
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
    if not isinstance(node, dict) or node.get("recalled"):  # a recap: not what was said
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
    gist = (
        f"opened “{node['label']}”"
        if "label" in node and "say" not in node
        else f"asked about “{asked['under']}”: {asked['asked'] or 'go deeper'}"
        if asked["under"]
        else f"asked: {asked['asked']}"
    )
    return {
        "title": f"{title} · {day(at)}",
        "content": "\n".join(lines),
        "gist": _cut(gist, 140),
        "place": {"thread": tid, "path": path, "title": title},
        "at": at,
    }


def _conversation(
    state: dict, tid: str, title: str, updated: float, within: Callable[[float | None], bool]
) -> dict[str, Any] | None:
    """A whole conversation, as the questions asked in it, if it was active `within`."""
    places = [(p, a) for p, a in answers(state) if not a.get("recalled")]  # not recaps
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
        "gist": _cut(f"{len(asked)} questions, from: {asked[0][2:]}" if asked else "", 140),
        "place": {"thread": tid, "path": "/turns/0", "title": title},
        "at": at,
    }


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "…"

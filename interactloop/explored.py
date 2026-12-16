"""Everything explored, across conversations: each conversation in the order it started,
and the links between them. A link is either an answer that built on an idea from an
earlier conversation (it names that idea and where it came up), or an idea two
conversations share (from the memory's events; one link from each conversation to the
next one the idea came up in, not every pair).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import pairwise
from typing import Any

from interactloop.conversation import _ITEM_LISTS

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
    conversations.sort(key=lambda c: (c["started"], c["updated"]), reverse=True)
    links.sort(key=lambda link: link["at"] or 0)
    return {"conversations": conversations, "links": links}


# ── a topic over time ─────────────────────────────────────────────────────────

MAX_TOPIC_STEPS = 200
EXCERPT = 240  # characters of the sentence that mentions the topic


def terms(query: str, idea_names: list[str]) -> list[re.Pattern[str]]:
    """What counts as a mention: the search itself, as a whole word or phrase, and the
    names of the ideas it matched."""
    phrases = [query.strip(), *idea_names]
    out: list[re.Pattern[str]] = []
    for p in phrases:
        words = p.split()
        if words:
            out.append(
                re.compile(r"\b" + r"\s+".join(map(re.escape, words)) + r"\b", re.IGNORECASE)
            )
    return out


def place_text(node: Any) -> list[tuple[str, str]]:
    """The text at a place, best first, each with where it shows within the place (""
    for the place itself): an answer's paragraphs ("#p<n>", as the page splits them),
    then its view's items (their path inside the view; not the answers asked under them:
    those are places of their own), then its question. An item: its detail and label."""
    if not isinstance(node, dict):
        return []
    if "label" in node and "say" not in node:  # an item
        return [(str(node.get("detail") or ""), ""), (str(node["label"]), "")]
    paras = _PARAGRAPHS.split(str(node.get("say") or ""))
    out = [(p, f"#p{i}" if len(paras) > 1 else "") for i, p in enumerate(paras)]
    out += list(_view_text(node.get("view"), "/view", ""))
    out.append((str(node.get("ask") or ""), ""))
    return out


_PARAGRAPHS = re.compile(r"\n\s*\n")  # the page's paragraphs (Answer.tsx)


def _view_text(value: Any, path: str, item: str) -> Iterator[tuple[str, str]]:
    """Text in a view, each with the innermost tappable item it's in ("" outside any)."""
    if isinstance(value, list):
        for i, v in enumerate(value):
            yield from _view_text(v, f"{path}/{i}", item)
    elif isinstance(value, dict):
        parent = path.rsplit("/", 2)[-2] if path.count("/") >= 2 else ""
        if "label" in value and "detail" in value and parent in _ITEM_LISTS:
            item = path
        for key, v in value.items():
            if key == "more":
                continue
            if key in ("label", "detail", "title", "text", "note") and isinstance(v, str):
                yield v, item
            else:
                yield from _view_text(v, f"{path}/{key}", item)


_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def excerpt(texts: list[tuple[str, str]], patterns: list[re.Pattern[str]]) -> tuple[str, str]:
    """(the first sentence that mentions the topic, clipped around the mention; where it
    shows within the place), or ("", "") when none does."""
    for text, spot in texts:
        for sentence in _SENTENCE.split(text):
            for p in patterns:
                m = p.search(sentence)
                if not m:
                    continue
                s = " ".join(sentence.split())
                if len(s) <= EXCERPT:
                    return s, spot
                start = max(0, min(m.start() - EXCERPT // 3, len(s) - EXCERPT))
                clip = s[start : start + EXCERPT].strip()
                more = "…" if start + EXCERPT < len(s) else ""
                return ("…" if start else "") + clip + more, spot
    return "", ""


_WORD = re.compile(r"[a-z0-9]{4,}")
MIN_SHARED = 2  # words a sentence must share with an idea to stand for it


def _words(text: str) -> set[str]:
    return {w.removesuffix("s") for w in _WORD.findall(text.lower())}


def closest(texts: list[tuple[str, str]], about: str) -> tuple[str, str]:
    """(the sentence sharing the most words with `about`, an idea's name and summary;
    where it shows), or ("", "") when none shares MIN_SHARED. Always the text as it is
    there: an idea's summary is the model's own paraphrase, and can say more than the
    answer did."""
    want = _words(about)
    best, score = ("", ""), MIN_SHARED - 1
    for text, spot in texts:
        for sentence in _SENTENCE.split(text):
            shared = len(want & _words(sentence))
            if shared > score:
                s = " ".join(sentence.split())
                clip = s if len(s) <= EXCERPT else s[:EXCERPT].rstrip() + "…"
                best, score = (clip, spot), shared
    return best


def topic(
    store: Any,
    idea_steps: list[dict[str, Any]],
    query: str,
    idea_names: list[str],
    first_seen: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Where a topic was explored: the places where a matching idea was explained,
    opened or gone deeper into (`idea_steps`, from the memory). An answer that only
    mentions the words isn't one: a passing mention isn't exploring it.

    Each step carries `excerpt`, the sentence there that names the topic or the idea (or,
    failing that, the one closest in wording to the idea; "" when none is), and `focus`,
    the paragraph ("…#p2") or item inside the place that says it, to go straight to it. In order of conversation (when each
    started), then of place in it: answers made before answers kept their time have
    none, so a global sort by time would misplace them."""
    patterns = terms(query, idea_names)
    first_seen = first_seen or {}
    states: dict[str, dict[str, Any]] = {}
    order: dict[str, dict[str, int]] = {}  # thread → answer path → position
    started: dict[str, float] = {}
    for tid in {s["thread"] for s in idea_steps}:
        state = states[tid] = store.get(tid)
        places = list(answers(state))
        order[tid] = {path: i for i, (path, _) in enumerate(places)}
        times = [a["at"] for _, a in places if isinstance(a.get("at"), (int, float))]
        if tid in first_seen:
            times.append(first_seen[tid])
        started[tid] = min(times, default=0.0)
    steps = list(idea_steps)
    for step in steps:
        node = _node(states[step["thread"]], step["path"])
        texts = place_text(node)
        text, spot = excerpt(texts, patterns)
        if not text:  # no sentence names it: the one closest to the ideas explained here
            ask = str(node.get("ask") or "") if isinstance(node, dict) else ""
            about = " ".join(f"{i['concept']} {i.get('summary') or ''}" for i in step["ideas"])
            text, spot = closest([t for t in texts if t[0] != ask], about)
        step["excerpt"] = text
        # Where to go: the paragraph or item inside the place that says it.
        step["focus"] = step["path"] + spot
    steps.sort(
        key=lambda s: (started[s["thread"]], _position(order[s["thread"]], s["path"])),
        reverse=True,
    )
    return steps[:MAX_TOPIC_STEPS]


def _position(order: dict[str, int], path: str) -> float:
    """Where a place sits in its conversation: an answer's position, or for an item, just
    after the answer it's in."""
    if path in order:
        return order[path]
    while "/" in path.strip("/"):
        path = path.rsplit("/", 1)[0]
        if path in order:
            return order[path] + 0.5
    return len(order)


def _node(state: dict[str, Any], path: str) -> Any:
    node: Any = state
    for part in path.strip("/").split("/"):
        if isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        elif isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node

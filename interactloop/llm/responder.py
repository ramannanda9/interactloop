"""One turn: text that streams, then (optionally) a validated view and code.

The model writes the text first and the JSON after a marker, so the text can be shown
token by token while the rest is still being written. The JSON is checked against the
catalog in `interactloop.views`; if it fails, one repair call asks for just the
corrected JSON (the text already on screen is kept). No JSON at all is a plain answer.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

from interactloop.llm.json_call import LLMOutputError, UsageMeter, complete_json, parse_json_text
from interactloop.llm.prompts import RESPOND_SYSTEM, VIEW_MARKER
from interactloop.views import ViewError, clean_say, validate_answer

SOURCE = "interactloop.respond"
FALLBACK_SAY = "Here's how it looks."
# JSON starting a line: a model that skipped the marker. Braces inside prose are fine.
_JSON_START = re.compile(r"(?:^|\n)\s*\{")


class HarnessResponder:
    def __init__(self, llm: Any, meter: UsageMeter | None = None, max_tokens: int = 8000) -> None:
        self._llm = llm
        self._max_tokens = max_tokens
        self.meter = meter or UsageMeter()

    async def respond(self, payload: dict[str, Any]) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("say", text_delta)* then exactly one ("answer", {say, view?, code?, followups})."""
        user = json.dumps(payload, ensure_ascii=False)
        buf, emitted, marker = "", 0, -1
        async for delta in self._stream(user):
            buf += delta
            if marker >= 0:
                continue
            marker = buf.find(VIEW_MARKER)
            if _looks_like_json(buf):  # model skipped the line; nothing to stream
                continue
            # Never emit a prefix of the marker (hold back len(marker)-1 chars), and stop
            # at JSON starting a line, so a model that skipped the marker doesn't leak its
            # view into the streamed text.
            end = marker if marker >= 0 else max(emitted, len(buf) - len(VIEW_MARKER) + 1)
            brace = _JSON_START.search(buf)
            if brace:
                end = min(end, brace.start())
            if end > emitted:
                yield "say", buf[emitted:end]
                emitted = end

        if marker >= 0:
            say_text, view_text = buf[:marker], buf[marker + len(VIEW_MARKER) :]
        else:
            say_text, view_text = _split_without_marker(buf)
        if say_text.strip() and not _looks_like_json(buf):
            if emitted < len(say_text):
                yield "say", say_text[emitted:]
            say = clean_say(say_text)
        else:  # nothing was streamed: send the line (or a stand-in) in one piece
            say = clean_say(say_text) if say_text.strip() else FALLBACK_SAY
            yield "say", say

        if not view_text.strip():  # just text: a plain answer
            yield "answer", {"say": say, "followups": []}
            return
        try:
            answer = validate_answer(parse_json_text(view_text))
        except (LLMOutputError, ViewError) as exc:
            answer = await self._repair(user, view_text, exc)
        yield "answer", {"say": say, **answer}

    async def _stream(self, user: str) -> AsyncIterator[str]:
        messages = [{"role": "user", "content": user}]
        stream = getattr(self._llm, "stream_complete", None)
        if stream is None:  # adapter without streaming: one big delta
            res = await self._llm.complete(
                RESPOND_SYSTEM, messages, source=SOURCE, max_tokens=self._max_tokens
            )
            self.meter.add(SOURCE, getattr(self._llm, "last_usage", None))
            yield res["text"] if isinstance(res, dict) else str(res)
            return
        async for delta in stream(
            RESPOND_SYSTEM, messages, source=SOURCE, max_tokens=self._max_tokens
        ):
            yield delta
        self.meter.add(SOURCE, getattr(self._llm, "last_usage", None))

    async def _repair(self, user: str, bad: str, error: Exception) -> dict[str, Any]:
        prompt = (
            f"{user}\n\nYour JSON after the marker was rejected: {error}\n"
            f"Rejected JSON: {bad.strip()[:4000]}\n"
            "Reply with ONLY the corrected JSON object (same keys: view and/or code, "
            "followups), no text before it."
        )
        return await complete_json(
            self._llm,
            system=RESPOND_SYSTEM,
            user=prompt,
            source=f"{SOURCE}.repair",
            validate=validate_answer,
            meter=self.meter,
            max_tokens=self._max_tokens,
        )


def _looks_like_json(buf: str) -> bool:
    """A reply that opens with JSON (or a fenced block) skipped the text. A single backtick
    is inline code in the text ("`m` is the row count"), not JSON."""
    return buf.lstrip().startswith(("{", "```"))


def _split_without_marker(buf: str) -> tuple[str, str]:
    """No marker: either a bare JSON object (maybe with a "say" key) or prose + JSON."""
    match = _JSON_START.search(buf)
    if match is None:
        return buf, ""
    start = buf.index("{", match.start())
    if _looks_like_json(buf):
        try:
            data = parse_json_text(buf)
        except LLMOutputError:
            return "", buf
        return str(data.get("say", "")), buf
    return buf[:start], buf[start:]

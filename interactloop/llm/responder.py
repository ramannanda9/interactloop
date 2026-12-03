"""One turn: a spoken line that streams, then a validated view.

The model writes the line first and the view JSON after a marker, so the line can be
shown token by token while the view is still being written. The view is checked
against the catalog in `interactloop.views`; if it fails, one repair call asks for
just the corrected JSON (the line already on screen is kept).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from interactloop.llm.json_call import LLMOutputError, UsageMeter, complete_json, parse_json_text
from interactloop.llm.prompts import RESPOND_SYSTEM, VIEW_MARKER
from interactloop.views import ViewError, clean_say, validate_answer

SOURCE = "interactloop.respond"
FALLBACK_SAY = "Here's how it looks."


class HarnessResponder:
    def __init__(self, llm: Any, meter: UsageMeter | None = None, max_tokens: int = 8000) -> None:
        self._llm = llm
        self._max_tokens = max_tokens
        self.meter = meter or UsageMeter()

    async def respond(self, payload: dict[str, Any]) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("say", text_delta)* then exactly one ("answer", {say, view, followups})."""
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
            # at a brace: a line never contains JSON, so a model that skipped the marker
            # doesn't leak its view into the streamed text.
            end = marker if marker >= 0 else max(emitted, len(buf) - len(VIEW_MARKER) + 1)
            brace = buf.find("{")
            if brace >= 0:
                end = min(end, brace)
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
            f"{user}\n\nYour view JSON was rejected: {error}\n"
            f"Rejected JSON: {bad.strip()[:4000]}\n"
            'Reply with ONLY the corrected JSON object {"view": ..., "followups": [...]}, '
            "no line before it."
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
    head = buf.lstrip()[:1]
    return head in ("{", "`")


def _split_without_marker(buf: str) -> tuple[str, str]:
    """No marker: either a bare JSON object (maybe with a "say" key) or prose + JSON."""
    start = buf.find("{")
    if start == -1:
        return buf, ""
    if _looks_like_json(buf):
        try:
            data = parse_json_text(buf)
        except LLMOutputError:
            return "", buf
        return str(data.get("say", "")), buf
    return buf[:start], buf[start:]

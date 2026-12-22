"""One structured LLM call: ask for JSON, parse, validate, retry once with the error.

Works with any agent-harness client (`async complete(system, messages, **kw)`).
Usage is read from the client's `last_usage` and accumulated in a `UsageMeter`.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

T = TypeVar("T")


class LLMOutputError(ValueError):
    """The model's output could not be parsed or failed validation."""


# Room for a one-word verdict. The model's thinking counts toward the limit and can't be
# turned off on current models: at 50, a hard pair came back with no text at all.
JUDGE_TOKENS = 2000


@dataclass
class UsageMeter:
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    by_source: dict[str, int] = field(default_factory=dict)
    searches: dict[str, int] = field(default_factory=dict)  # per search source; "built-in"
    cached: int = 0  # searches answered from the local cache (free)

    def add(self, source: str, usage: dict | None) -> None:
        self.calls += 1
        self.by_source[source] = self.by_source.get(source, 0) + 1
        if not usage:
            return
        self.tokens_in += int(usage.get("tokens_in", 0)) + int(usage.get("cache_read_tokens", 0))
        self.tokens_out += int(usage.get("tokens_out", 0))
        self.cost_usd += float(usage.get("cost_usd", 0.0) or 0.0)

    def search(self, source: str, cached: bool = False) -> None:
        if cached:
            self.cached += 1
        else:
            self.searches[source] = self.searches.get(source, 0) + 1

    def snapshot(self) -> dict:
        return {
            "calls": self.calls,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": round(self.cost_usd, 6),
            "searches": dict(self.searches),
            "cached": self.cached,
        }


def parse_json_text(text: str) -> dict[str, Any]:
    """Parse a JSON object, tolerating ```json fences and prose around it."""
    text = text.strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise LLMOutputError("no JSON object in response") from None
        try:
            value = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMOutputError(f"invalid JSON: {exc}") from None
    if not isinstance(value, dict):
        raise LLMOutputError("expected a JSON object")
    return value


def _response_text(response: Any) -> str:
    if isinstance(response, dict):
        if "text" in response:
            return str(response["text"])
        return json.dumps(response)  # some adapters return the parsed object
    return str(response)


async def complete_json(
    llm: Any,
    *,
    system: str,
    user: str,
    source: str,
    validate: Callable[[dict[str, Any]], T],
    meter: UsageMeter | None = None,
    retries: int = 1,
    max_tokens: int | None = None,
) -> T:
    messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
    kwargs: dict[str, Any] = {"source": source, "response_format": {"type": "json_object"}}
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens

    last_error: Exception | None = None
    for _ in range(retries + 1):
        response = await llm.complete(system, messages, **kwargs)
        if meter is not None:
            meter.add(source, getattr(llm, "last_usage", None))
        text = _response_text(response)
        try:
            return validate(parse_json_text(text))
        except (LLMOutputError, ValueError, KeyError, TypeError) as exc:
            last_error = exc
            messages = [
                *messages,
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": f"That output was rejected: {exc}. "
                    "Reply again with only the corrected JSON object.",
                },
            ]
    raise LLMOutputError(f"{source}: gave up after {retries + 1} attempts: {last_error}")

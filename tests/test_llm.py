"""LLM edges against a scripted fake client that follows the agent-harness contract."""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from interactloop.knowledge import ConceptGraph, ConceptRegistry, ingest
from interactloop.knowledge.sources.text import TextSource, pack_paragraphs
from interactloop.knowledge.sources.web import html_to_text
from interactloop.llm import (
    HarnessExtractor,
    HarnessJudge,
    LLMOutputError,
    UsageMeter,
)
from interactloop.llm.json_call import parse_json_text
from interactloop.memory import LLMJudge


class ScriptedLLM:
    """Returns queued responses; records every call. Mimics harness adapters."""

    def __init__(self, *responses: str | callable) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []
        self.last_usage: dict | None = None

    async def complete(self, system, messages, **kwargs):
        self.calls.append({"system": system, "messages": messages, "kwargs": kwargs})
        nxt = self._responses.pop(0)
        text = nxt(messages) if callable(nxt) else nxt
        self.last_usage = {"tokens_in": 100, "tokens_out": 20, "cost_usd": 0.001}
        return {"text": text, "usage": self.last_usage}


TEXT = (
    "A growth rate is the percent change in a quantity per period.\n\n"
    "Compound interest earns interest on previously earned interest."
)


def extraction_for(messages) -> str:
    """Cite whatever passage ids appear in the prompt."""
    prompt = messages[0]["content"]
    ids = [
        line[1:-1] for line in prompt.splitlines() if re.fullmatch(r"\[[\w.-]+:[^\s\]]+\]", line)
    ]
    return json.dumps(
        {
            "concepts": [
                {
                    "name": "Growth rate",
                    "summary": "Percent change per period.",
                    "shape": "definition",
                    "passage_ids": [ids[0]],
                    "requires": [],
                    "checks": [
                        {
                            "question": "10 → 11 is what growth?",
                            "options": ["1%", "10%", "11%"],
                            "answer": 1,
                            "explanation": "1 is 10% of 10.",
                            "passage_id": ids[0],
                        }
                    ],
                },
                {
                    "name": "Compound interest",
                    "summary": "Interest on interest.",
                    "shape": "quantity",
                    "passage_ids": [ids[-1]],
                    "requires": ["Growth rate"],
                    "checks": [],
                },
                {
                    "name": "Made up",
                    "summary": "Not in the text.",
                    "shape": "definition",
                    "passage_ids": ["not-a-real-id"],
                },
            ]
        }
    )


class TestJsonCall:
    def test_parses_fenced_json(self) -> None:
        assert parse_json_text('Sure!\n```json\n{"a": 1}\n```') == {"a": 1}

    def test_rejects_non_object(self) -> None:
        with pytest.raises(LLMOutputError):
            parse_json_text("[1, 2]")


class TestExtractor:
    def test_extracts_grounded_concepts_and_checks(self) -> None:
        llm = ScriptedLLM(extraction_for)
        ex = HarnessExtractor(llm)
        g, r = ConceptGraph(), ConceptRegistry()
        report = asyncio.run(ingest(TextSource("doc", TEXT, max_chars=80), ex, r, g))
        assert set(report.added) == {"growth-rate", "compound-interest"}
        assert g.prerequisites("compound-interest") == {"growth-rate"}
        assert len(report.checks) == 1 and report.checks[0].concept_id == "growth-rate"
        assert ("Made up", "no valid passage_ids") in ex.last_rejections
        assert llm.calls[0]["kwargs"]["response_format"] == {"type": "json_object"}
        assert llm.calls[0]["kwargs"]["source"] == "interactloop.extract"

    def test_retries_once_with_the_error(self) -> None:
        llm = ScriptedLLM("not json at all", extraction_for)
        ex = HarnessExtractor(llm)
        passages = asyncio.run(TextSource("doc", TEXT).passages())
        extraction = asyncio.run(ex.extract(passages))
        assert len(extraction.concepts) == 2
        assert "rejected" in llm.calls[1]["messages"][-1]["content"]

    def test_gives_up_after_retries(self) -> None:
        ex = HarnessExtractor(ScriptedLLM("nope", "still nope"))
        passages = asyncio.run(TextSource("doc", TEXT).passages())
        with pytest.raises(LLMOutputError):
            asyncio.run(ex.extract(passages))

    def test_existing_names_are_offered_for_reuse(self) -> None:
        llm = ScriptedLLM(extraction_for)
        ex = HarnessExtractor(llm, existing_names=lambda: ["Exponential growth"])
        asyncio.run(ex.extract(asyncio.run(TextSource("doc", TEXT).passages())))
        assert "Exponential growth" in llm.calls[0]["messages"][0]["content"]

    def test_batches_large_sources_and_merges_names(self) -> None:
        llm = ScriptedLLM(extraction_for, extraction_for)
        ex = HarnessExtractor(llm, batch_chars=70)
        passages = asyncio.run(TextSource("doc", TEXT, max_chars=80).passages())
        extraction = asyncio.run(ex.extract(passages))
        assert len(llm.calls) == 2
        names = [c.name for c in extraction.concepts]
        assert names.count("Growth rate") == 1  # merged across batches
        # the second batch is told about names found in the first
        assert "Growth rate" in llm.calls[1]["messages"][0]["content"]

    def test_usage_is_metered(self) -> None:
        meter = UsageMeter()
        ex = HarnessExtractor(ScriptedLLM(extraction_for), meter=meter)
        asyncio.run(ex.extract(asyncio.run(TextSource("doc", TEXT).passages())))
        assert meter.calls == 1 and meter.tokens_in == 100 and meter.cost_usd > 0


class TestJudge:
    def test_judge_drives_registry_merge(self) -> None:
        class Emb:
            def embed(self, texts):
                return [
                    [1, 0, 0] if t.lower().startswith("inflation") else [0.85, 0.5, 0]
                    for t in texts
                ]

        r = ConceptRegistry(embedder=Emb(), judge=HarnessJudge(ScriptedLLM('{"same": true}')))
        first = r.resolve("Inflation")
        second = asyncio.run(r.aresolve("Price level rise"))
        assert second.via == "judge" and second.concept_id == first.concept_id

    @pytest.mark.parametrize("judge", [HarnessJudge, LLMJudge])
    def test_a_verdict_leaves_room_for_thinking(self, judge) -> None:
        """Thinking counts toward max_tokens: at 50, pairs that match came back empty."""
        llm = ScriptedLLM('{"same": true}')
        assert asyncio.run(judge(llm).same("Backprop", "a", "Reverse-mode autodiff", "b"))
        assert llm.calls[0]["kwargs"]["max_tokens"] >= 1000


class TestSources:
    def test_html_to_text_keeps_content_drops_chrome(self) -> None:
        html = (
            "<html><head><title>Rates</title><style>p{}</style></head><body>"
            "<nav>Home | About</nav><h1>Growth</h1><p>A growth rate is a change.</p>"
            "<script>x()</script><ul><li>Item one</li></ul><footer>©</footer></body></html>"
        )
        title, text = html_to_text(html)
        assert title == "Rates"
        assert text.split("\n\n") == ["Growth", "A growth rate is a change.", "Item one"]

    def test_pack_paragraphs(self) -> None:
        assert pack_paragraphs(["aaaa", "bbbb", "cccc"], max_chars=8) == ["aaaa\n\nbbbb", "cccc"]

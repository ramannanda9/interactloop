"""LLM-backed SameConceptJudge for the registry's middle similarity band."""

from __future__ import annotations

import json
from typing import Any

from interactloop.llm.json_call import JUDGE_TOKENS, UsageMeter, complete_json
from interactloop.llm.prompts import JUDGE_SYSTEM


class HarnessJudge:
    def __init__(self, llm: Any, meter: UsageMeter | None = None) -> None:
        self._llm = llm
        self.meter = meter or UsageMeter()

    async def same(self, a_name: str, a_summary: str, b_name: str, b_summary: str) -> bool:
        user = json.dumps(
            {
                "A": {"name": a_name, "summary": a_summary},
                "B": {"name": b_name, "summary": b_summary},
            }
        )

        def validate(data: dict[str, Any]) -> bool:
            if not isinstance(data.get("same"), bool):
                raise TypeError('expected {"same": true|false}')
            return data["same"]

        return await complete_json(
            self._llm,
            system=JUDGE_SYSTEM,
            user=user,
            source="interactloop.judge",
            validate=validate,
            meter=self.meter,
            max_tokens=JUDGE_TOKENS,
        )

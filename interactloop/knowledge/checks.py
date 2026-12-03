"""Check items — the questions used for prediction, quiz and review cards.

Checks are knowledge (the same for everyone), grounded in a passage, and keyed
by canonical concept ID once ingested. The answer never leaves the server.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CheckItem:
    id: str
    concept_id: str
    question: str
    options: tuple[str, ...]
    answer: int
    explanation: str
    passage_id: str

    def __post_init__(self) -> None:
        if len(self.options) < 2:
            raise ValueError("a check needs at least two options")
        if not 0 <= self.answer < len(self.options):
            raise ValueError("answer index out of range")

    def is_correct(self, choice: int) -> bool:
        return choice == self.answer


@dataclass(frozen=True)
class ExtractedCheck:
    """A check as an extractor emits it — before the concept name is resolved."""

    question: str
    options: tuple[str, ...]
    answer: int
    explanation: str
    passage_id: str

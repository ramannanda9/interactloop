"""Evidence events — the append-only source of truth for the learner model.

Every interaction that says something about what a person knows becomes one
``EvidenceEvent``. Beliefs are derived from the log, never edited directly,
so the whole state can be replayed or re-scored when the update rule changes.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class EvidenceKind(str, Enum):
    QUIZ = "quiz"  # answered a question about the concept
    PREDICTION = "prediction"  # guessed before the reveal
    EXPLAIN_BACK = "explain_back"  # free-text explanation, graded 0..1 by an LLM rubric
    QUESTION = "question"  # asked about the concept → signal of a gap
    SELF_REPORT = "self_report"  # "I already know this" (people are poorly calibrated)
    DRILL_DOWN = "drill_down"  # opened more detail → interest, not mastery
    DWELL = "dwell"  # time on card → too noisy to move beliefs in v0
    TAUGHT = "taught"  # saw a teach card → forgive prior gap evidence (learning transition)


# Pseudo-observations per event. 0.0 = recorded for analytics, no belief change.
DEFAULT_WEIGHTS: Mapping[EvidenceKind, float] = {
    EvidenceKind.QUIZ: 1.0,
    EvidenceKind.PREDICTION: 0.8,
    EvidenceKind.EXPLAIN_BACK: 0.7,
    EvidenceKind.QUESTION: 0.3,
    EvidenceKind.SELF_REPORT: 0.5,
    EvidenceKind.DRILL_DOWN: 0.0,
    EvidenceKind.DWELL: 0.0,
    EvidenceKind.TAUGHT: 1.0,  # fraction of gap evidence (above the prior) forgiven
}

# Kinds that exercise recall — only these stretch or shrink the memory half-life.
RETRIEVAL_KINDS: frozenset[EvidenceKind] = frozenset(
    {EvidenceKind.QUIZ, EvidenceKind.PREDICTION, EvidenceKind.EXPLAIN_BACK}
)


@dataclass(frozen=True)
class EvidenceEvent:
    """One observation about one learner and one concept.

    ``outcome`` is in [0, 1]: 1 = demonstrated knowledge, 0 = demonstrated a gap.
    A QUESTION about a concept is recorded with outcome 0.
    """

    learner_id: str
    concept_id: str
    kind: EvidenceKind
    outcome: float
    ts: float = field(default_factory=time.time)
    weight: float | None = None  # override DEFAULT_WEIGHTS for this event
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not 0.0 <= self.outcome <= 1.0:
            raise ValueError(f"outcome must be in [0, 1], got {self.outcome}")
        if self.weight is not None and self.weight < 0:
            raise ValueError(f"weight must be >= 0, got {self.weight}")

    def effective_weight(self, weights: Mapping[EvidenceKind, float] = DEFAULT_WEIGHTS) -> float:
        return self.weight if self.weight is not None else weights.get(self.kind, 0.0)

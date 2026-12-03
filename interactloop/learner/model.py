"""LearnerModel — the one entry point the rest of the system talks to."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from interactloop.learner.beliefs import (
    DEFAULT_HALF_LIFE,
    Belief,
    HalfLifeParams,
    learn_transition,
    update,
)
from interactloop.learner.events import (
    DEFAULT_WEIGHTS,
    RETRIEVAL_KINDS,
    EvidenceEvent,
    EvidenceKind,
)
from interactloop.learner.store import LearnerStore


@dataclass
class LearnerModel:
    store: LearnerStore = field(default_factory=LearnerStore)
    weights: Mapping[EvidenceKind, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    half_life: HalfLifeParams = DEFAULT_HALF_LIFE

    def _apply(self, prior: Belief, event: EvidenceEvent) -> Belief:
        if event.kind is EvidenceKind.TAUGHT:
            return learn_transition(
                prior, forgive=event.effective_weight(self.weights), ts=event.ts
            )
        return update(
            prior,
            outcome=event.outcome,
            weight=event.effective_weight(self.weights),
            ts=event.ts,
            affects_half_life=event.kind in RETRIEVAL_KINDS,
            params=self.half_life,
        )

    def record(self, event: EvidenceEvent) -> Belief:
        """Append evidence and return the concept's updated belief."""
        prior = self.belief(event.learner_id, event.concept_id)
        posterior = self._apply(prior, event)
        self.store.append(event, posterior)
        return posterior

    def belief(self, learner_id: str, concept_id: str) -> Belief:
        return self.store.belief(learner_id, concept_id) or Belief(
            half_life_h=self.half_life.initial_h
        )

    def beliefs(self, learner_id: str) -> dict[str, Belief]:
        return self.store.beliefs(learner_id)

    def rebuild(self, learner_id: str | None = None) -> dict[tuple[str, str], Belief]:
        """Replay the log through the *current* weights and update rule.

        Use after changing weights or half-life params to re-score history.
        """
        state: dict[tuple[str, str], Belief] = {}
        for ev in self.store.events(learner_id):
            key = (ev.learner_id, ev.concept_id)
            prior = state.get(key, Belief(half_life_h=self.half_life.initial_h))
            state[key] = self._apply(prior, ev)
        self.store.replace_beliefs(learner_id, state)
        return state

"""Per-(learner, concept) belief: a Beta distribution plus a forgetting half-life.

Pure functions only — no I/O, no LLM. ``update`` returns a new ``Belief`` so the
store can replay the event log deterministically.
"""

from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class HalfLifeParams:
    initial_h: float = 24.0
    growth: float = 1.0  # successful recall multiplies half-life by (1 + growth·w·outcome)
    shrink: float = 0.5  # failed recall multiplies by max(floor, 1 - shrink·w·(1-outcome))
    floor_factor: float = 0.5
    min_h: float = 1.0
    max_h: float = 24.0 * 365


DEFAULT_HALF_LIFE = HalfLifeParams()


@dataclass(frozen=True)
class Belief:
    """Beta(alpha, beta) over 'knows this concept', with time decay on recall.

    Beta(1, 1) is the uninformed prior: mean 0.5, maximum uncertainty.
    """

    alpha: float = 1.0
    beta: float = 1.0
    half_life_h: float = DEFAULT_HALF_LIFE.initial_h
    last_evidence_ts: float | None = None
    n_events: int = 0

    def mean(self) -> float:
        return self.alpha / (self.alpha + self.beta)

    def variance(self) -> float:
        s = self.alpha + self.beta
        return (self.alpha * self.beta) / (s * s * (s + 1.0))

    def recall_prob(self, now: float) -> float:
        """Probability they can recall it *now*: mastery × exponential forgetting.

        v0 simplification: decay is applied to the mean. A trained model can
        separate 'learned' from 'retrievable' later behind the same interface.
        """
        if self.last_evidence_ts is None:
            return self.mean()
        hours = max(0.0, now - self.last_evidence_ts) / 3600.0
        return self.mean() * 2.0 ** (-hours / self.half_life_h)


def update(
    belief: Belief,
    *,
    outcome: float,
    weight: float,
    ts: float,
    affects_half_life: bool,
    params: HalfLifeParams = DEFAULT_HALF_LIFE,
) -> Belief:
    """Fold one weighted observation into a belief. Zero weight = no change."""
    if weight == 0.0:
        return belief

    half_life = belief.half_life_h
    if affects_half_life:
        if outcome >= 0.5:
            half_life *= 1.0 + params.growth * weight * outcome
        else:
            half_life *= max(params.floor_factor, 1.0 - params.shrink * weight * (1.0 - outcome))
        half_life = min(params.max_h, max(params.min_h, half_life))

    return replace(
        belief,
        alpha=belief.alpha + weight * outcome,
        beta=belief.beta + weight * (1.0 - outcome),
        half_life_h=half_life,
        last_evidence_ts=ts if affects_half_life else belief.last_evidence_ts or ts,
        n_events=belief.n_events + 1,
    )


def learn_transition(
    belief: Belief, *, forgive: float, ts: float, prior_beta: float = 1.0
) -> Belief:
    """Teaching changes what someone knows, so earlier wrong answers say less.

    Shrinks gap evidence above the prior by `forgive` (1.0 = reset to the prior).
    Success evidence is kept. This is the 'learn' step of knowledge tracing.
    """
    forgive = min(1.0, max(0.0, forgive))
    excess = max(0.0, belief.beta - prior_beta)
    return replace(
        belief,
        beta=prior_beta + excess * (1.0 - forgive),
        last_evidence_ts=belief.last_evidence_ts or ts,
        n_events=belief.n_events + 1,
    )

from __future__ import annotations

import pytest

from interactloop.learner import Belief, EvidenceEvent, EvidenceKind, LearnerModel, update
from tests.conftest import HOUR


def ev(kind: EvidenceKind, outcome: float, ts: float = 0.0, concept: str = "c") -> EvidenceEvent:
    return EvidenceEvent("alice", concept, kind, outcome, ts=ts)


class TestBelief:
    def test_prior_is_uninformed(self) -> None:
        b = Belief()
        assert b.mean() == 0.5
        assert b.variance() == pytest.approx(1 / 12)

    def test_success_raises_mean_and_lowers_variance(self) -> None:
        b = update(Belief(), outcome=1.0, weight=1.0, ts=0.0, affects_half_life=True)
        assert b.mean() > 0.5
        assert b.variance() < Belief().variance()

    def test_zero_weight_is_a_no_op(self) -> None:
        b = Belief()
        assert update(b, outcome=1.0, weight=0.0, ts=5.0, affects_half_life=True) is b

    def test_recall_halves_after_one_half_life(self) -> None:
        b = Belief(alpha=9, beta=1, half_life_h=24.0, last_evidence_ts=0.0)
        assert b.recall_prob(24 * HOUR) == pytest.approx(b.mean() / 2)

    def test_successful_recall_stretches_half_life_failure_shrinks_it(self) -> None:
        up = update(Belief(), outcome=1.0, weight=1.0, ts=0.0, affects_half_life=True)
        down = update(Belief(), outcome=0.0, weight=1.0, ts=0.0, affects_half_life=True)
        assert up.half_life_h > Belief().half_life_h > down.half_life_h

    def test_non_retrieval_evidence_leaves_half_life_alone(self) -> None:
        b = update(Belief(), outcome=0.0, weight=0.3, ts=0.0, affects_half_life=False)
        assert b.half_life_h == Belief().half_life_h


class TestEvents:
    def test_outcome_must_be_in_unit_interval(self) -> None:
        with pytest.raises(ValueError):
            ev(EvidenceKind.QUIZ, 1.5)


class TestLearnerModel:
    def test_quiz_success_moves_belief_more_than_self_report(self) -> None:
        m = LearnerModel()
        quiz = m.record(ev(EvidenceKind.QUIZ, 1.0, concept="a"))
        self_rep = m.record(ev(EvidenceKind.SELF_REPORT, 1.0, concept="b"))
        assert quiz.mean() > self_rep.mean() > 0.5

    def test_question_signals_a_gap(self) -> None:
        m = LearnerModel()
        assert m.record(ev(EvidenceKind.QUESTION, 0.0)).mean() < 0.5

    def test_drill_down_is_recorded_but_does_not_move_belief(self) -> None:
        m = LearnerModel()
        b = m.record(ev(EvidenceKind.DRILL_DOWN, 1.0))
        assert b.mean() == 0.5
        assert len(list(m.store.events("alice"))) == 1

    def test_rebuild_from_log_matches_live_state(self) -> None:
        m = LearnerModel()
        for i, (kind, outcome) in enumerate(
            [(EvidenceKind.PREDICTION, 0.0), (EvidenceKind.QUIZ, 1.0), (EvidenceKind.QUIZ, 1.0)]
        ):
            m.record(ev(kind, outcome, ts=i * HOUR))
        live = m.beliefs("alice")
        replayed = m.rebuild("alice")
        assert replayed[("alice", "c")] == live["c"]

    def test_rebuild_rescored_with_new_weights(self) -> None:
        m = LearnerModel()
        m.record(ev(EvidenceKind.SELF_REPORT, 1.0))
        before = m.belief("alice", "c").mean()
        m.weights = {**m.weights, EvidenceKind.SELF_REPORT: 0.0}
        m.rebuild("alice")
        assert m.belief("alice", "c").mean() == 0.5 < before

    def test_persists_to_sqlite_file(self, tmp_path) -> None:
        from interactloop.learner import LearnerStore

        path = str(tmp_path / "learner.db")
        m = LearnerModel(store=LearnerStore(path))
        m.record(ev(EvidenceKind.QUIZ, 1.0))
        m.store.close()
        reopened = LearnerModel(store=LearnerStore(path))
        assert reopened.belief("alice", "c").mean() > 0.5


class TestLearningFlow:
    """How many answers it takes to count as known — the user-facing feel of the model."""

    KNOWN = 0.7

    def _run(self, steps: list[tuple[EvidenceKind, float]]) -> float:
        m = LearnerModel()
        for i, (kind, outcome) in enumerate(steps):
            m.record(ev(kind, outcome, ts=float(i)))
        return m.belief("alice", "c").mean()

    def test_wrong_then_taught_then_two_right_is_known(self) -> None:
        q, t = EvidenceKind.QUIZ, EvidenceKind.TAUGHT
        assert self._run([(q, 0.0), (t, 1.0), (q, 1.0)]) < self.KNOWN
        assert self._run([(q, 0.0), (t, 1.0), (q, 1.0), (q, 1.0)]) >= self.KNOWN

    def test_self_report_plus_one_right_is_known(self) -> None:
        steps = [(EvidenceKind.SELF_REPORT, 1.0), (EvidenceKind.QUIZ, 1.0)]
        assert self._run(steps) >= self.KNOWN

    def test_cold_start_needs_two_right(self) -> None:
        q = EvidenceKind.QUIZ
        assert self._run([(q, 1.0)]) < self.KNOWN <= self._run([(q, 1.0), (q, 1.0)])

    def test_teaching_keeps_success_evidence(self) -> None:
        from interactloop.learner import learn_transition

        b = Belief(alpha=3.0, beta=2.0)
        after = learn_transition(b, forgive=1.0, ts=0.0)
        assert after.alpha == 3.0 and after.beta == 1.0

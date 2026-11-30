"""Fleiss' kappa: one agreement figure for a whole panel, not N(N-1)/2."""
from __future__ import annotations

import unittest

from juryrig import Judgment, MockJudge, agreement_matrix
from juryrig.agreement import (
    AgreementMatrixReport,
    AgreementThresholds,
    fleiss_kappa,
)

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
PAIRS = [
    ("How do plants make food?", "photosynthesis chlorophyll sunlight energy"),
    ("How do plants make food?", "plants eat soil"),
    ("What is chlorophyll?", "chlorophyll captures sunlight"),
]


class FixedScoreJudge:
    """Judge with a hard-coded score per response, for exact expectations."""

    def __init__(self, name: str, scores: dict[str, float]) -> None:
        self.name = name
        self._scores = scores

    def judge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        return Judgment(score=self._scores[response], reasoning=self.name)


class FleissKappaTest(unittest.TestCase):
    def test_matches_the_canonical_worked_example(self):
        # Fleiss' own 10-subject, 14-rater, 5-category table; published 0.210.
        counts = [
            [0, 0, 0, 0, 14],
            [0, 2, 6, 4, 2],
            [0, 0, 3, 5, 6],
            [0, 3, 9, 2, 0],
            [2, 2, 8, 1, 1],
            [7, 7, 0, 0, 0],
            [3, 2, 6, 3, 0],
            [2, 5, 3, 2, 2],
            [6, 5, 2, 1, 0],
            [0, 2, 2, 3, 7],
        ]
        raters: list[list[int]] = [[] for _ in range(14)]
        for row in counts:
            assigned = [cat for cat, n in enumerate(row, start=1) for _ in range(n)]
            self.assertEqual(len(assigned), 14)
            for rater, category in zip(raters, assigned):
                rater.append(category)

        self.assertAlmostEqual(fleiss_kappa(raters), 0.210, places=3)

    def test_perfect_agreement_is_one(self):
        self.assertEqual(fleiss_kappa([[1, 2, 3]] * 4), 1.0)

    def test_systematic_disagreement_is_negative(self):
        # Three raters, three categories, never any overlap: worse than chance.
        self.assertLess(fleiss_kappa([[1, 1], [2, 2], [3, 3]]), 0.0)

    def test_one_category_everywhere_is_perfect_not_undefined(self):
        # Chance agreement is already 1.0, so kappa has no denominator. Report
        # the concordance that was actually observed rather than NaN.
        self.assertEqual(fleiss_kappa([[1, 1, 1], [1, 1, 1]]), 1.0)

    def test_no_items_is_perfect(self):
        self.assertEqual(fleiss_kappa([[], [], []]), 1.0)

    def test_needs_two_raters(self):
        for raters in ([], [[1, 2]]):
            with self.subTest(raters=raters):
                with self.assertRaises(ValueError):
                    fleiss_kappa(raters)

    def test_ragged_input_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            fleiss_kappa([[1, 2], [1]])

        self.assertIn("same number of items", str(caught.exception))

    def test_tolerates_mixed_label_types(self):
        # Scores are floats here, but kappa is categorical and must not care.
        self.assertEqual(fleiss_kappa([["a", 1], ["a", 1]]), 1.0)


class PanelKappaReportTest(unittest.TestCase):
    def test_identical_judges_give_a_perfect_panel(self):
        report = agreement_matrix(
            [MockJudge("a", seed=0), MockJudge("b", seed=0)], PAIRS, RUBRIC
        )

        self.assertEqual(report.panel_kappa, 1.0)
        self.assertFalse(report.panel_flagged)

    def test_panel_kappa_appears_in_json_and_summary(self):
        report = agreement_matrix(
            [MockJudge("a", seed=0), MockJudge("b", seed=0)], PAIRS, RUBRIC
        )
        payload = report.to_dict()

        self.assertEqual(payload["panel_kappa"], 1.0)
        self.assertFalse(payload["panel_flagged"])
        self.assertIn("min_panel_kappa", payload["thresholds"])
        self.assertIn("panel Fleiss", report.summary())

    def test_a_three_way_split_is_caught_by_the_panel_figure(self):
        # Every judge scores every item differently, so no two ever agree.
        responses = [r for _, r in PAIRS]
        judges = [
            FixedScoreJudge("low", dict(zip(responses, [0.0, 0.1, 0.2]))),
            FixedScoreJudge("mid", dict(zip(responses, [0.4, 0.5, 0.6]))),
            FixedScoreJudge("high", dict(zip(responses, [0.7, 0.8, 0.9]))),
        ]
        report = agreement_matrix(judges, PAIRS, RUBRIC)

        self.assertLess(report.panel_kappa, 0.0)
        self.assertTrue(report.panel_flagged)
        self.assertIn("panel", report.failures)

    def test_a_raised_floor_can_gate_on_the_panel(self):
        # Noisy judges land on different buckets often enough for panel κ to
        # sit well below 1.0 while staying above the default floor of 0.0.
        # Raising the floor is what turns that into a failure.
        judges = [
            MockJudge(name, seed=i, noise=0.3) for i, name in enumerate("abc")
        ]
        loose = agreement_matrix(judges, PAIRS, RUBRIC)
        strict = agreement_matrix(
            judges,
            PAIRS,
            RUBRIC,
            thresholds=AgreementThresholds(min_panel_kappa=1.0),
        )

        self.assertEqual(loose.panel_kappa, strict.panel_kappa)
        self.assertLess(loose.panel_kappa, 1.0)
        self.assertGreater(loose.panel_kappa, 0.0)
        self.assertFalse(loose.panel_flagged)
        self.assertTrue(strict.panel_flagged)

    def test_minus_one_turns_the_panel_gate_off(self):
        # Kappa never goes below -1, so a -1 floor can never be undercut.
        responses = [r for _, r in PAIRS]
        judges = [
            FixedScoreJudge("low", dict(zip(responses, [0.0, 0.1, 0.2]))),
            FixedScoreJudge("high", dict(zip(responses, [0.7, 0.8, 0.9]))),
        ]
        report = agreement_matrix(
            judges,
            PAIRS,
            RUBRIC,
            thresholds=AgreementThresholds(min_panel_kappa=-1.0),
        )

        self.assertLess(report.panel_kappa, 0.0)
        self.assertFalse(report.panel_flagged)
        self.assertNotIn("panel", report.failures)

    def test_only_the_panel_floor_may_go_negative(self):
        AgreementThresholds(min_panel_kappa=-1.0)  # allowed
        for kwargs in (
            {"min_panel_kappa": -1.1},
            {"min_kappa": -0.5},
            {"min_within_eps_rate": -0.1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    AgreementThresholds(**kwargs)

    def test_an_unmeasured_panel_does_not_flag(self):
        # None means nobody computed it, which is not the same as passing —
        # but it is also nothing to fail.
        report = AgreementMatrixReport(
            judges=("a", "b"), cases=0, epsilon=0.05, panel_kappa=None
        )

        self.assertFalse(report.panel_flagged)
        self.assertEqual(report.failures, ())
        self.assertNotIn("panel Fleiss", report.summary())


if __name__ == "__main__":
    unittest.main()

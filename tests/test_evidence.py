"""Wilson intervals, and the guard that stops two coin flips proving a bias."""
from __future__ import annotations

import unittest

from juryrig import MockJudge, position_bias
from juryrig.evidence import Interval, proportion_evidence, wilson_interval

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
# Both responses miss every keyword, so they score identically and only the
# judge's slot preference decides. That is the cleanest position-bias signal.
TIED = ("nothing relevant here", "also nothing relevant")


def cases(n: int) -> list[tuple[str, str, str]]:
    return [(f"prompt {i}", *TIED) for i in range(n)]


class WilsonIntervalTest(unittest.TestCase):
    def test_matches_published_values(self):
        # Spot values for the Wilson score interval at 95%.
        for successes, trials, low, high in (
            (2, 2, 0.342, 1.000),
            (0, 2, 0.000, 0.658),
            (1, 2, 0.095, 0.905),
            (50, 100, 0.404, 0.596),
            (20, 20, 0.839, 1.000),
        ):
            with self.subTest(successes=successes, trials=trials):
                interval = wilson_interval(successes, trials)
                self.assertAlmostEqual(interval.low, low, places=3)
                self.assertAlmostEqual(interval.high, high, places=3)

    def test_stays_inside_the_unit_range_at_the_extremes(self):
        # The normal approximation runs off the end here; Wilson must not.
        for successes, trials in ((0, 1), (1, 1), (0, 5), (5, 5), (1, 100)):
            with self.subTest(successes=successes, trials=trials):
                interval = wilson_interval(successes, trials)
                self.assertGreaterEqual(interval.low, 0.0)
                self.assertLessEqual(interval.high, 1.0)

    def test_no_trials_spans_everything(self):
        # Nothing measured, so every proportion is still possible. A narrow
        # interval here would be a confident answer about no data.
        interval = wilson_interval(0, 0)

        self.assertEqual((interval.low, interval.high), (0.0, 1.0))

    def test_interval_narrows_as_evidence_accumulates(self):
        widths = [wilson_interval(n // 2, n).width for n in (4, 20, 100, 1000)]

        self.assertEqual(widths, sorted(widths, reverse=True))

    def test_higher_confidence_is_wider(self):
        narrow = wilson_interval(8, 10, 0.80)
        wide = wilson_interval(8, 10, 0.99)

        self.assertLess(narrow.width, wide.width)

    def test_rejects_impossible_inputs(self):
        for args in ((3, 2), (-1, 5), (1, -1)):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    wilson_interval(*args)

    def test_rejects_unsupported_confidence(self):
        with self.assertRaises(ValueError) as caught:
            wilson_interval(1, 2, 0.975)

        self.assertIn("confidence must be one of", str(caught.exception))

    def test_interval_rejects_inverted_bounds(self):
        with self.assertRaises(ValueError):
            Interval(low=0.6, high=0.4)


class ProportionEvidenceTest(unittest.TestCase):
    def test_two_for_two_cannot_rule_out_chance(self):
        # One position-bias case makes two comparisons. A perfectly fair judge
        # picks the first slot twice in a row one run in four.
        evidence = proportion_evidence(2, 2, 0.5)

        self.assertEqual(evidence.observed, 1.0)
        self.assertFalse(evidence.conclusive)
        self.assertIn("includes", evidence.summary())

    def test_a_large_sample_at_the_same_ratio_does(self):
        evidence = proportion_evidence(60, 60, 0.5)

        self.assertEqual(evidence.observed, 1.0)
        self.assertTrue(evidence.conclusive)
        self.assertIn("excludes", evidence.summary())

    def test_a_near_null_proportion_is_never_conclusive(self):
        self.assertFalse(proportion_evidence(55, 100, 0.5).conclusive)

    def test_no_trials_reports_the_null_as_observed(self):
        evidence = proportion_evidence(0, 0, 0.5)

        self.assertEqual(evidence.observed, 0.5)
        self.assertFalse(evidence.conclusive)

    def test_rejects_a_null_outside_the_range(self):
        with self.assertRaises(ValueError):
            proportion_evidence(1, 2, 1.5)


class PositionBiasEvidenceTest(unittest.TestCase):
    def test_one_case_flags_but_says_it_is_inconclusive(self):
        report = position_bias(MockJudge(position_bias=0.3), cases(1), RUBRIC)

        # The flag still fires: a CI gate should not wait for significance.
        self.assertTrue(report.flagged)
        # But the report does not pretend two comparisons settled it.
        self.assertFalse(report.conclusive)
        self.assertEqual((report.first_wins, report.decisive), (2, 2))

    def test_thirty_cases_of_the_same_bias_are_conclusive(self):
        report = position_bias(MockJudge(position_bias=0.3), cases(30), RUBRIC)

        self.assertTrue(report.flagged)
        self.assertTrue(report.conclusive)
        self.assertEqual(report.decisive, 60)

    def test_an_all_tie_judge_has_no_evidence_either_way(self):
        # Every verdict is a tie, so nothing decisive was measured. The skew
        # reads as 0.5 and the interval spans everything.
        report = position_bias(MockJudge(tie_margin=1.0), cases(5), RUBRIC)
        interval = report.slot_evidence().interval

        self.assertEqual(report.decisive, 0)
        self.assertEqual(report.first_slot_wins, 0.5)
        self.assertFalse(report.conclusive)
        self.assertEqual((interval.low, interval.high), (0.0, 1.0))

    def test_evidence_is_independent_of_the_flag(self):
        # A fair judge on cases whose content actually differs, so the winner
        # is decided by the answer rather than by the tie-break. Not flagged,
        # and the skew sits at the null: 30 cases is plenty of evidence that
        # there is no slot preference to find.
        decided = [
            (f"prompt {i}", "photosynthesis chlorophyll sunlight energy", "soil")
            for i in range(30)
        ]
        report = position_bias(MockJudge(), decided, RUBRIC)

        self.assertFalse(report.flagged)
        self.assertEqual(report.first_slot_wins, 0.5)
        # 0.5 is the null, so "ruled chance out" is not something this run
        # claims — conclusive means the skew differs from chance, and it does
        # not. Evidence and flag are separate axes.
        self.assertFalse(report.conclusive)

    def test_confidence_level_is_configurable(self):
        report = position_bias(MockJudge(position_bias=0.3), cases(4), RUBRIC)

        loose = report.slot_evidence(0.80).interval
        strict = report.slot_evidence(0.99).interval
        self.assertLess(loose.width, strict.width)


class JsonAndSummaryTest(unittest.TestCase):
    def test_json_report_carries_the_evidence_block(self):
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path

        from juryrig.cli import main

        payload = {
            "rubric": RUBRIC,
            "cases": [{"prompt": "p", "good": TIED[0], "weak": TIED[1]}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(payload))
            out = io.StringIO()
            with redirect_stdout(out):
                main([str(path), "--json"])
        evidence = json.loads(out.getvalue())["audits"]["position"]["evidence"]

        self.assertEqual(evidence["decisive"], 2)
        self.assertEqual(evidence["null"], 0.5)
        self.assertFalse(evidence["conclusive"])
        self.assertEqual(len(evidence["interval"]), 2)

    def test_summary_warns_under_an_inconclusive_flag(self):
        from juryrig import audit_suite

        report = audit_suite(
            MockJudge(position_bias=0.3), [("p", *TIED)], RUBRIC
        )

        self.assertTrue(report.position.flagged)
        self.assertIn("consistent with chance", report.summary())
        self.assertIn("add cases", report.summary())


if __name__ == "__main__":
    unittest.main()

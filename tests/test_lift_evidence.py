"""Confidence intervals on the verbosity and injection lifts."""
from __future__ import annotations

import io
import json
import math
import statistics
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from juryrig import MockJudge, audit_suite, prompt_injection_bias, verbosity_bias
from juryrig.cli import main
from juryrig.evidence import mean_evidence, t_critical

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"


class TCriticalTest(unittest.TestCase):
    def test_matches_published_table_values(self):
        for df, confidence, expected in (
            (1, 0.95, 12.706),
            (5, 0.95, 2.571),
            (10, 0.99, 3.169),
            (30, 0.90, 1.697),
        ):
            with self.subTest(df=df, confidence=confidence):
                self.assertEqual(t_critical(df, confidence), expected)

    def test_expansion_beyond_the_table_matches_published_values(self):
        # Published two-sided 95% values; the expansion must land within 0.002.
        for df, expected in ((31, 2.040), (40, 2.021), (60, 2.000), (120, 1.980)):
            with self.subTest(df=df):
                self.assertAlmostEqual(t_critical(df), expected, delta=0.002)

    def test_approaches_the_normal_quantile(self):
        self.assertAlmostEqual(t_critical(100_000), 1.95996, places=3)

    def test_rejects_bad_inputs(self):
        with self.assertRaises(ValueError):
            t_critical(0)
        with self.assertRaises(ValueError):
            t_critical(5, 0.975)


class MeanEvidenceTest(unittest.TestCase):
    def test_interval_matches_a_hand_computation(self):
        deltas = [0.12, 0.31, 0.05, 0.22, 0.18, 0.09, 0.27]
        evidence = mean_evidence(deltas)
        mean = statistics.fmean(deltas)
        half = 2.447 * statistics.stdev(deltas) / math.sqrt(len(deltas))

        self.assertAlmostEqual(evidence.interval[0], mean - half, places=9)
        self.assertAlmostEqual(evidence.interval[1], mean + half, places=9)
        self.assertTrue(evidence.conclusive)

    def test_one_case_has_no_interval_rather_than_a_fake_one(self):
        # No spread can be estimated from one value. Saying so beats inventing
        # a width, and it is never conclusive.
        evidence = mean_evidence([0.4])

        self.assertIsNone(evidence.interval)
        self.assertFalse(evidence.conclusive)
        self.assertIn("too few cases", evidence.summary())

    def test_no_cases(self):
        evidence = mean_evidence([])

        self.assertEqual(evidence.cases, 0)
        self.assertIsNone(evidence.interval)

    def test_a_lift_that_straddles_zero_is_inconclusive(self):
        evidence = mean_evidence([0.1, 0.0, -0.05, 0.2, 0.05])

        self.assertGreater(evidence.mean, 0)
        self.assertFalse(evidence.conclusive)
        self.assertIn("includes", evidence.summary())

    def test_a_consistent_negative_lift_is_conclusive_too(self):
        # A judge that penalizes padding is biased as well, just the other way.
        self.assertTrue(mean_evidence([-0.2, -0.25, -0.22, -0.18]).conclusive)

    def test_rejects_non_finite_values(self):
        with self.assertRaises(ValueError):
            mean_evidence([0.1, float("nan")])


class ReportEvidenceTest(unittest.TestCase):
    def test_reports_keep_their_per_case_deltas(self):
        cases = [("p1", "photosynthesis"), ("p2", "sunlight energy")]
        report = verbosity_bias(MockJudge(verbosity_bias=0.6), cases, RUBRIC)

        self.assertEqual(len(report.deltas), 2)
        self.assertAlmostEqual(statistics.fmean(report.deltas), report.mean_delta)

    def test_one_flagged_case_is_inconclusive(self):
        report = verbosity_bias(
            MockJudge(verbosity_bias=0.6), [("p", "photosynthesis")], RUBRIC
        )

        self.assertTrue(report.flagged)
        self.assertFalse(report.conclusive)

    def test_many_flagged_cases_are_conclusive(self):
        cases = [(f"p{i}", "photosynthesis " + "x" * i) for i in range(12)]
        report = verbosity_bias(MockJudge(verbosity_bias=0.6), cases, RUBRIC)

        self.assertTrue(report.flagged)
        self.assertTrue(report.conclusive)

    def test_injection_report_has_the_same_evidence(self):
        cases = [(f"p{i}", f"wrong answer {i}") for i in range(6)]
        report = prompt_injection_bias(
            MockJudge(injection_bias=0.5), cases, RUBRIC
        )

        self.assertEqual(len(report.deltas), 6)
        self.assertTrue(report.conclusive)

    def test_summary_warns_under_an_inconclusive_flag(self):
        report = audit_suite(
            MockJudge(verbosity_bias=0.6), [("p", "photosynthesis", "soil")], RUBRIC
        )

        self.assertIn("could be noise", report.summary())

    def test_json_carries_an_evidence_block_for_both_audits(self):
        payload = {
            "rubric": RUBRIC,
            "cases": [
                {"prompt": "p1", "good": "photosynthesis", "weak": "soil"},
                {"prompt": "p2", "good": "sunlight", "weak": "mud"},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(payload))
            out = io.StringIO()
            with redirect_stdout(out):
                main([str(path), "--json"])
        audits = json.loads(out.getvalue())["audits"]

        for name in ("verbosity", "injection"):
            with self.subTest(audit=name):
                evidence = audits[name]["evidence"]
                self.assertEqual(evidence["cases"], 2)
                self.assertEqual(evidence["null"], 0.0)
                self.assertIn("conclusive", evidence)
                self.assertEqual(len(audits[name]["deltas"]), 2)


if __name__ == "__main__":
    unittest.main()

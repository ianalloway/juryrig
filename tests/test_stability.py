"""juryrig consistency: does the judge give the same answer twice?"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import Judgment, MockJudge
from juryrig.cli import main
from juryrig.stability import case_stability

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASES = [(f"p{i}", "photosynthesis chlorophyll", "soil") for i in range(4)]


class Flipper:
    """A pairwise judge that alternates its verdict on every call."""

    name = "flipper"

    def __init__(self) -> None:
        self.calls = 0

    def judge(self, *, prompt, response, rubric) -> Judgment:
        return Judgment(score=0.5)

    def compare(self, *, prompt, a, b, rubric):
        self.calls += 1
        return "A" if self.calls % 2 else "B"


class ScoreOnly:
    name = "score-only"

    def judge(self, *, prompt, response, rubric) -> Judgment:
        return Judgment(score=0.5)


class CaseStabilityTest(unittest.TestCase):
    def test_a_steady_judge_is_stable_everywhere(self):
        report = case_stability(MockJudge(), CASES, RUBRIC)

        self.assertFalse(report.flagged)
        self.assertEqual(report.unstable_verdicts, ())
        self.assertIn("is order, not wavering", report.summary())

    def test_a_flipping_judge_is_caught_per_case(self):
        report = case_stability(Flipper(), CASES, RUBRIC, runs=4)

        self.assertTrue(report.flagged)
        self.assertEqual(report.unstable_verdicts, (0, 1, 2, 3))
        self.assertIn("changing its mind", report.summary())

    def test_score_instability_is_reported_separately(self):
        report = case_stability(MockJudge(instability=0.9), CASES, RUBRIC)

        self.assertTrue(report.unstable_scores)

    def test_a_score_only_judge_skips_verdicts_and_says_so(self):
        report = case_stability(ScoreOnly(), CASES, RUBRIC)

        self.assertFalse(report.pairwise)
        self.assertTrue(all(case.verdict is None for case in report.cases))
        self.assertIn("skipped", report.summary())

    def test_one_run_is_refused(self):
        # One run cannot disagree with itself.
        with self.assertRaises(ValueError):
            case_stability(MockJudge(), CASES, RUBRIC, runs=1)

    def test_no_cases_is_refused(self):
        with self.assertRaises(ValueError):
            case_stability(MockJudge(), [], RUBRIC)

    def test_to_dict_has_every_case(self):
        payload = case_stability(Flipper(), CASES[:2], RUBRIC).to_dict()

        self.assertEqual(len(payload["cases"]), 2)
        self.assertEqual(payload["unstable_verdicts"], [0, 1])
        self.assertIn("counts", payload["cases"][0]["verdict"])


class ConsistencyCliTest(unittest.TestCase):
    def run_cli(self, *args):
        payload = {
            "rubric": RUBRIC,
            "cases": [{"prompt": p, "good": g, "weak": w} for p, g, w in CASES],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(payload))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["consistency", str(path), *args])
            return code, out.getvalue(), err.getvalue()

    def test_stable_mock_exits_zero(self):
        code, out, _ = self.run_cli()

        self.assertEqual(code, 0)
        self.assertIn("STABLE", out)
        self.assertIn("usage", out)

    def test_json_is_versioned_and_counts_calls(self):
        _, out, _ = self.run_cli("--json", "--runs", "3")
        payload = json.loads(out)

        self.assertEqual(payload["report"], "consistency")
        self.assertEqual(payload["runs"], 3)
        # 4 cases x 3 runs of the fixed-order comparison, and of the score.
        self.assertEqual(payload["usage"]["compare_calls"], 12)
        self.assertEqual(payload["usage"]["judge_calls"], 12)

    def test_bad_runs_exits_two(self):
        code, _, err = self.run_cli("--runs", "1")

        self.assertEqual(code, 2)
        self.assertIn("runs", err)


if __name__ == "__main__":
    unittest.main()

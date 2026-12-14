"""juryrig diff on consistency and calibrate-judge reports."""
from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig.cli import main
from juryrig.diff import diff_reports

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASES = {
    "rubric": RUBRIC,
    "cases": [
        {"prompt": "p1", "good": "photosynthesis chlorophyll", "weak": "soil"},
        {"prompt": "p2", "good": "sunlight energy", "weak": "mud"},
    ],
}
ANNOTATIONS = (
    "annotator,prompt,response,label\n"
    "a,p1,photosynthesis chlorophyll,5\n"
    "b,p1,photosynthesis chlorophyll,4\n"
    "a,p2,nothing relevant,1\n"
    "b,p2,nothing relevant,2\n"
)


def run(argv: list[str]) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue() + err.getvalue()


class _Reports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cases, ann = root / "cases.json", root / "ann.csv"
        cases.write_text(json.dumps(CASES))
        ann.write_text(ANNOTATIONS)
        cls.root = root
        _, out = run(["consistency", str(cases), "--json"])
        cls.consistency = json.loads(out)
        _, out = run([
            "calibrate-judge", str(ann), "--rubric", RUBRIC, "--pass-at", "4",
            "--label-scale", "1,5", "--json",
        ])
        cls.calibration = json.loads(out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def write(self, name: str, report: dict) -> str:
        path = self.root / name
        path.write_text(json.dumps(report))
        return str(path)


def unstable(report: dict, index: int) -> dict:
    """The same report with case `index` turned verdict-unstable."""
    report = copy.deepcopy(report)
    case = report["cases"][index]
    case["flagged"] = True
    case["verdict"] = {"stability": 0.6, "modal": "A", "counts": {"A": 3, "B": 2}}
    report["unstable_verdicts"] = sorted({*report["unstable_verdicts"], index})
    report["flagged"] = True
    return report


class ConsistencyDiffTest(_Reports):
    def test_identical_reports_do_not_regress(self):
        diff = diff_reports(self.consistency, self.consistency)
        self.assertFalse(diff.regressed)
        self.assertEqual(diff.warnings, ())
        metrics = {c.metric for c in diff.changes}
        self.assertEqual(metrics, {
            "unstable_verdict_rate", "unstable_score_rate",
            "mean_verdict_stability", "max_score_spread",
        })

    def test_a_newly_unstable_case_is_a_regression(self):
        diff = diff_reports(self.consistency, unstable(self.consistency, 0))
        self.assertTrue(diff.regressed)
        by_metric = {c.metric: c for c in diff.changes}
        self.assertAlmostEqual(by_metric["unstable_verdict_rate"].delta, 0.5)
        self.assertTrue(by_metric["unstable_verdict_rate"].regression)
        # Stability falling is the bad direction for that metric.
        self.assertTrue(by_metric["mean_verdict_stability"].regression)
        self.assertIn("consistency: newly flagged", diff.regressions)

    def test_recovering_is_an_improvement(self):
        diff = diff_reports(unstable(self.consistency, 0), self.consistency)
        self.assertFalse(diff.regressed)
        self.assertTrue(diff.improvements)

    def test_rates_not_counts_across_suite_sizes(self):
        # One unstable case in two, then one in four: the rate halved, so a
        # bigger suite with the same single failure is not a regression.
        small = unstable(self.consistency, 0)
        big = copy.deepcopy(small)
        extra = copy.deepcopy(self.consistency["cases"])
        for offset, case in enumerate(extra):
            case["index"] = 2 + offset
            case["prompt"] = f"extra {offset}"
        big["cases"] = big["cases"] + extra
        diff = diff_reports(small, big)
        rate = next(c for c in diff.changes if c.metric == "unstable_verdict_rate")
        self.assertAlmostEqual(rate.before, 0.5)
        self.assertAlmostEqual(rate.after, 0.25)
        self.assertFalse(rate.regression)
        self.assertTrue(any("prompts differ" in w for w in diff.warnings))

    def test_changed_results_alone_do_not_warn_about_the_suite(self):
        diff = diff_reports(self.consistency, unstable(self.consistency, 1))
        self.assertFalse(any("prompts" in w for w in diff.warnings))

    def test_run_count_change_warns(self):
        more = copy.deepcopy(self.consistency)
        more["runs"] = 10
        diff = diff_reports(self.consistency, more)
        self.assertTrue(any(w.startswith("runs differ") for w in diff.warnings))

    def test_verdict_rate_is_unknown_without_pairwise(self):
        report = copy.deepcopy(self.consistency)
        report["pairwise"] = False
        for case in report["cases"]:
            case["verdict"] = None
        diff = diff_reports(report, report)
        by_metric = {c.metric: c for c in diff.changes}
        self.assertIsNone(by_metric["unstable_verdict_rate"].before)
        self.assertIsNone(by_metric["mean_verdict_stability"].before)
        self.assertFalse(diff.regressed)

    def test_cli_exit_code(self):
        before = self.write("c_before.json", self.consistency)
        after = self.write("c_after.json", unstable(self.consistency, 0))
        code, out = run(["diff", before, after])
        self.assertEqual(code, 1)
        self.assertIn("unstable_verdict_rate", out)
        code, _ = run(["diff", before, before])
        self.assertEqual(code, 0)


class CalibrateJudgeDiffTest(_Reports):
    def test_identical_reports_do_not_regress(self):
        diff = diff_reports(self.calibration, self.calibration)
        self.assertFalse(diff.regressed)
        self.assertEqual(
            {c.metric for c in diff.changes},
            {"expected_calibration_error", "brier_score"},
        )

    def test_worse_ece_is_a_regression(self):
        worse = copy.deepcopy(self.calibration)
        worse["expected_calibration_error"] += 0.2
        diff = diff_reports(self.calibration, worse)
        self.assertTrue(diff.regressed)

    def test_pass_mark_must_match(self):
        other = copy.deepcopy(self.calibration)
        other["pass_at"] = 3
        with self.assertRaisesRegex(ValueError, "pass_at"):
            diff_reports(self.calibration, other)

    def test_bins_must_match(self):
        other = copy.deepcopy(self.calibration)
        other["bins"] = other["bins"] + 1
        with self.assertRaisesRegex(ValueError, "bins"):
            diff_reports(self.calibration, other)

    def test_judge_change_warns(self):
        other = copy.deepcopy(self.calibration)
        other["judge"] = "another"
        diff = diff_reports(self.calibration, other)
        self.assertTrue(any(w.startswith("judge differ") for w in diff.warnings))

    def test_cli_refuses_mismatched_pass_mark(self):
        other = copy.deepcopy(self.calibration)
        other["pass_at"] = 3
        code, out = run([
            "diff", self.write("cj_a.json", self.calibration),
            self.write("cj_b.json", other),
        ])
        self.assertEqual(code, 2)
        self.assertIn("pass_at", out)


if __name__ == "__main__":
    unittest.main()

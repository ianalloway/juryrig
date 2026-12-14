"""estimate for consistency and calibrate-judge: counts match real runs."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig.annotators import annotators_from_records
from juryrig.cli import main
from juryrig.estimate import count_calibration_calls, count_calls

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASES = {
    "rubric": RUBRIC,
    "cases": [
        {"prompt": "p1", "good": "photosynthesis chlorophyll", "weak": "soil"},
        {"prompt": "p2", "good": "sunlight energy", "weak": "mud"},
        {"prompt": "p3", "good": "chlorophyll", "weak": "rocks"},
    ],
}
# p2 splits evenly at --pass-at 4 (5 passes, 1 fails), so it is not scored.
ANNOTATIONS = (
    "annotator,prompt,response,label\n"
    "a,p1,r1,5\nb,p1,r1,4\n"
    "a,p2,r2,1\nb,p2,r2,5\n"
    "a,p3,r3,2\nb,p3,r3,1\n"
)


def run(argv: list[str]) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue() + err.getvalue()


class _Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cases = root / "cases.json"
        self.cases.write_text(json.dumps(CASES))
        self.labels = root / "labels.csv"
        self.labels.write_text(ANNOTATIONS)

    def tearDown(self):
        self.tmp.cleanup()

    def estimate(self, *extra: str) -> dict:
        code, out = run(["estimate", *extra, "--json"])
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def real_calls(self, *argv: str) -> int:
        _, out = run([*argv, "--json"])
        return json.loads(out)["usage"]["calls"]


class ConsistencyEstimateTest(_Files):
    def test_matches_a_real_run(self):
        for runs in ("2", "5"):
            with self.subTest(runs=runs):
                est = self.estimate(
                    str(self.cases), "--command", "consistency", "--runs", runs
                )
                self.assertEqual(est["command"], "consistency")
                self.assertEqual(
                    est["calls"],
                    self.real_calls("consistency", str(self.cases), "--runs", runs),
                )

    def test_runs_times_cases_on_each_side(self):
        cases = [(c["prompt"], c["good"], c["weak"]) for c in CASES["cases"]]
        self.assertEqual(count_calls("consistency", cases, RUBRIC, runs=4), (12, 12))
        self.assertEqual(
            count_calls("consistency", cases, RUBRIC, runs=4, pairwise=False),
            (12, 0),
        )

    def test_one_run_is_refused_as_consistency_would(self):
        code, out = run([
            "estimate", str(self.cases), "--command", "consistency", "--runs", "1",
        ])
        self.assertEqual(code, 2)
        self.assertIn("at least 2", out)


class CalibrateJudgeEstimateTest(_Files):
    def test_matches_a_real_run(self):
        est = self.estimate(
            str(self.labels), "--command", "calibrate-judge", "--pass-at", "4",
            "--label-scale", "1,5",
        )
        self.assertEqual(est["calls"], 2)
        self.assertEqual(est["compare_calls"], 0)
        self.assertEqual(
            est["calls"],
            self.real_calls(
                "calibrate-judge", str(self.labels), "--rubric", RUBRIC,
                "--pass-at", "4", "--label-scale", "1,5",
            ),
        )

    def test_the_pass_mark_changes_the_count(self):
        records = [
            {"annotator": a, "prompt": p, "response": r, "label": label}
            for a, p, r, label in (
                ("a", "p1", "r1", 5), ("b", "p1", "r1", 4),
                ("a", "p2", "r2", 1), ("b", "p2", "r2", 5),
                ("a", "p3", "r3", 2), ("b", "p3", "r3", 1),
            )
        ]
        annotators = annotators_from_records(records, scale=(1, 5))
        self.assertEqual(count_calibration_calls(annotators, 4), (2, 0))
        # At 1 every label passes, so nothing splits and all three are scored.
        self.assertEqual(count_calibration_calls(annotators, 1), (3, 0))

    def test_needs_a_pass_mark(self):
        code, out = run(["estimate", str(self.labels), "--command", "calibrate-judge"])
        self.assertEqual(code, 2)
        self.assertIn("--pass-at", out)

    def test_pass_mark_is_refused_for_other_commands(self):
        code, out = run(["estimate", str(self.cases), "--pass-at", "4"])
        self.assertEqual(code, 2)
        self.assertIn("only applies", out)

    def test_count_calls_points_elsewhere(self):
        with self.assertRaisesRegex(ValueError, "count_calibration_calls"):
            count_calls("calibrate-judge", [], RUBRIC)


if __name__ == "__main__":
    unittest.main()

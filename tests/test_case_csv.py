"""--cases-csv: one row per case, safe to open in a spreadsheet."""
from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path

from juryrig import Judgment, MockJudge, audit_suite
from juryrig.cli import main
from juryrig.suite import CASE_COLUMNS, case_rows, spreadsheet_safe

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASES = [
    ("How do plants make food?", "photosynthesis chlorophyll", "soil"),
    ("What do leaves contain?", "nothing relevant", "also nothing"),
]


class CaseRowsTest(unittest.TestCase):
    def test_one_row_per_case_with_every_column(self):
        rows = case_rows(audit_suite(MockJudge(), CASES, RUBRIC), CASES)

        self.assertEqual(len(rows), 2)
        self.assertEqual(tuple(rows[0]), CASE_COLUMNS)
        self.assertEqual([r["position_flipped"] for r in rows], ["no", "yes"])

    def test_numbers_match_the_report(self):
        report = audit_suite(MockJudge(verbosity_bias=0.6), CASES, RUBRIC)
        rows = case_rows(report, CASES)

        self.assertEqual(
            [r["verbosity_delta"] for r in rows], list(report.verbosity.deltas)
        )
        self.assertEqual(
            [r["consistency_spread"] for r in rows], list(report.consistency_spreads)
        )

    def test_a_skipped_position_audit_is_blank_not_no(self):
        # "no" would claim the case passed an audit that never ran.
        class ScoreOnly:
            name = "score-only"

            def judge(self, *, prompt, response, rubric):
                return Judgment(score=0.5)

        rows = case_rows(audit_suite(ScoreOnly(), CASES, RUBRIC), CASES)

        self.assertEqual([r["position_flipped"] for r in rows], ["", ""])

    def test_missing_per_case_data_is_blank_not_zero(self):
        report = audit_suite(MockJudge(), CASES, RUBRIC)
        bare = replace(report, consistency_spreads=())

        self.assertEqual(case_rows(bare, CASES)[0]["consistency_spread"], "")


class SpreadsheetSafeTest(unittest.TestCase):
    def test_formula_prefixes_are_neutralized(self):
        for text in ("=HYPERLINK(\"x\")", "+1+1", "-2+3", "@SUM(A1)", "\tx", "\rx"):
            with self.subTest(text=text):
                self.assertEqual(spreadsheet_safe(text), "'" + text)

    def test_ordinary_text_is_untouched(self):
        self.assertEqual(spreadsheet_safe("How do plants?"), "How do plants?")
        self.assertEqual(spreadsheet_safe(""), "")

    def test_numbers_are_untouched_even_when_negative(self):
        self.assertEqual(spreadsheet_safe(-0.25), -0.25)
        self.assertEqual(spreadsheet_safe(0), 0)


class CaseCsvCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.csv_path = Path(self.tmp.name) / "out.csv"

    def run_audit(self, cases, *args):
        payload = {
            "rubric": RUBRIC,
            "cases": [{"prompt": p, "good": g, "weak": w} for p, g, w in cases],
        }
        path = Path(self.tmp.name) / "cases.json"
        path.write_text(json.dumps(payload))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(path), *args])
        return code, out.getvalue(), err.getvalue()

    def read_rows(self) -> list[dict]:
        with self.csv_path.open(newline="", encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    def test_writes_the_file_alongside_normal_output(self):
        code, out, _ = self.run_audit(CASES, "--cases-csv", str(self.csv_path))

        self.assertEqual(code, 1)
        self.assertIn("FLAGGED", out)
        self.assertEqual([r["prompt"] for r in self.read_rows()],
                         [p for p, _, _ in CASES])

    def test_a_formula_prompt_is_written_as_text(self):
        hostile = [("=HYPERLINK(\"http://x\",\"click\")", "photosynthesis", "soil")]
        self.run_audit(hostile, "--cases-csv", str(self.csv_path))

        self.assertTrue(self.read_rows()[0]["prompt"].startswith("'="))

    def test_an_unwritable_path_exits_two(self):
        code, _, err = self.run_audit(
            CASES, "--cases-csv", "/nonexistent/dir/out.csv"
        )

        self.assertEqual(code, 2)
        self.assertIn("could not write", err)


if __name__ == "__main__":
    unittest.main()

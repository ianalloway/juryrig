"""--explain: the cases behind each flag."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import Judgment, MockJudge, audit_suite, position_bias
from juryrig.cli import main
from juryrig.suite import explain

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASES = [
    ("How do plants make food?", "photosynthesis chlorophyll", "soil"),
    ("What do leaves contain?", "nothing relevant", "also nothing"),
    ("Where does plant energy come from?", "sunlight energy", "mud"),
]


class FlippedTest(unittest.TestCase):
    def test_position_report_records_which_cases_flipped(self):
        report = position_bias(MockJudge(), CASES, RUBRIC)

        # Only the tied case (no keyword in either answer) is decided by order.
        self.assertEqual(report.flipped, (1,))
        self.assertEqual(report.flips, len(report.flipped))

    def test_no_flips_is_an_empty_tuple(self):
        decided = [CASES[0], CASES[2]]

        self.assertEqual(position_bias(MockJudge(), decided, RUBRIC).flipped, ())


class ExplainTest(unittest.TestCase):
    def test_names_the_flipped_case_by_prompt(self):
        report = audit_suite(MockJudge(), CASES, RUBRIC)
        lines = explain(report, CASES)

        self.assertIn("position: 1 of 3 case(s) flipped", lines[0])
        self.assertIn("#1  What do leaves contain?", lines[1])

    def test_lifts_are_ranked_largest_first(self):
        report = audit_suite(MockJudge(verbosity_bias=0.6), CASES, RUBRIC)
        lines = explain(report, CASES)
        start = lines.index("verbosity: largest score lifts")
        lifts = [float(line.split()[1]) for line in lines[start + 1 : start + 4]]

        self.assertEqual(lifts, sorted(lifts, reverse=True))

    def test_top_limits_each_list(self):
        report = audit_suite(MockJudge(verbosity_bias=0.6), CASES, RUBRIC)
        lines = explain(report, CASES, top=1)
        start = lines.index("verbosity: largest score lifts")
        rows = []
        for line in lines[start + 1 :]:
            if not line.startswith("  #"):
                break
            rows.append(line)

        self.assertEqual(len(rows), 1)

    def test_consistency_lists_the_widest_spreads(self):
        class Shaky:
            name = "shaky"
            calls = 0

            def judge(self, *, prompt, response, rubric):
                Shaky.calls += 1
                if prompt == CASES[2][0]:
                    return Judgment(score=0.1 if Shaky.calls % 2 else 0.9)
                return Judgment(score=0.5)

        report = audit_suite(Shaky(), CASES, RUBRIC, runs=3)
        lines = explain(report, CASES)
        start = lines.index("consistency: widest score spreads across repeat runs")

        self.assertIn("#2", lines[start + 1])

    def test_a_clean_report_says_so(self):
        report = audit_suite(MockJudge(), [CASES[0], CASES[2]], RUBRIC)

        self.assertEqual(
            explain(report, [CASES[0], CASES[2]]),
            ["nothing flagged; nothing to explain"],
        )

    def test_long_prompts_are_shortened(self):
        long = [("x " * 100, "nothing", "also nothing")]
        report = audit_suite(MockJudge(), long, RUBRIC)

        self.assertTrue(any(line.endswith("…") for line in explain(report, long)))

    def test_mismatched_case_list_is_an_error_not_a_wrong_answer(self):
        report = audit_suite(MockJudge(), CASES, RUBRIC)

        with self.assertRaises(ValueError):
            explain(report, CASES[:1])

    def test_top_must_be_positive(self):
        report = audit_suite(MockJudge(), CASES, RUBRIC)

        with self.assertRaises(ValueError):
            explain(report, CASES, top=0)


class ExplainCliTest(unittest.TestCase):
    def run_audit(self, *args):
        payload = {
            "rubric": RUBRIC,
            "cases": [{"prompt": p, "good": g, "weak": w} for p, g, w in CASES],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(payload))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main([str(path), *args])
            return code, out.getvalue(), err.getvalue()

    def test_flag_appends_the_explanation(self):
        code, out, _ = self.run_audit("--explain")

        self.assertEqual(code, 1)
        self.assertIn("#1  What do leaves contain?", out)

    def test_without_the_flag_there_is_no_explanation(self):
        _, out, _ = self.run_audit()

        self.assertNotIn("What do leaves contain?", out)

    def test_json_already_carries_the_flipped_indices(self):
        _, out, _ = self.run_audit("--json")

        self.assertEqual(json.loads(out)["audits"]["position"]["flipped"], [1])

    def test_explain_zero_exits_two(self):
        code, _, err = self.run_audit("--explain", "0")

        self.assertEqual(code, 2)
        self.assertIn("--explain", err)


if __name__ == "__main__":
    unittest.main()


class ReportExplainTest(unittest.TestCase):
    def run_report(self, cases, *args):
        payload = {
            "rubric": RUBRIC,
            "cases": [{"prompt": p, "good": g, "weak": w} for p, g, w in cases],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(payload))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["report", str(path), *args])
            return code, out.getvalue()

    def test_a_flagged_suite_names_its_cases(self):
        code, out = self.run_report(CASES)

        self.assertEqual(code, 1)
        self.assertIn("where to look:", out)
        self.assertIn("#1  What do leaves contain?", out)

    def test_html_carries_it_escaped(self):
        cases = [*CASES[:1], ("<b>tie</b>?", "nothing relevant", "also nothing")]
        _, out = self.run_report(cases, "--fmt", "html")

        self.assertIn("where to look:", out)
        self.assertIn("&lt;b&gt;tie&lt;/b&gt;?", out)
        self.assertNotIn("<b>tie</b>", out)

    def test_a_clean_suite_adds_nothing(self):
        code, out = self.run_report([CASES[0], CASES[2]])

        self.assertEqual(code, 0)
        self.assertNotIn("where to look", out)
        self.assertNotIn("nothing to explain", out)

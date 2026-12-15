"""agree --explain: the items behind each flagged pair."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import Judgment, agreement_matrix
from juryrig.agreement import AgreementThresholds, explain_disagreement
from juryrig.cli import main

RUBRIC = "r"
CASES = [("first prompt", "a"), ("second prompt", "b"), ("third prompt", "c")]


class Fixed:
    def __init__(self, name, scores):
        self.name = name
        self.scores = scores

    def judge(self, *, prompt, response, rubric):
        return Judgment(score=self.scores[response])


class ExplainDisagreementTest(unittest.TestCase):
    def report(self, **thresholds):
        judges = [
            Fixed("x", {"a": 0.1, "b": 0.5, "c": 0.9}),
            Fixed("y", {"a": 0.9, "b": 0.5, "c": 0.8}),
        ]
        return agreement_matrix(
            judges, CASES, RUBRIC, thresholds=AgreementThresholds(**thresholds)
        )

    def test_a_flagged_pair_lists_its_widest_disagreements_first(self):
        lines = explain_disagreement(self.report(), CASES)

        self.assertEqual(lines[0], "x vs y: widest disagreements")
        self.assertIn("#0  x=0.10 y=0.90  first prompt", lines[1])
        self.assertIn("#2", lines[2])  # 0.1 apart beats 0.0

    def test_top_limits_the_list(self):
        lines = explain_disagreement(self.report(), CASES, top=1)

        self.assertEqual(len([line for line in lines if line.startswith("  #")]), 1)

    def test_a_flagged_panel_lists_the_widest_spread(self):
        lines = explain_disagreement(self.report(min_panel_kappa=1.0), CASES)

        start = lines.index("panel: widest spread across every judge")
        self.assertIn("spread=0.80  first prompt", lines[start + 1])

    def test_nothing_flagged(self):
        clean = self.report(
            min_within_eps_rate=0.0, min_kappa=0.0, min_panel_kappa=-1.0
        )

        self.assertEqual(
            explain_disagreement(clean, CASES), ["nothing flagged; nothing to explain"]
        )

    def test_a_different_case_list_is_refused(self):
        with self.assertRaises(ValueError):
            explain_disagreement(self.report(), CASES[:2])

    def test_top_must_be_positive(self):
        with self.assertRaises(ValueError):
            explain_disagreement(self.report(), CASES, top=0)


class AgreeExplainCliTest(unittest.TestCase):
    def run_agree(self, *args):
        payload = {
            "rubric": "Answer must mention photosynthesis chlorophyll sunlight energy",
            "cases": [{"prompt": "p", "good": "photosynthesis", "weak": "w"}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(payload))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["agree", str(path), "--seeds", "0,1", *args])
            return code, out.getvalue(), err.getvalue()

    def test_clean_panel_says_nothing_to_explain(self):
        _, out, _ = self.run_agree("--explain")

        self.assertIn("nothing flagged; nothing to explain", out)

    def test_bad_count_exits_two(self):
        code, _, err = self.run_agree("--explain", "0")

        self.assertEqual(code, 2)
        self.assertIn("--explain", err)

    def test_without_the_flag_there_is_no_explanation(self):
        _, out, _ = self.run_agree()

        self.assertNotIn("nothing to explain", out)


if __name__ == "__main__":
    unittest.main()

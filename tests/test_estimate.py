"""juryrig estimate: exact call counts, honest about time and tokens."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import MockJudge, agreement_matrix, audit_suite, metered
from juryrig.cli import main
from juryrig.estimate import Estimate, count_calls, rates_from_report

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASES = [(f"p{i}", "photosynthesis chlorophyll", "soil") for i in range(4)]


class CountMatchesRealityTest(unittest.TestCase):
    """The whole point: the estimate equals what a real run makes."""

    def test_audit(self):
        for runs in (1, 3, 5):
            with self.subTest(runs=runs):
                real = metered(MockJudge())
                audit_suite(real, CASES, RUBRIC, runs=runs)
                judge, compare = count_calls("audit", CASES, RUBRIC, runs=runs)
                self.assertEqual(
                    (judge, compare),
                    (real.usage().judge_calls, real.usage().compare_calls),
                )

    def test_a_score_only_judge_makes_no_compare_calls(self):
        judge, compare = count_calls("audit", CASES, RUBRIC, pairwise=False)

        self.assertEqual(compare, 0)
        self.assertGreater(judge, 0)

    def test_agree(self):
        panel = [metered(MockJudge(f"j{i}", seed=i)) for i in range(3)]
        agreement_matrix(panel, [(p, g) for p, g, _ in CASES], RUBRIC)
        real = sum(member.usage().calls for member in panel)

        judge, compare = count_calls("agree", CASES, RUBRIC, panel_size=3)
        self.assertEqual(judge + compare, real)

    def test_atlas_costs_the_same_as_agree(self):
        self.assertEqual(
            count_calls("atlas", CASES, RUBRIC, panel_size=2),
            count_calls("agree", CASES, RUBRIC, panel_size=2),
        )

    def test_report_adds_rubric_and_panel_sections(self):
        base = sum(count_calls("report", CASES, RUBRIC))
        with_rubrics = sum(
            count_calls("report", CASES, RUBRIC, rubrics=["a b c d", "e f g h"])
        )
        with_panel = sum(count_calls("report", CASES, RUBRIC, panel_size=2))

        self.assertEqual(with_rubrics - base, 2 * len(CASES))
        self.assertEqual(with_panel - base, 2 * len(CASES))

    def test_matches_the_cli_on_a_real_file(self):
        payload = {
            "rubric": RUBRIC,
            "cases": [{"prompt": p, "good": g, "weak": w} for p, g, w in CASES],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(payload))
            run, est = io.StringIO(), io.StringIO()
            with redirect_stdout(run):
                main([str(path), "--json"])
            with redirect_stdout(est):
                main(["estimate", str(path), "--json"])

        self.assertEqual(
            json.loads(est.getvalue())["calls"],
            json.loads(run.getvalue())["usage"]["calls"],
        )

    def test_rejects_unknown_commands_and_small_panels(self):
        with self.assertRaises(ValueError):
            count_calls("calibrate", CASES, RUBRIC)
        with self.assertRaises(ValueError):
            count_calls("agree", CASES, RUBRIC, panel_size=1)


class RatesTest(unittest.TestCase):
    def usage(self, calls, seconds, tokens):
        return {
            "calls": calls,
            "seconds": seconds,
            "tokens": None if tokens is None else {"total_tokens": tokens},
        }

    def test_flat_usage(self):
        seconds, tokens = rates_from_report({"usage": self.usage(10, 5.0, 2000)})

        self.assertEqual((seconds, tokens), (0.5, 200.0))

    def test_per_judge_usage_is_pooled_by_calls(self):
        report = {"usage": {
            "a": self.usage(10, 1.0, 1000),
            "b": self.usage(30, 9.0, 9000),
        }}
        seconds, tokens = rates_from_report(report)

        self.assertEqual(seconds, 10.0 / 40)
        self.assertEqual(tokens, 10000 / 40)

    def test_any_unknown_tokens_make_the_projection_unknown(self):
        # A partial total would understate the bill, and a cost estimate must
        # never err in that direction.
        report = {"usage": {
            "a": self.usage(10, 1.0, 1000),
            "humans": self.usage(10, 0.0, None),
        }}

        self.assertIsNone(rates_from_report(report)[1])

    def test_a_report_without_usage_is_rejected(self):
        for report in ({}, {"usage": {}}, {"usage": self.usage(0, 0.0, None)}):
            with self.subTest(report=report):
                with self.assertRaises(ValueError):
                    rates_from_report(report)


class EstimateTest(unittest.TestCase):
    def test_projection_scales_with_calls(self):
        estimate = Estimate("audit", 30, 10, seconds_per_call=0.5, tokens_per_call=100)

        self.assertEqual(estimate.calls, 40)
        self.assertEqual(estimate.seconds, 20.0)
        self.assertEqual(estimate.tokens, 4000)

    def test_unknown_stays_unknown_in_the_summary(self):
        text = Estimate("audit", 30, 10).summary()

        self.assertIn("time:   unknown", text)
        self.assertIn("tokens: unknown", text)


class EstimateCliTest(unittest.TestCase):
    PAYLOAD = {
        "rubric": RUBRIC,
        "cases": [{"prompt": p, "good": g, "weak": w} for p, g, w in CASES],
    }
    PREVIOUS = {
        "usage": {"calls": 10, "seconds": 2.0, "tokens": {"total_tokens": 500}},
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cases = Path(self.tmp.name) / "cases.json"
        self.cases.write_text(json.dumps(self.PAYLOAD))
        self.previous = Path(self.tmp.name) / "previous.json"
        self.previous.write_text(json.dumps(self.PREVIOUS))

    def run_estimate(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["estimate", str(self.cases), *args])
        return code, out.getvalue(), err.getvalue()

    def test_text_output(self):
        code, out, _ = self.run_estimate()

        self.assertEqual(code, 0)
        self.assertIn("audit: 44 call(s) (judge=36 compare=8)", out)

    def test_projection_from_an_earlier_report(self):
        # 0.2 s and 50 tokens per call, measured; 44 calls projected.
        _, out, _ = self.run_estimate("--from", str(self.previous), "--json")
        payload = json.loads(out)

        self.assertEqual(payload["report"], "estimate")
        self.assertAlmostEqual(payload["seconds"], 44 * 0.2)
        self.assertAlmostEqual(payload["tokens"], 44 * 50)

    def test_bad_runs_exits_two(self):
        self.assertEqual(self.run_estimate("--runs", "0")[0], 2)

    def test_missing_source_report_exits_two(self):
        code, _, err = self.run_estimate("--from", "/nonexistent.json")

        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("juryrig:"))


if __name__ == "__main__":
    unittest.main()

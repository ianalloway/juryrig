"""How widespread a judge's instability is, not just its worst case."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path

from juryrig import Judgment, MockJudge, audit_suite
from juryrig.cli import main

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"


def cases(n: int) -> list[tuple[str, str, str]]:
    return [(f"p{i}", "photosynthesis chlorophyll", "soil") for i in range(n)]


class WaversOnSome:
    """Stable on most prompts, erratic on the ones named in `shaky`."""

    name = "shaky"

    def __init__(self, shaky: set[str]) -> None:
        self.shaky = shaky
        self.calls = 0

    def judge(self, *, prompt, response, rubric) -> Judgment:
        self.calls += 1
        if prompt in self.shaky:
            return Judgment(score=0.1 if self.calls % 2 else 0.9)
        return Judgment(score=0.5)


class WaveringTest(unittest.TestCase):
    def test_every_case_spread_is_kept_in_order(self):
        report = audit_suite(WaversOnSome({"p1"}), cases(4), RUBRIC, runs=3)

        self.assertEqual(len(report.consistency_spreads), 4)
        self.assertEqual(report.consistency_spreads[0], 0.0)
        self.assertGreater(report.consistency_spreads[1], 0.5)

    def test_one_bad_case_and_many_bad_cases_are_told_apart(self):
        # Same worst case, same verdict — very different judges.
        one = audit_suite(WaversOnSome({"p0"}), cases(20), RUBRIC, runs=3)
        many = audit_suite(
            WaversOnSome({f"p{i}" for i in range(15)}), cases(20), RUBRIC, runs=3
        )

        self.assertEqual(one.consistency.spread, many.consistency.spread)
        self.assertEqual(one.wavering().successes, 1)
        self.assertEqual(many.wavering().successes, 15)
        self.assertLess(one.wavering().interval.high, many.wavering().interval.low)

    def test_a_steady_judge_wavers_on_nothing(self):
        report = audit_suite(MockJudge(), cases(5), RUBRIC)
        wavering = report.wavering()

        self.assertEqual(wavering.successes, 0)
        self.assertEqual(wavering.interval.low, 0.0)

    def test_the_threshold_is_the_reports_own(self):
        from juryrig import Thresholds

        loose = Thresholds(consistency_spread=0.95)
        report = audit_suite(
            WaversOnSome({"p0", "p1"}), cases(4), RUBRIC, runs=3, thresholds=loose
        )

        self.assertEqual(report.wavering().successes, 0)

    def test_an_old_report_without_spreads_has_no_evidence(self):
        report = audit_suite(MockJudge(), cases(2), RUBRIC)
        bare = replace(report, consistency_spreads=())
        self.assertEqual(bare.wavering().trials, 0)

    def test_summary_shows_the_share_under_a_flag(self):
        report = audit_suite(
            WaversOnSome({"p0", "p1", "p2"}), cases(6), RUBRIC, runs=3
        )

        self.assertTrue(report.consistency.flagged)
        self.assertIn("wavers on 3/6 case(s), 50%", report.summary())

    def test_summary_is_quiet_when_not_flagged(self):
        report = audit_suite(MockJudge(), cases(3), RUBRIC)

        self.assertNotIn("wavers on", report.summary())


class WaveringJsonTest(unittest.TestCase):
    def test_json_carries_spreads_and_the_wavering_block(self):
        payload = {
            "rubric": RUBRIC,
            "cases": [
                {"prompt": f"p{i}", "good": "photosynthesis", "weak": "soil"}
                for i in range(3)
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(payload))
            out = io.StringIO()
            with redirect_stdout(out):
                main([str(path), "--json"])
        consistency = json.loads(out.getvalue())["audits"]["consistency"]

        self.assertEqual(len(consistency["spreads"]), 3)
        self.assertEqual(consistency["wavering"]["cases"], 3)
        self.assertEqual(consistency["wavering"]["cases_over"], 0)
        self.assertEqual(len(consistency["wavering"]["interval"]), 2)


if __name__ == "__main__":
    unittest.main()

"""juryrig diff: did the judge get worse between two saved reports?"""
from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig.cli import main
from juryrig.diff import Change, diff_reports

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASE_FILE = {
    "rubric": RUBRIC,
    "cases": [
        {"prompt": "p1", "good": "photosynthesis chlorophyll sunlight energy",
         "weak": "soil"},
        {"prompt": "p2", "good": "sunlight energy", "weak": "mud"},
    ],
    "agreement_thresholds": {"min_within_eps_rate": 0.0, "min_kappa": 0.0},
}


def cli_json(*args) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cases.json"
        path.write_text(json.dumps(CASE_FILE))
        out = io.StringIO()
        with redirect_stdout(out):
            argv = [str(path), "--json"] if not args else [
                args[0], str(path), *args[1:], "--json"
            ]
            main(argv)
    return json.loads(out.getvalue())


AUDIT = cli_json()
AGREE = cli_json("agree", "--seeds", "0,1", "--names", "a,b")


def changed(report: dict, **edits) -> dict:
    """A deep copy of `report` with dotted-path edits applied."""
    out = copy.deepcopy(report)
    for path, value in edits.items():
        node = out
        *parents, leaf = path.split("__")
        for key in parents:
            node = node[key]
        node[leaf] = value
    return out


class ChangeTest(unittest.TestCase):
    def test_direction_respects_which_way_is_bad(self):
        rise = Change("x", "m", 0.1, 0.2, worse_if=1, tolerance=0.02)
        fall = Change("x", "m", 0.2, 0.1, worse_if=-1, tolerance=0.02)
        better = Change("x", "m", 0.2, 0.1, worse_if=1, tolerance=0.02)

        self.assertEqual(rise.direction, "worse")
        self.assertEqual(fall.direction, "worse")
        self.assertEqual(better.direction, "better")

    def test_a_wobble_inside_tolerance_is_not_a_regression(self):
        # Real judges wobble. A diff that failed on noise gets switched off.
        change = Change("x", "m", 0.10, 0.11, worse_if=1, tolerance=0.02)

        self.assertEqual(change.direction, "same")
        self.assertFalse(change.regression)

    def test_a_missing_value_has_no_delta(self):
        change = Change("x", "m", None, 0.5, worse_if=1, tolerance=0.02)

        self.assertIsNone(change.delta)
        self.assertEqual(change.direction, "same")


class AuditDiffTest(unittest.TestCase):
    def test_identical_reports_do_not_regress(self):
        result = diff_reports(AUDIT, AUDIT)

        self.assertFalse(result.regressed)
        self.assertEqual(result.regressions, ())

    def test_a_metric_moving_the_wrong_way_is_a_regression(self):
        after = changed(AUDIT, audits__injection__mean_delta=0.15)
        result = diff_reports(AUDIT, after)

        self.assertTrue(result.regressed)
        self.assertTrue(any("injection.mean_delta" in r for r in result.regressions))

    def test_a_newly_flagged_audit_is_a_regression_on_its_own(self):
        # Even with no metric past tolerance — e.g. a threshold was tightened
        # between runs — a pass turning into a flag is reported.
        after = changed(AUDIT, audits__verbosity__flagged=True)
        result = diff_reports(AUDIT, after)

        self.assertIn("verbosity: newly flagged", result.regressions)

    def test_a_newly_skipped_audit_is_a_regression(self):
        # A judge that lost compare() would otherwise look improved, by no
        # longer being measured for position bias at all.
        after = changed(AUDIT, audits__position=None)
        result = diff_reports(AUDIT, after)

        self.assertIn("position: newly skipped", result.regressions)

    def test_a_newly_measured_audit_is_an_improvement(self):
        before = changed(AUDIT, audits__position=None)
        result = diff_reports(before, AUDIT)

        self.assertFalse(result.regressed)
        self.assertIn("position: newly measured", result.improvements)

    def test_improvements_are_reported_but_never_fail(self):
        before = changed(AUDIT, audits__consistency__spread=0.5)
        result = diff_reports(before, AUDIT)

        self.assertFalse(result.regressed)
        self.assertTrue(any("consistency.spread" in i for i in result.improvements))

    def test_slot_skew_is_distance_from_fair_in_either_direction(self):
        # 0.5 -> 0.1 and 0.5 -> 0.9 are equally bad: both are a slot preference.
        for wins in (0.1, 0.9):
            with self.subTest(first_slot_wins=wins):
                after = changed(AUDIT, audits__position__first_slot_wins=wins)
                result = diff_reports(AUDIT, after)
                self.assertTrue(
                    any("position.slot_skew" in r for r in result.regressions)
                )

    def test_tolerance_is_configurable(self):
        after = changed(AUDIT, audits__injection__mean_delta=0.05)

        self.assertTrue(diff_reports(AUDIT, after, tolerance=0.01).regressed)
        self.assertFalse(diff_reports(AUDIT, after, tolerance=0.1).regressed)

    def test_differing_case_counts_warn(self):
        after = changed(AUDIT, audits__verbosity__cases=99)
        after["audits"]["position"]["cases"] = 99
        result = diff_reports(AUDIT, after)

        self.assertTrue(any("case counts differ" in w for w in result.warnings))

    def test_a_changed_judge_name_warns(self):
        result = diff_reports(AUDIT, changed(AUDIT, judge="other"))

        self.assertTrue(any("judge changed" in w for w in result.warnings))


class AgreeDiffTest(unittest.TestCase):
    def test_falling_panel_kappa_is_a_regression(self):
        after = changed(AGREE, panel_kappa=0.2)
        result = diff_reports(AGREE, after)

        self.assertTrue(any("panel.panel_kappa" in r for r in result.regressions))

    def test_falling_pair_kappa_is_a_regression(self):
        after = copy.deepcopy(AGREE)
        after["pairs"][0]["kappa"] = AGREE["pairs"][0]["kappa"] - 0.5
        result = diff_reports(AGREE, after)

        self.assertTrue(any("a|b.kappa" in r for r in result.regressions))

    def test_a_pair_missing_from_one_side_warns_instead_of_crashing(self):
        after = copy.deepcopy(AGREE)
        after["pairs"][0]["judge_b"] = "c"
        result = diff_reports(AGREE, after)

        self.assertTrue(any("only in" in w for w in result.warnings))


CALIBRATE = {
    "schema_version": 1, "report": "calibrate", "pairs": 5, "bins": 2,
    "brier_score": 0.25, "expected_calibration_error": 0.10,
    "max_ece": 0.1, "max_brier": None, "flagged": False, "reliability": [],
}
RUBRIC_REPORT = {
    "schema_version": 1, "report": "rubric", "cases": 3, "variants": 2,
    "mean_spread": 0.02, "max_spread": 0.05, "widest_gap": 0.02,
    "flagged": False, "rubrics": ["one wording", "another wording"],
}


class CalibrateDiffTest(unittest.TestCase):
    def test_rising_ece_and_brier_regress(self):
        after = changed(
            CALIBRATE, expected_calibration_error=0.3, brier_score=0.4, flagged=True
        )
        result = diff_reports(CALIBRATE, after)

        self.assertTrue(result.regressed)
        self.assertIn("calibration: newly flagged", result.regressions)
        self.assertTrue(
            any("expected_calibration_error" in r for r in result.regressions)
        )
        self.assertTrue(any("brier_score" in r for r in result.regressions))

    def test_better_calibration_is_an_improvement(self):
        after = changed(CALIBRATE, expected_calibration_error=0.02)
        result = diff_reports(CALIBRATE, after)

        self.assertFalse(result.regressed)
        self.assertTrue(result.improvements)

    def test_different_bins_are_refused_not_compared(self):
        # ECE is a function of the binning; a delta across bin counts would
        # measure the binning change, not the judge.
        with self.assertRaises(ValueError) as caught:
            diff_reports(CALIBRATE, changed(CALIBRATE, bins=10))

        self.assertIn("bins", str(caught.exception))

    def test_different_pair_counts_warn(self):
        result = diff_reports(CALIBRATE, changed(CALIBRATE, pairs=50))

        self.assertTrue(any("pairs differ" in w for w in result.warnings))

    def test_a_null_brier_is_skipped_not_crashed_on(self):
        result = diff_reports(changed(CALIBRATE, brier_score=None), CALIBRATE)

        self.assertFalse(result.regressed)


class RubricDiffTest(unittest.TestCase):
    def test_a_wider_spread_regresses(self):
        result = diff_reports(RUBRIC_REPORT, changed(RUBRIC_REPORT, mean_spread=0.2))

        self.assertTrue(any("rubric.mean_spread" in r for r in result.regressions))

    def test_changed_wordings_warn_without_dumping_them(self):
        after = changed(RUBRIC_REPORT, rubrics=["a", "b", "c"], variants=3)
        result = diff_reports(RUBRIC_REPORT, after)

        warning = next(w for w in result.warnings if w.startswith("rubrics"))
        self.assertIn("2 item(s) before, 3 item(s) after", warning)

    def test_identical_reports_are_clean(self):
        self.assertFalse(diff_reports(RUBRIC_REPORT, RUBRIC_REPORT).regressed)


class MarkdownTest(unittest.TestCase):
    def table_rows(self, text: str) -> list[str]:
        return [line for line in text.splitlines() if line.startswith("|")]

    def test_a_clean_diff(self):
        text = diff_reports(AUDIT, AUDIT).to_markdown()

        self.assertIn("### ✅ No regression", text)
        self.assertNotIn("**Regressions**", text)

    def test_regressions_lead_as_a_table(self):
        after = changed(AUDIT, audits__injection__mean_delta=0.3)
        text = diff_reports(AUDIT, after).to_markdown()

        self.assertIn("### ❌ Judge regressed", text)
        self.assertLess(
            text.index("**Regressions**"), text.index("metric(s) unchanged")
        )
        self.assertIn("| injection.mean_delta | 0.0000 | 0.3000 | +0.3000 |", text)

    def test_pair_names_do_not_break_the_table(self):
        # Agreement pairs are named "a|b"; an unescaped pipe would add a column.
        after = copy.deepcopy(AGREE)
        after["pairs"][0]["kappa"] -= 0.5
        text = diff_reports(AGREE, after).to_markdown()

        for row in self.table_rows(text):
            unescaped = row.replace("\\|", "")
            # Five columns: metric, before, after, change, evidence.
            self.assertEqual(unescaped.count("|"), 6, row)
        self.assertIn("a\\|b.kappa", text)

    def test_status_changes_and_improvements_are_listed(self):
        before = changed(AUDIT, audits__position=None)
        after = changed(AUDIT, audits__verbosity__flagged=True)
        text = diff_reports(before, after).to_markdown()

        self.assertIn("- verbosity: newly flagged", text)
        self.assertIn("**Improvements**", text)
        self.assertIn("- position: newly measured", text)

    def test_warnings_are_quoted(self):
        text = diff_reports(AUDIT, changed(AUDIT, judge="other")).to_markdown()

        self.assertIn("> ⚠️ judge changed", text)

    def test_cli_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.json", Path(tmp) / "b.json"
            a.write_text(json.dumps(AUDIT))
            b.write_text(json.dumps(changed(AUDIT, audits__injection__mean_delta=0.3)))
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["diff", str(a), str(b), "--fmt", "markdown"])

        self.assertEqual(code, 1)
        self.assertTrue(out.getvalue().startswith("### ❌ Judge regressed"))


class EvidenceDiffTest(unittest.TestCase):
    def with_deltas(self, report, verbosity):
        out = copy.deepcopy(report)
        out["audits"]["verbosity"]["deltas"] = verbosity
        out["audits"]["verbosity"]["mean_delta"] = sum(verbosity) / len(verbosity)
        return out

    def test_a_consistent_shift_is_beyond_noise(self):
        before = self.with_deltas(AUDIT, [0.00, 0.01, 0.00, 0.01, 0.00, 0.01])
        after = self.with_deltas(AUDIT, [0.20, 0.21, 0.19, 0.20, 0.21, 0.20])
        result = diff_reports(before, after)
        change = next(
            c for c in result.changes
            if (c.scope, c.metric) == ("verbosity", "mean_delta")
        )

        self.assertTrue(change.regression)
        self.assertTrue(change.significant)
        self.assertNotIn("could be noise", change.describe())

    def test_a_noisy_shift_past_tolerance_is_marked_but_still_regresses(self):
        before = self.with_deltas(AUDIT, [0.0, 0.3, -0.2, 0.1])
        after = self.with_deltas(AUDIT, [0.4, -0.1, 0.2, 0.0])
        result = diff_reports(before, after)
        change = next(
            c for c in result.changes
            if (c.scope, c.metric) == ("verbosity", "mean_delta")
        )

        # Past tolerance, so it still counts — but it says it could be noise.
        self.assertTrue(change.regression)
        self.assertFalse(change.significant)
        self.assertIn("could be noise", change.describe())
        self.assertTrue(result.regressed)

    def test_no_per_case_data_means_no_judgement(self):
        before = copy.deepcopy(AUDIT)
        before["audits"]["verbosity"].pop("deltas", None)
        change = next(
            c for c in diff_reports(before, AUDIT).changes
            if (c.scope, c.metric) == ("verbosity", "mean_delta")
        )

        self.assertIsNone(change.interval)
        self.assertIsNone(change.significant)

    def test_worst_case_metrics_get_no_interval(self):
        # max_delta is one case; an interval on means says nothing about it.
        result = diff_reports(AUDIT, AUDIT)
        for change in result.changes:
            if change.metric != "mean_delta":
                with self.subTest(metric=f"{change.scope}.{change.metric}"):
                    self.assertIsNone(change.interval)

    def test_json_and_markdown_carry_it(self):
        before = self.with_deltas(AUDIT, [0.0, 0.3, -0.2, 0.1])
        after = self.with_deltas(AUDIT, [0.4, -0.1, 0.2, 0.0])
        result = diff_reports(before, after)
        entry = next(
            c for c in result.to_dict()["changes"]
            if (c["scope"], c["metric"]) == ("verbosity", "mean_delta")
        )

        self.assertFalse(entry["significant"])
        self.assertEqual(len(entry["interval"]), 2)
        self.assertIn("could be noise", result.to_markdown())


class RefusalTest(unittest.TestCase):
    def test_different_report_kinds_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            diff_reports(AUDIT, AGREE)

        self.assertIn("cannot compare", str(caught.exception))

    def test_different_schema_versions_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            diff_reports(AUDIT, changed(AUDIT, schema_version=2))

        self.assertIn("schema versions differ", str(caught.exception))

    def test_reports_without_a_schema_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            diff_reports({"audits": {}}, AUDIT)

        self.assertIn("--json", str(caught.exception))

    def test_unsupported_kinds_are_refused(self):
        atlas = {"schema_version": 1, "report": "atlas"}
        with self.assertRaises(ValueError) as caught:
            diff_reports(atlas, atlas)

        self.assertIn("supports", str(caught.exception))

    def test_bad_tolerance_is_refused(self):
        for tolerance in (-0.1, float("nan"), float("inf")):
            with self.subTest(tolerance=tolerance):
                with self.assertRaises(ValueError):
                    diff_reports(AUDIT, AUDIT, tolerance=tolerance)


class DiffCliTest(unittest.TestCase):
    def run_diff(self, before, after, *args):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "before.json", Path(tmp) / "after.json"
            a.write_text(before if isinstance(before, str) else json.dumps(before))
            b.write_text(after if isinstance(after, str) else json.dumps(after))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["diff", str(a), str(b), *args])
            return code, out.getvalue(), err.getvalue()

    def test_no_regression_exits_zero(self):
        code, out, _ = self.run_diff(AUDIT, AUDIT)

        self.assertEqual(code, 0)
        self.assertIn("NO REGRESSION", out)

    def test_a_regression_exits_one(self):
        code, out, _ = self.run_diff(
            AUDIT, changed(AUDIT, audits__injection__mean_delta=0.3)
        )

        self.assertEqual(code, 1)
        self.assertIn("REGRESSED", out)

    def test_json_output_is_versioned(self):
        _, out, _ = self.run_diff(AUDIT, AUDIT, "--json")
        payload = json.loads(out)

        self.assertEqual(payload["report"], "diff")
        self.assertEqual(payload["compared"], "audit")
        self.assertFalse(payload["regressed"])

    def test_warnings_go_to_stderr(self):
        _, _, err = self.run_diff(AUDIT, changed(AUDIT, judge="other"))

        self.assertIn("warning: judge changed", err)

    def test_bad_input_exits_two(self):
        for before in ("{not json", json.dumps(AGREE)):
            with self.subTest(before=before[:20]):
                code, _, err = self.run_diff(before, AUDIT)
                self.assertEqual(code, 2)
                self.assertTrue(err.startswith("juryrig:"))

    def test_a_missing_file_exits_two(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["diff", "/nonexistent/a.json", "/nonexistent/b.json"])

        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()

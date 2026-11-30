"""juryrig validate: files that run but would mislead."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import DEFAULT_THRESHOLDS, MockJudge, Thresholds, position_bias
from juryrig.annotators import Annotator
from juryrig.cli import main
from juryrig.validate import (
    Finding,
    cases_needed_for_position,
    validate_annotations,
    validate_case_file,
)


def case(prompt="p", good="photosynthesis", weak="soil"):
    return (prompt, good, weak)


def distinct(n: int) -> list[tuple[str, str, str]]:
    return [case(prompt=f"p{i}") for i in range(n)]


def messages(findings, severity=None):
    return [f.message for f in findings if severity in (None, f.severity)]


class CasesNeededTest(unittest.TestCase):
    def test_default_line_needs_twelve_cases(self):
        self.assertEqual(cases_needed_for_position(DEFAULT_THRESHOLDS), 12)

    def test_the_count_really_is_the_boundary(self):
        # A judge at the line (70% first slot) is inconclusive one case below
        # the number and conclusive at it.
        from juryrig.evidence import wilson_interval

        needed = cases_needed_for_position(DEFAULT_THRESHOLDS)
        below = 2 * (needed - 1)
        at = 2 * needed
        self.assertLessEqual(wilson_interval(round(0.7 * below), below).low, 0.5)
        self.assertGreater(wilson_interval(round(0.7 * at), at).low, 0.5)

    def test_a_stricter_line_needs_more_cases(self):
        strict = Thresholds(position_slot_skew=0.1)
        self.assertGreater(
            cases_needed_for_position(strict),
            cases_needed_for_position(DEFAULT_THRESHOLDS),
        )

    def test_a_zero_skew_line_has_no_answer(self):
        self.assertIsNone(cases_needed_for_position(Thresholds(position_slot_skew=0)))

    def test_the_real_audit_agrees_at_that_count(self):
        # Through position_bias() itself, not just the arithmetic: at the
        # computed count, a judge that always picks slot A is conclusive.
        tied = [(f"p{i}", "nothing", "also nothing") for i in range(12)]
        report = position_bias(MockJudge(position_bias=0.3), tied, "r")

        self.assertTrue(report.conclusive)


class CaseFileFindingsTest(unittest.TestCase):
    def test_a_clean_large_file_has_no_findings(self):
        self.assertEqual(
            validate_case_file({}, distinct(12), DEFAULT_THRESHOLDS), []
        )

    def test_duplicates_are_found_ignoring_case_and_whitespace(self):
        cases = [*distinct(12), case("p0 ", "Photosynthesis", "SOIL")]
        findings = validate_case_file({}, cases, DEFAULT_THRESHOLDS)

        self.assertEqual(len(findings), 1)
        self.assertIn("#0, #12", findings[0].where)
        self.assertIn("independent evidence", findings[0].message)

    def test_duplicates_do_not_count_toward_the_minimum(self):
        # Twelve copies of one case is one case of evidence.
        findings = validate_case_file({}, [case()] * 12, DEFAULT_THRESHOLDS)

        self.assertTrue(any("1 distinct case" in m for m in messages(findings)))

    def test_identical_good_and_weak(self):
        cases = [*distinct(12), case("x", "Same text", "same  text")]
        findings = validate_case_file({}, cases, DEFAULT_THRESHOLDS)

        self.assertTrue(any("same text" in m for m in messages(findings)))

    def test_too_few_cases_names_the_number_needed(self):
        findings = validate_case_file({}, distinct(3), DEFAULT_THRESHOLDS)

        self.assertTrue(any("needs 12" in m for m in messages(findings, "warning")))

    def test_one_case_gets_no_lift_interval_warning(self):
        findings = validate_case_file({}, distinct(1), DEFAULT_THRESHOLDS)

        self.assertTrue(any("no confidence interval" in m for m in messages(findings)))

    def test_duplicate_rubric_wordings(self):
        raw = {"rubrics": ["Mention X.", "mention  x.", "Something else"]}
        findings = validate_case_file(raw, distinct(12), DEFAULT_THRESHOLDS)

        self.assertTrue(any("duplicate wording" in m for m in messages(findings)))

    def test_a_single_rubric_wording_is_info(self):
        findings = validate_case_file(
            {"rubrics": ["only one"]}, distinct(12), DEFAULT_THRESHOLDS
        )

        self.assertEqual([f.severity for f in findings], ["info"])

    def test_malformed_rubrics_are_an_error(self):
        for rubrics in ("not a list", ["ok", ""], ["ok", 3]):
            with self.subTest(rubrics=rubrics):
                findings = validate_case_file(
                    {"rubrics": rubrics}, distinct(12), DEFAULT_THRESHOLDS
                )
                self.assertEqual(findings[0].severity, "error")

    def test_bad_calibration_data_is_checked_by_the_real_code(self):
        for raw, fragment in (
            ({"scores": [0.5], "labels": [1, 0]}, "same length"),
            ({"scores": [1.5], "labels": [1]}, "[0, 1]"),
            ({"scores": [0.5], "labels": [2]}, "0 or 1"),
            ({"scores": [0.5]}, "only one of"),
        ):
            with self.subTest(raw=raw):
                findings = validate_case_file(raw, distinct(12), DEFAULT_THRESHOLDS)
                errors = messages(findings, "error")
                self.assertTrue(any(fragment in m for m in errors), errors)

    def test_good_calibration_data_passes(self):
        raw = {"scores": [0.9, 0.1], "labels": [1, 0]}
        self.assertEqual(validate_case_file(raw, distinct(12), DEFAULT_THRESHOLDS), [])

    def test_jsonl_extras_that_report_ignores_are_flagged(self):
        raw = {"rubrics": ["a", "b"], "scores": [0.9], "labels": [1]}
        findings = validate_case_file(
            raw, distinct(12), DEFAULT_THRESHOLDS, jsonl=True
        )

        self.assertEqual(
            sum("reads" in m and ".json" in m for m in messages(findings)), 2
        )


class AnnotationFindingsTest(unittest.TestCase):
    def test_partial_and_missing_coverage(self):
        cases = distinct(3)
        full = Annotator("full", {(p, g): 1.0 for p, g, _ in cases})
        partial = Annotator("partial", {(cases[0][0], cases[0][1]): 1.0})
        findings = validate_annotations([full, partial], cases)

        self.assertIn("labelled 1 of 3 cases", messages(findings, "info")[0])
        self.assertTrue(any("only 1 of 3" in m for m in messages(findings)))

    def test_no_shared_case_is_an_error(self):
        cases = distinct(2)
        a = Annotator("a", {(cases[0][0], cases[0][1]): 1.0})
        b = Annotator("b", {(cases[1][0], cases[1][1]): 1.0})

        self.assertTrue(any(
            "every annotator" in m
            for m in messages(validate_annotations([a, b], cases), "error")
        ))

    def test_an_annotator_who_labelled_nothing_relevant(self):
        stranger = Annotator("stranger", {("x", "y"): 1.0})
        findings = validate_annotations([stranger], distinct(2))

        self.assertTrue(any("none of" in m for m in messages(findings, "error")))


class FindingTest(unittest.TestCase):
    def test_rejects_unknown_severity(self):
        with self.assertRaises(ValueError):
            Finding("fatal", "x", "y")


class ValidateCliTest(unittest.TestCase):
    def run_validate(self, payload, *args, suffix=".json"):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"cases{suffix}"
            text = payload if isinstance(payload, str) else json.dumps(payload)
            path.write_text(text)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["validate", str(path), *args])
            return code, out.getvalue(), err.getvalue()

    def payload(self, n=12, **extra):
        return {
            "rubric": "r",
            "cases": [
                {"prompt": f"p{i}", "good": "photosynthesis", "weak": "soil"}
                for i in range(n)
            ],
            **extra,
        }

    def test_clean_file_exits_zero(self):
        code, out, _ = self.run_validate(self.payload())

        self.assertEqual(code, 0)
        self.assertIn("0 error(s), 0 warning(s)  OK", out)

    def test_warnings_pass_unless_strict(self):
        small = self.payload(n=3)

        self.assertEqual(self.run_validate(small)[0], 0)
        self.assertEqual(self.run_validate(small, "--strict")[0], 1)

    def test_errors_exit_one(self):
        code, _, _ = self.run_validate(self.payload(scores=[0.5], labels=[1, 0]))

        self.assertEqual(code, 1)

    def test_an_unloadable_file_exits_two(self):
        code, _, err = self.run_validate("{not json")

        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("juryrig:"))

    def test_json_output(self):
        _, out, _ = self.run_validate(self.payload(n=3), "--json")
        payload = json.loads(out)

        self.assertEqual(payload["report"], "validate")
        self.assertEqual(payload["cases"], 3)
        self.assertFalse(payload["failed"])
        self.assertEqual(payload["findings"][0]["severity"], "warning")

    def test_jsonl_case_files_are_checked(self):
        lines = [json.dumps({"rubric": "r", "rubrics": ["a", "b"]})] + [
            json.dumps({"prompt": f"p{i}", "good": "g", "weak": "w"})
            for i in range(12)
        ]
        code, out, _ = self.run_validate("\n".join(lines), suffix=".jsonl")

        self.assertEqual(code, 0)
        self.assertIn("reads rubrics only from a .json", out)


if __name__ == "__main__":
    unittest.main()

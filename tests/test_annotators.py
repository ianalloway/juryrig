"""Human annotators as judges: the inter-annotator view."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import Judge, MockJudge, PairwiseJudge, agreement_matrix
from juryrig.annotators import (
    Annotator,
    Scale,
    annotators_from_records,
    common_cases,
)
from juryrig.cli import load_annotators, main

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
GOOD = "photosynthesis chlorophyll sunlight energy"
WEAK = "plants eat soil"
PROMPT = "How do plants make food?"

ROWS = [
    {"annotator": "alice", "prompt": PROMPT, "response": GOOD, "label": 5},
    {"annotator": "alice", "prompt": PROMPT, "response": WEAK, "label": 1},
    {"annotator": "bob", "prompt": PROMPT, "response": GOOD, "label": 4},
    {"annotator": "bob", "prompt": PROMPT, "response": WEAK, "label": 2},
]


class ScaleTest(unittest.TestCase):
    def test_maps_a_likert_label_onto_the_unit_range(self):
        scale = Scale(1, 5)

        self.assertEqual(scale.normalize(1), 0.0)
        self.assertEqual(scale.normalize(3), 0.5)
        self.assertEqual(scale.normalize(5), 1.0)

    def test_off_scale_labels_raise_rather_than_clamp(self):
        # A 7 on a 1-5 scale is a data error or the wrong scale. Clamping it
        # to 1.0 would bury that inside a report that looks healthy.
        scale = Scale(1, 5)

        for label in (0, 6, -1, 5.5):
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    scale.normalize(label)

    def test_rejects_non_numeric_labels(self):
        for label in ("5", None, True):
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    Scale().normalize(label)

    def test_rejects_an_empty_or_inverted_range(self):
        for args in ((1, 1), (5, 1)):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    Scale(*args)


class AnnotatorTest(unittest.TestCase):
    def test_satisfies_judge_but_not_pairwise_judge(self):
        # Not pairwise on purpose: audit_suite() looks for compare() to decide
        # whether to run the position audit, and a recorded label cannot
        # re-rank a pair it never saw. Claiming compare() would make the suite
        # report a position result it never measured.
        annotator = Annotator("alice", {(PROMPT, GOOD): 1.0})

        self.assertIsInstance(annotator, Judge)
        self.assertNotIsInstance(annotator, PairwiseJudge)

    def test_returns_the_recorded_label(self):
        annotator = Annotator("alice", {(PROMPT, GOOD): 4}, scale=(1, 5))

        judgment = annotator.judge(prompt=PROMPT, response=GOOD, rubric=RUBRIC)
        self.assertEqual(judgment.score, 0.75)
        self.assertIn("alice", judgment.reasoning)

    def test_an_unlabelled_pair_raises_instead_of_inventing_a_score(self):
        annotator = Annotator("alice", {(PROMPT, GOOD): 1.0})

        with self.assertRaises(KeyError) as caught:
            annotator.judge(prompt=PROMPT, response=WEAK, rubric=RUBRIC)

        self.assertIn("no label", str(caught.exception))

    def test_bad_labels_fail_at_construction_not_mid_audit(self):
        # Fail where the data was written, before an audit spends API calls.
        with self.assertRaises(ValueError):
            Annotator("alice", {(PROMPT, GOOD): 9}, scale=(1, 5))

    def test_rejects_an_empty_name_or_no_labels(self):
        with self.assertRaises(ValueError):
            Annotator("  ", {(PROMPT, GOOD): 1.0})
        with self.assertRaises(ValueError):
            Annotator("alice", {})

    def test_covers_and_len_report_coverage(self):
        annotator = Annotator("alice", {(PROMPT, GOOD): 1.0})

        self.assertEqual(len(annotator), 1)
        self.assertTrue(annotator.covers(PROMPT, GOOD))
        self.assertFalse(annotator.covers(PROMPT, WEAK))


class FromRecordsTest(unittest.TestCase):
    def test_groups_rows_by_annotator_sorted(self):
        annotators = annotators_from_records(ROWS, scale=(1, 5))

        self.assertEqual([a.name for a in annotators], ["alice", "bob"])
        self.assertEqual([len(a) for a in annotators], [2, 2])

    def test_missing_columns_name_themselves(self):
        with self.assertRaises(ValueError) as caught:
            annotators_from_records([{"annotator": "a", "prompt": "p"}])

        message = str(caught.exception)
        self.assertIn("label", message)
        self.assertIn("response", message)

    def test_a_duplicate_label_is_an_error_not_a_silent_pick(self):
        # Averaging or last-wins would hide an annotator disagreeing with
        # themselves, which is exactly the signal this view is for.
        with self.assertRaises(ValueError) as caught:
            annotators_from_records([ROWS[0], ROWS[0]], scale=(1, 5))

        self.assertIn("twice", str(caught.exception))

    def test_no_rows_is_an_error(self):
        with self.assertRaises(ValueError):
            annotators_from_records([])

    def test_custom_column_names(self):
        rows = [{"who": "a", "q": PROMPT, "a": GOOD, "rating": 1.0}]
        annotators = annotators_from_records(
            rows,
            annotator_key="who",
            prompt_key="q",
            response_key="a",
            label_key="rating",
        )

        self.assertEqual(annotators[0].name, "a")


class CommonCasesTest(unittest.TestCase):
    def test_returns_only_pairs_everyone_labelled(self):
        partial = [
            *ROWS,
            {"annotator": "carol", "prompt": PROMPT, "response": GOOD, "label": 3},
        ]
        annotators = annotators_from_records(partial, scale=(1, 5))

        # carol never labelled WEAK, so it drops out for everyone.
        self.assertEqual(common_cases(annotators), [(PROMPT, GOOD)])

    def test_intersects_with_a_given_case_list(self):
        annotators = annotators_from_records(ROWS, scale=(1, 5))

        self.assertEqual(
            common_cases(annotators, [(PROMPT, WEAK), ("other", "x")]),
            [(PROMPT, WEAK)],
        )

    def test_preserves_the_first_annotators_order(self):
        annotators = annotators_from_records(ROWS, scale=(1, 5))

        self.assertEqual(common_cases(annotators), [(PROMPT, GOOD), (PROMPT, WEAK)])

    def test_needs_an_annotator(self):
        with self.assertRaises(ValueError):
            common_cases([])


class MatrixWithHumansTest(unittest.TestCase):
    def test_humans_and_a_model_share_one_matrix(self):
        annotators = annotators_from_records(ROWS, scale=(1, 5))
        cases = common_cases(annotators)

        report = agreement_matrix([*annotators, MockJudge("model")], cases, RUBRIC)

        self.assertEqual(report.judges, ("alice", "bob", "model"))
        # The comparison that matters: the model against each human, and the
        # humans against each other, on the same items.
        self.assertEqual(len(report.pairs), 3)
        self.assertIsNotNone(report.panel_kappa)


class CliLabelsTest(unittest.TestCase):
    CASES = {
        "rubric": RUBRIC,
        "cases": [{"prompt": PROMPT, "good": GOOD, "weak": WEAK}],
        "agreement_thresholds": {"min_within_eps_rate": 0.0, "min_kappa": 0.0},
    }

    def run_agree(self, labels, *args):
        with tempfile.TemporaryDirectory() as tmp:
            cases = Path(tmp) / "cases.json"
            cases.write_text(json.dumps(self.CASES))
            label_file = Path(tmp) / "labels.json"
            label_file.write_text(
                labels if isinstance(labels, str) else json.dumps(labels)
            )
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(
                    [
                        "agree",
                        str(cases),
                        "--seeds",
                        "0,1",
                        "--names",
                        "m1,m2",
                        "--labels",
                        str(label_file),
                        *args,
                    ]
                )
            return code, out.getvalue(), err.getvalue()

    def test_annotators_join_the_matrix(self):
        rows = [r for r in ROWS if r["response"] == GOOD]
        code, out, _ = self.run_agree({"annotations": rows}, "--label-scale", "1,5")

        self.assertIn(code, (0, 1))
        self.assertIn("alice", out)
        self.assertIn("bob", out)
        self.assertIn("alice vs m1", out)

    def test_a_bare_list_of_rows_is_accepted(self):
        rows = [r for r in ROWS if r["response"] == GOOD]
        code, out, _ = self.run_agree(rows, "--label-scale", "1,5")

        self.assertIn(code, (0, 1))
        self.assertIn("alice", out)

    def test_json_output_includes_the_humans(self):
        rows = [r for r in ROWS if r["response"] == GOOD]
        _, out, _ = self.run_agree(
            {"annotations": rows}, "--label-scale", "1,5", "--json"
        )
        payload = json.loads(out)

        self.assertEqual(payload["judges"], ["alice", "bob", "m1", "m2"])
        # Human labels are free; the usage table must not imply otherwise.
        self.assertIn("alice", payload["usage"])

    def test_no_overlap_is_a_clear_error_not_an_empty_matrix(self):
        rows = [
            {
                "annotator": "alice",
                "prompt": "unrelated",
                "response": "unrelated",
                "label": 1,
            }
        ]
        code, _, err = self.run_agree(rows)

        self.assertEqual(code, 2)
        self.assertIn("labelled by every annotator", err)

    def test_a_bad_scale_is_rejected(self):
        rows = [r for r in ROWS if r["response"] == GOOD]
        code, _, err = self.run_agree(rows, "--label-scale", "5,1")

        self.assertEqual(code, 2)
        self.assertIn("--label-scale", err)

    def test_malformed_label_files_are_rejected(self):
        for labels, message in (
            ("{not json", "not valid JSON"),
            ({"annotations": []}, "non-empty list"),
            ([1, 2], "must be an object"),
        ):
            with self.subTest(labels=labels):
                code, _, err = self.run_agree(labels)
                self.assertEqual(code, 2)
                self.assertIn(message, err)

    def test_loader_reads_both_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "labels.json"
            for payload in (ROWS, {"annotations": ROWS}):
                with self.subTest(payload=type(payload).__name__):
                    path.write_text(json.dumps(payload))
                    annotators = load_annotators(path, (1, 5))
                    self.assertEqual(
                        [a.name for a in annotators], ["alice", "bob"]
                    )


if __name__ == "__main__":
    unittest.main()

"""--labels on atlas and report, and annotation files as CSV or JSONL."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig.cli import load_annotators, main

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
PROMPT = "How do plants make food?"
GOOD = "photosynthesis chlorophyll sunlight energy"
CASES = {
    "rubric": RUBRIC,
    "cases": [{"prompt": PROMPT, "good": GOOD, "weak": "soil"}],
    "agreement_thresholds": {"min_within_eps_rate": 0.0, "min_kappa": 0.0},
}
CSV = (
    "annotator,prompt,response,label\n"
    f"alice,{PROMPT},{GOOD},5\n"
    f"bob,{PROMPT},{GOOD},4\n"
)


def run(command: list[str], labels: str, suffix: str) -> tuple[int, str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        cases = Path(tmp) / "cases.json"
        cases.write_text(json.dumps(CASES))
        label_file = Path(tmp) / f"labels{suffix}"
        label_file.write_text(labels)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(
                [command[0], str(cases), *command[1:],
                 "--labels", str(label_file), "--label-scale", "1,5"]
            )
        return code, out.getvalue(), err.getvalue()


class AnnotationFormatTest(unittest.TestCase):
    def load(self, text: str, suffix: str):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"labels{suffix}"
            path.write_text(text)
            return load_annotators(path, (1, 5))

    def test_csv_with_a_header_row(self):
        annotators = self.load(CSV, ".csv")

        self.assertEqual([a.name for a in annotators], ["alice", "bob"])
        self.assertEqual(
            annotators[0].judge(prompt=PROMPT, response=GOOD, rubric=RUBRIC).score,
            1.0,
        )

    def test_csv_with_an_excel_byte_order_mark(self):
        # Excel prefixes UTF-8 CSVs with a BOM, which would otherwise glue
        # itself to the first header and make "annotator" go missing.
        self.assertEqual(len(self.load("﻿" + CSV, ".csv")), 2)

    def test_csv_quoted_fields_with_commas(self):
        text = (
            "annotator,prompt,response,label\n"
            'alice,"Why, exactly?","Because, mostly.",3\n'
        )
        annotator = self.load(text, ".csv")[0]

        self.assertTrue(annotator.covers("Why, exactly?", "Because, mostly."))

    def test_a_non_numeric_csv_label_names_its_line(self):
        text = "annotator,prompt,response,label\nalice,p,r,5\nbob,p,r,five\n"
        with self.assertRaises(ValueError) as caught:
            self.load(text, ".csv")

        self.assertIn("line 3", str(caught.exception))
        self.assertIn("'five'", str(caught.exception))

    def test_an_empty_csv_is_an_error(self):
        with self.assertRaises(ValueError):
            self.load("", ".csv")

    def test_a_csv_missing_a_column_says_which(self):
        with self.assertRaises(ValueError) as caught:
            self.load("annotator,prompt,label\nalice,p,5\n", ".csv")

        self.assertIn("response", str(caught.exception))

    def test_jsonl_one_row_per_line(self):
        rows = [
            {"annotator": "alice", "prompt": PROMPT, "response": GOOD, "label": 5},
            {"annotator": "bob", "prompt": PROMPT, "response": GOOD, "label": 4},
        ]
        text = "\n".join(json.dumps(r) for r in rows) + "\n\n"

        self.assertEqual(len(self.load(text, ".jsonl")), 2)

    def test_a_bad_jsonl_line_names_its_line(self):
        with self.assertRaises(ValueError) as caught:
            self.load('{"annotator": "a"}\n{nope\n', ".jsonl")

        self.assertIn("line 2", str(caught.exception))


class AtlasLabelsTest(unittest.TestCase):
    def test_annotators_join_the_atlas(self):
        code, out, _ = run(["atlas", "--seeds", "0,1"], CSV, ".csv")

        self.assertEqual(code, 0)
        self.assertIn("judges: alice, bob, judge-0, judge-1", out)

    def test_atlas_json_lists_the_humans(self):
        _, out, _ = run(["atlas", "--seeds", "0,1", "--json"], CSV, ".csv")

        self.assertEqual(json.loads(out)["judges"][:2], ["alice", "bob"])

    def test_no_overlap_is_an_error(self):
        unrelated = "annotator,prompt,response,label\nalice,x,y,3\n"
        code, _, err = run(["atlas", "--seeds", "0,1"], unrelated, ".csv")

        self.assertEqual(code, 2)
        self.assertIn("labelled by every annotator", err)


class ReportLabelsTest(unittest.TestCase):
    def test_labels_alone_compare_humans_with_the_audited_judge(self):
        _, out, _ = run(["report"], CSV, ".csv")

        self.assertIn("Panel agreement and disagreement atlas", out)
        self.assertIn("judges     alice, bob, mock", out)
        omitted = out.split("## Omitted")[-1] if "## Omitted" in out else ""
        self.assertNotIn("Panel agreement", omitted)

    def test_labels_with_a_panel_adds_the_humans_to_it(self):
        _, out, _ = run(["report", "--panel-seeds", "0,1"], CSV, ".csv")

        self.assertIn("judges     alice, bob, judge-0, judge-1", out)

    def test_the_omitted_reason_mentions_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases = Path(tmp) / "cases.json"
            cases.write_text(json.dumps(CASES))
            out = io.StringIO()
            with redirect_stdout(out):
                main(["report", str(cases)])

        self.assertIn("--labels", out.getvalue())


if __name__ == "__main__":
    unittest.main()

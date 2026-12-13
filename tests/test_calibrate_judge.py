"""Calibrate a live judge against human annotators' majority verdict."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import Judgment, MockJudge
from juryrig.annotators import (
    Annotator,
    annotators_from_records,
    calibrate_against_humans,
    consensus_labels,
)
from juryrig.cli import main

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"


def rows(*entries):
    return [
        {"annotator": a, "prompt": p, "response": r, "label": label}
        for a, p, r, label in entries
    ]


class ConsensusTest(unittest.TestCase):
    def test_majority_verdict_per_item(self):
        annotators = annotators_from_records(rows(
            ("x", "p", "r1", 5), ("y", "p", "r1", 4), ("z", "p", "r1", 2),
            ("x", "p", "r2", 1), ("y", "p", "r2", 2), ("z", "p", "r2", 5),
        ), scale=(1, 5))
        items, labels, split = consensus_labels(annotators, 4)

        self.assertEqual(items, [("p", "r1"), ("p", "r2")])
        self.assertEqual(labels, [1, 0])
        self.assertEqual(split, [])

    def test_an_even_split_is_left_out_not_coin_flipped(self):
        annotators = annotators_from_records(rows(
            ("x", "p", "r", 5), ("y", "p", "r", 1),
        ), scale=(1, 5))
        items, labels, split = consensus_labels(annotators, 4)

        self.assertEqual((items, labels), ([], []))
        self.assertEqual(split, [("p", "r")])

    def test_each_item_uses_only_the_annotators_who_rated_it(self):
        annotators = annotators_from_records(rows(
            ("x", "p", "r1", 5), ("y", "p", "r2", 1),
        ), scale=(1, 5))

        self.assertEqual(consensus_labels(annotators, 4)[1], [1, 0])

    def test_pass_at_is_on_the_labels_own_scale(self):
        annotators = annotators_from_records(rows(("x", "p", "r", 3)), scale=(1, 5))

        self.assertEqual(consensus_labels(annotators, 3)[1], [1])
        self.assertEqual(consensus_labels(annotators, 4)[1], [0])

    def test_a_pass_mark_off_the_scale_is_refused(self):
        annotators = annotators_from_records(rows(("x", "p", "r", 3)), scale=(1, 5))

        with self.assertRaises(ValueError):
            consensus_labels(annotators, 9)

    def test_mixed_scales_are_refused(self):
        a = Annotator("a", {("p", "r"): 1.0})
        b = Annotator("b", {("p", "r"): 3}, scale=(1, 5))

        with self.assertRaises(ValueError):
            consensus_labels([a, b], 0.5)


class CalibrateAgainstHumansTest(unittest.TestCase):
    def test_scores_every_item_with_a_majority(self):
        class Fixed:
            name = "fixed"
            calls = 0

            def judge(self, *, prompt, response, rubric):
                Fixed.calls += 1
                return Judgment(score=0.9 if response == "good" else 0.1)

        annotators = annotators_from_records(rows(
            ("x", "p", "good", 5), ("x", "p", "bad", 1),
        ), scale=(1, 5))
        result = calibrate_against_humans(Fixed(), annotators, RUBRIC, 4)

        self.assertEqual(result.scores, (0.9, 0.1))
        self.assertEqual(result.labels, (1, 0))
        self.assertEqual(Fixed.calls, 2)

    def test_nothing_to_calibrate_against_is_an_error(self):
        annotators = annotators_from_records(rows(
            ("x", "p", "r", 5), ("y", "p", "r", 1),
        ), scale=(1, 5))

        with self.assertRaises(ValueError):
            calibrate_against_humans(MockJudge(), annotators, RUBRIC, 4)


class CalibrateJudgeCliTest(unittest.TestCase):
    CSV = (
        "annotator,prompt,response,label\n"
        "alice,q,photosynthesis chlorophyll sunlight energy,5\n"
        "bob,q,photosynthesis chlorophyll sunlight energy,5\n"
        "alice,q,plants eat soil,1\n"
        "bob,q,plants eat soil,2\n"
        "alice,q2,chlorophyll,4\n"
        "bob,q2,chlorophyll,2\n"
    )

    def run_cli(self, *args, text=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "labels.csv"
            path.write_text(self.CSV if text is None else text)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main([
                    "calibrate-judge", str(path), "--rubric", RUBRIC,
                    "--label-scale", "1,5", *args,
                ])
            return code, out.getvalue(), err.getvalue()

    def test_text_report_names_the_split_items(self):
        code, out, _ = self.run_cli("--pass-at", "4", "--bins", "2")

        self.assertIn(code, (0, 1))
        self.assertIn("items: 2", out)
        self.assertIn("left out 1 item(s)", out)

    def test_json_report(self):
        _, out, _ = self.run_cli("--pass-at", "4", "--json", "--binning", "mass")
        payload = json.loads(out)

        self.assertEqual(payload["report"], "calibrate-judge")
        self.assertEqual((payload["items"], payload["split_items"]), (2, 1))
        self.assertEqual(payload["binning"], "mass")
        self.assertEqual(payload["usage"]["calls"], 2)

    def test_a_generous_ceiling_passes(self):
        code, _, _ = self.run_cli("--pass-at", "4", "--max-ece", "1")

        self.assertEqual(code, 0)

    def test_pass_at_is_required(self):
        with self.assertRaises(SystemExit):
            self.run_cli()

    def test_no_majority_anywhere_exits_two(self):
        text = "annotator,prompt,response,label\na,q,r,5\nb,q,r,1\n"
        code, _, err = self.run_cli("--pass-at", "4", text=text)

        self.assertEqual(code, 2)
        self.assertIn("majority", err)


if __name__ == "__main__":
    unittest.main()

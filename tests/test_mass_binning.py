"""Equal-mass calibration bins."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import expected_calibration_error, reliability_table
from juryrig.cli import main
from juryrig.diff import diff_reports

# A judge whose scores cluster at 0.80-0.99: always wrong below 0.86, always
# right above 0.94. Equal-width bins put all twelve in one row.
CLUSTERED = [0.80, 0.82, 0.84, 0.86, 0.88, 0.90, 0.92, 0.94, 0.96, 0.98, 0.99, 0.99]
LABELS = [0, 0, 0, 0, 1, 0, 1, 1, 1, 1, 1, 1]


class MassBinningTest(unittest.TestCase):
    def test_clustered_scores_collapse_under_width_but_not_mass(self):
        width = reliability_table(CLUSTERED, LABELS, 5, "width")
        mass = reliability_table(CLUSTERED, LABELS, 5, "mass")

        self.assertEqual(len(width), 1)
        self.assertEqual(len(mass), 5)
        # The overconfident low end is visible only under mass binning.
        self.assertEqual(mass[0].accuracy, 0.0)
        self.assertEqual(mass[-1].accuracy, 1.0)

    def test_every_score_lands_in_exactly_one_bin(self):
        for bins in (1, 2, 3, 5, 12, 50):
            with self.subTest(bins=bins):
                table = reliability_table(CLUSTERED, LABELS, bins, "mass")
                self.assertEqual(sum(b.count for b in table), len(CLUSTERED))

    def test_bins_are_roughly_equal_in_size(self):
        scores = [i / 100 for i in range(100)]
        labels = [i % 2 for i in range(100)]
        counts = [b.count for b in reliability_table(scores, labels, 4, "mass")]

        self.assertEqual(counts, [25, 25, 25, 25])

    def test_identical_scores_are_never_split(self):
        # Ten 0.5s and two others; a rank boundary inside the run of 0.5s
        # must move to its end so each bin covers a well-defined range.
        scores = [0.1] + [0.5] * 10 + [0.9]
        labels = [0] * 6 + [1] * 6
        table = reliability_table(scores, labels, 4, "mass")

        for value in set(scores):
            homes = [row for row in table if row.lower <= value <= row.upper]
            self.assertEqual(len(homes), 1, f"{value} spans {homes}")
        self.assertEqual(sum(b.count for b in table), len(scores))

    def test_more_bins_than_scores(self):
        table = reliability_table([0.2, 0.8], [0, 1], 10, "mass")

        self.assertEqual([b.count for b in table], [1, 1])

    def test_bin_ranges_are_ordered_and_disjoint(self):
        table = reliability_table(CLUSTERED, LABELS, 4, "mass")
        for left, right in zip(table, table[1:]):
            self.assertLess(left.upper, right.lower)

    def test_ece_depends_on_the_binning(self):
        self.assertNotEqual(
            expected_calibration_error(CLUSTERED, LABELS, 5, "width"),
            expected_calibration_error(CLUSTERED, LABELS, 5, "mass"),
        )

    def test_width_is_still_the_default(self):
        self.assertEqual(
            reliability_table(CLUSTERED, LABELS, 5),
            reliability_table(CLUSTERED, LABELS, 5, "width"),
        )

    def test_unknown_binning_is_rejected(self):
        with self.assertRaises(ValueError):
            reliability_table(CLUSTERED, LABELS, 5, "quantile")


class CalibrateCliTest(unittest.TestCase):
    def run_calibrate(self, payload, *args):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "labels.json"
            path.write_text(json.dumps(payload))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["calibrate", str(path), *args])
            return code, out.getvalue(), err.getvalue()

    PAYLOAD = {"scores": CLUSTERED, "labels": LABELS, "bins": 5}

    def test_flag_selects_mass_binning(self):
        _, out, _ = self.run_calibrate(self.PAYLOAD, "--binning", "mass", "--json")
        report = json.loads(out)

        self.assertEqual(report["binning"], "mass")
        self.assertEqual(len(report["reliability"]), 5)

    def test_the_file_can_choose_it(self):
        _, out, _ = self.run_calibrate({**self.PAYLOAD, "binning": "mass"}, "--json")

        self.assertEqual(json.loads(out)["binning"], "mass")

    def test_the_flag_overrides_the_file(self):
        _, out, _ = self.run_calibrate(
            {**self.PAYLOAD, "binning": "mass"}, "--binning", "width", "--json"
        )

        self.assertEqual(json.loads(out)["binning"], "width")

    def test_a_bad_binning_in_the_file_exits_two(self):
        code, _, err = self.run_calibrate({**self.PAYLOAD, "binning": "nope"})

        self.assertEqual(code, 2)
        self.assertIn("binning", err)


class DiffBinningTest(unittest.TestCase):
    BASE = {
        "schema_version": 1, "report": "calibrate", "pairs": 5, "bins": 5,
        "brier_score": 0.2, "expected_calibration_error": 0.1, "flagged": False,
    }

    def test_different_binnings_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            diff_reports({**self.BASE, "binning": "width"},
                         {**self.BASE, "binning": "mass"})

        self.assertIn("binning", str(caught.exception))

    def test_a_report_from_before_binning_existed_counts_as_width(self):
        # Otherwise every older calibrate report would be refused.
        result = diff_reports(self.BASE, {**self.BASE, "binning": "width"})

        self.assertFalse(result.regressed)


if __name__ == "__main__":
    unittest.main()

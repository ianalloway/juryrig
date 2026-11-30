"""The disagreement atlas inside `juryrig report`."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig.cli import main

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASE_FILE = {
    "rubric": RUBRIC,
    "cases": [
        {"prompt": "first prompt", "good": "photosynthesis chlorophyll",
         "weak": "soil"},
        {"prompt": "second prompt", "good": "sunlight energy", "weak": "mud"},
    ],
}


def report(*args, payload=CASE_FILE) -> tuple[int, str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cases.json"
        path.write_text(json.dumps(payload))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["report", str(path), *args])
        return code, out.getvalue(), err.getvalue()


class ReportAtlasTest(unittest.TestCase):
    def test_without_a_panel_the_section_is_listed_as_omitted(self):
        # One judge cannot disagree with itself, so the section can't run —
        # and an omitted audit must say so rather than vanish.
        _, out, _ = report()

        self.assertIn("## Omitted", out)
        self.assertIn("Panel agreement and disagreement atlas", out)
        self.assertIn("--panel-seeds", out)

    def test_a_panel_adds_the_section(self):
        _, out, _ = report("--panel-seeds", "0,1,2", "--panel-names", "a,b,c")

        self.assertIn("## ✅ Panel agreement and disagreement atlas", out)
        self.assertIn("panel κ", out)
        self.assertIn("a vs b", out)
        self.assertIn("most disputed items", out)
        # And it is no longer listed as omitted.
        omitted = out.split("## Omitted")[-1] if "## Omitted" in out else ""
        self.assertNotIn("Panel agreement", omitted)

    def test_disputed_items_are_named_by_prompt(self):
        _, out, _ = report("--panel-seeds", "0,1")

        self.assertIn("first prompt", out)

    def test_panel_cost_is_reported_per_judge(self):
        _, out, _ = report("--panel-seeds", "0,1", "--panel-names", "a,b")
        cost = out.split("Cost")[-1]

        self.assertIn("a: calls=", cost)
        self.assertIn("b: calls=", cost)

    def test_an_agreeing_panel_passes(self):
        # Mock judges from the CLI carry no noise, so seeds alone agree.
        code, out, _ = report("--panel-seeds", "0,1")

        self.assertIn("✅ Panel agreement", out)
        self.assertEqual(code, 0)

    def test_a_disagreeing_panel_fails_the_report(self):
        # The CLI's mock panel always agrees, so swap in judges that score
        # every item at opposite ends of the scale.
        from unittest import mock

        from juryrig import Judgment

        class Fixed:
            def __init__(self, name: str, score: float) -> None:
                self.name = name
                self._score = score

            def judge(self, *, prompt, response, rubric):
                return Judgment(score=self._score)

        with mock.patch(
            "juryrig.cli.build_agreement_judges",
            return_value=[Fixed("low", 0.0), Fixed("high", 1.0)],
        ):
            code, out, _ = report("--panel-seeds", "0,1")

        self.assertIn("❌ Panel agreement", out)
        self.assertIn("FLAGGED", out)
        self.assertEqual(code, 1)

    def test_html_rendering_includes_the_section(self):
        _, out, _ = report("--panel-seeds", "0,1", "--fmt", "html")

        self.assertIn("Panel agreement and disagreement atlas", out)
        self.assertIn("<!doctype html>", out.lower())

    def test_bad_panel_arguments_exit_two(self):
        for args in (
            ("--panel-seeds", "0"),
            ("--panel-seeds", "0,1", "--panel-names", "only-one"),
            ("--panel-seeds", "0,1", "--panel-names", "same,same"),
            ("--top", "0"),
        ):
            with self.subTest(args=args):
                code, _, err = report(*args)
                self.assertEqual(code, 2)
                self.assertTrue(err.startswith("juryrig:"))

    def test_top_limits_the_disputed_list(self):
        _, out, _ = report("--panel-seeds", "0,1", "--top", "1")

        self.assertIn("most disputed items (top 1)", out)
        self.assertIn("#", out)


if __name__ == "__main__":
    unittest.main()

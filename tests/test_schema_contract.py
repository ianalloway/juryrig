"""Every --json report keeps the keys juryrig.schema guarantees.

schema_version promises keys are never removed or renamed within a version.
This runs every command and checks its report against the registry, so a
breaking change fails here instead of shipping under the same version.
"""
from __future__ import annotations

import copy
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import cli
from juryrig.cli import main
from juryrig.schema import REQUIRED, SCHEMA_VERSION, missing_keys

ROOT = Path(__file__).resolve().parent.parent
RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASES = {
    "rubric": RUBRIC,
    "rubrics": [RUBRIC, "Mention photosynthesis, chlorophyll and sunlight."],
    "cases": [
        {"prompt": "p1", "good": "photosynthesis chlorophyll", "weak": "soil"},
        {"prompt": "p2", "good": "nothing relevant", "weak": "also nothing"},
    ],
}
LABELS = {"scores": [0.9, 0.2, 0.7], "labels": [1, 0, 0], "bins": 2}
ANNOTATIONS = (
    "annotator,prompt,response,label\n"
    "a,p1,photosynthesis chlorophyll,5\n"
    "b,p1,photosynthesis chlorophyll,4\n"
    "a,p2,nothing relevant,1\n"
    "b,p2,nothing relevant,2\n"
)


def run(argv: list[str]) -> dict:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    if code == 2:
        raise AssertionError(f"{argv[0]} failed: {err.getvalue()}")
    return json.loads(out.getvalue())


class ContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cases = root / "cases.json"
        cases.write_text(json.dumps(CASES))
        labels = root / "labels.json"
        labels.write_text(json.dumps(LABELS))
        annotations = root / "annotations.csv"
        annotations.write_text(ANNOTATIONS)
        c, lab, ann = str(cases), str(labels), str(annotations)

        cls.reports = {
            "audit": run([c, "--json"]),
            "agree": run(["agree", c, "--seeds", "0,1", "--json"]),
            "atlas": run(["atlas", c, "--seeds", "0,1", "--json"]),
            "calibrate": run(["calibrate", lab, "--json"]),
            "calibrate-judge": run([
                "calibrate-judge", ann, "--rubric", RUBRIC, "--pass-at", "4",
                "--label-scale", "1,5", "--json",
            ]),
            "rubric": run(["rubric", c, "--json"]),
            "consistency": run(["consistency", c, "--json"]),
            "estimate": run(["estimate", c, "--json"]),
            "validate": run(["validate", c, "--json"]),
        }
        before = root / "before.json"
        before.write_text(json.dumps(cls.reports["audit"]))
        cls.reports["diff"] = run(["diff", str(before), str(before), "--json"])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_report_keeps_its_guaranteed_keys(self):
        for kind, report in self.reports.items():
            with self.subTest(report=kind):
                self.assertEqual(report["report"], kind)
                self.assertEqual(report["schema_version"], SCHEMA_VERSION)
                self.assertEqual(missing_keys(report), [])

    def test_the_test_covers_every_contract(self):
        self.assertEqual(set(self.reports), set(REQUIRED))

    def test_a_score_only_judges_skipped_position_is_allowed(self):
        report = copy.deepcopy(self.reports["audit"])
        report["audits"]["position"] = None

        self.assertEqual(missing_keys(report), [])

    def test_removing_a_guaranteed_key_is_caught(self):
        for path in (
            ("flagged",),
            ("audits", "verbosity", "deltas"),
            ("usage", "tokens"),
        ):
            with self.subTest(path=".".join(path)):
                report = copy.deepcopy(self.reports["audit"])
                node = report
                for key in path[:-1]:
                    node = node[key]
                del node[path[-1]]
                self.assertIn(".".join(path), missing_keys(report))

    def test_per_judge_usage_is_checked_too(self):
        report = copy.deepcopy(self.reports["agree"])
        judge = next(iter(report["usage"]))
        del report["usage"][judge]["seconds"]

        self.assertIn(f"usage.{judge}.seconds", missing_keys(report))

    def test_unknown_kinds_and_versions_are_flagged(self):
        self.assertTrue(missing_keys({"schema_version": 1, "report": "mystery"}))
        self.assertTrue(missing_keys({**self.reports["audit"], "schema_version": 2}))
        self.assertTrue(missing_keys({"report": "audit"}))
        self.assertTrue(missing_keys([]))


class RegistryCompletenessTest(unittest.TestCase):
    def test_every_report_the_cli_emits_has_a_contract(self):
        # A new subcommand cannot ship a --json report without an entry.
        source = Path(cli.__file__).read_text()
        emitted = set(re.findall(r'_emit_json\(\s*"([a-z-]+)"', source))
        emitted |= set(re.findall(r'"report": "([a-z-]+)"', source))

        self.assertTrue(emitted)
        self.assertEqual(emitted - set(REQUIRED), set())

    def test_the_cli_uses_the_registrys_version(self):
        self.assertIs(cli.SCHEMA_VERSION, SCHEMA_VERSION)

    def test_the_docs_mention_every_report_kind(self):
        docs = (ROOT / "docs" / "report-schema.md").read_text()
        for kind in REQUIRED:
            with self.subTest(report=kind):
                self.assertIn(f"`{kind}`", docs)


if __name__ == "__main__":
    unittest.main()

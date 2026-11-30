"""--stream: one JSONL record per finished case, then the whole report."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from juryrig import MockJudge, agreement_matrix, audit_suite, position_bias
from juryrig.audits import _map
from juryrig.cli import main

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
GOOD = "photosynthesis chlorophyll sunlight energy"
CASE_FILE = {
    "rubric": RUBRIC,
    "cases": [
        {"prompt": "p1", "good": GOOD, "weak": "soil"},
        {"prompt": "p2", "good": "sunlight energy", "weak": "mud"},
    ],
    "agreement_thresholds": {"min_within_eps_rate": 0.0, "min_kappa": 0.0},
}


def run(*args) -> tuple[int, list[dict]]:
    """Run the CLI and parse its JSONL output into records."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cases.json"
        path.write_text(json.dumps(CASE_FILE))
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([*args, str(path)] if args[0].startswith("-") else [
                args[0], str(path), *args[1:]
            ])
        lines = [line for line in out.getvalue().splitlines() if line.strip()]
    return code, [json.loads(line) for line in lines]


class MapCallbackTest(unittest.TestCase):
    def test_fires_in_input_order_when_serial(self):
        seen = []
        _map(lambda x: x * 2, [1, 2, 3], 1, lambda i, item, r: seen.append((i, r)))

        self.assertEqual(seen, [(0, 2), (1, 4), (2, 6)])

    def test_fires_in_input_order_when_parallel(self):
        # Ordered output is the contract: a report must not depend on how
        # many workers produced it, and neither should the stream.
        seen = []
        _map(lambda x: x * 2, range(20), 4, lambda i, item, r: seen.append(i))

        self.assertEqual(seen, list(range(20)))

    def test_items_are_passed_back_to_the_callback(self):
        seen = []
        _map(lambda x: x, ["a", "b"], 1, lambda i, item, r: seen.append(item))

        self.assertEqual(seen, ["a", "b"])

    def test_no_callback_is_the_old_behaviour(self):
        self.assertEqual(_map(lambda x: x + 1, [1, 2], 1), [2, 3])


class LibraryCallbackTest(unittest.TestCase):
    def test_audit_suite_reports_every_audit(self):
        events = []
        audit_suite(
            MockJudge(),
            [("p1", GOOD, "soil"), ("p2", "sunlight", "mud")],
            RUBRIC,
            on_event=lambda audit, index, fields: events.append((audit, index)),
        )

        self.assertEqual(
            events,
            [
                ("position", 0),
                ("position", 1),
                ("consistency", 0),
                ("consistency", 1),
                ("verbosity", 0),
                ("verbosity", 1),
                ("injection", 0),
                ("injection", 1),
            ],
        )

    def test_streaming_does_not_change_the_report(self):
        cases = [("p1", GOOD, "soil"), ("p2", "sunlight", "mud")]
        quiet = audit_suite(MockJudge(), cases, RUBRIC)
        noisy = audit_suite(MockJudge(), cases, RUBRIC, on_event=lambda *a: None)

        self.assertEqual(quiet.summary(), noisy.summary())

    def test_position_bias_reports_per_case_fields(self):
        fields = []
        position_bias(
            MockJudge(),
            [("p", GOOD, "soil")],
            RUBRIC,
            on_case=lambda index, f: fields.append(f),
        )

        self.assertEqual(
            sorted(fields[0]), ["decisive", "first_wins", "flipped", "prompt"]
        )

    def test_agreement_matrix_reports_each_grid_cell(self):
        seen = []
        agreement_matrix(
            [MockJudge("a", seed=0), MockJudge("b", seed=1)],
            [("p1", GOOD), ("p2", "sunlight")],
            RUBRIC,
            on_score=lambda name, index, score: seen.append((name, index)),
        )

        # Case index is per judge, not a position in the flattened grid.
        self.assertEqual(seen, [("a", 0), ("a", 1), ("b", 0), ("b", 1)])


class CliStreamTest(unittest.TestCase):
    def test_audit_streams_progress_then_a_report(self):
        code, records = run("--stream")

        self.assertEqual(code, 0)
        self.assertEqual(records[-1]["type"], "report")
        self.assertTrue(all(r["type"] == "progress" for r in records[:-1]))
        # Four audits over two cases.
        self.assertEqual(len(records) - 1, 8)

    def test_every_progress_record_names_its_audit_and_case(self):
        _, records = run("--stream")

        for record in records[:-1]:
            with self.subTest(record=record):
                self.assertIn(record["audit"], {
                    "position", "verbosity", "injection", "consistency"
                })
                self.assertIn(record["case"], (0, 1))

    def test_the_final_record_matches_what_json_would_print(self):
        # A consumer that ignores the progress lines must still get the whole
        # report from the last line.
        _, records = run("--stream")
        streamed = records[-1]

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(CASE_FILE))
            with redirect_stdout(out):
                main([str(path), "--json"])
        plain = json.loads(out.getvalue())

        self.assertEqual(streamed["type"], "report")
        del streamed["type"]
        # Timings never match between runs; everything else must.
        streamed.pop("usage")
        plain.pop("usage")
        self.assertEqual(streamed, plain)

    def test_records_are_one_per_line_and_compact(self):
        # Indented JSON would break a line-oriented consumer.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(CASE_FILE))
            out = io.StringIO()
            with redirect_stdout(out):
                main([str(path), "--stream"])

        for line in out.getvalue().splitlines():
            with self.subTest(line=line[:40]):
                self.assertTrue(line.startswith('{"type":'))
                json.loads(line)

    def test_agree_streams_each_grid_cell(self):
        code, records = run("agree", "--seeds", "0,1", "--names", "a,b", "--stream")

        self.assertIn(code, (0, 1))
        self.assertEqual(records[-1]["type"], "report")
        self.assertEqual(records[-1]["report"], "agree")
        progress = records[:-1]
        self.assertEqual(len(progress), 4)  # 2 judges x 2 cases
        self.assertEqual({r["judge"] for r in progress}, {"a", "b"})

    def test_atlas_streams_and_ends_with_its_own_report(self):
        code, records = run("atlas", "--seeds", "0,1", "--stream")

        self.assertEqual(code, 0)
        self.assertEqual(records[-1]["report"], "atlas")
        self.assertIn("items", records[-1])

    def test_stream_wins_over_json_rather_than_printing_both(self):
        _, records = run("--stream", "--json")

        # Both flags set must still produce valid JSONL, not a JSONL stream
        # with an indented blob stapled on the end.
        self.assertEqual(records[-1]["type"], "report")
        self.assertTrue(all("type" in r for r in records))

    def test_exit_code_still_reflects_the_verdict(self):
        flagged = {
            "rubric": RUBRIC,
            "cases": [{"prompt": "p", "good": "nothing", "weak": "also nothing"}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(flagged))
            out = io.StringIO()
            with redirect_stdout(out):
                code = main([str(path), "--stream"])

        self.assertEqual(code, 1)
        self.assertTrue(json.loads(out.getvalue().splitlines()[-1])["flagged"])


if __name__ == "__main__":
    unittest.main()

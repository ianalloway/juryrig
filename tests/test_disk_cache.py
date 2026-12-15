"""cached(judge, path): answers that survive between runs, and stay valid."""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from juryrig import Judgment, MockJudge, audit_suite, cached, metered, self_consistency
from juryrig.caching import DiskStore
from juryrig.cli import _NamedJudge, main

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASES = [("p", "photosynthesis chlorophyll", "soil")]


class Modelled:
    """A judge whose answers depend on its model, like a provider's."""

    def __init__(self, model: str) -> None:
        self.model = model
        self.name = f"fake:{model}"
        self.calls = 0

    def judge(self, *, prompt, response, rubric):
        self.calls += 1
        return Judgment(score=0.9 if self.model == "big" else 0.1, reasoning=self.model)


class DiskCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "cache.jsonl"
        DiskStore._open.clear()
        self.addCleanup(DiskStore._open.clear)

    def new_process(self):
        """Forget open stores, as a fresh process would."""
        DiskStore._open.clear()

    def test_answers_survive_into_a_new_process(self):
        first = metered(MockJudge())
        audit_suite(cached(first, self.path), CASES, RUBRIC)
        self.new_process()
        second = metered(MockJudge())
        cache = cached(second, self.path)
        audit_suite(cache, CASES, RUBRIC)

        # Only the consistency audit's deliberately fresh calls are repeated.
        self.assertEqual(second.usage().calls, 5)
        self.assertEqual(cache.cache_stats().misses, 0)

    def test_a_hit_returns_the_same_judgment(self):
        cached(Modelled("big"), self.path).judge(prompt="p", response="r", rubric="x")
        self.new_process()
        hit = cached(Modelled("big"), self.path).judge(
            prompt="p", response="r", rubric="x"
        )

        self.assertEqual((hit.score, hit.reasoning), (0.9, "big"))

    def test_a_model_change_misses(self):
        cached(Modelled("big"), self.path).judge(prompt="p", response="r", rubric="x")
        self.new_process()
        small = Modelled("small")
        result = cached(small, self.path).judge(prompt="p", response="r", rubric="x")

        self.assertEqual((small.calls, result.score), (1, 0.1))

    def test_same_panel_name_different_model_misses(self):
        # `agree --names a,b` names members "a" whatever model is behind them.
        cached(metered(_NamedJudge("a", Modelled("big"))), self.path).judge(
            prompt="p", response="r", rubric="x"
        )
        self.new_process()
        small = Modelled("small")
        result = cached(metered(_NamedJudge("a", small)), self.path).judge(
            prompt="p", response="r", rubric="x"
        )

        self.assertEqual((small.calls, result.score), (1, 0.1))

    def test_a_juryrig_upgrade_misses(self):
        cached(Modelled("big"), self.path).judge(prompt="p", response="r", rubric="x")
        self.new_process()
        judge = Modelled("big")
        with mock.patch("juryrig.__version__", "99.0.0"):
            cached(judge, self.path).judge(prompt="p", response="r", rubric="x")

        self.assertEqual(judge.calls, 1)

    def test_the_file_holds_no_prompts_or_responses(self):
        cached(MockJudge(), self.path).judge(
            prompt="SECRET-PROMPT", response="SECRET-RESPONSE", rubric="SECRET-RUBRIC"
        )
        text = self.path.read_text()

        for secret in ("SECRET-PROMPT", "SECRET-RESPONSE", "SECRET-RUBRIC"):
            self.assertNotIn(secret, text)

    def test_compare_persists_per_ordering(self):
        cache = cached(MockJudge(), self.path)
        cache.compare(prompt="p", a="x", b="y", rubric=RUBRIC)
        cache.compare(prompt="p", a="y", b="x", rubric=RUBRIC)
        self.new_process()
        again = cached(MockJudge(), self.path)
        again.compare(prompt="p", a="x", b="y", rubric=RUBRIC)
        again.compare(prompt="p", a="y", b="x", rubric=RUBRIC)

        self.assertEqual(again.cache_stats().hits, 2)

    def test_malformed_lines_are_skipped_and_counted(self):
        cached(Modelled("big"), self.path).judge(prompt="p", response="r", rubric="x")
        with self.path.open("a") as handle:
            handle.write("{not json\n")
            handle.write('{"no_key": 1}\n')
            handle.write('{"key": "abc", "score": 0.5')  # crash mid-write
        self.new_process()
        store = DiskStore.for_path(self.path)

        self.assertEqual(store.skipped_lines, 3)
        self.assertEqual(len(store), 1)

    def test_consistency_still_makes_fresh_calls(self):
        judge = MockJudge(instability=0.9)
        report = self_consistency(
            cached(judge, self.path), prompt="p", response="r", rubric=RUBRIC, runs=5
        )

        self.assertGreater(report.spread, 0.0)

    def test_concurrent_writes_stay_one_record_per_line(self):
        cache = cached(MockJudge(), self.path)
        threads = [
            threading.Thread(
                target=cache.judge,
                kwargs={"prompt": f"p{i}", "response": "r", "rubric": RUBRIC},
            )
            for i in range(20)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        lines = self.path.read_text().splitlines()
        self.assertEqual(len(lines), 20)
        for line in lines:
            json.loads(line)

    def test_two_wrappers_on_one_file_share_one_store(self):
        self.assertIs(DiskStore.for_path(self.path), DiskStore.for_path(self.path))


class DiskCacheCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cases = root / "cases.json"
        self.cases.write_text(json.dumps({
            "rubric": RUBRIC,
            "cases": [{"prompt": "p", "good": "photosynthesis", "weak": "soil"}],
        }))
        self.cache = root / "cache.jsonl"
        DiskStore._open.clear()
        self.addCleanup(DiskStore._open.clear)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        argv = [str(self.cases) if a == "CASES" else a for a in argv]
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_a_second_run_makes_only_the_fresh_calls(self):
        _, first, _ = self.run_cli("CASES", "--cache", str(self.cache), "--json")
        DiskStore._open.clear()
        _, second, _ = self.run_cli("CASES", "--cache", str(self.cache), "--json")
        first, second = json.loads(first), json.loads(second)

        self.assertEqual(first["usage"]["calls"], 11)
        self.assertEqual(second["usage"]["calls"], 5)
        self.assertEqual(second["cache"]["misses"], 0)
        self.assertEqual(first["audits"], second["audits"])

    def test_text_output_shows_the_cache_line(self):
        _, out, _ = self.run_cli("CASES", "--cache", str(self.cache))

        self.assertIn("cache hits=", out)

    def test_panel_commands_accept_it(self):
        for argv in (
            ("agree", "CASES", "--seeds", "0,1"),
            ("atlas", "CASES", "--seeds", "0,1"),
            ("report", "CASES", "--panel-seeds", "0,1"),
        ):
            with self.subTest(command=argv[0]):
                code, _, err = self.run_cli(*argv, "--cache", str(self.cache))
                self.assertIn(code, (0, 1), err)

    def test_consistency_does_not_offer_it(self):
        # Every call there must be fresh, so a cache would only mislead.
        with self.assertRaises(SystemExit):
            self.run_cli("consistency", "CASES", "--cache", str(self.cache))


if __name__ == "__main__":
    unittest.main()

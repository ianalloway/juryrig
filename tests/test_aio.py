"""Async judges behind the synchronous audits."""
from __future__ import annotations

import asyncio
import threading
import unittest

from juryrig import (
    Judge,
    Judgment,
    PairwiseJudge,
    audit_suite,
    metered,
    position_bias,
)
from juryrig.aio import (
    AsyncJudge,
    AsyncJudgeAdapter,
    AsyncPairwiseJudge,
    from_async,
    run_in_thread,
)
from juryrig.metering import TokenCounting, TokenTally, TokenUsage

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
CASES = [(f"p{i}", "photosynthesis chlorophyll", "soil") for i in range(6)]


class ScoreOnly:
    name = "score-only"

    async def ajudge(self, *, prompt, response, rubric) -> Judgment:
        return Judgment(score=0.5, reasoning="async")


class Pairwise(ScoreOnly):
    name = "pairwise"

    async def acompare(self, *, prompt, a, b, rubric):
        return "A" if len(a) >= len(b) else "B"


class Tracking(Pairwise):
    """Records how many calls overlap, under a lock (calls cross threads)."""

    name = "tracking"

    def __init__(self, hold: float = 0.02) -> None:
        self.hold = hold
        self.in_flight = 0
        self.peak = 0
        self._lock = threading.Lock()

    async def ajudge(self, *, prompt, response, rubric) -> Judgment:
        with self._lock:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
        try:
            await asyncio.sleep(self.hold)
        finally:
            with self._lock:
                self.in_flight -= 1
        return Judgment(score=0.5)


class Rendezvous(ScoreOnly):
    """Each call waits until `n` calls are in flight at once.

    Deterministic proof of concurrency: serial execution can never release
    the first call, so it times out instead of passing by luck. (A wall-clock
    speedup check would be flaky; an asyncio.Barrier would need Python 3.11.)
    """

    name = "rendezvous"

    def __init__(self, n: int) -> None:
        self.n = n
        self.arrived = 0
        self._event: asyncio.Event | None = None

    async def ajudge(self, *, prompt, response, rubric) -> Judgment:
        # Created lazily, on the loop that awaits it.
        if self._event is None:
            self._event = asyncio.Event()
        self.arrived += 1
        if self.arrived >= self.n:
            self._event.set()
        await asyncio.wait_for(self._event.wait(), timeout=5)
        return Judgment(score=0.5)


class ProtocolTest(unittest.TestCase):
    def test_async_protocols_recognise_async_judges(self):
        self.assertIsInstance(ScoreOnly(), AsyncJudge)
        self.assertNotIsInstance(ScoreOnly(), AsyncPairwiseJudge)
        self.assertIsInstance(Pairwise(), AsyncPairwiseJudge)

    def test_a_sync_judge_is_refused_with_a_clear_message(self):
        from juryrig import MockJudge

        with self.assertRaises(TypeError) as caught:
            from_async(MockJudge())

        self.assertIn("ajudge", str(caught.exception))

    def test_concurrency_must_be_positive(self):
        with self.assertRaises(ValueError):
            from_async(ScoreOnly(), concurrency=0)


class AdapterTest(unittest.TestCase):
    def test_adapted_judge_is_a_sync_judge(self):
        with from_async(ScoreOnly()) as judge:
            self.assertIsInstance(judge, Judge)
            self.assertEqual(
                judge.judge(prompt="p", response="r", rubric=RUBRIC).score, 0.5
            )
            self.assertEqual(judge.name, "score-only")

    def test_compare_appears_only_when_the_judge_has_acompare(self):
        # audit_suite() decides whether to run the position audit by looking
        # for compare(); an adapter that always had one would make the suite
        # report a position result it never measured.
        with from_async(ScoreOnly()) as score_only, from_async(Pairwise()) as pair:
            self.assertNotIsInstance(score_only, PairwiseJudge)
            self.assertIsInstance(pair, PairwiseJudge)
            self.assertEqual(
                pair.compare(prompt="p", a="long", b="x", rubric=RUBRIC), "A"
            )

    def test_the_suite_skips_position_for_a_score_only_async_judge(self):
        with from_async(ScoreOnly()) as judge:
            report = audit_suite(judge, CASES[:2], RUBRIC, runs=2)

        self.assertIsNone(report.position)
        self.assertIn("position", report.skipped_reasons)

    def test_the_full_suite_runs_on_a_pairwise_async_judge(self):
        with from_async(Pairwise()) as judge:
            report = audit_suite(judge, CASES[:2], RUBRIC, runs=2)

        self.assertIsNotNone(report.position)
        self.assertEqual(report.judge, "pairwise")

    def test_close_is_idempotent(self):
        judge = from_async(ScoreOnly())
        judge.close()
        judge.close()


class ConcurrencyTest(unittest.TestCase):
    def test_parallel_workers_really_overlap_on_the_loop(self):
        # Four calls must all be in flight together to release; serial
        # execution would time out rather than pass by luck.
        cases = [(f"p{i}", "r") for i in range(4)]
        with from_async(Rendezvous(4), concurrency=4) as judge:
            from juryrig import verbosity_bias

            report = verbosity_bias(
                judge, cases, RUBRIC, max_workers=4
            )

        self.assertEqual(report.cases, 4)

    def test_concurrency_caps_in_flight_calls(self):
        # An upper bound, so it holds however the threads are scheduled.
        inner = Tracking()
        with from_async(inner, concurrency=2) as judge:
            audit_suite(judge, CASES, RUBRIC, runs=2, max_workers=8)

        self.assertLessEqual(inner.peak, 2)
        self.assertGreaterEqual(inner.peak, 1)

    def test_results_match_serial_execution(self):
        # Concurrency must change speed, never the answer.
        with from_async(Pairwise(), concurrency=8) as judge:
            parallel = position_bias(judge, CASES, RUBRIC, max_workers=8)
        with from_async(Pairwise(), concurrency=1) as judge:
            serial = position_bias(judge, CASES, RUBRIC, max_workers=1)

        self.assertEqual(parallel, serial)


class IntegrationTest(unittest.TestCase):
    def test_tokens_are_forwarded_to_metered(self):
        class Counting(ScoreOnly):
            def __init__(self) -> None:
                self._tally = TokenTally()

            def token_usage(self) -> TokenUsage:
                return self._tally.usage()

            async def ajudge(self, *, prompt, response, rubric) -> Judgment:
                self._tally.add(5, 1)
                return Judgment(score=0.5)

        with from_async(Counting()) as judge:
            self.assertIsInstance(judge, TokenCounting)
            wrapped = metered(judge)
            wrapped.judge(prompt="p", response="r", rubric=RUBRIC)

            self.assertEqual(wrapped.usage().tokens.total_tokens, 6)

    def test_a_judge_without_token_usage_does_not_grow_one(self):
        with from_async(ScoreOnly()) as judge:
            self.assertNotIsInstance(judge, TokenCounting)
            self.assertIsNone(metered(judge).usage().tokens)

    def test_errors_from_the_async_judge_surface_to_the_caller(self):
        class Broken(ScoreOnly):
            async def ajudge(self, *, prompt, response, rubric):
                raise RuntimeError("upstream 500")

        with from_async(Broken()) as judge:
            with self.assertRaises(RuntimeError) as caught:
                judge.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertIn("upstream 500", str(caught.exception))

    def test_run_in_thread_lets_async_code_run_an_audit(self):
        async def main():
            with from_async(Pairwise()) as judge:
                return await run_in_thread(
                    audit_suite, judge, CASES[:2], RUBRIC, runs=2
                )

        report = asyncio.run(main())

        self.assertEqual(report.judge, "pairwise")

    def test_calling_from_the_adapters_own_loop_raises_not_deadlocks(self):
        # A judge that re-enters its own adapter would wait on the loop it is
        # running on, which can never finish. Fail fast with a reason instead.
        holder: dict = {}

        class Reentrant(ScoreOnly):
            async def ajudge(self, *, prompt, response, rubric):
                return holder["adapter"].judge(
                    prompt=prompt, response=response, rubric=rubric
                )

        with from_async(Reentrant()) as judge:
            holder["adapter"] = judge
            with self.assertRaises(RuntimeError) as caught:
                judge.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertIn("own event loop", str(caught.exception))

    def test_adapter_type_is_exported(self):
        with from_async(ScoreOnly()) as judge:
            self.assertIsInstance(judge, AsyncJudgeAdapter)


if __name__ == "__main__":
    unittest.main()

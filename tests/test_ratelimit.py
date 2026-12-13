"""Client-side rate limiting, tested on a fake clock."""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig import (
    Judgment,
    MockJudge,
    PairwiseJudge,
    cached,
    metered,
    self_consistency,
)
from juryrig.cli import main
from juryrig.metering import TokenCounting, TokenTally
from juryrig.ratelimit import RateLimitedPairwiseJudge, RateLimiter, rate_limited

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"


class FakeTime:
    """A clock that only moves when something sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []
        self._lock = threading.Lock()

    def clock(self) -> float:
        with self._lock:
            return self.now

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.slept.append(seconds)

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds


class RateLimiterTest(unittest.TestCase):
    def limiter(self, per_minute=60):
        fake = FakeTime()
        return RateLimiter(per_minute, clock=fake.clock, sleep=fake.sleep), fake

    def test_back_to_back_calls_are_spaced_evenly(self):
        limiter, fake = self.limiter(per_minute=60)  # one per second
        waits = [limiter.acquire() for _ in range(4)]

        self.assertEqual(waits, [0.0, 1.0, 2.0, 3.0])
        self.assertEqual(fake.slept, [1.0, 2.0, 3.0])

    def test_an_idle_gap_means_no_wait(self):
        limiter, fake = self.limiter(per_minute=60)
        limiter.acquire()
        fake.advance(5.0)

        self.assertEqual(limiter.acquire(), 0.0)

    def test_total_wait_is_recorded(self):
        limiter, _ = self.limiter(per_minute=120)
        for _ in range(3):
            limiter.acquire()

        self.assertAlmostEqual(limiter.waited, 0.5 + 1.0)

    def test_concurrent_callers_get_distinct_slots(self):
        limiter, _ = self.limiter(per_minute=60)
        waits: list[float] = []
        lock = threading.Lock()

        def take() -> None:
            wait = limiter.acquire()
            with lock:
                waits.append(wait)

        threads = [threading.Thread(target=take) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        # Eight distinct slots, one second apart, whatever the scheduling.
        self.assertEqual(sorted(waits), [float(i) for i in range(8)])

    def test_rejects_bad_rates(self):
        for rate in (0, -5, float("inf"), float("nan"), True, "60"):
            with self.subTest(rate=rate):
                with self.assertRaises(ValueError):
                    RateLimiter(rate)


class WrapperTest(unittest.TestCase):
    def test_every_call_waits_for_a_slot(self):
        fake = FakeTime()
        limiter = RateLimiter(60, clock=fake.clock, sleep=fake.sleep)
        judge = rate_limited(MockJudge(), limiter)
        judge.judge(prompt="p", response="r", rubric=RUBRIC)
        judge.compare(prompt="p", a="x", b="y", rubric=RUBRIC)
        judge.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertEqual(fake.slept, [1.0, 2.0])

    def test_compare_appears_only_for_a_pairwise_judge(self):
        class ScoreOnly:
            name = "s"

            def judge(self, *, prompt, response, rubric):
                return Judgment(score=0.5)

        limiter = RateLimiter(60)
        self.assertNotIsInstance(rate_limited(ScoreOnly(), limiter), PairwiseJudge)
        self.assertIsInstance(rate_limited(MockJudge(), limiter), PairwiseJudge)

    def test_token_usage_and_usage_read_through(self):
        class Counting:
            name = "c"

            def __init__(self):
                self.tally = TokenTally()

            def token_usage(self):
                return self.tally.usage()

            def judge(self, *, prompt, response, rubric):
                self.tally.add(3, 1)
                return Judgment(score=0.5)

        limiter = RateLimiter(6000)
        self.assertIsInstance(rate_limited(Counting(), limiter), TokenCounting)

        wrapped = rate_limited(metered(Counting()), limiter)
        wrapped.judge(prompt="p", response="r", rubric=RUBRIC)
        self.assertEqual(wrapped.usage().tokens.total_tokens, 4)

    def test_metered_outside_the_limiter_still_counts_tokens(self):
        # Regression: forwarding token_usage through __getattr__ hid it from
        # protocol checks on Python 3.12+, which use getattr_static, so
        # metered() around the limiter reported tokens as unknown.
        class Counting:
            name = "c"

            def __init__(self):
                self.tally = TokenTally()

            def token_usage(self):
                return self.tally.usage()

            def judge(self, *, prompt, response, rubric):
                self.tally.add(5, 2)
                return Judgment(score=0.5)

        judge = metered(rate_limited(Counting(), RateLimiter(6000)))
        judge.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertEqual(judge.usage().tokens.total_tokens, 7)

    def test_a_judge_without_tokens_does_not_grow_token_usage(self):
        self.assertNotIsInstance(
            rate_limited(MockJudge(), RateLimiter(60)), TokenCounting
        )

    def test_waiting_is_not_counted_as_time_inside_the_judge(self):
        # Wrapped outside metered(), the wait for a slot stays out of the
        # per-call seconds that `juryrig estimate --from` projects from.
        fake = FakeTime()

        def slow_sleep(seconds):
            fake.sleep(seconds)
            fake.advance(seconds)

        limiter = RateLimiter(60, clock=fake.clock, sleep=slow_sleep)
        judge = rate_limited(metered(MockJudge(), clock=fake.clock), limiter)
        for _ in range(3):
            judge.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertEqual(judge.usage().seconds, 0.0)
        self.assertEqual(limiter.waited, 2.0)

    def test_the_cache_bypass_stays_rate_limited(self):
        # The consistency audits reach for `uncached`. Forwarding the inner
        # judge's would make their real calls skip the limiter.
        limiter = RateLimiter(60_000)
        judge = rate_limited(cached(MockJudge(instability=0.9)), limiter)

        self.assertIsInstance(judge.uncached, RateLimitedPairwiseJudge)
        self.assertIs(judge.uncached.limiter, limiter)
        report = self_consistency(
            judge, prompt="p", response="r", rubric=RUBRIC, runs=5
        )
        self.assertGreater(report.spread, 0.0)

    def test_an_uncached_judge_returns_itself(self):
        judge = rate_limited(MockJudge(), RateLimiter(60))

        self.assertIs(judge.uncached, judge)

    def test_missing_attributes_still_raise(self):
        judge = rate_limited(MockJudge(), RateLimiter(60))

        with self.assertRaises(AttributeError):
            judge.no_such_thing  # noqa: B018


class RateCliTest(unittest.TestCase):
    def run_cli(self, *argv):
        payload = {
            "rubric": RUBRIC,
            "cases": [{"prompt": "p", "good": "photosynthesis", "weak": "soil"}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(payload))
            out, err = io.StringIO(), io.StringIO()
            argv = [a if a != "CASES" else str(path) for a in argv]
            with redirect_stdout(out), redirect_stderr(err):
                code = main(argv)
            return code, out.getvalue(), err.getvalue()

    def test_every_command_accepts_rate(self):
        for argv in (
            ("CASES",),
            ("agree", "CASES", "--seeds", "0,1"),
            ("atlas", "CASES", "--seeds", "0,1"),
            ("consistency", "CASES"),
            ("report", "CASES", "--panel-seeds", "0,1"),
        ):
            with self.subTest(command=argv[0]):
                code, _, err = self.run_cli(*argv, "--rate", "600000")
                self.assertIn(code, (0, 1), err)

    def test_a_bad_rate_exits_two(self):
        code, _, err = self.run_cli("CASES", "--rate", "0")

        self.assertEqual(code, 2)
        self.assertIn("per_minute", err)

    def test_usage_still_reports_through_the_limiter(self):
        _, out, _ = self.run_cli("CASES", "--rate", "600000", "--json")

        self.assertEqual(json.loads(out)["usage"]["calls"], 11)


if __name__ == "__main__":
    unittest.main()

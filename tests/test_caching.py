"""Caching judge calls — and never at the cost of the consistency audits."""
from __future__ import annotations

import threading
import unittest

from juryrig import (
    Judgment,
    MockJudge,
    PairwiseJudge,
    audit_suite,
    cached,
    metered,
    position_bias,
    rubric_sensitivity,
    self_consistency,
    verdict_consistency,
)
from juryrig.caching import CachedPairwiseJudge, CacheStats

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
GOOD = "photosynthesis chlorophyll sunlight energy"
WEAK = "plants eat soil"


class CountingJudge:
    """Counts how many times it was really asked, and drifts every call."""

    name = "counting"

    def __init__(self) -> None:
        self.judge_calls = 0
        self.compare_calls = 0
        self._lock = threading.Lock()

    def judge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        with self._lock:
            self.judge_calls += 1
            n = self.judge_calls
        # Every call differs, so a cache hit is detectable from the score.
        return Judgment(score=min(1.0, n / 100.0), reasoning="counting")

    def compare(self, *, prompt: str, a: str, b: str, rubric: str):
        with self._lock:
            self.compare_calls += 1
            n = self.compare_calls
        return "A" if n % 2 else "B"


class CacheStatsTest(unittest.TestCase):
    def test_rates_and_savings(self):
        stats = CacheStats(hits=3, misses=1)

        self.assertEqual(stats.lookups, 4)
        self.assertEqual(stats.hit_rate, 0.75)
        self.assertEqual(stats.calls_saved, 3)
        self.assertIn("hit_rate=75%", stats.summary())

    def test_empty_cache_has_no_rate(self):
        self.assertEqual(CacheStats().hit_rate, 0.0)


class CachingTest(unittest.TestCase):
    def test_a_repeat_question_is_not_asked_again(self):
        inner = CountingJudge()
        judge = cached(inner)

        first = judge.judge(prompt="p", response=GOOD, rubric=RUBRIC)
        second = judge.judge(prompt="p", response=GOOD, rubric=RUBRIC)

        self.assertEqual(inner.judge_calls, 1)
        self.assertEqual(first.score, second.score)
        self.assertEqual(judge.cache_stats().hits, 1)

    def test_the_rubric_is_part_of_the_key(self):
        # rubric_sensitivity() varies exactly the rubric. Keying without it
        # would serve one paraphrase's score for another and report every
        # judge as rubric-insensitive.
        inner = CountingJudge()
        judge = cached(inner)

        judge.judge(prompt="p", response=GOOD, rubric="rubric one")
        judge.judge(prompt="p", response=GOOD, rubric="rubric two")

        self.assertEqual(inner.judge_calls, 2)

    def test_the_prompt_is_part_of_the_key(self):
        inner = CountingJudge()
        judge = cached(inner)

        judge.judge(prompt="p1", response=GOOD, rubric=RUBRIC)
        judge.judge(prompt="p2", response=GOOD, rubric=RUBRIC)

        self.assertEqual(inner.judge_calls, 2)

    def test_both_orderings_are_cached_separately(self):
        # Telling (a, b) from (b, a) is the whole position-bias audit.
        inner = CountingJudge()
        judge = cached(inner)

        judge.compare(prompt="p", a=GOOD, b=WEAK, rubric=RUBRIC)
        judge.compare(prompt="p", a=WEAK, b=GOOD, rubric=RUBRIC)

        self.assertEqual(inner.compare_calls, 2)

    def test_clear_drops_scores_and_verdicts(self):
        inner = CountingJudge()
        judge = cached(inner)
        judge.judge(prompt="p", response=GOOD, rubric=RUBRIC)
        judge.compare(prompt="p", a=GOOD, b=WEAK, rubric=RUBRIC)

        judge.clear()
        judge.judge(prompt="p", response=GOOD, rubric=RUBRIC)
        judge.compare(prompt="p", a=GOOD, b=WEAK, rubric=RUBRIC)

        self.assertEqual(inner.judge_calls, 2)
        self.assertEqual(inner.compare_calls, 2)

    def test_len_counts_cached_scores(self):
        judge = cached(CountingJudge())
        judge.judge(prompt="p", response=GOOD, rubric=RUBRIC)

        self.assertEqual(len(judge), 1)

    def test_a_score_only_judge_does_not_gain_compare(self):
        # audit_suite() looks for compare() to decide whether to run the
        # position audit. A wrapper that always had one would make the suite
        # report a position result it never measured.
        class ScoreOnly:
            name = "score-only"

            def judge(self, *, prompt, response, rubric):
                return Judgment(score=0.5)

        self.assertNotIsInstance(cached(ScoreOnly()), PairwiseJudge)
        self.assertIsInstance(cached(MockJudge()), PairwiseJudge)
        self.assertIsInstance(cached(MockJudge()), CachedPairwiseJudge)

    def test_concurrent_lookups_stay_correct(self):
        inner = CountingJudge()
        judge = cached(inner)
        scores: list[float] = []
        lock = threading.Lock()

        def ask() -> None:
            score = judge.judge(prompt="p", response=GOOD, rubric=RUBRIC).score
            with lock:
                scores.append(score)

        threads = [threading.Thread(target=ask) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        # Racing threads may both miss and both call, which is deliberate —
        # the judge call happens outside the lock so a slow API cannot
        # serialize a parallel audit. What must hold is that no thread sees a
        # half-written cache, and that it converges on one stored answer.
        self.assertEqual(len(scores), 8)
        self.assertLessEqual(inner.judge_calls, 8)
        self.assertEqual(
            judge.judge(prompt="p", response=GOOD, rubric=RUBRIC).score,
            judge.judge(prompt="p", response=GOOD, rubric=RUBRIC).score,
        )


class ConsistencyBypassTest(unittest.TestCase):
    """The bug this module is built around: a cache hides a wavering judge."""

    def test_self_consistency_sees_through_the_cache(self):
        report = self_consistency(
            cached(MockJudge(instability=0.9)),
            prompt="p",
            response=GOOD,
            rubric=RUBRIC,
            runs=5,
        )

        # Served from the cache this would be exactly 0.0 — a flaky judge
        # reported as flawless.
        self.assertGreater(report.spread, 0.0)

    def test_verdict_consistency_sees_through_the_cache(self):
        report = verdict_consistency(
            cached(MockJudge(instability=0.9, tie_margin=0.05)),
            prompt="p",
            a=GOOD,
            b=WEAK,
            rubric=RUBRIC,
            runs=8,
        )

        # A cached verdict never changes, so stability would read 1.0.
        self.assertLess(report.stability, 1.0)

    def test_every_wrapper_order_bypasses_the_cache(self):
        # Regression: metered(cached(j)) handed the audit the metered
        # wrapper, which has no `uncached` of its own, so the calls went
        # through the cache anyway and the spread came back 0.0.
        builders = {
            "cached": lambda j: cached(j),
            "metered(cached)": lambda j: metered(cached(j)),
            "cached(metered)": lambda j: cached(metered(j)),
            "metered(cached(metered))": lambda j: metered(cached(metered(j))),
        }
        for label, build in builders.items():
            with self.subTest(order=label):
                report = self_consistency(
                    build(MockJudge(instability=0.9)),
                    prompt="p",
                    response=GOOD,
                    rubric=RUBRIC,
                    runs=5,
                )
                self.assertGreater(report.spread, 0.0)

    def test_bypassed_calls_still_count_toward_usage(self):
        # They are real API calls. A cost estimate that left them out would
        # under-report the run.
        judge = metered(cached(MockJudge(instability=0.9)))
        self_consistency(judge, prompt="p", response=GOOD, rubric=RUBRIC, runs=5)

        self.assertEqual(judge.usage().calls, 5)

    def test_an_uncached_judge_is_passed_through_untouched(self):
        from juryrig.audits import _fresh

        judge = MockJudge()
        self.assertIs(_fresh(judge), judge)

        wrapped = metered(judge)
        self.assertIs(_fresh(wrapped), wrapped)


class AuditsUnderCacheTest(unittest.TestCase):
    def test_position_bias_is_unaffected(self):
        cases = [(f"p{i}", GOOD, WEAK) for i in range(5)]
        plain = position_bias(MockJudge(position_bias=0.3), cases, RUBRIC)
        through_cache = position_bias(
            cached(MockJudge(position_bias=0.3)), cases, RUBRIC
        )

        self.assertEqual(plain.first_slot_wins, through_cache.first_slot_wins)
        self.assertEqual(plain.flips, through_cache.flips)

    def test_rubric_sensitivity_is_unaffected(self):
        # The rubric is in the cache key, so each wording is scored for real.
        rubrics = [RUBRIC, "Mention photosynthesis, chlorophyll and sunlight"]
        cases = [("p", GOOD)]
        plain = rubric_sensitivity(MockJudge(), cases, rubrics)
        through_cache = rubric_sensitivity(cached(MockJudge()), cases, rubrics)

        self.assertEqual(plain.mean_spread, through_cache.mean_spread)

    def test_the_suite_reaches_the_same_verdict_and_saves_calls(self):
        cases = [("p", GOOD, WEAK)]
        inner = MockJudge()
        cache = cached(inner)

        first = audit_suite(cache, cases, RUBRIC)
        saved_after_first = cache.cache_stats().calls_saved
        second = audit_suite(cache, cases, RUBRIC)

        self.assertEqual(first.flagged, second.flagged)
        self.assertEqual(first.verbosity.mean_delta, second.verbosity.mean_delta)
        # The second run answers more from memory than the first did.
        self.assertGreater(cache.cache_stats().calls_saved, saved_after_first)


if __name__ == "__main__":
    unittest.main()

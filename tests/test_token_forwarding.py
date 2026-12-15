"""Every wrapper passes token counts through — and only when it should."""
from __future__ import annotations

import unittest

from juryrig import Judgment, MockJudge, PairwiseJudge, cached, metered
from juryrig.aio import from_async
from juryrig.cli import _NamedJudge
from juryrig.metering import TokenCounting, TokenTally, with_token_forwarding
from juryrig.ratelimit import RateLimiter, rate_limited

RUBRIC = "r"


class Counting:
    name = "counting"

    def __init__(self) -> None:
        self.tally = TokenTally()

    def token_usage(self):
        return self.tally.usage()

    def judge(self, *, prompt, response, rubric):
        self.tally.add(5, 2)
        return Judgment(score=0.5)


class CountingPairwise(Counting):
    def compare(self, *, prompt, a, b, rubric):
        self.tally.add(9, 1)
        return "A"


class AsyncCounting:
    name = "async-counting"

    def __init__(self) -> None:
        self.tally = TokenTally()

    def token_usage(self):
        return self.tally.usage()

    async def ajudge(self, *, prompt, response, rubric):
        self.tally.add(5, 2)
        return Judgment(score=0.5)


def wrappers():
    """Every token-preserving wrapper juryrig ships, applied to `judge`."""
    return {
        "cached": cached,
        "rate_limited": lambda j: rate_limited(j, RateLimiter(600_000)),
    }


class ForwardingTest(unittest.TestCase):
    def test_metered_outside_each_wrapper_counts_tokens(self):
        # Regression: metered(cached(judge)) — the order the README
        # recommends — reported tokens as unknown.
        for name, wrap in wrappers().items():
            with self.subTest(wrapper=name):
                judge = metered(wrap(Counting()))
                judge.judge(prompt="p", response="r", rubric=RUBRIC)
                self.assertEqual(judge.usage().tokens.total_tokens, 7)

    def test_wrappers_compose(self):
        judge = metered(cached(rate_limited(Counting(), RateLimiter(600_000))))
        judge.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertEqual(judge.usage().tokens.total_tokens, 7)

    def test_a_cache_hit_adds_no_tokens(self):
        judge = metered(cached(Counting()))
        for _ in range(3):
            judge.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertEqual(judge.usage().calls, 3)
        self.assertEqual(judge.usage().tokens.total_tokens, 7)

    def test_compare_tokens_pass_through_too(self):
        judge = metered(cached(CountingPairwise()))
        judge.compare(prompt="p", a="x", b="y", rubric=RUBRIC)

        self.assertIsInstance(judge, PairwiseJudge)
        self.assertEqual(judge.usage().tokens.total_tokens, 10)

    def test_a_judge_without_tokens_never_grows_token_usage(self):
        for name, wrap in wrappers().items():
            with self.subTest(wrapper=name):
                self.assertNotIsInstance(wrap(MockJudge()), TokenCounting)
                self.assertIsNone(metered(wrap(MockJudge())).usage().tokens)

    def test_async_adapter_still_forwards(self):
        with from_async(AsyncCounting()) as adapter:
            judge = metered(adapter)
            judge.judge(prompt="p", response="r", rubric=RUBRIC)
            self.assertEqual(judge.usage().tokens.total_tokens, 7)

    def test_named_panel_members_do_not_forward(self):
        # They share one judge and one counter; forwarding would have every
        # member report the whole panel's tokens.
        shared = Counting()
        panel = [metered(_NamedJudge(n, shared)) for n in ("a", "b")]
        for member in panel:
            member.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertTrue(all(m.usage().tokens is None for m in panel))


class HelperTest(unittest.TestCase):
    def test_returns_the_class_unchanged_for_a_non_counting_judge(self):
        class Base:
            pass

        self.assertIs(with_token_forwarding(Base, MockJudge()), Base)

    def test_reuses_one_subclass_per_base(self):
        class Base:
            pass

        first = with_token_forwarding(Base, Counting())
        self.assertIs(first, with_token_forwarding(Base, Counting()))
        self.assertTrue(issubclass(first, Base))


if __name__ == "__main__":
    unittest.main()

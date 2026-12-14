"""Retries take rate-limiter slots too, not just the first attempt."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import juryrig.providers as providers
from juryrig.cli import _limit, _wrap, build_parser
from juryrig.http_judge import HttpJudge
from juryrig.metering import innermost, metered
from juryrig.providers import AnthropicJudge, OpenAIJudge, RetryPolicy, _http_json
from juryrig.ratelimit import RateLimiter, rate_limited


def http_error(code):
    return urllib.error.HTTPError(
        url="https://api.example/v1", code=code, msg="err", hdrs=None,
        fp=io.BytesIO(b'{"error":"boom"}'),
    )


class FakeTransport:
    """Stands in for urlopen, replaying a scripted sequence of outcomes."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self, request, timeout=None):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class OkResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode()

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


NO_WAIT = RetryPolicy(attempts=3, backoff=0.0)


class CountingLimiter:
    def __init__(self):
        self.acquired = 0

    def acquire(self):
        self.acquired += 1
        return 0.0


def chat(score: float = 0.7) -> OkResponse:
    content = json.dumps({"score": score, "reason": "ok"})
    return OkResponse({"choices": [{"message": {"content": content}}]})


class HttpJsonTest(unittest.TestCase):
    def call(self, transport, limiter):
        with mock.patch.object(providers, "_urlopen", transport):
            return _http_json(
                "https://api.example/v1", {}, {},
                retry=NO_WAIT, sleep=lambda s: None, limiter=limiter,
            )

    def test_each_retry_takes_a_slot(self):
        limiter = CountingLimiter()
        transport = FakeTransport(http_error(429), http_error(503), OkResponse({}))
        self.call(transport, limiter)
        self.assertEqual(transport.calls, 3)
        # Attempts 2 and 3; the first attempt's slot is the wrapper's.
        self.assertEqual(limiter.acquired, 2)

    def test_a_first_try_success_takes_none(self):
        limiter = CountingLimiter()
        self.call(FakeTransport(OkResponse({})), limiter)
        self.assertEqual(limiter.acquired, 0)

    def test_without_a_limiter_retries_as_before(self):
        transport = FakeTransport(http_error(429), OkResponse({"ok": 1}))
        self.assertEqual(self.call(transport, None), {"ok": 1})

    def test_a_permanent_error_takes_no_retry_slot(self):
        limiter = CountingLimiter()
        with self.assertRaises(RuntimeError):
            self.call(FakeTransport(http_error(401)), limiter)
        self.assertEqual(limiter.acquired, 0)


class JudgeTest(unittest.TestCase):
    def test_every_request_takes_exactly_one_slot(self):
        # Wrapper slot for the call, provider slots for the two retries:
        # three HTTP requests, three slots.
        limiter = CountingLimiter()
        judge = HttpJudge(
            "http://localhost:1/v1/chat/completions", "m",
            retry=NO_WAIT, retry_limiter=limiter,
        )
        wrapped = rate_limited(metered(judge), limiter)
        transport = FakeTransport(http_error(429), http_error(429), chat())
        with mock.patch.object(providers, "_urlopen", transport):
            wrapped.judge(prompt="p", response="r", rubric="x")
        self.assertEqual(transport.calls, 3)
        self.assertEqual(limiter.acquired, 3)

    def test_providers_accept_and_default_it(self):
        for cls in (AnthropicJudge, OpenAIJudge):
            with self.subTest(judge=cls.__name__):
                self.assertIsNone(cls().retry_limiter)
                limiter = CountingLimiter()
                self.assertIs(cls(retry_limiter=limiter).retry_limiter, limiter)

    def test_openai_judge_passes_it_through(self):
        limiter = CountingLimiter()
        judge = OpenAIJudge(retry=NO_WAIT, retry_limiter=limiter)
        transport = FakeTransport(http_error(500), chat())
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "k"}), \
                mock.patch.object(providers, "_urlopen", transport):
            judge.judge(prompt="p", response="r", rubric="x")
        self.assertEqual(limiter.acquired, 1)


class CliWiringTest(unittest.TestCase):
    def args(self, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            return build_parser().parse_args([str(path), *extra])

    def test_rate_hands_the_provider_the_shared_limiter(self):
        args = self.args("--rate", "60")
        provider = OpenAIJudge()
        wrapped = _wrap(provider, args)
        self.assertIsInstance(provider.retry_limiter, RateLimiter)
        self.assertIs(provider.retry_limiter, wrapped.limiter)
        self.assertIs(innermost(wrapped), provider)

    def test_no_rate_leaves_it_unset(self):
        provider = OpenAIJudge()
        _wrap(provider, self.args())
        self.assertIsNone(provider.retry_limiter)

    def test_a_judge_without_retries_is_left_alone(self):
        from juryrig import MockJudge

        judge = MockJudge()
        _limit(metered(judge), self.args("--rate", "60"))
        self.assertFalse(hasattr(judge, "retry_limiter"))

    def test_a_limiter_already_given_is_kept(self):
        mine = CountingLimiter()
        provider = OpenAIJudge(retry_limiter=mine)
        _wrap(provider, self.args("--rate", "60"))
        self.assertIs(provider.retry_limiter, mine)


class InnermostTest(unittest.TestCase):
    def test_walks_every_wrapper(self):
        from juryrig import MockJudge, cached

        judge = MockJudge()
        stacked = cached(rate_limited(metered(judge), RateLimiter(600)))
        self.assertIs(innermost(stacked), judge)

    def test_an_unwrapped_judge_is_its_own(self):
        from juryrig import MockJudge

        judge = MockJudge()
        self.assertIs(innermost(judge), judge)


if __name__ == "__main__":
    unittest.main()

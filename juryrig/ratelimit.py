"""Stay under an API's rate limit instead of retrying after hitting it.

With `max_workers=16` against a key allowed 60 requests a minute, an audit
spends its first seconds collecting 429s. `RetryPolicy` recovers from
those, but it is the wrong tool: every rejected request is wasted, the
backoff stalls every worker at once, and a provider may slow or block a
key that keeps going over.

    from juryrig import audit_suite, metered
    from juryrig.ratelimit import RateLimiter, rate_limited

    limit = RateLimiter(per_minute=60)        # one per API key
    judge = rate_limited(metered(my_judge), limit)
    report = audit_suite(judge, cases, rubric, max_workers=8)

Calls are spaced evenly: one may *start* every 60/per_minute seconds,
across every thread and every judge sharing the limiter. Calls already in
flight are not waited on, so parallelism still overlaps a slow API's
latency. Spacing is stricter than a provider's per-minute window, which
would allow a burst at the start of each minute — staying strictly under
is the point.

Wrap *outside* `metered()`: then the wait for a slot is not counted as
time inside the judge, and `juryrig estimate`'s per-call rates stay the
API's own.
"""
from __future__ import annotations

import math
import threading
import time

from .judge import Judge, Judgment, PairwiseJudge, Verdict


class RateLimiter:
    """Hands out evenly spaced start times. Share one per API key."""

    def __init__(self, per_minute: float, *, clock=time.monotonic, sleep=time.sleep):
        if isinstance(per_minute, bool) or not isinstance(per_minute, (int, float)):
            raise ValueError("per_minute must be a number.")
        if not math.isfinite(per_minute) or per_minute <= 0:
            raise ValueError("per_minute must be a positive, finite number.")
        self.per_minute = per_minute
        self.interval = 60.0 / per_minute
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = None  # start time of the next free slot
        self.waited = 0.0  # total seconds callers spent waiting for slots

    def acquire(self) -> float:
        """Block until this caller's slot; return how long it waited.

        The slot is reserved under the lock and the waiting happens outside
        it, so threads queue for successive slots instead of serializing on
        the lock for the whole wait.
        """
        with self._lock:
            now = self._clock()
            slot = now if self._next is None else max(now, self._next)
            self._next = slot + self.interval
            wait = slot - now
            self.waited += wait
        if wait > 0:
            self._sleep(wait)
        return wait


class RateLimitedJudge:
    """A judge whose calls each wait for a slot from a shared `RateLimiter`."""

    def __init__(self, judge: Judge, limiter: RateLimiter) -> None:
        self._judge = judge
        self.limiter = limiter
        self.name = getattr(judge, "name", judge.__class__.__name__)

    @property
    def inner(self) -> Judge:
        return self._judge

    @property
    def uncached(self):
        """This judge with any cache beneath it removed, still rate-limited.

        The consistency audits reach for `uncached` to get fresh calls.
        Forwarding the inner judge's would hand them a judge outside the
        limiter, and their calls — the ones made fresh precisely because
        they cost real requests — would ignore the rate limit.
        """
        beneath = getattr(self._judge, "uncached", None)
        if beneath is None or beneath is self._judge:
            return self
        return rate_limited(beneath, self.limiter)

    def __getattr__(self, name: str):
        # Everything not defined here — usage(), token_usage(), cache_stats()
        # — reads straight through, so wrapping keeps metering and token
        # accounting working. Calls that cost a request are defined
        # explicitly above and below, so none can slip past the limiter.
        if name.startswith("__") or name in ("judge", "compare", "_judge"):
            raise AttributeError(name)
        return getattr(self._judge, name)

    def judge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        self.limiter.acquire()
        return self._judge.judge(prompt=prompt, response=response, rubric=rubric)


class RateLimitedPairwiseJudge(RateLimitedJudge):
    def compare(self, *, prompt: str, a: str, b: str, rubric: str) -> Verdict:
        self.limiter.acquire()
        return self._judge.compare(prompt=prompt, a=a, b=b, rubric=rubric)


class _TokenForwarding:
    """An explicit `token_usage()`, for wrapping a judge that counts tokens.

    `__getattr__` forwarding is not enough here. From Python 3.12,
    `isinstance()` against a runtime-checkable protocol looks attributes up
    with `inspect.getattr_static`, which deliberately skips `__getattr__` —
    so a forwarded `token_usage` is invisible to `TokenCounting`, and
    `metered()` around this wrapper would report tokens as unknown.
    """

    def token_usage(self):  # type: ignore[no-untyped-def]
        return self._judge.token_usage()  # type: ignore[attr-defined]


def rate_limited(judge: Judge, limiter: RateLimiter) -> RateLimitedJudge:
    """Wrap `judge` so every call waits for a slot from `limiter`.

    Grows `compare()` only when the judge has one: `audit_suite()` decides
    whether to run the position audit by looking for it, so a wrapper that
    always had one would report a position result never measured. Grows an
    explicit `token_usage()` only when the judge has one, for the same
    reason and because protocol checks cannot see forwarded attributes.
    """
    base: type[RateLimitedJudge] = (
        RateLimitedPairwiseJudge
        if isinstance(judge, PairwiseJudge)
        else RateLimitedJudge
    )
    if callable(getattr(judge, "token_usage", None)):
        base = _COUNTING[base]
    return base(judge, limiter)


_COUNTING: dict[type, type] = {
    cls: type(f"TokenCounting{cls.__name__}", (_TokenForwarding, cls), {})
    for cls in (RateLimitedJudge, RateLimitedPairwiseJudge)
}

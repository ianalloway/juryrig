"""Count what an audit costs: calls and wall-clock time.

Wrap a judge before auditing it, then read the usage afterwards:

    from juryrig import audit_suite, metered

    judge = metered(my_judge)
    report = audit_suite(judge, cases, rubric)
    print(judge.usage().summary())

Nothing here talks to a billing API. It counts calls, measures elapsed
time, and passes along the token counts a judge reports, which is what you
need to estimate the cost of a run on a paid provider before pointing it at
a large case set.

Token counts come from the judge, never from a guess here. A judge that
exposes `token_usage()` (the provider judges do, from the `usage` block the
API returns) gets counted; any other judge reports `tokens=None`, which
means "unknown", not zero. Estimating tokens from string length would be a
number with no provenance, and a cost estimate you can't trust is worse
than none.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .judge import Judge, Judgment, PairwiseJudge, Verdict


@dataclass(frozen=True)
class TokenUsage:
    """Tokens a provider billed for, as the provider counted them."""

    prompt_tokens: int = 0
    completion_tokens: int = 0

    def __post_init__(self) -> None:
        for field in ("prompt_tokens", "completion_tokens"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"TokenUsage.{field} must be an int.")
            if value < 0:
                raise ValueError(f"TokenUsage.{field} must be non-negative.")

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
        )

    def __sub__(self, other: TokenUsage) -> TokenUsage:
        # Used to subtract a baseline taken when the judge was wrapped, so the
        # wrapper reports what this audit spent rather than the judge's whole
        # life. Clamped at zero: a judge whose counter was reset underneath us
        # should read as "nothing measured", not as a negative bill.
        return TokenUsage(
            prompt_tokens=max(0, self.prompt_tokens - other.prompt_tokens),
            completion_tokens=max(
                0, self.completion_tokens - other.completion_tokens
            ),
        )

    def summary(self) -> str:
        return (
            f"tokens={self.total_tokens} "
            f"(prompt={self.prompt_tokens} completion={self.completion_tokens})"
        )


@runtime_checkable
class TokenCounting(Protocol):
    """A judge that knows how many tokens it has spent so far.

    Cumulative over the judge's life, not per call. Aggregating is all the
    usage report needs, and a cumulative counter is the one shape that stays
    correct when an audit runs calls in parallel: per-call attribution would
    have to guess which concurrent call a given count belonged to.
    """

    def token_usage(self) -> TokenUsage:
        ...


class ForwardsTokenUsage:
    """Mixin: an explicit `token_usage()` that reads the wrapped `_judge`'s.

    Wrappers must define it explicitly rather than forward it through
    `__getattr__`: from Python 3.12, `isinstance()` against a
    runtime-checkable protocol looks attributes up with
    `inspect.getattr_static`, which skips `__getattr__`, so a forwarded
    method is invisible to `TokenCounting` and `metered()` reports tokens
    as unknown. Only mix it in when the wrapped judge counts tokens — see
    `with_token_forwarding()` — so a wrapper never claims a capability its
    judge lacks.
    """

    def token_usage(self) -> TokenUsage:
        return self._judge.token_usage()  # type: ignore[attr-defined]


_FORWARDING: dict[type, type] = {}


def innermost(judge: object) -> object:
    """The judge that actually answers, beneath every wrapper's `inner`.

    Read with `object.__getattribute__` so a wrapper's `__getattr__`
    forwarding cannot answer for it, and bounded so a wrapper that names
    itself, or a cycle, cannot loop forever.
    """
    seen: set[int] = set()
    current = judge
    while id(current) not in seen and len(seen) < 32:
        seen.add(id(current))
        try:
            beneath = object.__getattribute__(current, "inner")
        except AttributeError:
            break
        if beneath is None or beneath is current:
            break
        current = beneath
    return current


def with_token_forwarding(cls: type, judge: object) -> type:
    """`cls`, plus `token_usage()` if and only if `judge` has one."""
    if not callable(getattr(judge, "token_usage", None)):
        return cls
    if cls not in _FORWARDING:
        _FORWARDING[cls] = type(f"TokenCounting{cls.__name__}",
                                (ForwardsTokenUsage, cls), {})
    return _FORWARDING[cls]


class TokenTally:
    """Lock-guarded cumulative token counter, for judges to embed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._usage = TokenUsage()

    def add(self, prompt_tokens: int, completion_tokens: int) -> None:
        with self._lock:
            self._usage = self._usage + TokenUsage(
                prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
            )

    def usage(self) -> TokenUsage:
        with self._lock:
            return self._usage


@dataclass(frozen=True)
class UsageReport:
    """How many calls an audit made, and how long they took."""

    judge_calls: int
    compare_calls: int
    seconds: float
    tokens: TokenUsage | None = None
    """Tokens spent, or None when the judge does not report them.

    None and TokenUsage() are different answers: the first means nobody
    counted, the second means the judge counted and the total was zero.
    """

    @property
    def calls(self) -> int:
        return self.judge_calls + self.compare_calls

    @property
    def seconds_per_call(self) -> float:
        return self.seconds / self.calls if self.calls else 0.0

    def projected_seconds(self, calls: int) -> float:
        """Rough wall-clock estimate for `calls`, at the rate observed so far.

        Serial and only as good as the sample: a handful of fast calls will
        under-predict a long run against a rate-limited API.
        """
        if calls < 0:
            raise ValueError("calls must be non-negative.")
        return self.seconds_per_call * calls

    @property
    def tokens_per_call(self) -> float:
        """Mean total tokens per call, or 0.0 when tokens are unknown."""
        if self.tokens is None or not self.calls:
            return 0.0
        return self.tokens.total_tokens / self.calls

    def projected_tokens(self, calls: int) -> float | None:
        """Rough token estimate for `calls`, or None when tokens are unknown.

        As with `projected_seconds`, only as good as the sample: short cases
        will under-predict a run over long ones.
        """
        if calls < 0:
            raise ValueError("calls must be non-negative.")
        if self.tokens is None:
            return None
        return self.tokens_per_call * calls

    def summary(self) -> str:
        tokens = "tokens=unknown" if self.tokens is None else self.tokens.summary()
        return (
            f"calls={self.calls} (judge={self.judge_calls} "
            f"compare={self.compare_calls})  "
            f"seconds={self.seconds:.3f}  "
            f"per_call={self.seconds_per_call:.4f}  "
            f"{tokens}"
        )


class _Counter:
    """Shared tally. Audits can run in parallel, so the counters need a lock."""

    def __init__(self, clock, tokens: TokenCounting | None = None) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.judge_calls = 0
        self.compare_calls = 0
        self.seconds = 0.0
        self._tokens = tokens
        # The judge may have been used before it was wrapped. Subtracting this
        # baseline keeps the report about this audit rather than the judge's
        # whole history.
        self._baseline = tokens.token_usage() if tokens is not None else None

    def record(self, kind: str, elapsed: float) -> None:
        with self._lock:
            if kind == "judge":
                self.judge_calls += 1
            else:
                self.compare_calls += 1
            # Summed per call, so under parallelism this is total work done,
            # not elapsed wall time for the run as a whole.
            self.seconds += elapsed

    def tokens(self) -> TokenUsage | None:
        if self._tokens is None or self._baseline is None:
            return None
        return self._tokens.token_usage() - self._baseline

    def report(self) -> UsageReport:
        # Read tokens outside the lock: the judge's own counter has its own,
        # and taking ours first would nest two locks in one fixed order here
        # while a concurrent judge call takes them in the other.
        tokens = self.tokens()
        with self._lock:
            return UsageReport(
                judge_calls=self.judge_calls,
                compare_calls=self.compare_calls,
                seconds=self.seconds,
                tokens=tokens,
            )


class MeteredJudge:
    """A judge that counts its own `judge()` calls."""

    def __init__(self, judge: Judge, clock=time.monotonic) -> None:
        self._judge = judge
        self._clock = clock
        self._counter = _Counter(
            clock, judge if isinstance(judge, TokenCounting) else None
        )
        self.name = getattr(judge, "name", judge.__class__.__name__)

    @property
    def inner(self) -> Judge:
        return self._judge

    @property
    def uncached(self) -> "MeteredJudge":
        """This judge with any cache beneath it removed, still metered.

        The consistency audits look for `uncached` to get fresh calls (see
        `audits._fresh`). Without this forwarding, `metered(cached(j))` would
        hand them the metered wrapper, whose calls still go through the
        cache — and a cached score never varies, so the audit would report a
        wavering judge as perfectly stable.

        The twin shares this wrapper's counter, so the calls the bypass
        forces still appear in the usage report. They are real calls against
        a real API and the cost estimate must include them.
        """
        beneath = getattr(self._judge, "uncached", None)
        if beneath is None or beneath is self._judge:
            return self
        twin = metered(beneath, self._clock)
        twin._counter = self._counter
        twin.name = self.name
        return twin

    def usage(self) -> UsageReport:
        return self._counter.report()

    def judge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        started = self._clock()
        try:
            return self._judge.judge(prompt=prompt, response=response, rubric=rubric)
        finally:
            # Charged even when the call raises: a failed request still costs
            # time, and on a paid API it may still have been billed.
            self._counter.record("judge", self._clock() - started)


class MeteredPairwiseJudge(MeteredJudge):
    """A metered judge that also counts `compare()` calls."""

    def compare(self, *, prompt: str, a: str, b: str, rubric: str) -> Verdict:
        started = self._clock()
        try:
            return self._judge.compare(prompt=prompt, a=a, b=b, rubric=rubric)
        finally:
            self._counter.record("compare", self._clock() - started)


def metered(judge: Judge, clock=time.monotonic) -> MeteredJudge:
    """Wrap `judge` so it counts its calls, preserving what it can do.

    The wrapper only grows a `compare()` when the judge it wraps has one.
    That matters: `audit_suite()` decides whether to run the position audit
    by checking for `compare()`, so a wrapper that always had one would make
    a score-only judge look pairwise and quietly undo the skipped-audit
    reporting.
    """
    if isinstance(judge, PairwiseJudge):
        return MeteredPairwiseJudge(judge, clock)
    return MeteredJudge(judge, clock)

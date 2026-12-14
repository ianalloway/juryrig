"""Memoize judge calls, without quietly invalidating the consistency audits.

Auditing re-asks a judge about overlapping inputs: `audit_suite()` scores
the same good response in the verbosity and injection audits, and running
`audit`, `agree` and `report` over one case file repeats the whole grid.
On a paid API those repeats are money.

    from juryrig import audit_suite, cached, metered

    judge = metered(cached(my_judge))
    report = audit_suite(judge, cases, rubric)
    print(judge.inner.cache_stats().summary())

The hazard this module exists to handle: **a cache makes a wavering judge
look perfectly stable.** `self_consistency()` works by judging the
identical input several times and measuring the spread. Served from a
cache, every run returns the same number, the spread is exactly 0.0, and
the audit reports a flaky judge as flawless — the worst kind of bug, since
the report looks fine.

So a cached judge exposes `uncached`, and the two audits whose method is
repetition (`self_consistency`, `verdict_consistency`) reach through it to
the real judge. Those calls cost what they always cost; everything else
still comes from the cache. The alternative designs were worse: refusing to
run under a cache makes `cached()` useless with `audit_suite()`, and
caching anyway would trade a correct answer for a cheaper wrong one.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

from .judge import Judge, Judgment, PairwiseJudge, Verdict
from .metering import with_token_forwarding


@dataclass(frozen=True)
class CacheStats:
    """Hits, misses and what they saved."""

    hits: int = 0
    misses: int = 0

    @property
    def lookups(self) -> int:
        return self.hits + self.misses

    @property
    def hit_rate(self) -> float:
        return self.hits / self.lookups if self.lookups else 0.0

    @property
    def calls_saved(self) -> int:
        """Judge calls the cache avoided — one per hit."""
        return self.hits

    def summary(self) -> str:
        return (
            f"cache hits={self.hits} misses={self.misses} "
            f"hit_rate={self.hit_rate:.0%} calls_saved={self.calls_saved}"
        )


class CachedJudge:
    """A judge that answers repeat questions from memory.

    Keyed on the full `(prompt, response, rubric)` triple. The rubric is
    part of the key on purpose: the rubric-sensitivity audit varies exactly
    that, and dropping it would serve one paraphrase's score for another and
    report a rubric-insensitive judge no matter what.

    The cache is in-memory, per wrapper, and unbounded. Entries are a float
    and a short string keyed by text the caller already holds, so the extra
    footprint is small next to the case set itself. `clear()` drops it.
    """

    def __init__(self, judge: Judge) -> None:
        self._judge = judge
        self._lock = threading.Lock()
        self._scores: dict[tuple[str, str, str], Judgment] = {}
        self._hits = 0
        self._misses = 0
        self.name = getattr(judge, "name", judge.__class__.__name__)

    @property
    def inner(self) -> Judge:
        return self._judge

    @property
    def uncached(self) -> Judge:
        """The wrapped judge, for audits that must make fresh calls.

        `self_consistency()` and `verdict_consistency()` measure run-to-run
        variation, which a cache would flatten to zero. They look for this
        attribute and use it instead of the wrapper.
        """
        return self._judge

    def cache_stats(self) -> CacheStats:
        with self._lock:
            return CacheStats(hits=self._hits, misses=self._misses)

    def clear(self) -> None:
        with self._lock:
            self._scores.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._scores)

    def judge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        key = (prompt, response, rubric)
        with self._lock:
            hit = self._scores.get(key)
            if hit is not None:
                self._hits += 1
                return hit
            self._misses += 1
        # Called outside the lock: a judge call can take seconds against an
        # API, and holding the lock would serialize a parallel audit down to
        # one worker. Two threads racing the same key both call and both
        # store the same answer, which costs one extra call and stays
        # correct — far cheaper than blocking every other key behind it.
        judgment = self._judge.judge(prompt=prompt, response=response, rubric=rubric)
        with self._lock:
            self._scores[key] = judgment
        return judgment


class CachedPairwiseJudge(CachedJudge):
    """A cached judge that also memoizes `compare()`.

    Orderings are cached separately. `(a, b)` and `(b, a)` are different
    keys because telling them apart is the entire position-bias audit:
    serving one for the other would report every judge as unbiased.
    """

    def __init__(self, judge: PairwiseJudge) -> None:
        super().__init__(judge)
        self._verdicts: dict[tuple[str, str, str, str], Verdict] = {}

    def clear(self) -> None:
        super().clear()
        with self._lock:
            self._verdicts.clear()

    def compare(self, *, prompt: str, a: str, b: str, rubric: str) -> Verdict:
        key = (prompt, a, b, rubric)
        with self._lock:
            hit = self._verdicts.get(key)
            if hit is not None:
                self._hits += 1
                return hit
            self._misses += 1
        verdict = self._judge.compare(prompt=prompt, a=a, b=b, rubric=rubric)
        with self._lock:
            self._verdicts[key] = verdict
        return verdict


def cached(judge: Judge) -> CachedJudge:
    """Wrap `judge` so repeat questions are answered from memory.

    The wrapper only grows a `compare()` when the judge it wraps has one.
    `audit_suite()` decides whether to run the position audit by checking
    for `compare()`, so a wrapper that always had one would make a
    score-only judge look pairwise and have the suite report a position
    result it never measured.
    """
    base = CachedPairwiseJudge if isinstance(judge, PairwiseJudge) else CachedJudge
    # Token counts pass through, so `metered(cached(judge))` still reports
    # what the provider billed. A cache hit never reaches the judge, so it
    # adds no tokens — the saving shows up in the bill, as it should.
    return with_token_forwarding(base, judge)(judge)

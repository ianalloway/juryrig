"""How much a proportion from a small sample is actually worth.

A position-bias audit over one case makes two comparisons. If the judge
picks the first slot both times, the measured skew is 1.0 — maximal bias —
and a judge that is in fact perfectly fair produces exactly that result one
run in four. The point estimate alone cannot tell the two apart.

This module puts an interval around such a proportion so a report can say
so. It changes no verdict: `flagged` stays a point-estimate decision,
because a CI gate should fail loudly on a bad signal rather than wait for
statistical significance. What it adds is the ability to print "flagged,
but this is consistent with chance" instead of leaving a reader to assume
two coin flips proved something.

Wilson's score interval, not the textbook normal approximation: at the
small samples this library actually sees, and at proportions near 0 and 1
where bias audits land, the normal interval runs off the end of [0, 1] and
its coverage collapses. Wilson stays inside the range and keeps roughly its
nominal coverage down to a handful of trials. Stdlib `math` only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# Two-sided normal quantiles, so the usual confidence levels need no erf
# inverse. Keyed by confidence level.
_Z = {
    0.80: 1.2815515655446004,
    0.90: 1.6448536269514722,
    0.95: 1.959963984540054,
    0.99: 2.5758293035489004,
}

DEFAULT_CONFIDENCE = 0.95


@dataclass(frozen=True)
class Interval:
    """A confidence interval for a proportion, clamped to [0, 1]."""

    low: float
    high: float
    confidence: float = DEFAULT_CONFIDENCE

    def __post_init__(self) -> None:
        if not 0.0 <= self.low <= self.high <= 1.0:
            raise ValueError("Interval must satisfy 0 <= low <= high <= 1.")

    @property
    def width(self) -> float:
        return self.high - self.low

    def contains(self, value: float) -> bool:
        return self.low <= value <= self.high

    def summary(self) -> str:
        return f"[{self.low:.3f}, {self.high:.3f}] at {self.confidence:.0%}"


def wilson_interval(
    successes: int, trials: int, confidence: float = DEFAULT_CONFIDENCE
) -> Interval:
    """Wilson score interval for `successes` out of `trials`.

    With no trials the answer is the whole range: nothing was measured, so
    every proportion remains possible. That is the honest width, and it is
    what makes a zero-evidence run visibly different from a confident one.
    """
    if trials < 0:
        raise ValueError("trials must be non-negative.")
    if not 0 <= successes <= trials:
        raise ValueError("successes must be between 0 and trials.")
    if confidence not in _Z:
        raise ValueError(
            "confidence must be one of " + ", ".join(str(c) for c in sorted(_Z))
        )
    if trials == 0:
        return Interval(low=0.0, high=1.0, confidence=confidence)

    z = _Z[confidence]
    phat = successes / trials
    denominator = 1 + z**2 / trials
    centre = (phat + z**2 / (2 * trials)) / denominator
    margin = (
        z
        / denominator
        * math.sqrt(phat * (1 - phat) / trials + z**2 / (4 * trials**2))
    )
    return Interval(
        low=max(0.0, centre - margin),
        high=min(1.0, centre + margin),
        confidence=confidence,
    )


@dataclass(frozen=True)
class Evidence:
    """Whether a measured proportion is distinguishable from a null value.

    `null` is the proportion a fair judge would produce: 0.5 for a two-slot
    position audit, since a judge with no order preference wins each slot
    half the time.
    """

    successes: int
    trials: int
    null: float
    interval: Interval

    @property
    def observed(self) -> float:
        return self.successes / self.trials if self.trials else self.null

    @property
    def conclusive(self) -> bool:
        """True when the interval excludes the null, i.e. chance is ruled out.

        False does not mean the judge is fine. It means this run is too small
        to tell, which is a reason to add cases, not to ship the judge.
        """
        return not self.interval.contains(self.null)

    def summary(self) -> str:
        verdict = "excludes" if self.conclusive else "includes"
        return (
            f"{self.successes}/{self.trials} = {self.observed:.3f}, "
            f"{self.interval.summary()} {verdict} {self.null:.3f}"
        )


def proportion_evidence(
    successes: int,
    trials: int,
    null: float,
    confidence: float = DEFAULT_CONFIDENCE,
) -> Evidence:
    """Bundle a proportion with its interval and a verdict against `null`."""
    if not 0.0 <= null <= 1.0:
        raise ValueError("null must be in [0, 1].")
    return Evidence(
        successes=successes,
        trials=trials,
        null=null,
        interval=wilson_interval(successes, trials, confidence),
    )

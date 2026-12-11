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


# Two-sided Student-t critical values, df 1..30, per confidence level.
# Beyond 30 a Cornish-Fisher expansion in 1/df is accurate to ~0.001.
_T_TABLE = {
    0.80: (3.078, 1.886, 1.638, 1.533, 1.476, 1.440, 1.415, 1.397, 1.383, 1.372,
           1.363, 1.356, 1.350, 1.345, 1.341, 1.337, 1.333, 1.330, 1.328, 1.325,
           1.323, 1.321, 1.319, 1.318, 1.316, 1.315, 1.314, 1.313, 1.311, 1.310),
    0.90: (6.314, 2.920, 2.353, 2.132, 2.015, 1.943, 1.895, 1.860, 1.833, 1.812,
           1.796, 1.782, 1.771, 1.761, 1.753, 1.746, 1.740, 1.734, 1.729, 1.725,
           1.721, 1.717, 1.714, 1.711, 1.708, 1.706, 1.703, 1.701, 1.699, 1.697),
    0.95: (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
           2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
           2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042),
    0.99: (63.657, 9.925, 5.841, 4.604, 4.032, 3.707, 3.499, 3.355, 3.250, 3.169,
           3.106, 3.055, 3.012, 2.977, 2.947, 2.921, 2.898, 2.878, 2.861, 2.845,
           2.831, 2.819, 2.807, 2.797, 2.787, 2.779, 2.771, 2.763, 2.756, 2.750),
}


def t_critical(df: int, confidence: float = DEFAULT_CONFIDENCE) -> float:
    """Two-sided Student-t critical value for `df` degrees of freedom."""
    if df < 1:
        raise ValueError("df must be at least 1.")
    if confidence not in _T_TABLE:
        raise ValueError(
            "confidence must be one of " + ", ".join(str(c) for c in sorted(_T_TABLE))
        )
    if df <= 30:
        return _T_TABLE[confidence][df - 1]
    z = _Z[confidence]
    return (
        z
        + (z**3 + z) / (4 * df)
        + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * df**2)
    )


@dataclass(frozen=True)
class MeanEvidence:
    """A mean of per-case deltas, with a t-interval and a verdict against 0.

    The bias audits report a mean score lift. One case lifting by 0.3 and
    fifty cases each lifting by 0.3 print the same mean; only the second is
    evidence of anything. `interval` is None below two cases, where no
    spread can be estimated at all — that is reported, not papered over.
    """

    mean: float
    cases: int
    stdev: float
    confidence: float
    interval: tuple[float, float] | None
    null: float = 0.0

    @property
    def conclusive(self) -> bool:
        """True when the interval excludes `null` (no lift at all).

        False below two cases, and whenever the lift could plausibly be
        zero. As with position evidence this never changes `flagged`.
        """
        if self.interval is None:
            return False
        low, high = self.interval
        return not low <= self.null <= high

    def summary(self) -> str:
        if self.interval is None:
            return (
                f"mean {self.mean:+.3f} over {self.cases} case(s); "
                "too few cases for an interval"
            )
        low, high = self.interval
        verdict = "excludes" if self.conclusive else "includes"
        return (
            f"mean {self.mean:+.3f} over {self.cases} cases, "
            f"[{low:+.3f}, {high:+.3f}] at {self.confidence:.0%} {verdict} "
            f"{self.null:+.3f}"
        )


def mean_evidence(
    values, confidence: float = DEFAULT_CONFIDENCE, null: float = 0.0
) -> MeanEvidence:
    """Student-t interval for the mean of `values`.

    A t-interval rather than a bootstrap: bias audits usually run on tens
    of cases, where the bootstrap's own sampling error is large and its
    intervals are too narrow. The t-interval assumes roughly normal deltas,
    which a few outliers can strain — the per-case deltas are in the report
    for anyone who wants to look.

    All-identical deltas give a zero-width interval. That is what the data
    says, but with few cases it is overconfident; read it with `cases`.
    """
    data = [float(v) for v in values]
    if any(not math.isfinite(v) for v in data):
        raise ValueError("values must be finite.")
    if confidence not in _T_TABLE:
        raise ValueError(
            "confidence must be one of " + ", ".join(str(c) for c in sorted(_T_TABLE))
        )
    n = len(data)
    if n == 0:
        return MeanEvidence(0.0, 0, 0.0, confidence, None, null)
    mean = sum(data) / n
    if n < 2:
        return MeanEvidence(mean, n, 0.0, confidence, None, null)
    stdev = math.sqrt(sum((v - mean) ** 2 for v in data) / (n - 1))
    half = t_critical(n - 1, confidence) * stdev / math.sqrt(n)
    return MeanEvidence(mean, n, stdev, confidence, (mean - half, mean + half), null)


def welch_interval(
    before, after, confidence: float = DEFAULT_CONFIDENCE
) -> tuple[float, float] | None:
    """Interval for mean(after) - mean(before), Welch's unequal-variance t.

    Unpaired on purpose: two saved reports don't record which prompts their
    cases were, so nothing confirms the samples line up case for case, and
    pairing mismatched cases would be wrong. Welch is valid either way, just
    less sharp than a paired test when the cases do match.

    The Welch-Satterthwaite degrees of freedom are fractional; they are
    rounded down, which widens the interval slightly — the conservative
    direction. None when either side has fewer than two values.
    """
    a = [float(v) for v in before]
    b = [float(v) for v in after]
    if len(a) < 2 or len(b) < 2:
        return None
    if any(not math.isfinite(v) for v in a + b):
        raise ValueError("values must be finite.")
    mean_a, mean_b = sum(a) / len(a), sum(b) / len(b)
    var_a = sum((v - mean_a) ** 2 for v in a) / (len(a) - 1)
    var_b = sum((v - mean_b) ** 2 for v in b) / (len(b) - 1)
    term_a, term_b = var_a / len(a), var_b / len(b)
    diff = mean_b - mean_a
    se = math.sqrt(term_a + term_b)
    if se == 0.0:
        return (diff, diff)
    df = (term_a + term_b) ** 2 / (
        term_a**2 / (len(a) - 1) + term_b**2 / (len(b) - 1)
    )
    half = t_critical(max(1, math.floor(df)), confidence) * se
    return (diff - half, diff + half)

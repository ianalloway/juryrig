"""Calibration of judge scores against human labels.

A judge that says 0.9 should be right about 90% of the time. These
helpers quantify how far a judge's confidence is from reality.
"""
from __future__ import annotations

from dataclasses import dataclass


def brier_score(scores: list[float], labels: list[int]) -> float:
    """Mean squared error between scores and binary human labels (lower is better)."""
    _check(scores, labels)
    return sum((s - y) ** 2 for s, y in zip(scores, labels)) / len(scores)


BINNINGS = ("width", "mass")


@dataclass(frozen=True)
class CalibrationBin:
    lower: float
    upper: float
    count: int
    mean_score: float
    accuracy: float


def _bin(members: list[tuple[float, int]], lower: float, upper: float):
    return CalibrationBin(
        lower=lower,
        upper=upper,
        count=len(members),
        mean_score=sum(s for s, _ in members) / len(members),
        accuracy=sum(y for _, y in members) / len(members),
    )


def _mass_table(
    scores: list[float], labels: list[int], bins: int
) -> list[CalibrationBin]:
    """Equal-count bins over the sorted scores.

    Judges cluster their scores — often everything lands in 0.8-1.0 — and
    equal-width bins then put nearly all the data in one row, averaging away
    the overconfidence a reliability table exists to show. Equal-mass bins
    give every row the same number of scores, so resolution follows the data.

    Identical scores are never split across two bins: a boundary that falls
    inside a run of equal scores moves to the end of the run. Bins are then
    only roughly equal when scores tie heavily, but each covers a
    well-defined score range, reported inclusively as [lower, upper].
    """
    pairs = sorted(zip(scores, labels))
    n = len(pairs)
    table: list[CalibrationBin] = []
    start = 0
    for i in range(1, bins + 1):
        end = max(start, (i * n) // bins)
        while 0 < end < n and pairs[end][0] == pairs[end - 1][0]:
            end += 1
        if end > start:
            members = pairs[start:end]
            table.append(_bin(members, members[0][0], members[-1][0]))
            start = end
    return table


def reliability_table(
    scores: list[float], labels: list[int], bins: int = 10, binning: str = "width"
) -> list[CalibrationBin]:
    """Bucket scores and compare each bucket's mean score to its accuracy.

    `binning="width"` (the default) splits [0, 1] into equal-width buckets;
    `"mass"` gives each bucket an equal share of the scores instead.
    """
    _check(scores, labels)
    _check_bins(bins)
    _check_binning(binning)
    if binning == "mass":
        return _mass_table(scores, labels, bins)
    table = []
    for i in range(bins):
        lower, upper = i / bins, (i + 1) / bins
        members = [
            (s, y)
            for s, y in zip(scores, labels)
            if lower <= s < upper or (i == bins - 1 and s == 1.0)
        ]
        if not members:
            continue
        table.append(_bin(members, lower, upper))
    return table


def expected_calibration_error(
    scores: list[float], labels: list[int], bins: int = 10, binning: str = "width"
) -> float:
    """Weighted mean |confidence - accuracy| across bins. 0 = perfectly calibrated.

    Depends on the binning as well as the bin count: the same scores give a
    different ECE under each, so compare ECEs only when both match.
    """
    _check(scores, labels)
    _check_bins(bins)
    _check_binning(binning)
    total = len(scores)
    return sum(
        b.count / total * abs(b.mean_score - b.accuracy)
        for b in reliability_table(scores, labels, bins, binning)
    )


def _check(scores: list[float], labels: list[int]) -> None:
    if len(scores) != len(labels):
        raise ValueError("scores and labels must be the same length.")
    if not scores:
        raise ValueError("Need at least one (score, label) pair.")
    if any(not 0.0 <= s <= 1.0 for s in scores):
        raise ValueError("Scores must be in [0, 1].")
    if any(y not in (0, 1) for y in labels):
        raise ValueError("Labels must be 0 or 1.")


def _check_bins(bins: int) -> None:
    # Without this, bins <= 0 bucketed nothing and reported ECE 0.0 —
    # an overconfident judge looking perfectly calibrated.
    if bins < 1:
        raise ValueError("bins must be at least 1.")


def _check_binning(binning: str) -> None:
    if binning not in BINNINGS:
        raise ValueError(f"binning must be one of {', '.join(BINNINGS)}.")

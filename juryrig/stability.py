"""Per-case stability: does the judge give the same answer twice?

A position-bias flip means the verdict changed when the answers swapped
slots. A judge that simply changes its mind run to run produces exactly
the same flip with no order involved, so a position flag only means
position bias once the verdict is stable for a fixed ordering. That check
is `verdict_consistency()`, and until now nothing ran it from the command
line.

`case_stability()` runs, for every case, the fixed-order verdict check on
(good, weak) and the score check on the good response, and reports both
side by side. `audit_suite()` deliberately leaves verdict consistency out —
it re-asks the judge, which costs calls and shifts any call-counted state
— so this is its own command, run when a position flag needs explaining.
"""
from __future__ import annotations

from dataclasses import dataclass

from .audits import (
    DEFAULT_THRESHOLDS,
    ConsistencyReport,
    Thresholds,
    VerdictConsistencyReport,
    self_consistency,
    verdict_consistency,
)
from .judge import Judge, PairwiseJudge


@dataclass(frozen=True)
class CaseStability:
    index: int
    prompt: str
    score: ConsistencyReport
    verdict: VerdictConsistencyReport | None  # None for a judge without compare()

    @property
    def flagged(self) -> bool:
        return self.score.flagged or (
            self.verdict is not None and self.verdict.flagged
        )


@dataclass(frozen=True)
class StabilityReport:
    judge: str
    runs: int
    cases: tuple[CaseStability, ...]
    thresholds: Thresholds = DEFAULT_THRESHOLDS

    @property
    def pairwise(self) -> bool:
        return any(case.verdict is not None for case in self.cases)

    @property
    def unstable_verdicts(self) -> tuple[int, ...]:
        """Indices of cases whose verdict wavered for a fixed ordering."""
        return tuple(
            case.index
            for case in self.cases
            if case.verdict is not None and case.verdict.flagged
        )

    @property
    def unstable_scores(self) -> tuple[int, ...]:
        return tuple(case.index for case in self.cases if case.score.flagged)

    @property
    def flagged(self) -> bool:
        return any(case.flagged for case in self.cases)

    def summary(self) -> str:
        lines = [
            f"judge: {self.judge}  runs per case: {self.runs}",
            "",
            "  case  verdict stability (mode)   score spread  flagged",
        ]
        for case in self.cases:
            if case.verdict is None:
                verdict = "n/a (no compare)"
            else:
                verdict = (
                    f"{case.verdict.stability:>5.0%} ({case.verdict.modal_verdict})"
                )
            lines.append(
                f"  #{case.index:<4} {verdict:<26} {case.score.spread:>12.3f}"
                f"  {case.flagged}"
            )
        lines.append("")
        if not self.pairwise:
            lines.append(
                "verdict stability: skipped; the judge has no compare(), so it "
                "has no verdicts to repeat"
            )
        elif self.unstable_verdicts:
            n, total = len(self.unstable_verdicts), len(self.cases)
            lines.append(
                f"{n}/{total} case(s) changed verdict with the answers in a fixed "
                "order. A position-bias flip on these cases can come from the "
                "judge changing its mind, not from the order."
            )
        else:
            lines.append(
                "verdicts held for a fixed ordering on every case, so a "
                "position-bias flip on these cases is order, not wavering"
            )
        lines.append("FLAGGED" if self.flagged else "STABLE")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "judge": self.judge,
            "runs": self.runs,
            "flagged": self.flagged,
            "pairwise": self.pairwise,
            "unstable_verdicts": list(self.unstable_verdicts),
            "unstable_scores": list(self.unstable_scores),
            "thresholds": {
                "verdict_stability": self.thresholds.verdict_stability,
                "consistency_spread": self.thresholds.consistency_spread,
            },
            "cases": [
                {
                    "index": case.index,
                    "prompt": case.prompt,
                    "flagged": case.flagged,
                    "score_spread": case.score.spread,
                    "score_mean": case.score.mean,
                    "verdict": None if case.verdict is None else {
                        "stability": case.verdict.stability,
                        "modal": case.verdict.modal_verdict,
                        "counts": case.verdict.counts,
                    },
                }
                for case in self.cases
            ],
        }


def case_stability(
    judge: Judge,
    cases: list[tuple[str, str, str]],
    rubric: str,
    *,
    runs: int = 5,
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    max_workers: int = 1,
) -> StabilityReport:
    """Repeat each case's comparison and scoring `runs` times."""
    if not cases:
        raise ValueError("case_stability needs at least one case.")
    if runs < 2:
        # One run cannot disagree with itself, so it would report every judge
        # as perfectly stable.
        raise ValueError("runs must be at least 2 to measure stability.")
    pairwise = isinstance(judge, PairwiseJudge)
    results = []
    for index, (prompt, good, weak) in enumerate(cases):
        verdict = (
            verdict_consistency(
                judge,
                prompt=prompt,
                a=good,
                b=weak,
                rubric=rubric,
                runs=runs,
                thresholds=thresholds,
                max_workers=max_workers,
            )
            if pairwise
            else None
        )
        score = self_consistency(
            judge,
            prompt=prompt,
            response=good,
            rubric=rubric,
            runs=runs,
            thresholds=thresholds,
            max_workers=max_workers,
        )
        results.append(CaseStability(index, prompt, score, verdict))
    return StabilityReport(
        judge=getattr(judge, "name", judge.__class__.__name__),
        runs=runs,
        cases=tuple(results),
        thresholds=thresholds,
    )

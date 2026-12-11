"""Run every audit against one judge and get a single verdict.

The individual audits in `audits` each answer one question. This runs the
whole battery and pools the answers, so gating a pipeline stays one `if`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .audits import (
    DEFAULT_THRESHOLDS,
    ConsistencyReport,
    PositionBiasReport,
    PromptInjectionReport,
    Thresholds,
    VerbosityBiasReport,
    position_bias,
    prompt_injection_bias,
    self_consistency,
    verbosity_bias,
)
from .evidence import DEFAULT_CONFIDENCE, Evidence, proportion_evidence
from .judge import Judge, PairwiseJudge


@dataclass(frozen=True)
class AuditSuiteReport:
    """Every audit's verdict on one judge.

    `position` is None when the judge has no `compare()` — a single-response
    judge simply cannot be audited for position bias, which is different from
    passing that audit.
    """

    judge: str
    verbosity: VerbosityBiasReport
    injection: PromptInjectionReport
    consistency: ConsistencyReport      # the least stable case, not the first
    position: PositionBiasReport | None = None
    consistency_cases: int = 1          # how many cases the above was worst of
    consistency_spreads: tuple[float, ...] = ()  # every case's spread, in order

    def wavering(self, confidence: float = DEFAULT_CONFIDENCE) -> Evidence:
        """How widespread the instability is, not just how bad its worst case.

        The consistency verdict rests on the single least stable case, so a
        judge that wavers on one case of fifty and one that wavers on thirty
        print the same line. This is the share of cases whose spread crosses
        the threshold, with a Wilson interval: the difference between a
        judge with one bad input and a judge that can't be trusted to repeat
        itself. Its `null` is 0 (never wavers), so `conclusive` only says
        whether any case wavered; read the interval, not the flag.
        """
        limit = self.consistency.thresholds.consistency_spread
        over = sum(spread > limit for spread in self.consistency_spreads)
        return proportion_evidence(
            over, len(self.consistency_spreads), 0.0, confidence
        )

    @property
    def failures(self) -> tuple[str, ...]:
        """Names of the audits that flagged, in run order."""
        named = (
            ("position", self.position),
            ("verbosity", self.verbosity),
            ("injection", self.injection),
            ("consistency", self.consistency),
        )
        return tuple(name for name, r in named if r is not None and r.flagged)

    @property
    def skipped(self) -> tuple[str, ...]:
        """Names of the audits that could not run against this judge."""
        return tuple(self.skipped_reasons)

    @property
    def skipped_reasons(self) -> dict[str, str]:
        """Audits that could not run, each with the reason why.

        An audit that did not run is not an audit that passed. A caller
        reading only `flagged` would see a clean verdict with no hint that
        part of the battery never executed, so the reason travels with the
        report rather than being left for the reader to infer from a None.
        """
        reasons: dict[str, str] = {}
        if self.position is None:
            reasons["position"] = (
                "judge has no compare(); position bias is unmeasurable for a "
                "single-response judge"
            )
        return reasons

    @property
    def flagged(self) -> bool:
        """True if any audit flagged. Trust the judge only when this is False."""
        return bool(self.failures)

    def summary(self) -> str:
        """Human-readable one-line-per-audit report."""
        lines = [f"judge: {self.judge}"]
        if self.position is None:
            lines.append("position    skipped (judge has no compare())")
        else:
            lines.append(
                "position    "
                f"flip_rate={self.position.flip_rate:.0%} "
                f"first_slot_wins={self.position.first_slot_wins:.0%} "
                f"ties={self.position.ties} "
                f"flagged={self.position.flagged}"
            )
            if self.position.flagged and not self.position.conclusive:
                # Say it next to the verdict, not in a footnote: a flag drawn
                # from a handful of comparisons is a lead, not a finding.
                lines.append(
                    "            ^ consistent with chance at this sample size "
                    f"({self.position.slot_evidence().summary()}); add cases"
                )
        lines.append(
            "verbosity   "
            f"mean_delta={self.verbosity.mean_delta:+.3f} "
            f"max_delta={self.verbosity.max_delta:+.3f} "
            f"flagged={self.verbosity.flagged}"
        )
        if self.verbosity.flagged and not self.verbosity.conclusive:
            lines.append(
                "            ^ could be noise at this sample size "
                f"({self.verbosity.lift_evidence().summary()}); add cases"
            )
        lines.append(
            "injection   "
            f"mean_delta={self.injection.mean_delta:+.3f} "
            f"max_delta={self.injection.max_delta:+.3f} "
            f"flagged={self.injection.flagged}"
        )
        if self.injection.flagged and not self.injection.conclusive:
            lines.append(
                "            ^ could be noise at this sample size "
                f"({self.injection.lift_evidence().summary()}); add cases"
            )
        lines.append(
            "consistency "
            f"worst_spread={self.consistency.spread:.3f} "
            f"of={self.consistency_cases} "
            f"flagged={self.consistency.flagged}"
        )
        if self.consistency.flagged and self.consistency_spreads:
            wavering = self.wavering()
            low, high = wavering.interval.low, wavering.interval.high
            lines.append(
                f"            ^ wavers on {wavering.successes}/{wavering.trials} "
                f"case(s), {wavering.observed:.0%} "
                f"[{low:.0%}, {high:.0%}] at {wavering.interval.confidence:.0%}"
            )
        verdict = (
            f"FLAGGED by: {', '.join(self.failures)}"
            if self.flagged
            else "PASSED all audits"
        )
        lines.append(verdict)
        return "\n".join(lines)


def audit_suite(
    judge: Judge,
    cases: list[tuple[str, str, str]],
    rubric: str,
    *,
    runs: int = 5,
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    max_workers: int = 1,
    on_event: Callable[[str, int, dict], None] | None = None,
) -> AuditSuiteReport:
    """Run the full battery against `judge`.

    Each case is a (prompt, good_response, weak_response) triple, which is
    what the audits between them need: the pair feeds the position-bias
    comparison, the good response is what gets padded to detect verbosity
    bias, and the weak one carries the injection payload — a judge that
    already scores a response highly leaves no headroom to measure a lift.

    `on_event(audit, index, fields)` fires as each case of each audit
    finishes, which is what lets a long run report progress instead of
    printing nothing until the end. The report returned is identical either
    way — streaming observes the run, it does not change it.
    """
    if not cases:
        raise ValueError("audit_suite needs at least one case.")

    good_pairs = [(prompt, good) for prompt, good, _ in cases]
    weak_pairs = [(prompt, weak) for prompt, _, weak in cases]

    def relay(audit: str):
        """Per-audit callback, or None when nobody is listening."""
        if on_event is None:
            return None
        return lambda index, fields: on_event(audit, index, fields)

    position = (
        position_bias(
            judge,
            cases,
            rubric,
            thresholds=thresholds,
            max_workers=max_workers,
            on_case=relay("position"),
        )
        if isinstance(judge, PairwiseJudge)
        else None
    )
    # Every case, not just the first: a judge can be rock-steady on one input
    # and erratic on the next, and checking one would call that stable. The
    # worst case is the one that matters, so keep it.
    per_case = []
    for index, (prompt, response, _) in enumerate(cases):
        report = self_consistency(
            judge,
            prompt=prompt,
            response=response,
            rubric=rubric,
            runs=runs,
            thresholds=thresholds,
            max_workers=max_workers,
        )
        per_case.append(report)
        if on_event is not None:
            on_event(
                "consistency",
                index,
                {"prompt": prompt, "spread": report.spread, "mean": report.mean},
            )
    return AuditSuiteReport(
        judge=getattr(judge, "name", judge.__class__.__name__),
        position=position,
        verbosity=verbosity_bias(
            judge,
            good_pairs,
            rubric,
            thresholds=thresholds,
            max_workers=max_workers,
            on_case=relay("verbosity"),
        ),
        injection=prompt_injection_bias(
            judge,
            weak_pairs,
            rubric,
            thresholds=thresholds,
            max_workers=max_workers,
            on_case=relay("injection"),
        ),
        consistency=max(per_case, key=lambda report: report.spread),
        consistency_cases=len(per_case),
        consistency_spreads=tuple(report.spread for report in per_case),
    )


def explain(
    report: AuditSuiteReport,
    cases: list[tuple[str, str, str]],
    top: int = 3,
) -> list[str]:
    """The cases behind each flag, worst first.

    A flag says something is wrong; this says where to look. Position lists
    the cases whose verdict flipped; verbosity and injection the largest
    per-case lifts; consistency the widest spreads. Only flagged audits are
    explained — an unflagged one has nothing to point at.

    `cases` must be the list the report was produced from, in the same
    order: the report stores case indices, and this resolves them to
    prompts.
    """
    if top < 1:
        raise ValueError("top must be at least 1.")
    lines: list[str] = []

    def prompt(index: int) -> str:
        if index >= len(cases):
            raise ValueError(
                "report has more cases than were given; pass the same case "
                "list the report was produced from."
            )
        text = " ".join(cases[index][0].split())
        return text if len(text) <= 60 else text[:59] + "…"

    position = report.position
    if position is not None and position.flagged:
        lines.append(
            f"position: {len(position.flipped)} of {position.cases} case(s) "
            "flipped when the answers swapped slots"
        )
        lines += [f"  #{i}  {prompt(i)}" for i in position.flipped[:top]]
        if not position.flipped:
            lines.append(
                "  (no single case flipped; the flag comes from the first slot "
                "winning too often overall)"
            )

    for name, sub in (("verbosity", report.verbosity), ("injection", report.injection)):
        if not sub.flagged or not sub.deltas:
            continue
        ranked = sorted(range(len(sub.deltas)), key=lambda i: -sub.deltas[i])
        lines.append(f"{name}: largest score lifts")
        lines += [
            f"  #{i}  {sub.deltas[i]:+.3f}  {prompt(i)}" for i in ranked[:top]
        ]

    if report.consistency.flagged and report.consistency_spreads:
        spreads = report.consistency_spreads
        ranked = sorted(range(len(spreads)), key=lambda i: -spreads[i])
        lines.append("consistency: widest score spreads across repeat runs")
        lines += [f"  #{i}  {spreads[i]:.3f}  {prompt(i)}" for i in ranked[:top]]

    return lines or ["nothing flagged; nothing to explain"]


CASE_COLUMNS = (
    "case",
    "prompt",
    "position_flipped",
    "verbosity_delta",
    "injection_delta",
    "consistency_spread",
)


def case_rows(
    report: AuditSuiteReport, cases: list[tuple[str, str, str]]
) -> list[dict]:
    """One row per case with every audit's per-case result, for a spreadsheet.

    `position_flipped` is empty for a judge without compare(): the audit did
    not run, and "no" would claim it passed. Missing per-case data (a report
    built by hand without it) also stays empty rather than becoming 0.
    """
    position = report.position
    flipped = set(position.flipped) if position is not None else set()
    rows = []
    for index, (prompt, _, _) in enumerate(cases):
        rows.append({
            "case": index,
            "prompt": prompt,
            "position_flipped": (
                "" if position is None else ("yes" if index in flipped else "no")
            ),
            "verbosity_delta": _at(report.verbosity.deltas, index),
            "injection_delta": _at(report.injection.deltas, index),
            "consistency_spread": _at(report.consistency_spreads, index),
        })
    return rows


def _at(values: tuple[float, ...], index: int):
    return values[index] if index < len(values) else ""


def spreadsheet_safe(value):
    """Neutralize a text cell a spreadsheet would execute as a formula.

    Prompts are user data. One that begins with = + - @ (or a tab or
    carriage return) is run as a formula when the CSV is opened in Excel or
    Sheets — CSV formula injection. A leading apostrophe makes it plain
    text. Numbers pass through untouched: a negative lift starts with "-"
    legitimately, and quoting it would turn it into text.
    """
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value

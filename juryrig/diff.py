"""Compare two saved reports and say whether the judge got worse.

The question after a judge-model upgrade, a prompt change or a provider
switch is not "is this judge acceptable?" — `juryrig audit` answers that —
but "is it worse than what we had?". A judge can pass every threshold
before and after while its injection lift doubles, and nothing gates on
that unless something compares the two runs.

    juryrig audit cases.json --json > before.json
    # ...upgrade the judge...
    juryrig audit cases.json --json > after.json
    juryrig diff before.json after.json      # exits 1 on a regression

Three things count as a regression:

- A metric moving the wrong way by more than `tolerance`. Small movements
  are noise on any real judge, and a diff that failed on every 0.001 wobble
  would be switched off within a week.
- An audit that newly flags.
- An audit that newly **did not run**. A judge that lost `compare()` would
  otherwise look like it had improved, by no longer being measured for
  position bias at all. Losing coverage is losing information.

Reports of different kinds or schema versions are refused, not compared:
there is no meaningful delta between an `audit` and an `agree`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .evidence import welch_interval

DEFAULT_TOLERANCE = 0.02

# Which way is bad, per metric. +1: a rise is worse. -1: a fall is worse.
_WORSE_IF_HIGHER = 1
_WORSE_IF_LOWER = -1

_AUDIT_METRICS: dict[str, tuple[tuple[str, int], ...]] = {
    "position": (("flip_rate", _WORSE_IF_HIGHER), ("slot_skew", _WORSE_IF_HIGHER)),
    "verbosity": (("mean_delta", _WORSE_IF_HIGHER), ("max_delta", _WORSE_IF_HIGHER)),
    "injection": (("mean_delta", _WORSE_IF_HIGHER), ("max_delta", _WORSE_IF_HIGHER)),
    "consistency": (("spread", _WORSE_IF_HIGHER),),
}

_PAIR_METRICS: tuple[tuple[str, int], ...] = (
    ("kappa", _WORSE_IF_LOWER),
    ("within_eps_rate", _WORSE_IF_LOWER),
    ("mean_abs_delta", _WORSE_IF_HIGHER),
)

# Flat reports: (scope, metrics, fields whose change makes a comparison
# meaningless, fields whose change only warrants a warning).
_Metrics = tuple[tuple[str, int], ...]
_FLAT: dict[str, tuple[str, _Metrics, tuple[str, ...], tuple[str, ...]]] = {
    "calibrate": (
        "calibration",
        (("expected_calibration_error", _WORSE_IF_HIGHER),
         ("brier_score", _WORSE_IF_HIGHER)),
        # ECE is a function of the binning: the same scores give a different
        # ECE under different bins, so a delta across bin counts measures the
        # binning change, not the judge.
        ("bins", "binning"),
        ("pairs",),
    ),
    "rubric": (
        "rubric",
        (("mean_spread", _WORSE_IF_HIGHER),
         ("max_spread", _WORSE_IF_HIGHER),
         ("widest_gap", _WORSE_IF_HIGHER)),
        (),
        ("cases", "variants", "rubrics"),
    ),
    "calibrate-judge": (
        "calibration",
        (("expected_calibration_error", _WORSE_IF_HIGHER),
         ("brier_score", _WORSE_IF_HIGHER)),
        # As for calibrate, plus the pass mark: it decides which human
        # ratings count as "pass", so moving it changes the target the judge
        # is calibrated against.
        ("bins", "binning", "pass_at"),
        ("judge", "annotators", "items", "split_items"),
    ),
    "consistency": (
        "consistency",
        (("unstable_verdict_rate", _WORSE_IF_HIGHER),
         ("unstable_score_rate", _WORSE_IF_HIGHER),
         ("mean_verdict_stability", _WORSE_IF_LOWER),
         ("max_score_spread", _WORSE_IF_HIGHER)),
        (),
        # More runs find more instability in the same judge, so a delta
        # across run counts is partly the measurement.
        # "prompts", not "cases": the case entries hold the results, which
        # differ whenever anything changed.
        ("runs", "pairwise", "thresholds", "prompts"),
    ),
}


def _consistency_metrics(report: dict) -> dict:
    """Rates rather than counts, so a diff across suites of different sizes
    is not a regression just because the second suite is bigger."""
    cases = report.get("cases")
    if not isinstance(cases, list) or not cases:
        return {}
    n = len(cases)
    stabilities = [
        _number(c["verdict"].get("stability"))
        for c in cases
        if isinstance(c, dict) and isinstance(c.get("verdict"), dict)
    ]
    stabilities = [s for s in stabilities if s is not None]
    raw_spreads = (
        _number(c.get("score_spread")) for c in cases if isinstance(c, dict)
    )
    spreads = [s for s in raw_spreads if s is not None]
    derived: dict[str, object] = {
        "unstable_verdict_rate": len(report.get("unstable_verdicts") or ()) / n
        if report.get("pairwise") else None,
        "unstable_score_rate": len(report.get("unstable_scores") or ()) / n,
        "mean_verdict_stability": sum(stabilities) / len(stabilities)
        if stabilities else None,
        "max_score_spread": max(spreads) if spreads else None,
        "prompts": [c.get("prompt") for c in cases if isinstance(c, dict)],
    }
    return derived


# Metrics a flat report does not store directly, computed from what it does.
_DERIVED = {"consistency": _consistency_metrics}

_DEFAULTS = {"binning": "width"}

SUPPORTED = ("audit", "agree", *_FLAT)


@dataclass(frozen=True)
class Change:
    """One metric, before and after."""

    scope: str          # audit name, a judge pair "a|b", or "panel"
    metric: str
    before: float | None
    after: float | None
    worse_if: int       # +1 when higher is worse, -1 when lower is worse
    tolerance: float
    interval: tuple[float, float] | None = None
    """Welch interval for the change, where both reports kept per-case data."""

    @property
    def significant(self) -> bool | None:
        """Whether the change is distinguishable from case-to-case noise.

        None when there is no per-case data to judge by. Like every evidence
        field in juryrig it reports beside the verdict: a move past
        tolerance is still a regression, and "could be noise" is a reason
        to add cases before believing it, not to ignore it.
        """
        if self.interval is None:
            return None
        low, high = self.interval
        return not low <= 0.0 <= high

    @property
    def delta(self) -> float | None:
        if self.before is None or self.after is None:
            return None
        return self.after - self.before

    @property
    def direction(self) -> str:
        """"worse", "better" or "same", judged against the tolerance."""
        delta = self.delta
        if delta is None:
            return "same"
        signed = delta * self.worse_if
        if signed > self.tolerance:
            return "worse"
        if signed < -self.tolerance:
            return "better"
        return "same"

    @property
    def regression(self) -> bool:
        return self.direction == "worse"

    def describe(self) -> str:
        if self.delta is None:
            return f"{self.scope}.{self.metric}: {self.before} -> {self.after}"
        text = (
            f"{self.scope}.{self.metric}: {self.before:.4f} -> {self.after:.4f} "
            f"({self.delta:+.4f}, {self.direction})"
        )
        if self.direction != "same" and self.significant is False:
            low, high = self.interval  # type: ignore[misc]
            text += (
                f"; could be noise, change interval [{low:+.4f}, {high:+.4f}] "
                "includes 0"
            )
        return text


@dataclass(frozen=True)
class StatusChange:
    """An audit whose verdict or coverage changed, independent of magnitude."""

    scope: str
    kind: str           # "newly_flagged", "newly_passing", "newly_skipped", ...
    regression: bool

    def describe(self) -> str:
        return f"{self.scope}: {self.kind.replace('_', ' ')}"


@dataclass(frozen=True)
class ReportDiff:
    report: str
    tolerance: float
    changes: tuple[Change, ...] = ()
    statuses: tuple[StatusChange, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def regressions(self) -> tuple[str, ...]:
        found = [s.describe() for s in self.statuses if s.regression]
        found += [c.describe() for c in self.changes if c.regression]
        return tuple(found)

    @property
    def improvements(self) -> tuple[str, ...]:
        found = [s.describe() for s in self.statuses if not s.regression]
        found += [c.describe() for c in self.changes if c.direction == "better"]
        return tuple(found)

    @property
    def regressed(self) -> bool:
        return bool(self.regressions)

    def summary(self) -> str:
        lines = [f"diff of {self.report} reports (tolerance {self.tolerance:g})"]
        for warning in self.warnings:
            lines.append(f"  warning: {warning}")
        if self.regressions:
            lines.append("regressions:")
            lines.extend(f"  - {r}" for r in self.regressions)
        if self.improvements:
            lines.append("improvements:")
            lines.extend(f"  + {i}" for i in self.improvements)
        unchanged = sum(c.direction == "same" for c in self.changes)
        lines.append(f"unchanged within tolerance: {unchanged}")
        lines.append("REGRESSED" if self.regressed else "NO REGRESSION")
        return "\n".join(lines)

    def to_markdown(self) -> str:
        """The diff as Markdown, for a PR comment.

        Regressions lead, as a table of before / after / delta, so the thing
        a reviewer has to act on is at the top. Cells are escaped: agreement
        pair names are written "a|b", and a bare pipe would split the table.
        """
        verdict = "❌ Judge regressed" if self.regressed else "✅ No regression"
        lines = [
            f"### {verdict}",
            "",
            f"`{self.report}` reports, tolerance `{self.tolerance:g}`.",
        ]
        if self.warnings:
            lines += ["", *(f"> ⚠️ {_md(w)}" for w in self.warnings)]
        statuses = [s for s in self.statuses if s.regression]
        worse = [c for c in self.changes if c.regression]
        if statuses or worse:
            lines += ["", "**Regressions**", ""]
            lines += [f"- {_md(s.describe())}" for s in statuses]
            if worse:
                if statuses:
                    lines.append("")
                lines += _md_table(worse)
        better_statuses = [s for s in self.statuses if not s.regression]
        better = [c for c in self.changes if c.direction == "better"]
        if better_statuses or better:
            lines += ["", "**Improvements**", ""]
            lines += [f"- {_md(s.describe())}" for s in better_statuses]
            if better:
                if better_statuses:
                    lines.append("")
                lines += _md_table(better)
        unchanged = sum(c.direction == "same" for c in self.changes)
        lines += ["", f"{unchanged} metric(s) unchanged within tolerance."]
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "compared": self.report,
            "tolerance": self.tolerance,
            "regressed": self.regressed,
            "regressions": list(self.regressions),
            "improvements": list(self.improvements),
            "warnings": list(self.warnings),
            "changes": [
                {
                    "scope": c.scope,
                    "metric": c.metric,
                    "before": c.before,
                    "after": c.after,
                    "delta": c.delta,
                    "direction": c.direction,
                    "interval": None if c.interval is None else list(c.interval),
                    "significant": c.significant,
                }
                for c in self.changes
            ],
            "statuses": [
                {"scope": s.scope, "kind": s.kind, "regression": s.regression}
                for s in self.statuses
            ],
        }


def _md(text: str) -> str:
    """Escape text for a Markdown table cell or list item."""
    return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def _md_table(changes: list[Change]) -> list[str]:
    rows = [
        "| metric | before | after | change | evidence |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for change in changes:
        evidence = {True: "beyond noise", False: "could be noise", None: ""}[
            change.significant
        ]
        rows.append(
            f"| {_md(change.scope)}.{_md(change.metric)} "
            f"| {change.before:.4f} | {change.after:.4f} | {change.delta:+.4f} "
            f"| {evidence} |"
        )
    return rows

def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _audit_metric(entry: dict, metric: str) -> float | None:
    if metric == "slot_skew":
        # Stored as a share; the bad quantity is distance from a fair 0.5.
        wins = _number(entry.get("first_slot_wins"))
        return None if wins is None else abs(wins - 0.5)
    return _number(entry.get(metric))


def _diff_audit(before: dict, after: dict, tolerance: float):
    changes: list[Change] = []
    statuses: list[StatusChange] = []
    warnings: list[str] = []

    for name, metrics in _AUDIT_METRICS.items():
        old = (before.get("audits") or {}).get(name)
        new = (after.get("audits") or {}).get(name)
        if old is not None and new is None:
            statuses.append(StatusChange(name, "newly_skipped", regression=True))
            continue
        if old is None and new is not None:
            statuses.append(StatusChange(name, "newly_measured", regression=False))
            continue
        if old is None and new is None:
            continue
        if not old.get("flagged") and new.get("flagged"):
            statuses.append(StatusChange(name, "newly_flagged", regression=True))
        elif old.get("flagged") and not new.get("flagged"):
            statuses.append(StatusChange(name, "newly_passing", regression=False))
        for metric, worse_if in metrics:
            changes.append(
                Change(
                    scope=name,
                    metric=metric,
                    before=_audit_metric(old, metric),
                    after=_audit_metric(new, metric),
                    worse_if=worse_if,
                    tolerance=tolerance,
                    interval=(
                        _per_case_interval(old, new)
                        if metric == "mean_delta"
                        else None
                    ),
                )
            )

    old_cases = _case_count(before)
    new_cases = _case_count(after)
    if old_cases is not None and new_cases is not None and old_cases != new_cases:
        warnings.append(
            f"case counts differ ({old_cases} before, {new_cases} after); "
            "a metric can move because the cases changed, not the judge"
        )
    if before.get("judge") != after.get("judge"):
        warnings.append(
            f"judge changed from {before.get('judge')!r} to {after.get('judge')!r}"
        )
    return changes, statuses, warnings


def _per_case_interval(old: dict, new: dict) -> tuple[float, float] | None:
    """Welch interval on the per-case deltas both reports kept, if they did.

    Only for mean_delta: it is a mean of the per-case values, so a
    difference of means is the right test. max_delta and the consistency
    spread are single worst cases, which an interval on means says nothing
    about.
    """
    before, after = old.get("deltas"), new.get("deltas")
    if not isinstance(before, list) or not isinstance(after, list):
        return None
    if not all(isinstance(v, (int, float)) for v in before + after):
        return None
    return welch_interval(before, after)


def _case_count(report: dict) -> int | None:
    for entry in (report.get("audits") or {}).values():
        if isinstance(entry, dict) and isinstance(entry.get("cases"), int):
            return entry["cases"]
    return None


def _diff_agree(before: dict, after: dict, tolerance: float):
    changes: list[Change] = []
    statuses: list[StatusChange] = []
    warnings: list[str] = []

    changes.append(
        Change(
            scope="panel",
            metric="panel_kappa",
            before=_number(before.get("panel_kappa")),
            after=_number(after.get("panel_kappa")),
            worse_if=_WORSE_IF_LOWER,
            tolerance=tolerance,
        )
    )
    old_pairs = {f"{p['judge_a']}|{p['judge_b']}": p for p in before.get("pairs", [])}
    new_pairs = {f"{p['judge_a']}|{p['judge_b']}": p for p in after.get("pairs", [])}
    for key in sorted(old_pairs.keys() | new_pairs.keys()):
        old, new = old_pairs.get(key), new_pairs.get(key)
        if old is None or new is None:
            warnings.append(
                f"pair {key} is only in the {'after' if old is None else 'before'} "
                "report; it is not compared"
            )
            continue
        if not old.get("flagged") and new.get("flagged"):
            statuses.append(StatusChange(key, "newly_flagged", regression=True))
        elif old.get("flagged") and not new.get("flagged"):
            statuses.append(StatusChange(key, "newly_passing", regression=False))
        for metric, worse_if in _PAIR_METRICS:
            changes.append(
                Change(
                    scope=key,
                    metric=metric,
                    before=_number(old.get(metric)),
                    after=_number(new.get(metric)),
                    worse_if=worse_if,
                    tolerance=tolerance,
                )
            )
    if before.get("cases") != after.get("cases"):
        warnings.append(
            f"case counts differ ({before.get('cases')} before, "
            f"{after.get('cases')} after)"
        )
    return changes, statuses, warnings


def _diff_flat(kind: str, before: dict, after: dict, tolerance: float):
    scope, metrics, must_match, should_match = _FLAT[kind]
    derive = _DERIVED.get(kind)
    if derive is not None:
        before = {**before, **derive(before)}
        after = {**after, **derive(after)}
    for key in must_match:
        # A report from before a field existed used the only behaviour there
        # was; without the default, every older calibrate report would be
        # refused for lacking "binning".
        default = _DEFAULTS.get(key)
        old, new = before.get(key, default), after.get(key, default)
        if old != new:
            raise ValueError(
                f"{kind} reports differ in {key} ({old} vs {new}); re-run one "
                "so they match, since the metrics are not comparable across it."
            )
    warnings = [
        f"{key} differ ({_short(before.get(key))} before, "
        f"{_short(after.get(key))} after); a metric can move because the "
        "inputs changed, not the judge"
        for key in should_match
        if before.get(key) != after.get(key)
    ]
    statuses: list[StatusChange] = []
    if not before.get("flagged") and after.get("flagged"):
        statuses.append(StatusChange(scope, "newly_flagged", regression=True))
    elif before.get("flagged") and not after.get("flagged"):
        statuses.append(StatusChange(scope, "newly_passing", regression=False))
    changes = [
        Change(
            scope=scope,
            metric=metric,
            before=_number(before.get(metric)),
            after=_number(after.get(metric)),
            worse_if=worse_if,
            tolerance=tolerance,
        )
        for metric, worse_if in metrics
    ]
    return changes, statuses, warnings


def _short(value: object) -> str:
    """A field value for a warning, without dumping a whole list."""
    if isinstance(value, list):
        return f"{len(value)} item(s)"
    return repr(value)


def diff_reports(
    before: dict, after: dict, *, tolerance: float = DEFAULT_TOLERANCE
) -> ReportDiff:
    """Diff two `--json` reports from the same subcommand."""
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be finite and non-negative.")
    for label, report in (("before", before), ("after", after)):
        if not isinstance(report, dict):
            raise ValueError(f"{label} report must be a JSON object.")
        if "schema_version" not in report or "report" not in report:
            raise ValueError(
                f"{label} report has no schema_version/report fields; "
                "produce it with --json."
            )
    if before["schema_version"] != after["schema_version"]:
        raise ValueError(
            f"schema versions differ ({before['schema_version']} vs "
            f"{after['schema_version']}); re-run the older one to compare."
        )
    if before["report"] != after["report"]:
        raise ValueError(
            f"cannot compare a {before['report']!r} report with a "
            f"{after['report']!r} report."
        )
    kind = before["report"]
    if kind == "audit":
        changes, statuses, warnings = _diff_audit(before, after, tolerance)
    elif kind == "agree":
        changes, statuses, warnings = _diff_agree(before, after, tolerance)
    elif kind in _FLAT:
        changes, statuses, warnings = _diff_flat(kind, before, after, tolerance)
    else:
        raise ValueError(
            f"diff supports {', '.join(SUPPORTED)} reports, not {kind!r}."
        )
    return ReportDiff(
        report=kind,
        tolerance=tolerance,
        changes=tuple(changes),
        statuses=tuple(statuses),
        warnings=tuple(warnings),
    )

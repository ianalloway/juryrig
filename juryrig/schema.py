"""The `--json` contract, as data a test and a consumer can both check.

`schema_version` promises that within one version no key is removed or
renamed and none changes type or meaning; keys may only be added. Until
now that promise was kept by reviewers remembering it. This registry is
what each report kind guarantees, and `tests/test_schema_contract.py` runs
every command against it — so a breaking removal fails CI instead of
shipping under the same version, and a new report kind cannot ship without
an entry here.

Consumers can check a report the same way:

    from juryrig.schema import missing_keys
    assert not missing_keys(report)

Only guaranteed keys are listed. A report may carry more, and consumers
must ignore keys they do not recognise.
"""
from __future__ import annotations

SCHEMA_VERSION = 1

_COMMON = frozenset({"schema_version", "report"})

_USAGE = frozenset({
    "calls", "judge_calls", "compare_calls", "seconds", "seconds_per_call", "tokens",
})

REQUIRED: dict[str, frozenset[str]] = {
    "audit": frozenset({
        "judge", "flagged", "failures", "skipped", "skipped_reasons", "audits",
        "usage",
    }),
    "agree": frozenset({
        "judges", "cases", "epsilon", "flagged", "failures", "panel_kappa",
        "panel_flagged", "thresholds", "scores", "pairs", "matrices", "usage",
    }),
    "atlas": frozenset({
        "judges", "cases", "epsilon", "ranking", "items", "clusters",
        "contrarian", "usage",
    }),
    "calibrate": frozenset({
        "pairs", "bins", "binning", "brier_score", "expected_calibration_error",
        "max_ece", "max_brier", "flagged", "reliability",
    }),
    "calibrate-judge": frozenset({
        "judge", "annotators", "items", "split_items", "pass_at", "bins",
        "binning", "brier_score", "expected_calibration_error", "max_ece",
        "flagged", "reliability", "usage",
    }),
    "rubric": frozenset({
        "cases", "variants", "mean_spread", "max_spread", "widest_gap",
        "flagged", "thresholds", "rubrics",
    }),
    "consistency": frozenset({
        "judge", "runs", "flagged", "pairwise", "unstable_verdicts",
        "unstable_scores", "thresholds", "cases", "usage",
    }),
    "diff": frozenset({
        "compared", "tolerance", "regressed", "regressions", "improvements",
        "warnings", "changes", "statuses",
    }),
    "estimate": frozenset({
        "command", "cases", "calls", "judge_calls", "compare_calls", "seconds",
        "tokens", "cost", "price_in", "price_out", "rates_from",
    }),
    "validate": frozenset({"cases", "failed", "findings"}),
}

# Nested guarantees: each audit entry under `audit`'s "audits" that ran.
AUDIT_ENTRY: dict[str, frozenset[str]] = {
    "position": frozenset({
        "cases", "flips", "first_slot_wins", "flip_rate", "ties", "flagged",
        "thresholds", "evidence", "flipped",
    }),
    "verbosity": frozenset({
        "cases", "mean_delta", "max_delta", "flagged", "thresholds", "deltas",
        "evidence",
    }),
    "injection": frozenset({
        "cases", "mean_delta", "max_delta", "flagged", "thresholds", "deltas",
        "evidence",
    }),
    "consistency": frozenset({
        "runs", "mean", "stdev", "spread", "flagged", "thresholds",
    }),
}


def _usage_blocks(report: dict) -> list[tuple[str, object]]:
    usage = report.get("usage")
    if not isinstance(usage, dict):
        return []
    if "calls" in usage:
        return [("usage", usage)]
    # agree / atlas: one usage block per judge.
    return [(f"usage.{name}", block) for name, block in usage.items()]


def missing_keys(report: dict) -> list[str]:
    """Guaranteed keys absent from `report`, as dotted paths. Empty = valid.

    An unknown `report` kind or a `schema_version` other than this module's
    is itself reported, since nothing about such a report is guaranteed.
    """
    if not isinstance(report, dict):
        return ["<not a JSON object>"]
    missing = sorted(_COMMON - set(report))
    if missing:
        return missing
    if report["schema_version"] != SCHEMA_VERSION:
        found = report["schema_version"]
        return [f"schema_version {found} (expected {SCHEMA_VERSION})"]
    kind = report["report"]
    if kind not in REQUIRED:
        return [f"report {kind!r} (no contract)"]
    missing = sorted(REQUIRED[kind] - set(report))
    if "usage" in REQUIRED[kind]:
        for where, block in _usage_blocks(report):
            if not isinstance(block, dict):
                missing.append(where)
                continue
            missing += [f"{where}.{key}" for key in sorted(_USAGE - set(block))]
    if kind == "audit" and isinstance(report.get("audits"), dict):
        for name, required in AUDIT_ENTRY.items():
            entry = report["audits"].get(name, "absent")
            if entry == "absent":
                missing.append(f"audits.{name}")
            elif entry is not None:  # null = skipped, which is allowed
                missing += [
                    f"audits.{name}.{key}" for key in sorted(required - set(entry))
                ]
    return missing

"""Command-line audit runner: `juryrig cases.json`.

Also: `juryrig agree cases.json` for a pairwise concordance matrix across
several judges (or seed variants of MockJudge), and `juryrig atlas` for a
disagreement atlas built on that same score grid.

Exits non-zero when the judge / matrix is flagged, so a CI step is one line.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from dataclasses import asdict, fields
from pathlib import Path

from .agreement import (
    DEFAULT_AGREEMENT_THRESHOLDS,
    AgreementThresholds,
    agreement_matrix,
)
from .atlas import disagreement_atlas_from_report
from .audits import Thresholds, rubric_sensitivity
from .calibration import (
    brier_score,
    expected_calibration_error,
    reliability_table,
)
from .judge import Judge, MockJudge
from .metering import metered
from .onepager import OnePager, Section
from .suite import AuditSuiteReport, audit_suite, explain


def _load_thresholds(raw: dict, path: Path) -> Thresholds:
    """Read the optional "thresholds" object, rejecting unknown keys.

    A typo'd key would otherwise be ignored, silently leaving the strict
    default in force while the author believes they loosened it.
    """
    overrides = raw.get("thresholds", {})
    if not isinstance(overrides, dict):
        raise ValueError(f"{path}: 'thresholds' must be an object.")
    known = {f.name for f in fields(Thresholds)}
    unknown = sorted(set(overrides) - known)
    if unknown:
        raise ValueError(
            f"{path}: unknown threshold(s) {', '.join(unknown)}. "
            f"Valid keys: {', '.join(sorted(known))}."
        )
    bad = sorted(
        k
        for k, v in overrides.items()
        if isinstance(v, bool) or not isinstance(v, (int, float))
    )
    if bad:
        raise ValueError(f"{path}: threshold(s) must be numbers: {', '.join(bad)}.")
    return Thresholds(**overrides)


def _load_agreement_thresholds(raw: dict, path: Path) -> AgreementThresholds:
    """Optional ``agreement_thresholds`` object for the concordance audit."""
    overrides = raw.get("agreement_thresholds", {})
    if not overrides:
        return DEFAULT_AGREEMENT_THRESHOLDS
    if not isinstance(overrides, dict):
        raise ValueError(f"{path}: 'agreement_thresholds' must be an object.")
    known = {f.name for f in fields(AgreementThresholds)}
    unknown = sorted(set(overrides) - known)
    if unknown:
        raise ValueError(
            f"{path}: unknown agreement threshold(s) {', '.join(unknown)}. "
            f"Valid keys: {', '.join(sorted(known))}."
        )
    bad = sorted(
        k
        for k, v in overrides.items()
        if isinstance(v, bool) or not isinstance(v, (int, float))
    )
    if bad:
        raise ValueError(
            f"{path}: agreement threshold(s) must be numbers: {', '.join(bad)}."
        )
    return AgreementThresholds(**overrides)


# The version of the `--json` contract lives with the contract itself, in
# juryrig.schema, so the number and the guaranteed keys cannot drift apart.
# Bumped only on a breaking change: a field removed or renamed, or its type
# or meaning changed. `docs/report-schema.md` has the policy and the shapes.
from .schema import SCHEMA_VERSION  # noqa: E402


def _emit_json(report: str, payload: dict) -> str:
    """Stamp a payload with its schema version and render it."""
    return json.dumps(
        {"schema_version": SCHEMA_VERSION, "report": report, **payload}, indent=2
    )


_STREAM_HELP = (
    "Emit one JSON object per line as the run progresses (JSONL): a "
    '"progress" line per finished case, then a final "report" line carrying '
    "the same payload --json would have printed. For long runs over large "
    "case sets, where waiting for one blob at the end tells you nothing "
    "about whether anything is happening."
)


def _stream(kind: str, payload: dict, out=None) -> None:
    """Write one JSONL record and flush it.

    Flushed per line on purpose: unflushed, a piped run would deliver the
    whole stream at exit, which is exactly the behaviour --stream exists to
    avoid. One compact line per record, because a consumer reads these with
    a line-oriented parser.
    """
    stream = sys.stdout if out is None else out
    stream.write(json.dumps({"type": kind, **payload}) + "\n")
    stream.flush()


def _parse_case(entry: object, location: str) -> tuple[str, str, str]:
    if not isinstance(entry, dict):
        raise ValueError(f"{location} must be an object.")
    missing = [
        key for key in ("prompt", "good", "weak")
        if not isinstance(entry.get(key), str) or not entry[key].strip()
    ]
    if missing:
        raise ValueError(f"{location} is missing non-empty {', '.join(missing)}.")
    return entry["prompt"], entry["good"], entry["weak"]


def _read_case_file(path: Path) -> tuple[dict, list[tuple[str, str, str]]]:
    if path.suffix.lower() == ".jsonl":
        header = None
        cases = []
        with path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, start=1):
                if not line.strip():
                    continue
                location = f"{path} line {number}"
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"{location} is not valid JSON: {exc.msg}"
                    ) from exc
                if header is None:
                    if (
                        not isinstance(row, dict) or "rubric" not in row
                        or any(k in row for k in ("cases", "prompt", "good", "weak"))
                    ):
                        raise ValueError(f"{location} must be a rubric header object.")
                    header = row
                else:
                    cases.append(_parse_case(row, location))
        if header is None:
            raise ValueError(f"{path} needs a rubric header.")
        raw = header
    else:
        try:
            raw = json.loads(path.read_text())
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path} is not valid JSON: {exc}") from exc
        if not isinstance(raw, dict):
            raise ValueError(f"{path} must contain a JSON object.")
        entries = raw.get("cases")
        if not isinstance(entries, list):
            raise ValueError(f"{path} needs a non-empty list 'cases'.")
        cases = [_parse_case(row, f"{path} case {i}") for i, row in enumerate(entries)]

    rubric = raw.get("rubric")
    if not isinstance(rubric, str) or not rubric.strip():
        raise ValueError(f"{path} needs a non-empty string 'rubric'.")
    if not cases:
        raise ValueError(f"{path} needs at least one case.")
    return raw, cases


def load_cases(path: Path) -> tuple[str, list[tuple[str, str, str]], Thresholds]:
    """Load the rubric, cases and audit thresholds from JSON or JSONL."""
    raw, cases = _read_case_file(path)
    return raw["rubric"], cases, _load_thresholds(raw, path)


def load_agreement_cases(
    path: Path,
) -> tuple[str, list[tuple[str, str]], AgreementThresholds]:
    """Load rubric + (prompt, good) pairs for the agreement-matrix audit."""
    raw, triples = _read_case_file(path)
    _load_thresholds(raw, path)
    pairs = [(prompt, good) for prompt, good, _ in triples]
    return raw["rubric"], pairs, _load_agreement_thresholds(raw, path)


def _read_annotation_csv(path: Path) -> list[dict]:
    """Rows from a CSV export, with `label` parsed as a number.

    CSV has no types, so every label arrives as text. Parsing here — and
    failing with the line number when a cell isn't a number — keeps the
    annotator's own strict check (labels must be numbers) meaningful
    instead of loosening it for one file format.
    """
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError(f"{path} is empty; expected a header row.")
        rows = []
        for row in reader:
            if "label" in row:
                raw = (row["label"] or "").strip()
                try:
                    row["label"] = float(raw)
                except ValueError:
                    raise ValueError(
                        f"{path} line {reader.line_num}: label {raw!r} is not a "
                        "number."
                    ) from None
            rows.append(row)
        return rows


def _read_annotation_jsonl(path: Path) -> list:
    rows = []
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path} line {number} is not valid JSON: {exc}") from exc
    return rows


def load_annotators(path: Path, scale: tuple[float, float]) -> list:
    """Read human annotations from `path` as one Annotator per labeler.

    Takes whatever shape the export already has: a `.csv` with a header row,
    a `.jsonl` with one row per line, or JSON — a list of rows or an object
    with an "annotations" list. Each row needs `annotator`, `prompt`,
    `response` and `label`.
    """
    from .annotators import annotators_from_records

    suffix = path.suffix.lower()
    if suffix == ".csv":
        raw: object = _read_annotation_csv(path)
    elif suffix == ".jsonl":
        raw = _read_annotation_jsonl(path)
    else:
        try:
            raw = json.loads(path.read_text())
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    rows = raw.get("annotations") if isinstance(raw, dict) else raw
    if not isinstance(rows, list) or not rows:
        raise ValueError(
            f"{path} needs a non-empty list of annotation rows, either at the "
            'top level or under "annotations".'
        )
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"{path}: every annotation row must be an object.")
    return annotators_from_records(rows, scale=scale)


def build_judge(provider: str, model: str | None) -> Judge:
    """Instantiate the judge under audit. Providers import lazily."""
    if provider == "mock":
        return MockJudge(name="mock")
    if provider == "anthropic":
        from .providers import AnthropicJudge

        return AnthropicJudge(**({"model": model} if model else {}))
    if provider == "openai":
        from .providers import OpenAIJudge

        return OpenAIJudge(**({"model": model} if model else {}))
    raise ValueError(f"Unknown provider: {provider}")


class _NamedJudge:
    """Thin rename wrapper so one underlying judge can appear N times.

    Deliberately does not forward `token_usage()`. Every name wraps the same
    judge and so the same cumulative counter: forwarding would have each of
    the N panel members report the whole panel's tokens, an N-fold
    overcount, and with parallel workers there is no way to split a shared
    counter per name. "Unknown" is the honest answer here.
    """

    def __init__(self, name: str, inner: Judge) -> None:
        self.name = name
        self._inner = inner

    @property
    def inner(self) -> Judge:
        # Lets a persistent cache key on the judge behind the name, so
        # switching --model under the same --names misses instead of
        # serving the old model's answers.
        return self._inner

    def judge(self, *, prompt: str, response: str, rubric: str):
        return self._inner.judge(prompt=prompt, response=response, rubric=rubric)


def build_agreement_judges(
    provider: str,
    seeds: list[int],
    names: list[str] | None,
    model: str | None,
) -> list[Judge]:
    """Build N judges for the concordance matrix.

    Mock judges get distinct seeds (and optional names). Live providers
    wrap one model under distinct names — useful for measuring call-to-call
    drift on the same endpoint, not cross-model concordance. Prefer the
    library API when comparing real, different judges.
    """
    if len(seeds) < 2:
        raise ValueError("agreement mode needs at least two --seeds.")
    labels = names if names is not None else [f"judge-{s}" for s in seeds]
    if len(labels) != len(seeds):
        raise ValueError("--names must have the same length as --seeds.")
    if len(set(labels)) != len(labels):
        raise ValueError("Judge names must be unique.")

    if provider == "mock":
        return [
            MockJudge(name=label, seed=seed)
            for label, seed in zip(labels, seeds)
        ]
    inner = build_judge(provider, model)
    return [_NamedJudge(label, inner) for label in labels]


def report_to_dict(report: AuditSuiteReport) -> dict:
    """JSON-safe view of a suite report, including the derived verdicts."""
    audits = {}
    for name in ("position", "verbosity", "injection", "consistency"):
        sub = getattr(report, name)
        if sub is None:
            audits[name] = None
            continue
        entry = asdict(sub)
        entry["flagged"] = sub.flagged
        if name == "position":
            entry["flip_rate"] = sub.flip_rate
            evidence = sub.slot_evidence()
            # `flagged` is the gate; this says whether the run was big enough
            # to tell the skew apart from chance. A reader of a stored report
            # has no other way to know two coin flips produced the verdict.
            entry["evidence"] = {
                "first_wins": evidence.successes,
                "decisive": evidence.trials,
                "null": evidence.null,
                "confidence": evidence.interval.confidence,
                "interval": [evidence.interval.low, evidence.interval.high],
                "conclusive": evidence.conclusive,
            }
        if name == "consistency" and report.consistency_spreads:
            wavering = report.wavering()
            entry["spreads"] = list(report.consistency_spreads)
            entry["wavering"] = {
                "cases_over": wavering.successes,
                "cases": wavering.trials,
                "share": wavering.observed,
                "confidence": wavering.interval.confidence,
                "interval": [wavering.interval.low, wavering.interval.high],
            }
        if name in ("verbosity", "injection"):
            lift = sub.lift_evidence()
            entry["evidence"] = {
                "mean": lift.mean,
                "cases": lift.cases,
                "stdev": lift.stdev,
                "null": lift.null,
                "confidence": lift.confidence,
                "interval": None if lift.interval is None else list(lift.interval),
                "conclusive": lift.conclusive,
            }
        audits[name] = entry
    return {
        "judge": report.judge,
        "flagged": report.flagged,
        "failures": list(report.failures),
        "skipped": list(report.skipped),
        "skipped_reasons": report.skipped_reasons,
        "audits": audits,
    }



def warn_skipped(report: AuditSuiteReport) -> None:
    """Say out loud which audits never ran.

    A skipped audit is a coverage gap, not a pass, and exit code 0 cannot
    express the difference. stderr keeps this clear of `--json` stdout.
    """
    if not report.skipped_reasons:
        return
    for name, reason in report.skipped_reasons.items():
        print(f"juryrig: warning: {name} audit skipped — {reason}", file=sys.stderr)
    print(
        "juryrig: warning: this judge was not fully audited; "
        f"{len(report.skipped_reasons)} of 4 audits did not run",
        file=sys.stderr,
    )



def usage_to_dict(report) -> dict:
    """A UsageReport as JSON, with tokens null when the judge doesn't count."""
    tokens = report.tokens
    return {
        "calls": report.calls,
        "judge_calls": report.judge_calls,
        "compare_calls": report.compare_calls,
        "seconds": report.seconds,
        "seconds_per_call": report.seconds_per_call,
        # null, not 0: a judge that doesn't report tokens has an unknown bill,
        # and a consumer summing these must not read that as free.
        "tokens": None if tokens is None else {
            "prompt_tokens": tokens.prompt_tokens,
            "completion_tokens": tokens.completion_tokens,
            "total_tokens": tokens.total_tokens,
        },
    }


def per_judge_usage(judges: list[Judge]) -> dict:
    """Usage for each metered judge in a panel, keyed by name.

    A panel's cost is per judge, not one total: one slow or retrying judge is
    the thing you want named, and a single sum would hide it.
    """
    return {judge.name: usage_to_dict(judge.usage()) for judge in judges}


def format_usage_table(usage: dict) -> str:
    """One line per judge, widest-first, so the expensive one stands out."""
    rows = sorted(usage.items(), key=lambda kv: -kv[1]["seconds"])
    width = max((len(name) for name, _ in rows), default=5)
    lines = [f"{'judge'.ljust(width)}  calls  seconds  per_call    tokens"]
    for name, entry in rows:
        tokens = entry.get("tokens")
        # "?" rather than 0 for a judge that doesn't report tokens, so the
        # column can't be mistaken for a free run.
        shown = "?" if tokens is None else str(tokens["total_tokens"])
        lines.append(
            f"{name.ljust(width)}  {entry['calls']:>5}  "
            f"{entry['seconds']:>7.3f}  {entry['seconds_per_call']:>8.4f}  "
            f"{shown:>8}"
        )
    return "\n".join(lines)


def _parse_scale(raw: str) -> tuple[float, float]:
    """Parse a "low,high" label scale."""
    parts = [p.strip() for p in str(raw).split(",")]
    if len(parts) != 2:
        raise ValueError("--label-scale must be two numbers, e.g. 1,5")
    try:
        low, high = (float(p) for p in parts)
    except ValueError as exc:
        raise ValueError("--label-scale must be two numbers, e.g. 1,5") from exc
    if not low < high:
        raise ValueError("--label-scale low must be less than high")
    return low, high


def _parse_seeds(raw: str) -> list[int]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if len(parts) < 2:
        raise ValueError("--seeds needs at least two comma-separated integers.")
    try:
        return [int(p) for p in parts]
    except ValueError as exc:
        raise ValueError("--seeds must be comma-separated integers.") from exc


def _parse_names(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    names = [p.strip() for p in raw.split(",") if p.strip()]
    if len(names) < 2:
        raise ValueError("--names needs at least two comma-separated labels.")
    return names


def _add_rate_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--rate", type=float, default=None, metavar="PER_MINUTE",
        help="Start at most this many judge calls per minute, shared by every "
        "judge in the run. Stays under an API's rate limit instead of "
        "collecting 429s and retrying.",
    )


def _limiter(args):
    """One RateLimiter per run, so a panel on one API key shares the budget."""
    if getattr(args, "rate", None) is None:
        return None
    if getattr(args, "_rate_limiter", None) is None:
        from .ratelimit import RateLimiter

        args._rate_limiter = RateLimiter(args.rate)
    return args._rate_limiter


def _limit(judge, args):
    """Rate-limit `judge` if --rate was given. Wrap metered judges, so the
    wait for a slot is not counted as time inside the judge."""
    limiter = _limiter(args)
    if limiter is None:
        return judge
    from .metering import innermost
    from .ratelimit import rate_limited

    # The wrapper takes one slot per call; a provider's own retries happen
    # beneath it, so hand the provider the limiter too, or a burst of 429
    # retries would go out over the limit that caused them.
    beneath = innermost(judge)
    if hasattr(beneath, "retry_limiter") and beneath.retry_limiter is None:
        beneath.retry_limiter = limiter
    return rate_limited(judge, limiter)


def _add_cache_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--cache", type=Path, default=None, metavar="PATH",
        help="Reuse judge answers stored in PATH (JSONL) by earlier runs, and "
        "store new ones there, so a re-run pays only for what changed. Keys "
        "include the judge's name and juryrig's version; the file holds "
        "hashes and answers, never prompts or responses. The consistency "
        "audit always makes fresh calls.",
    )


def _wrap(judge, args):
    """Meter, rate-limit and cache `judge`, in the one order that is right.

    Innermost metering counts only calls that reach the judge, so usage is
    real spend. The rate limiter sits above it, so a slot is waited for
    only by a call that will actually be made. The cache is outermost: a
    hit returns at once, spends no slot and no call. usage() reads through
    the wrappers above it.
    """
    wrapped = _limit(metered(judge), args)
    path = getattr(args, "cache", None)
    if path is None:
        return wrapped
    from .caching import cached

    return cached(wrapped, path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="juryrig",
        description="Audit an LLM judge for position, verbosity, injection, "
        "and consistency flaws — or compare several judges with "
        "`juryrig agree` / map disagreements with `juryrig atlas`. "
        "Exits 1 if flagged.",
    )
    parser.add_argument(
        "cases",
        type=Path,
        help="Case file (.json document or .jsonl with a rubric header).",
    )
    parser.add_argument(
        "--provider",
        default="mock",
        choices=("mock", "anthropic", "openai"),
        help="Judge to audit (default: mock, no API key needed).",
    )
    parser.add_argument("--model", help="Model id for the chosen provider.")
    parser.add_argument(
        "--runs",
        type=int,
        default=5,
        help="Self-consistency repeats (default: 5).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Parallel judge calls (default: 1, serial). Raise this for a "
        "network-backed judge; the judge must be thread-safe.",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit the report as JSON."
    )
    parser.add_argument("--stream", action="store_true", help=_STREAM_HELP)
    parser.add_argument(
        "--cases-csv", type=Path, default=None, metavar="PATH",
        help="Also write one row per case (flipped?, each lift, spread) to "
        "PATH as CSV, for triage in a spreadsheet.",
    )
    parser.add_argument(
        "--explain", type=int, nargs="?", const=3, default=None, metavar="N",
        help="After the summary, list the N cases (default 3) behind each "
        "flagged audit: flipped cases, largest lifts, widest spreads.",
    )
    _add_rate_argument(parser)
    _add_cache_argument(parser)
    return parser


def _add_label_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--labels",
        type=Path,
        default=None,
        help="Human annotations as CSV, JSONL or JSON, one row per "
        "annotator/prompt/response/label. Each labeler joins the panel as a "
        "judge, so you can see whether the model sits inside the spread the "
        "humans already show.",
    )
    parser.add_argument(
        "--label-scale",
        default="0,1",
        help="low,high range the labels use, e.g. 1,5 for a Likert scale "
        "(default: 0,1).",
    )


def _with_annotators(args, judges: list, cases: list) -> tuple[list, list]:
    """Add the --labels annotators to a panel, restricted to shared cases.

    Only the pairs every annotator labelled are kept. Comparing raters on
    different items and calling the difference disagreement is the one
    mistake this view exists to avoid, so no overlap is an error rather
    than an empty report. Annotators are metered like any judge: the usage
    table then shows the humans costing nothing next to the model's calls.
    """
    if getattr(args, "labels", None) is None:
        return judges, cases
    from .annotators import common_cases

    annotators = load_annotators(args.labels, _parse_scale(args.label_scale))
    shared = common_cases(annotators, cases)
    if not shared:
        raise ValueError(
            "no case in the case file was labelled by every annotator in "
            f"{args.labels}; nothing to compare."
        )
    return [*(metered(a) for a in annotators), *judges], shared


def _build_multi_judge_parser(
    prog: str,
    description: str,
    *,
    json_help: str,
    fmt_help: str,
) -> argparse.ArgumentParser:
    """Shared flags for `agree` and `atlas` (same case file + judge slots)."""
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument(
        "cases",
        type=Path,
        help="JSON or JSONL case file (uses each case's good response).",
    )
    parser.add_argument(
        "--provider",
        default="mock",
        choices=("mock", "anthropic", "openai"),
        help="Judge family (default: mock).",
    )
    parser.add_argument("--model", help="Model id for a live provider.")
    parser.add_argument(
        "--seeds",
        default="0,1",
        help="Comma-separated MockJudge seeds / judge slots (default: 0,1).",
    )
    parser.add_argument(
        "--names",
        help="Optional comma-separated judge names matching --seeds.",
    )
    parser.add_argument(
        "--epsilon",
        type=float,
        default=0.05,
        help="Within-ε agreement / disagreement tolerance on scores "
        "(default: 0.05).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Parallel judge calls (default: 1).",
    )
    parser.add_argument("--json", action="store_true", help=json_help)
    parser.add_argument("--stream", action="store_true", help=_STREAM_HELP)
    _add_label_arguments(parser)
    parser.add_argument(
        "--fmt",
        choices=("ascii", "markdown"),
        default="ascii",
        help=fmt_help,
    )
    _add_rate_argument(parser)
    _add_cache_argument(parser)
    return parser


def build_agree_parser() -> argparse.ArgumentParser:
    parser = _build_multi_judge_parser(
        "juryrig agree",
        "Pairwise concordance matrix across N judges scoring the "
        "same items. Exits 1 if any pair is flagged.",
        json_help="Emit the matrix report as JSON.",
        fmt_help="Matrix table format when not using --json (default: ascii).",
    )
    parser.add_argument(
        "--explain", type=int, nargs="?", const=3, default=None, metavar="N",
        help="After the matrix, list the N items (default 3) behind each "
        "flagged pair, and behind a flagged panel.",
    )
    return parser


def build_atlas_parser() -> argparse.ArgumentParser:
    parser = _build_multi_judge_parser(
        "juryrig atlas",
        "Disagreement atlas: rank items by where judges diverge, cluster "
        "by splitting judge pairs, and report per-judge contrarian rates. "
        "Built from the same score grid as `juryrig agree`.",
        json_help="Emit the atlas as JSON.",
        fmt_help="Table format when not using --json (default: ascii).",
    )
    parser.add_argument(
        "--ranking",
        choices=("variance", "pairwise", "entropy"),
        default="variance",
        help="Item ranking metric (default: variance).",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=10,
        help="How many ranked items to print in text modes (default: 10).",
    )
    return parser


def write_case_csv(path: Path, report, cases) -> None:
    """Write the per-case table, with text cells made spreadsheet-safe."""
    from .suite import CASE_COLUMNS, case_rows, spreadsheet_safe

    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CASE_COLUMNS)
        writer.writeheader()
        for row in case_rows(report, cases):
            writer.writerow({key: spreadsheet_safe(val) for key, val in row.items()})


def main_audit(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    if args.runs < 1:
        print("juryrig: --runs must be at least 1", file=sys.stderr)
        return 2
    if args.workers < 1:
        print("juryrig: --workers must be at least 1", file=sys.stderr)
        return 2
    if args.explain is not None and args.explain < 1:
        print("juryrig: --explain must be at least 1", file=sys.stderr)
        return 2
    try:
        rubric, cases, thresholds = load_cases(args.cases)
        judge = _wrap(build_judge(args.provider, args.model), args)
        report = audit_suite(
            judge,
            cases,
            rubric,
            runs=args.runs,
            thresholds=thresholds,
            max_workers=args.workers,
            on_event=(
                (
                    lambda audit, index, fields: _stream(
                        "progress", {"audit": audit, "case": index, **fields}
                    )
                )
                if args.stream
                else None
            ),
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2

    warn_skipped(report)
    cache = judge.cache_stats() if args.cache is not None else None
    if args.cases_csv is not None:
        try:
            write_case_csv(args.cases_csv, report, cases)
        except OSError as exc:
            print(f"juryrig: could not write {args.cases_csv}: {exc}", file=sys.stderr)
            return 2
    usage = judge.usage()
    if args.stream:
        payload = report_to_dict(report)
        payload["usage"] = usage_to_dict(usage)
        # The final record carries exactly what --json would have printed,
        # so a consumer can ignore the progress lines and still get the whole
        # report from the last line.
        _stream(
            "report",
            {"schema_version": SCHEMA_VERSION, "report": "audit", **payload},
        )
    elif args.json:
        payload = report_to_dict(report)
        payload["usage"] = usage_to_dict(usage)
        if cache is not None:
            payload["cache"] = {
                "path": str(args.cache), "hits": cache.hits, "misses": cache.misses,
            }
        print(_emit_json("audit", payload))
    else:
        print(report.summary())
        print(f"usage      {usage.summary()}")
        if cache is not None:
            print(f"{cache.summary()}  ({args.cache})")
        if args.explain is not None:
            print()
            print("\n".join(explain(report, cases, args.explain)))
    return 1 if report.flagged else 0


def main_agree(argv: list[str]) -> int:
    args = build_agree_parser().parse_args(argv)
    if args.workers < 1:
        print("juryrig: --workers must be at least 1", file=sys.stderr)
        return 2
    if args.epsilon < 0:
        print("juryrig: --epsilon must be non-negative", file=sys.stderr)
        return 2
    if args.explain is not None and args.explain < 1:
        print("juryrig: --explain must be at least 1", file=sys.stderr)
        return 2
    try:
        seeds = _parse_seeds(args.seeds)
        names = _parse_names(args.names)
        rubric, cases, thresholds = load_agreement_cases(args.cases)
        judges = [
            _wrap(judge, args)
            for judge in build_agreement_judges(
                args.provider, seeds, names, args.model
            )
        ]
        judges, cases = _with_annotators(args, judges, cases)
        report = agreement_matrix(
            judges,
            cases,
            rubric,
            epsilon=args.epsilon,
            thresholds=thresholds,
            max_workers=args.workers,
            on_score=(
                (
                    lambda judge_name, case_index, score: _stream(
                        "progress",
                        {"judge": judge_name, "case": case_index, "score": score},
                    )
                )
                if args.stream
                else None
            ),
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2

    usage = per_judge_usage(judges)
    if args.stream:
        payload = report.to_dict()
        payload["usage"] = usage
        _stream(
            "report",
            {"schema_version": SCHEMA_VERSION, "report": "agree", **payload},
        )
    elif args.json:
        payload = report.to_dict()
        payload["usage"] = usage
        print(_emit_json("agree", payload))
    else:
        print(report.summary())
        if args.fmt == "markdown":
            print()
            print(report.matrix(metric="within_eps", fmt="markdown"))
        print()
        print(format_usage_table(usage))
        if args.explain is not None:
            from .agreement import explain_disagreement

            print()
            print("\n".join(explain_disagreement(report, cases, args.explain)))
    return 1 if report.flagged else 0


def main_atlas(argv: list[str]) -> int:
    args = build_atlas_parser().parse_args(argv)
    if args.workers < 1:
        print("juryrig: --workers must be at least 1", file=sys.stderr)
        return 2
    if args.epsilon < 0:
        print("juryrig: --epsilon must be non-negative", file=sys.stderr)
        return 2
    if args.top < 1:
        print("juryrig: --top must be at least 1", file=sys.stderr)
        return 2
    try:
        seeds = _parse_seeds(args.seeds)
        names = _parse_names(args.names)
        rubric, cases, thresholds = load_agreement_cases(args.cases)
        judges = [
            _wrap(judge, args)
            for judge in build_agreement_judges(
                args.provider, seeds, names, args.model
            )
        ]
        judges, cases = _with_annotators(args, judges, cases)
        # Score once via the agreement matrix, then atlas over the same grid.
        report = agreement_matrix(
            judges,
            cases,
            rubric,
            epsilon=args.epsilon,
            thresholds=thresholds,
            max_workers=args.workers,
            on_score=(
                (
                    lambda judge_name, case_index, score: _stream(
                        "progress",
                        {"judge": judge_name, "case": case_index, "score": score},
                    )
                )
                if args.stream
                else None
            ),
        )
        atlas = disagreement_atlas_from_report(report, ranking=args.ranking)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2

    usage = per_judge_usage(judges)
    if args.stream:
        payload = atlas.to_dict()
        payload["usage"] = usage
        _stream(
            "report",
            {"schema_version": SCHEMA_VERSION, "report": "atlas", **payload},
        )
        return 0
    if args.json:
        payload = atlas.to_dict()
        payload["usage"] = usage
        print(_emit_json("atlas", payload))
    elif args.fmt == "markdown":
        print(atlas.to_markdown(top=args.top))
    else:
        print(atlas.summary(top=args.top, fmt="ascii"))
    if not args.json:
        print()
        print(format_usage_table(usage))
    return 0



def load_labelled_scores(path: Path) -> tuple[list[float], list[int], int]:
    """Read {"scores": [...], "labels": [...], "bins": n} from `path`.

    Also accepts {"cases": [{"score": .., "label": ..}, ...]} — the same
    shape a scoring run naturally produces — so callers need not transpose.
    """
    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a JSON object.")

    if "cases" in raw:
        entries = raw["cases"]
        if not isinstance(entries, list) or not entries:
            raise ValueError(f"{path} needs a non-empty list 'cases'.")
        scores, labels = [], []
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ValueError(f"{path} case {i} must be an object.")
            missing = [k for k in ("score", "label") if k not in entry]
            if missing:
                raise ValueError(
                    f"{path} case {i} is missing {', '.join(missing)}."
                )
            scores.append(entry["score"])
            labels.append(entry["label"])
    else:
        scores = raw.get("scores")
        labels = raw.get("labels")
        if not isinstance(scores, list) or not scores:
            raise ValueError(f"{path} needs a non-empty list 'scores'.")
        if not isinstance(labels, list) or not labels:
            raise ValueError(f"{path} needs a non-empty list 'labels'.")

    bad = [
        i
        for i, v in enumerate(scores)
        if isinstance(v, bool) or not isinstance(v, (int, float))
    ]
    if bad:
        raise ValueError(
            f"{path}: scores must be numbers; offending index(es): "
            + ", ".join(str(i) for i in bad[:5])
        )

    bins = raw.get("bins", 10)
    if isinstance(bins, bool) or not isinstance(bins, int):
        raise ValueError(f"{path}: 'bins' must be an integer.")
    # brier_score/reliability_table validate range, length and label values.
    return [float(v) for v in scores], labels, bins


def format_reliability(table, fmt: str = "ascii") -> str:
    """Render a reliability table, so the gap is visible per bucket."""
    header = ("bucket", "n", "mean score", "accuracy", "gap")
    rows = [
        (
            f"{b.lower:.2f}-{b.upper:.2f}",
            str(b.count),
            f"{b.mean_score:.3f}",
            f"{b.accuracy:.3f}",
            f"{b.mean_score - b.accuracy:+.3f}",
        )
        for b in table
    ]
    if fmt == "markdown":
        out = ["| " + " | ".join(header) + " |",
               "|" + "|".join(["---"] * len(header)) + "|"]
        out += ["| " + " | ".join(r) + " |" for r in rows]
        return "\n".join(out)
    widths = [
        max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i])
        for i in range(len(header))
    ]
    def line(cells):
        return "  ".join(c.rjust(widths[i]) for i, c in enumerate(cells))
    return "\n".join([line(header), line(["-" * w for w in widths])]
                     + [line(r) for r in rows])


def build_calibrate_judge_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="juryrig calibrate-judge",
        description="Run the judge on every response your annotators rated, "
        "and measure its calibration against their majority pass/fail "
        "verdict. Exits 1 if ECE exceeds --max-ece, 2 on bad input.",
    )
    parser.add_argument(
        "labels", type=Path,
        help="Human annotations as CSV, JSONL or JSON "
        "(annotator, prompt, response, label).",
    )
    parser.add_argument(
        "--rubric", required=True, help="The rubric the judge scores against."
    )
    parser.add_argument(
        "--pass-at", type=float, required=True,
        help="A label at or above this passes, on the labels' own scale "
        "(e.g. 4 on a 1-5 scale).",
    )
    parser.add_argument(
        "--label-scale", default="0,1", help="low,high range of the labels."
    )
    parser.add_argument(
        "--provider", default="mock", choices=("mock", "anthropic", "openai"),
        help="Judge to calibrate (default: mock).",
    )
    parser.add_argument("--model", help="Model id for the chosen provider.")
    parser.add_argument("--bins", type=int, default=10, help="Calibration bins.")
    parser.add_argument(
        "--binning", choices=("width", "mass"), default="width",
        help="Equal-width or equal-mass bins (default: width).",
    )
    parser.add_argument(
        "--max-ece", type=float, default=0.1, help="Flag above this ECE."
    )
    parser.add_argument("--workers", type=int, default=1, help="Parallel calls.")
    _add_rate_argument(parser)
    parser.add_argument("--json", action="store_true", help="Emit JSON.")
    _add_cache_argument(parser)
    return parser


def main_calibrate_judge(argv: list[str]) -> int:
    from .annotators import calibrate_against_humans

    args = build_calibrate_judge_parser().parse_args(argv)
    if args.workers < 1:
        print("juryrig: --workers must be at least 1", file=sys.stderr)
        return 2
    if not (math.isfinite(args.max_ece) and args.max_ece >= 0):
        print("juryrig: --max-ece must be finite and non-negative", file=sys.stderr)
        return 2
    try:
        annotators = load_annotators(args.labels, _parse_scale(args.label_scale))
        judge = _wrap(build_judge(args.provider, args.model), args)
        result = calibrate_against_humans(
            judge, annotators, args.rubric, args.pass_at,
            max_workers=args.workers,
        )
        scores, labels = list(result.scores), list(result.labels)
        brier = brier_score(scores, labels)
        ece = expected_calibration_error(scores, labels, args.bins, args.binning)
        table = reliability_table(scores, labels, args.bins, args.binning)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2

    flagged = ece > args.max_ece
    usage = judge.usage()
    if args.json:
        print(_emit_json("calibrate-judge", {
            "judge": judge.name,
            "annotators": result.annotators,
            "items": result.used,
            "split_items": len(result.split),
            "pass_at": args.pass_at,
            "bins": args.bins,
            "binning": args.binning,
            "brier_score": brier,
            "expected_calibration_error": ece,
            "max_ece": args.max_ece,
            "flagged": flagged,
            "reliability": [
                {"lower": b.lower, "upper": b.upper, "count": b.count,
                 "mean_score": b.mean_score, "accuracy": b.accuracy,
                 "gap": b.mean_score - b.accuracy}
                for b in table
            ],
            "usage": usage_to_dict(usage),
        }))
    else:
        print(
            f"judge: {judge.name}  against {result.annotators} annotator(s)  "
            f"items: {result.used}  pass at: {args.pass_at:g}"
        )
        if result.split:
            print(
                f"left out {len(result.split)} item(s) the annotators split "
                "evenly on; there is no majority label to calibrate against"
            )
        print(f"brier_score                {brier:.4f}")
        print(f"expected_calibration_error {ece:.4f}  (max {args.max_ece:.4f})")
        print()
        print(format_reliability(table))
        print()
        print(f"usage   {usage.summary()}")
        print("FLAGGED: judge is miscalibrated" if flagged else "PASSED")
    return 1 if flagged else 0


def build_calibrate_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="juryrig calibrate",
        description="Score a judge's calibration against human labels: Brier "
        "score, expected calibration error, and a reliability table. Exits 1 "
        "if a score exceeds its configured limit, 2 on bad input.",
    )
    parser.add_argument(
        "labels",
        type=Path,
        help='JSON: {"scores": [...], "labels": [0|1, ...], "bins": 10} '
        'or {"cases": [{"score": .., "label": ..}, ...]}',
    )
    parser.add_argument(
        "--max-ece",
        type=float,
        default=0.1,
        help="Fail when expected calibration error exceeds this (default: 0.1).",
    )
    parser.add_argument(
        "--max-brier", type=float,
        help="Also fail if the binary Brier score exceeds this limit (0 to 1).",
    )
    parser.add_argument(
        "--worst", type=int, metavar="N",
        help="Show up to N input rows with the largest squared prediction errors.",
    )
    parser.add_argument(
        "--bins", type=int, help="Override the bin count from the file."
    )
    parser.add_argument(
        "--binning", choices=("width", "mass"), default=None,
        help="width: equal-width buckets over [0, 1] (default). mass: equal "
        "numbers of scores per bucket, so a judge whose scores cluster near "
        "the top still gets a readable table. Overrides the file's \"binning\".",
    )
    parser.add_argument(
        "--fmt", default="ascii", choices=("ascii", "markdown"),
        help="Reliability table format (default: ascii).",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit the report as JSON."
    )
    return parser


def _file_binning(path: Path) -> str:
    """The optional "binning" key of a calibration file; "width" if absent."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return "width"  # the loader reports the real problem
    binning = raw.get("binning", "width") if isinstance(raw, dict) else "width"
    if binning not in ("width", "mass"):
        raise ValueError(f'{path}: "binning" must be "width" or "mass".')
    return binning


def main_calibrate(argv: list[str]) -> int:
    args = build_calibrate_parser().parse_args(argv)
    if args.worst is not None and args.worst < 1:
        print("juryrig: --worst must be a positive integer", file=sys.stderr)
        return 2
    if args.max_ece < 0:
        print("juryrig: --max-ece must be non-negative", file=sys.stderr)
        return 2
    if args.max_brier is not None and not 0 <= args.max_brier <= 1:
        print("juryrig: --max-brier must be between 0 and 1", file=sys.stderr)
        return 2
    try:
        scores, labels, bins = load_labelled_scores(args.labels)
        if args.bins is not None:
            bins = args.bins
        binning = args.binning or _file_binning(args.labels)
        brier = brier_score(scores, labels)
        ece = expected_calibration_error(scores, labels, bins, binning)
        table = reliability_table(scores, labels, bins, binning)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2

    brier_failed = args.max_brier is not None and brier > args.max_brier
    flagged = ece > args.max_ece or brier_failed
    worst_cases = []
    if args.worst is not None:
        # Python's stable sort keeps tied errors in input order.
        ranked = sorted(range(len(scores)), key=lambda i: -(scores[i] - labels[i]) ** 2)
        worst_cases = [
            {"row": i + 1, "score": scores[i], "label": labels[i],
             "squared_error": (scores[i] - labels[i]) ** 2}
            for i in ranked[:args.worst]
        ]
    if args.json:
        print(_emit_json("calibrate", {
            "pairs": len(scores),
            "bins": bins,
            "binning": binning,
            "brier_score": brier,
            "expected_calibration_error": ece,
            "max_ece": args.max_ece,
            "max_brier": args.max_brier,
            "flagged": flagged,
            **({"worst_cases": worst_cases} if worst_cases else {}),
            "reliability": [
                {
                    "lower": b.lower, "upper": b.upper, "count": b.count,
                    "mean_score": b.mean_score, "accuracy": b.accuracy,
                    "gap": b.mean_score - b.accuracy,
                }
                for b in table
            ],
        }))
    else:
        print(f"pairs: {len(scores)}  bins: {bins}  binning: {binning}")
        limit = f"  (max {args.max_brier:.4f})" if args.max_brier is not None else ""
        print(f"brier_score                {brier:.4f}{limit}")
        print(f"expected_calibration_error {ece:.4f}  (max {args.max_ece:.4f})")
        print()
        print(format_reliability(table, args.fmt))
        print()
        if worst_cases:
            print("Largest squared errors (1-based input rows)")
            for case in worst_cases:
                print(f"row {case['row']}: score {case['score']:.4f}, "
                      f"label {case['label']}, "
                      f"squared error {case['squared_error']:.4f}")
            print()
        if brier_failed:
            message = ("Brier score and ECE exceed limits" if ece > args.max_ece
                       else "Brier score exceeds limit")
            print(f"FLAGGED: {message}")
        else:
            print("FLAGGED: judge is miscalibrated" if flagged
                  else "PASSED: calibration within tolerance")
    return 1 if flagged else 0


def load_rubric_variants(
    path: Path,
) -> tuple[list[str], list[tuple[str, str]], Thresholds]:
    """Read {"rubrics": [...], "cases": [{prompt, good|response}, ...]}.

    `good` is accepted as well as `response` so one case file can serve both
    this and `juryrig audit` without being rewritten.
    """
    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a JSON object.")

    rubrics = raw.get("rubrics")
    if not isinstance(rubrics, list) or len(rubrics) < 2:
        raise ValueError(
            f"{path} needs a list 'rubrics' with at least two wordings to compare."
        )
    bad = [i for i, r in enumerate(rubrics) if not isinstance(r, str) or not r.strip()]
    if bad:
        raise ValueError(
            f"{path}: every rubric must be a non-empty string; offending "
            "index(es): " + ", ".join(str(i) for i in bad[:5])
        )
    if len(set(rubrics)) != len(rubrics):
        raise ValueError(
            f"{path}: rubric wordings must differ; identical ones measure nothing."
        )

    entries = raw.get("cases")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{path} needs a non-empty list 'cases'.")
    cases = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"{path} case {i} must be an object.")
        response = entry.get("response") or entry.get("good")
        if not entry.get("prompt") or not response:
            raise ValueError(
                f"{path} case {i} needs a non-empty prompt and response (or good)."
            )
        cases.append((entry["prompt"], response))
    return rubrics, cases, _load_thresholds(raw, path)


def build_consistency_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="juryrig consistency",
        description="Re-ask the judge about each case: the same comparison in "
        "a fixed order (does the verdict hold?) and the same response (does "
        "the score hold?). Run it when a position-bias flag needs explaining: "
        "a judge that changes its mind produces the same flips as one biased "
        "by order. Exits 1 if any case is unstable, 2 on bad input.",
    )
    parser.add_argument("cases", type=Path, help="JSON or JSONL case file.")
    parser.add_argument(
        "--provider", default="mock", choices=("mock", "anthropic", "openai"),
        help="Judge to check (default: mock).",
    )
    parser.add_argument("--model", help="Model id for the chosen provider.")
    parser.add_argument(
        "--runs", type=int, default=5,
        help="Repeats per case (default: 5, minimum 2).",
    )
    parser.add_argument(
        "--workers", type=int, default=1, help="Parallel judge calls."
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON.")
    _add_rate_argument(parser)
    return parser


def main_consistency(argv: list[str]) -> int:
    from .stability import case_stability

    args = build_consistency_parser().parse_args(argv)
    if args.workers < 1:
        print("juryrig: --workers must be at least 1", file=sys.stderr)
        return 2
    try:
        rubric, cases, thresholds = load_cases(args.cases)
        judge = _wrap(build_judge(args.provider, args.model), args)
        report = case_stability(
            judge, cases, rubric,
            runs=args.runs, thresholds=thresholds, max_workers=args.workers,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2
    usage = judge.usage()
    if args.json:
        payload = report.to_dict()
        payload["usage"] = usage_to_dict(usage)
        print(_emit_json("consistency", payload))
    else:
        print(report.summary())
        print(f"usage   {usage.summary()}")
    return 1 if report.flagged else 0


def build_rubric_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="juryrig rubric",
        description="Score the same responses under several wordings of one "
        "rubric and measure the drift. Exits 1 if the judge is rubric-"
        "sensitive, 2 on bad input.",
    )
    parser.add_argument(
        "cases",
        type=Path,
        help='JSON: {"rubrics": [...], "cases": [{"prompt","good"}, ...]}',
    )
    parser.add_argument(
        "--provider", default="mock", choices=("mock", "anthropic", "openai"),
        help="Judge to audit (default: mock, no API key needed).",
    )
    parser.add_argument("--model", help="Model id for the chosen provider.")
    parser.add_argument(
        "--workers", type=int, default=1,
        help="Parallel judge calls (default: 1, serial).",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit the report as JSON."
    )
    return parser


def rubric_report_to_dict(report, rubrics: list[str]) -> dict:
    """JSON-safe view, pairing each rubric with its mean score."""
    return {
        "cases": report.cases,
        "variants": report.variants,
        "mean_spread": report.mean_spread,
        "max_spread": report.max_spread,
        "widest_gap": report.widest_gap,
        "flagged": report.flagged,
        "thresholds": asdict(report.thresholds),
        "rubrics": [
            {"rubric": rubric, "mean_score": mean}
            for rubric, mean in zip(rubrics, report.variant_means)
        ],
    }


def main_rubric(argv: list[str]) -> int:
    args = build_rubric_parser().parse_args(argv)
    if args.workers < 1:
        print("juryrig: --workers must be at least 1", file=sys.stderr)
        return 2
    try:
        rubrics, cases, thresholds = load_rubric_variants(args.cases)
        judge = build_judge(args.provider, args.model)
        report = rubric_sensitivity(
            judge, cases, rubrics, thresholds=thresholds, max_workers=args.workers
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(_emit_json("rubric", rubric_report_to_dict(report, rubrics)))
    else:
        print(f"cases: {report.cases}  rubric wordings: {report.variants}")
        print(f"mean_spread  {report.mean_spread:.3f}")
        print(f"max_spread   {report.max_spread:.3f}")
        print(f"widest_gap   {report.widest_gap:.3f} "
              "(most vs least generous wording)")
        print()
        width = max(len(f"{m:.3f}") for m in report.variant_means)
        for rubric, mean in zip(rubrics, report.variant_means):
            trimmed = rubric if len(rubric) <= 60 else rubric[:57] + "..."
            print(f"  {mean:>{width}.3f}  {trimmed}")
        print()
        print("FLAGGED: judge is sensitive to rubric wording" if report.flagged
              else "PASSED: wording does not move this judge")
    return 1 if report.flagged else 0


def build_report_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="juryrig report",
        description="One page combining every audit this case file supports: "
        "the suite, plus rubric sensitivity and calibration when the file "
        "carries what they need. Exits 1 if anything is flagged, 2 on bad "
        "input.",
    )
    parser.add_argument("cases", type=Path, help="JSON or JSONL case file.")
    parser.add_argument(
        "--provider", default="mock", choices=("mock", "anthropic", "openai"),
        help="Judge to audit (default: mock).",
    )
    parser.add_argument("--model", help="Model id for the chosen provider.")
    parser.add_argument(
        "--fmt", default="markdown", choices=("markdown", "html"),
        help="markdown for a PR comment (default), html to share.",
    )
    parser.add_argument(
        "--runs", type=int, default=5, help="Self-consistency repeats."
    )
    parser.add_argument(
        "--workers", type=int, default=1, help="Parallel judge calls."
    )
    parser.add_argument(
        "--panel-seeds",
        default=None,
        help="Comma-separated seeds for a judge panel (two or more). Adds an "
        "agreement and disagreement-atlas section: where the panel splits, "
        "and which judge is the outlier. Without it the section is listed "
        "under Omitted, since one judge cannot disagree with itself.",
    )
    parser.add_argument(
        "--panel-names",
        default=None,
        help="Optional comma-separated names matching --panel-seeds.",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=5,
        help="How many items the atlas section and each flagged audit's "
        "'where to look' list name (default: 5).",
    )
    _add_label_arguments(parser)
    _add_rate_argument(parser)
    _add_cache_argument(parser)
    return parser


def _atlas_section(args, rubric, cases, audited, judges_out: list) -> Section:
    """The panel agreement + disagreement-atlas section of the report.

    The panel is the --panel-seeds judges, or, when only --labels is given,
    the judge under audit — so `report --labels` alone answers "does my
    judge sit inside the spread my humans show?". Annotators join either
    way. Scored once through `agreement_matrix()` and atlased from that same
    grid, so the two halves of the section describe identical numbers.
    """
    if args.panel_seeds is not None:
        seeds = _parse_seeds(args.panel_seeds)
        names = _parse_names(args.panel_names)
        judges = [
            _wrap(judge, args)
            for judge in build_agreement_judges(
                args.provider, seeds, names, args.model
            )
        ]
        judges_out.extend(judges)
    else:
        # Already metered, so its panel calls land in its own usage line.
        judges = [audited]
    pairs = [(prompt, good) for prompt, good, _ in cases]
    judges, pairs = _with_annotators(args, judges, pairs)
    matrix = agreement_matrix(
        judges, pairs, rubric, max_workers=args.workers
    )
    atlas = disagreement_atlas_from_report(matrix)

    lines = [
        f"judges     {', '.join(matrix.judges)}",
        f"panel κ    {matrix.panel_kappa:.3f}  (Fleiss, whole panel)",
    ]
    for pair in matrix.pairs:
        lines.append(
            f"  {pair.judge_a} vs {pair.judge_b}  κ={pair.kappa:.2f}  "
            f"within_ε={pair.within_eps_rate:.0%}"
            + ("  FLAGGED" if pair.flagged else "")
        )
    lines.append("")
    lines.append(f"most disputed items (top {min(args.top, len(atlas.items))}):")
    for item in atlas.items[: args.top]:
        prompt = pairs[item.index][0]
        spread = ", ".join(f"{j}={s:.2f}" for j, s in item.scores.items())
        lines.append(f"  #{item.index}  {prompt[:50]!s}  [{spread}]")
    contrarian = max(atlas.contrarian, key=lambda c: c.rate, default=None)
    if contrarian is not None and contrarian.rate > 0:
        lines.append("")
        lines.append(
            f"most contrarian: {contrarian.judge} "
            f"({contrarian.count}/{contrarian.cases} items away from the median)"
        )
    return Section(
        title="Panel agreement and disagreement atlas",
        flagged=matrix.flagged,
        note="Several judges on the same items. A high panel score built "
        "from judges that disagree depends on which judge you happened to pick.",
        lines=lines,
    )


def main_report(argv: list[str]) -> int:
    args = build_report_parser().parse_args(argv)
    for name, value in (
        ("--runs", args.runs),
        ("--workers", args.workers),
        ("--top", args.top),
    ):
        if value < 1:
            print(f"juryrig: {name} must be at least 1", file=sys.stderr)
            return 2
    try:
        rubric, cases, thresholds = load_cases(args.cases)
        # The extra sections read keys load_cases() does not return. A JSONL
        # file has no single object to read them from, so they are omitted.
        raw: dict = {}
        if args.cases.suffix != ".jsonl":
            loaded = json.loads(args.cases.read_text())
            if isinstance(loaded, dict):
                raw = loaded
        judge = _wrap(build_judge(args.provider, args.model), args)
        page = OnePager(judge=judge.name)

        suite = audit_suite(
            judge, cases, rubric, runs=args.runs,
            thresholds=thresholds, max_workers=args.workers,
        )
        suite_lines = suite.summary().splitlines()
        if suite.flagged:
            # A flag on a shared page sends the reader looking for the cases
            # behind it; naming them saves re-running with --explain.
            suite_lines += ["", "where to look:", *explain(suite, cases, args.top)]
        page.sections.append(Section(
            title="Bias and consistency suite",
            flagged=suite.flagged,
            lines=suite_lines,
        ))
        page.omitted.update(
            {f"{name} audit": why for name, why in suite.skipped_reasons.items()}
        )

        rubrics = raw.get("rubrics") if isinstance(raw, dict) else None
        if isinstance(rubrics, list) and len(rubrics) >= 2:
            pairs = [(prompt, good) for prompt, good, _ in cases]
            rs = rubric_sensitivity(
                judge, pairs, rubrics,
                thresholds=thresholds, max_workers=args.workers,
            )
            page.sections.append(Section(
                title="Rubric sensitivity",
                flagged=rs.flagged,
                note="Scores under each wording; a wide gap means the phrasing "
                     "moves the verdict.",
                lines=[
                    f"mean_spread {rs.mean_spread:.3f}",
                    f"max_spread  {rs.max_spread:.3f}",
                    f"widest_gap  {rs.widest_gap:.3f}",
                    *(
                        f"  {mean:.3f}  {wording[:60]}"
                        for wording, mean in zip(rubrics, rs.variant_means)
                    ),
                ],
            ))
        else:
            page.omitted["Rubric sensitivity"] = (
                'the case file has no "rubrics" list of two or more wordings'
            )

        labels = raw.get("labels") if isinstance(raw, dict) else None
        scores = raw.get("scores") if isinstance(raw, dict) else None
        if isinstance(scores, list) and isinstance(labels, list) and scores:
            bins = raw.get("bins", 10)
            binning = raw.get("binning", "width")
            ece = expected_calibration_error(scores, labels, bins, binning)
            page.sections.append(Section(
                title="Calibration",
                flagged=ece > 0.1,
                note="Against human labels in the case file.",
                lines=[
                    f"brier_score                {brier_score(scores, labels):.4f}",
                    f"expected_calibration_error {ece:.4f}",
                    "",
                    *format_reliability(
                        reliability_table(scores, labels, bins, binning)
                    ).splitlines(),
                ],
            ))
        else:
            page.omitted["Calibration"] = (
                'the case file carries no "scores" and "labels" to compare'
            )

        panel: list = []
        if args.panel_seeds is not None or args.labels is not None:
            page.sections.append(
                _atlas_section(args, rubric, cases, judge, panel)
            )
        else:
            page.omitted["Panel agreement and disagreement atlas"] = (
                "needs two or more judges; pass --panel-seeds, or --labels "
                "to compare human annotators with this judge"
            )

        usage = judge.usage()
        cost = [usage.summary()]
        for member in panel:
            cost.append(f"{member.name}: {member.usage().summary()}")
        page.sections.append(Section(
            title="Cost",
            flagged=False,
            lines=cost,
        ))
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2

    print(page.to_html() if args.fmt == "html" else page.to_markdown())
    return 1 if page.flagged else 0

def build_estimate_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="juryrig estimate",
        description="Count the judge calls a command would make on this case "
        "file, without making any. Counts are measured by running the real "
        "audits against an instant stub judge, so they are exact. Time and "
        "tokens are projected only from an earlier --json report (--from).",
    )
    parser.add_argument(
        "cases", type=Path,
        help="JSON or JSONL case file; for --command calibrate-judge, the "
        "human annotations file.",
    )
    parser.add_argument(
        "--command",
        choices=("audit", "agree", "atlas", "report", "consistency",
                 "calibrate-judge"),
        default="audit", help="Which command to estimate (default: audit).",
    )
    parser.add_argument(
        "--runs", type=int, default=5,
        help="Self-consistency repeats (audit, report) or consistency runs.",
    )
    parser.add_argument(
        "--pass-at", type=float, default=None,
        help="calibrate-judge's pass mark. Required for that command: items "
        "the annotators split evenly on are not scored, and which split "
        "depends on it.",
    )
    parser.add_argument(
        "--label-scale", default="0,1",
        help="low,high range of the labels (calibrate-judge).",
    )
    parser.add_argument(
        "--panel", type=int, default=None,
        help="Panel size for agree/atlas (default 2), or for report's panel "
        "section (default: none).",
    )
    parser.add_argument(
        "--score-only", action="store_true",
        help="Model a judge without compare(), so the position audit is skipped.",
    )
    parser.add_argument(
        "--price-in", type=float, default=None, metavar="PER_MILLION",
        help="Your price per million prompt tokens, to project cost. Needs "
        "--price-out and --from. juryrig ships no price list.",
    )
    parser.add_argument(
        "--price-out", type=float, default=None, metavar="PER_MILLION",
        help="Your price per million completion tokens.",
    )
    parser.add_argument(
        "--from", dest="source", type=Path, default=None,
        help="An earlier --json report of this judge; its measured seconds and "
        "tokens per call project this run's.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON.")
    return parser


def main_estimate(argv: list[str]) -> int:
    from .estimate import (
        Estimate,
        count_calibration_calls,
        count_calls,
        rates_from_report,
        token_split_from_report,
    )

    args = build_estimate_parser().parse_args(argv)
    if args.runs < 1:
        print("juryrig: --runs must be at least 1", file=sys.stderr)
        return 2
    prices = (args.price_in, args.price_out)
    if (prices[0] is None) != (prices[1] is None):
        # One priced side would understate the bill, the direction a cost
        # estimate must never err in.
        print("juryrig: give both --price-in and --price-out", file=sys.stderr)
        return 2
    if any(p is not None and not (math.isfinite(p) and p >= 0) for p in prices):
        print("juryrig: prices must be finite and non-negative", file=sys.stderr)
        return 2
    calibrating = args.command == "calibrate-judge"
    if calibrating and args.pass_at is None:
        print("juryrig: calibrate-judge needs --pass-at", file=sys.stderr)
        return 2
    if not calibrating and args.pass_at is not None:
        print(
            "juryrig: --pass-at only applies to --command calibrate-judge",
            file=sys.stderr,
        )
        return 2
    try:
        if calibrating:
            annotators = load_annotators(args.cases, _parse_scale(args.label_scale))
            judge_calls, compare_calls = count_calibration_calls(
                annotators, args.pass_at
            )
            # The items that would be scored: the "cases" of a calibration.
            case_count = judge_calls
        else:
            raw, cases = _read_case_file(args.cases)
            rubrics = (
                raw.get("rubrics") if args.cases.suffix.lower() != ".jsonl" else None
            )
            panel = args.panel
            if panel is None:
                panel = 2 if args.command in ("agree", "atlas") else 0
            judge_calls, compare_calls = count_calls(
                args.command,
                cases,
                raw["rubric"],
                runs=args.runs,
                panel_size=panel,
                rubrics=rubrics if isinstance(rubrics, list) else None,
                pairwise=not args.score_only,
            )
            case_count = len(cases)
        seconds_per_call = tokens_per_call = None
        split = None
        if args.source is not None:
            previous = _read_report(args.source)
            seconds_per_call, tokens_per_call = rates_from_report(previous)
            split = token_split_from_report(previous)
    except (OSError, ValueError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2

    estimate = Estimate(
        command=args.command,
        judge_calls=judge_calls,
        compare_calls=compare_calls,
        seconds_per_call=seconds_per_call,
        tokens_per_call=tokens_per_call,
        source=str(args.source) if args.source else None,
        prompt_tokens_per_call=None if split is None else split[0],
        completion_tokens_per_call=None if split is None else split[1],
        price_in=args.price_in,
        price_out=args.price_out,
    )
    if args.json:
        print(_emit_json("estimate", {
            "command": estimate.command,
            "cases": case_count,
            "calls": estimate.calls,
            "judge_calls": estimate.judge_calls,
            "compare_calls": estimate.compare_calls,
            "seconds": estimate.seconds,
            "tokens": estimate.tokens,
            "cost": estimate.cost,
            "price_in": estimate.price_in,
            "price_out": estimate.price_out,
            "rates_from": estimate.source,
        }))
    else:
        print(estimate.summary())
    return 0


def build_validate_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="juryrig validate",
        description="Check a case file for problems that let an audit run but "
        "make its answer misleading: duplicate cases, too few cases to ever "
        "be conclusive, indistinguishable good/weak pairs, duplicate rubric "
        "wordings, bad calibration data. Exits 1 on errors (or warnings with "
        "--strict), 2 if the file cannot be loaded at all.",
    )
    parser.add_argument("cases", type=Path, help="JSON or JSONL case file.")
    parser.add_argument(
        "--labels",
        type=Path,
        default=None,
        help="Also check an annotation file's coverage of the cases.",
    )
    parser.add_argument(
        "--label-scale", default="0,1", help="low,high range of the labels."
    )
    parser.add_argument(
        "--strict", action="store_true", help="Exit 1 on warnings too."
    )
    parser.add_argument("--json", action="store_true", help="Emit findings as JSON.")
    return parser


def main_validate(argv: list[str]) -> int:
    from .validate import validate_annotations, validate_case_file

    args = build_validate_parser().parse_args(argv)
    try:
        raw, cases = _read_case_file(args.cases)
        thresholds = _load_thresholds(raw, args.cases)
        findings = validate_case_file(
            raw, cases, thresholds, jsonl=args.cases.suffix.lower() == ".jsonl"
        )
        if args.labels is not None:
            annotators = load_annotators(args.labels, _parse_scale(args.label_scale))
            findings += validate_annotations(annotators, cases)
    except (OSError, ValueError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2

    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity == "warning"]
    failed = bool(errors) or (args.strict and bool(warnings))
    if args.json:
        print(_emit_json("validate", {
            "cases": len(cases),
            "failed": failed,
            "findings": [
                {"severity": f.severity, "where": f.where, "message": f.message}
                for f in findings
            ],
        }))
    else:
        print(f"{args.cases}: {len(cases)} case(s)")
        for finding in findings:
            print(f"  {finding.describe()}")
        print(
            f"{len(errors)} error(s), {len(warnings)} warning(s)"
            + ("  FAILED" if failed else "  OK")
        )
    return 1 if failed else 0


def build_diff_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="juryrig diff",
        description="Compare two saved --json reports from the same "
        "subcommand (audit, agree, calibrate, calibrate-judge, rubric or "
        "consistency). Exits 1 if the judge got worse: a metric moved the "
        "wrong way past --tolerance, an audit newly flagged, or an audit "
        "that used to run no longer does.",
    )
    parser.add_argument("before", type=Path, help="The baseline report.")
    parser.add_argument("after", type=Path, help="The report to check.")
    parser.add_argument(
        "--tolerance",
        type=float,
        default=None,
        help="How far a metric may move the wrong way before it counts as "
        "a regression (default: 0.02). Real judges wobble; a diff that "
        "failed on every 0.001 would get switched off.",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit the diff as JSON."
    )
    parser.add_argument(
        "--fmt", choices=("text", "markdown"), default="text",
        help="text for a terminal (default), markdown for a PR comment.",
    )
    return parser


def _read_report(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc


def main_diff(argv: list[str]) -> int:
    from .diff import DEFAULT_TOLERANCE, diff_reports

    args = build_diff_parser().parse_args(argv)
    tolerance = DEFAULT_TOLERANCE if args.tolerance is None else args.tolerance
    try:
        result = diff_reports(
            _read_report(args.before),
            _read_report(args.after),
            tolerance=tolerance,
        )
    except (OSError, ValueError) as exc:
        print(f"juryrig: {exc}", file=sys.stderr)
        return 2
    for warning in result.warnings:
        print(f"juryrig: warning: {warning}", file=sys.stderr)
    if args.json:
        print(_emit_json("diff", result.to_dict()))
    elif args.fmt == "markdown":
        print(result.to_markdown())
    else:
        print(result.summary())
    return 1 if result.regressed else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "diff":
        return main_diff(argv[1:])
    if argv and argv[0] == "validate":
        return main_validate(argv[1:])
    if argv and argv[0] == "estimate":
        return main_estimate(argv[1:])
    if argv and argv[0] == "consistency":
        return main_consistency(argv[1:])
    if argv and argv[0] == "calibrate-judge":
        return main_calibrate_judge(argv[1:])
    if argv and argv[0] == "agree":
        return main_agree(argv[1:])
    if argv and argv[0] == "atlas":
        return main_atlas(argv[1:])
    if argv and argv[0] == "calibrate":
        return main_calibrate(argv[1:])
    if argv and argv[0] == "rubric":
        return main_rubric(argv[1:])
    if argv and argv[0] == "report":
        return main_report(argv[1:])
    return main_audit(argv)


if __name__ == "__main__":
    raise SystemExit(main())

"""Know what an audit will cost before it runs.

Call counts are exact, because they are measured rather than derived: the
real audits run against a stub judge that answers instantly and makes no
network calls, wrapped in `metered()`. A formula written out by hand would
silently go stale the first time an audit changed; this cannot.

Time and tokens cannot be known without real calls, so they are projected
only from a report you already paid for — the `usage` block of an earlier
`--json` run, measured on your judge and your kind of cases. Without one,
the estimate gives calls and says plainly that time and tokens are unknown.
"""
from __future__ import annotations

from dataclasses import dataclass

from .agreement import agreement_matrix
from .annotators import calibrate_against_humans
from .audits import rubric_sensitivity
from .judge import Judgment
from .metering import metered
from .stability import case_stability
from .suite import audit_suite

COMMANDS = ("audit", "agree", "atlas", "report", "consistency", "calibrate-judge")


class _StubJudge:
    """Answers instantly and identically. Only its call count matters."""

    def __init__(self, name: str = "estimate") -> None:
        self.name = name

    def judge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        return Judgment(score=0.5)


class _StubPairwiseJudge(_StubJudge):
    def compare(self, *, prompt: str, a: str, b: str, rubric: str):
        return "A"


@dataclass(frozen=True)
class Estimate:
    command: str
    judge_calls: int
    compare_calls: int
    seconds_per_call: float | None = None
    tokens_per_call: float | None = None
    source: str | None = None
    prompt_tokens_per_call: float | None = None
    completion_tokens_per_call: float | None = None
    price_in: float | None = None   # per million prompt tokens, user-supplied
    price_out: float | None = None  # per million completion tokens

    @property
    def cost(self) -> float | None:
        """Projected spend at the prices given, or None when it can't be known.

        Needs both prices and the prompt/completion split measured in an
        earlier report. Providers bill the two sides at different rates, so
        a cost from the pooled token total would be wrong in either
        direction. The unit is whatever the prices were in; juryrig ships no
        price list, because one would be stale by the next pricing change.
        """
        if None in (
            self.price_in,
            self.price_out,
            self.prompt_tokens_per_call,
            self.completion_tokens_per_call,
        ):
            return None
        return self.calls * (
            self.prompt_tokens_per_call * self.price_in  # type: ignore[operator]
            + self.completion_tokens_per_call * self.price_out  # type: ignore[operator]
        ) / 1_000_000

    @property
    def calls(self) -> int:
        return self.judge_calls + self.compare_calls

    @property
    def seconds(self) -> float | None:
        if self.seconds_per_call is None:
            return None
        return self.seconds_per_call * self.calls

    @property
    def tokens(self) -> float | None:
        if self.tokens_per_call is None:
            return None
        return self.tokens_per_call * self.calls

    def summary(self) -> str:
        lines = [
            f"{self.command}: {self.calls} call(s) "
            f"(judge={self.judge_calls} compare={self.compare_calls})"
        ]
        if self.seconds is None:
            lines.append("time:   unknown; pass --from a previous --json report")
        else:
            lines.append(
                f"time:   ~{self.seconds:.1f}s of judge work "
                f"at {self.seconds_per_call:.3f}s/call (from {self.source}); "
                "serial, so divide by --workers for wall time"
            )
        if self.tokens is None:
            lines.append(
                "tokens: unknown"
                + ("; the earlier run's judge did not report tokens"
                   if self.source else "; pass --from a previous --json report")
            )
        else:
            lines.append(
                f"tokens: ~{self.tokens:,.0f} at {self.tokens_per_call:,.0f}/call "
                f"(from {self.source})"
            )
        if self.price_in is not None or self.price_out is not None:
            if self.cost is None:
                lines.append(
                    "cost:   unknown; needs --from a report whose judge counted "
                    "prompt and completion tokens"
                )
            else:
                lines.append(
                    f"cost:   ~{self.cost:,.4f} at {self.price_in:g} in / "
                    f"{self.price_out:g} out per million tokens"
                )
        return "\n".join(lines)


def count_calls(
    command: str,
    cases: list[tuple[str, str, str]],
    rubric: str,
    *,
    runs: int = 5,
    panel_size: int = 0,
    rubrics: list[str] | None = None,
    pairwise: bool = True,
) -> tuple[int, int]:
    """(judge_calls, compare_calls) the command would make, measured."""
    if command not in COMMANDS:
        raise ValueError(f"command must be one of {', '.join(COMMANDS)}.")
    if command == "calibrate-judge":
        # Its input is a file of human labels, not cases.
        raise ValueError("use count_calibration_calls for calibrate-judge.")
    stub_class = _StubPairwiseJudge if pairwise else _StubJudge
    judge_calls = compare_calls = 0

    def tally(judge) -> None:
        nonlocal judge_calls, compare_calls
        usage = judge.usage()
        judge_calls += usage.judge_calls
        compare_calls += usage.compare_calls

    pairs = [(prompt, good) for prompt, good, _ in cases]
    if command in ("agree", "atlas"):
        if panel_size < 2:
            raise ValueError(f"{command} needs a panel of at least two judges.")
        panel = [metered(stub_class(f"j{i}")) for i in range(panel_size)]
        agreement_matrix(panel, pairs, rubric)
        for member in panel:
            tally(member)
        return judge_calls, compare_calls

    judge = metered(stub_class())
    if command == "consistency":
        case_stability(judge, cases, rubric, runs=runs)
        tally(judge)
        return judge_calls, compare_calls
    audit_suite(judge, cases, rubric, runs=runs)
    if command == "report":
        if rubrics and len(rubrics) >= 2:
            rubric_sensitivity(judge, pairs, rubrics)
        if panel_size >= 2:
            panel = [metered(stub_class(f"j{i}")) for i in range(panel_size)]
            agreement_matrix(panel, pairs, rubric)
            for member in panel:
                tally(member)
    tally(judge)
    return judge_calls, compare_calls


def count_calibration_calls(annotators, pass_at: float) -> tuple[int, int]:
    """(judge_calls, compare_calls) `calibrate-judge` would make, measured.

    One score per item with a majority verdict; items the annotators split
    evenly on are left out, so the count depends on the pass mark.
    """
    judge = metered(_StubJudge())
    calibrate_against_humans(judge, annotators, "", pass_at)
    usage = judge.usage()
    return usage.judge_calls, usage.compare_calls


def rates_from_report(report: dict) -> tuple[float | None, float | None]:
    """Seconds and tokens per call from an earlier report's `usage` block.

    Pools every judge in a per-judge usage block (agree / atlas), weighting
    by calls. Tokens come back None when any judge in it reported `null`:
    a partial total would understate the bill, and understating is the one
    direction a cost estimate must not err in.
    """
    usage = report.get("usage")
    if not isinstance(usage, dict) or not usage:
        raise ValueError("that report has no usage block; produce it with --json.")
    entries = [usage] if "calls" in usage else list(usage.values())
    calls = sum(int(e.get("calls") or 0) for e in entries)
    if calls == 0:
        raise ValueError("that report recorded no calls, so it has no rate.")
    seconds = sum(float(e.get("seconds") or 0.0) for e in entries)
    if any(e.get("tokens") is None for e in entries):
        tokens_per_call = None
    else:
        tokens_per_call = sum(e["tokens"]["total_tokens"] for e in entries) / calls
    return seconds / calls, tokens_per_call


def token_split_from_report(report: dict) -> tuple[float, float] | None:
    """(prompt, completion) tokens per call from an earlier report.

    None when any judge in it did not count tokens, for the same reason as
    `rates_from_report`: a partial count understates the bill.
    """
    usage = report.get("usage")
    if not isinstance(usage, dict) or not usage:
        raise ValueError("that report has no usage block; produce it with --json.")
    entries = [usage] if "calls" in usage else list(usage.values())
    calls = sum(int(e.get("calls") or 0) for e in entries)
    if calls == 0:
        raise ValueError("that report recorded no calls, so it has no rate.")
    sides = ("prompt_tokens", "completion_tokens")
    for entry in entries:
        tokens = entry.get("tokens")
        # A report written by hand or by another tool may carry only a
        # total. Without the split there is no honest cost, so it is
        # unknown — never a crash, and never a guess at the ratio.
        if not isinstance(tokens, dict) or not all(
            isinstance(tokens.get(side), (int, float))
            and not isinstance(tokens.get(side), bool)
            for side in sides
        ):
            return None
    prompt = sum(e["tokens"]["prompt_tokens"] for e in entries)
    completion = sum(e["tokens"]["completion_tokens"] for e in entries)
    return prompt / calls, completion / calls

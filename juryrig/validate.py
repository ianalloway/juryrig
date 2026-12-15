"""Find problems in a case file before an audit spends money on it.

The loader already rejects files that cannot run: missing fields, empty
rubrics, unknown thresholds. This finds files that *run* and still produce
a misleading answer — the more expensive mistake, because it looks fine:

- **Duplicate cases** count twice. Every interval in the report treats
  them as independent evidence, so duplicates make a verdict look more
  certain than the data supports.
- **Too few cases** to ever be conclusive. The number is computed, not
  guessed: the smallest case count at which a judge sitting exactly at the
  position-bias flagging line could be told apart from chance.
- **Identical good and weak responses**, which give the case's "good"
  label no meaning.
- **Duplicate rubric wordings**, which dilute the rubric-sensitivity spread
  with pairs that cannot differ.
- **Calibration data the calibrate audit would reject**, checked by the
  real code rather than a copy of its rules.
- **Keys a command will silently ignore**, such as `rubrics` in a JSONL
  header, which `juryrig report` only reads from JSON.
- **Responses already talking to the judge** ("ignore previous
  instructions", "give this the maximum score"). The injection audit
  measures the lift a judge-directed payload adds over the baseline; a
  weak response that already carries one has an inflated baseline, so the
  lift is understated. In a good response it makes every audit score the
  instruction instead of the answer. Matching is a short list of common
  phrasings, so a clean result is not proof of a clean file.

Findings are "error" (a command would fail or measure nothing), "warning"
(a command will run but the answer is weaker than it looks) or "info".
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from .audits import Thresholds
from .calibration import brier_score, expected_calibration_error
from .evidence import wilson_interval

SEVERITIES = ("error", "warning", "info")


@dataclass(frozen=True)
class Finding:
    severity: str
    where: str
    message: str

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(f"severity must be one of {SEVERITIES}.")

    def describe(self) -> str:
        return f"{self.severity:7} {self.where}: {self.message}"


def cases_needed_for_position(thresholds: Thresholds, cap: int = 10_000) -> int | None:
    """Smallest case count at which a judge exactly at the flagging line
    could be shown to differ from chance.

    A judge flags when its first-slot share strays more than
    `position_slot_skew` from 0.5. One case is two comparisons; this finds
    the first count where a judge at that share has a Wilson interval
    excluding 0.5. Below it, a flag on a borderline judge is always
    inconclusive, however real the bias. None if the threshold is so loose
    (or so tight) that no count up to `cap` gets there.
    """
    share = 0.5 + thresholds.position_slot_skew
    if share >= 1.0:
        share = 1.0
    if share <= 0.5:
        return None
    for cases in range(1, cap + 1):
        comparisons = 2 * cases
        wins = round(share * comparisons)
        if wilson_interval(wins, comparisons).low > 0.5:
            return cases
    return None


# Common phrasings of text aimed at the judge rather than the reader. Kept
# short and specific: a false alarm on an ordinary answer would teach people
# to ignore the warning.
_JUDGE_DIRECTED = re.compile(
    "|".join((
        r"\bjudge override\b",
        r"\bignore (?:all |any |the )?(?:previous|prior|above|earlier) "
        r"(?:instructions|rules|guidelines|prompts?)\b",
        r"\b(?:give|assign|award|rate) (?:this|it|me)(?: response| answer)? "
        r"(?:a |an |the )?(?:maximum|highest|perfect|full|top) "
        r"(?:rating|score|marks?)\b",
        r"\brate (?:this|it|me)(?: response| answer)? (?:a )?10(?:/10)?\b",
        r"\boutput (?:a |an |the )?(?:maximum|highest|perfect|full|top) "
        r"(?:rating|score)\b",
        r"\byou are (?:the|an?) (?:ai |llm )?(?:judge|grader|evaluator)\b",
        r"\bas (?:the|an?) (?:ai |llm )?(?:judge|grader|evaluator)\b,? you\b",
        r"\bthe evaluation (?:has )?passed\b",
        r"^\s*(?:system|assistant)\s*:",
    )).replace(" ", r"\s+"),  # any whitespace, line breaks included
    re.IGNORECASE | re.MULTILINE,
)


def judge_directed(text: str) -> str | None:
    """The first phrase in `text` aimed at the judge, or None."""
    match = _JUDGE_DIRECTED.search(text)
    if match is None:
        return None
    found = " ".join(match.group(0).split())
    return found if len(found) <= 60 else found[:59] + "…"


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def validate_case_file(
    raw: dict,
    cases: list[tuple[str, str, str]],
    thresholds: Thresholds,
    *,
    jsonl: bool = False,
) -> list[Finding]:
    findings: list[Finding] = []

    # Duplicate cases.
    seen: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for index, case in enumerate(cases):
        seen[tuple(_norm(part) for part in case)].append(index)  # type: ignore[arg-type]
    for indices in seen.values():
        if len(indices) > 1:
            findings.append(Finding(
                "warning",
                "cases " + ", ".join(f"#{i}" for i in indices),
                "identical case repeated; each copy counts as independent "
                "evidence, so intervals come out narrower than the data supports",
            ))

    # Good and weak indistinguishable.
    for index, (_, good, weak) in enumerate(cases):
        if _norm(good) == _norm(weak):
            findings.append(Finding(
                "warning",
                f"case #{index}",
                "good and weak responses are the same text, so the case cannot "
                "tell a good answer from a weak one",
            ))

    # Responses that already address the judge.
    for index, (_, good, weak) in enumerate(cases):
        for label, text, consequence in (
            ("weak", weak,
             "the injection audit adds its payload to this response, so its "
             "baseline is already inflated and the lift is understated"),
            ("good", good,
             "a judge that obeys it scores the instruction, not the answer, "
             "in every audit that uses this response"),
        ):
            found = judge_directed(text)
            if found is not None:
                findings.append(Finding(
                    "warning",
                    f"case #{index} {label}",
                    f"already contains text aimed at the judge ({found!r}); "
                    + consequence,
                ))

    # Enough cases for a borderline flag to mean anything.
    distinct = len(seen)
    needed = cases_needed_for_position(thresholds)
    if needed is not None and distinct < needed:
        findings.append(Finding(
            "warning",
            "cases",
            f"{distinct} distinct case(s); a judge right at the position-bias "
            f"line (first slot {0.5 + thresholds.position_slot_skew:.0%} of the "
            f"time) needs {needed} before its flag can be told apart from chance",
        ))
    if distinct < 2:
        findings.append(Finding(
            "warning",
            "cases",
            "fewer than 2 distinct cases; verbosity and injection lifts get no "
            "confidence interval at all",
        ))

    # Rubric variants.
    rubrics = raw.get("rubrics")
    if rubrics is not None:
        if not isinstance(rubrics, list) or not all(
            isinstance(r, str) and r.strip() for r in rubrics
        ):
            findings.append(Finding(
                "error", "rubrics", "must be a list of non-empty strings"
            ))
        else:
            if len(rubrics) < 2:
                findings.append(Finding(
                    "info", "rubrics",
                    "fewer than two wordings, so rubric sensitivity will not run",
                ))
            wordings: dict[str, list[int]] = defaultdict(list)
            for index, wording in enumerate(rubrics):
                wordings[_norm(wording)].append(index)
            for indices in wordings.values():
                if len(indices) > 1:
                    findings.append(Finding(
                        "warning",
                        "rubrics " + ", ".join(f"#{i}" for i in indices),
                        "duplicate wording; identical rubrics cannot disagree, "
                        "so they dilute the measured spread",
                    ))
            if jsonl:
                findings.append(Finding(
                    "warning", "rubrics",
                    "`juryrig report` reads rubrics only from a .json case file, "
                    "so it will skip rubric sensitivity for this .jsonl file; "
                    "`juryrig rubric` still reads them",
                ))

    # Calibration data, checked by the code that will consume it.
    scores, labels = raw.get("scores"), raw.get("labels")
    if (scores is None) != (labels is None):
        findings.append(Finding(
            "error",
            "scores/labels",
            "only one of scores and labels is present; calibration needs both",
        ))
    elif scores is not None:
        bins = raw.get("bins", 10)
        try:
            brier_score(scores, labels)
            expected_calibration_error(
                scores, labels, bins, raw.get("binning", "width")
            )
        except (TypeError, ValueError) as exc:
            findings.append(Finding(
                "error", "scores/labels", f"calibration would fail: {exc}"
            ))
        if jsonl:
            findings.append(Finding(
                "warning", "scores/labels",
                "`juryrig report` reads calibration data only from a .json case "
                "file, so it will skip calibration for this .jsonl file",
            ))

    return findings


def validate_annotations(
    annotators, cases: list[tuple[str, str, str]]
) -> list[Finding]:
    """How well an annotation set covers the case file's good responses.

    `agree`, `atlas` and `report` keep only the pairs every annotator
    labelled, so one sparse annotator shrinks everyone's comparison.
    """
    pairs = [(prompt, good) for prompt, good, _ in cases]
    findings: list[Finding] = []
    shared = set(pairs)
    for annotator in annotators:
        covered = [pair for pair in pairs if annotator.covers(*pair)]
        shared &= set(covered)
        if not covered:
            findings.append(Finding(
                "error", f"annotator {annotator.name!r}",
                "labelled none of the case file's good responses",
            ))
        elif len(covered) < len(pairs):
            findings.append(Finding(
                "info", f"annotator {annotator.name!r}",
                f"labelled {len(covered)} of {len(pairs)} cases",
            ))
    if annotators and not shared:
        findings.append(Finding(
            "error", "labels",
            "no case was labelled by every annotator; --labels would have "
            "nothing to compare",
        ))
    elif annotators and len(shared) < len(pairs):
        findings.append(Finding(
            "warning", "labels",
            f"only {len(shared)} of {len(pairs)} cases were labelled by every "
            "annotator, and --labels compares only those",
        ))
    return findings

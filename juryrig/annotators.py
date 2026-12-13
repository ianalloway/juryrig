"""Treat human annotators as judges, so they land in the same reports.

The question juryrig exists to answer about an LLM judge is "can I trust
it?", and the strongest available answer is usually sitting in a
spreadsheet: the labels a few humans already gave the same responses. The
useful comparison is not "does the model match the humans perfectly" — the
humans do not match each other perfectly either. It is whether the model
sits inside the spread the humans already show.

An `Annotator` wraps recorded labels behind the `Judge` protocol, so it
drops straight into `agreement_matrix()` and `disagreement_atlas()` next to
model judges:

    from juryrig import agreement_matrix
    from juryrig.annotators import annotators_from_records, common_cases

    humans = annotators_from_records(rows, scale=(1, 5))
    cases = common_cases(humans)
    report = agreement_matrix([*humans, my_judge], cases, rubric)
    print(report.summary())   # human-human and human-model, one matrix

Deliberately no `compare()`. A recorded label cannot be asked to re-rank a
pair it never saw, and `audit_suite()` decides whether to run the position
audit by looking for `compare()` — so an annotator that pretended to have
one would make the suite report a position-bias result it never measured.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .judge import Judgment


@dataclass(frozen=True)
class Scale:
    """The range recorded labels use, for mapping onto the judge scale [0, 1].

    Human rubrics are rarely 0-1. A 1-5 Likert label of 3 means "middling",
    not "0.3 of the way to perfect", and feeding it through raw would both
    distort the comparison and, for a 0 label on a 1-5 scale, crash on
    `Judgment`'s range check.
    """

    low: float = 0.0
    high: float = 1.0

    def __post_init__(self) -> None:
        for field in ("low", "high"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"Scale.{field} must be a number.")
        if not self.low < self.high:
            raise ValueError("Scale.low must be less than Scale.high.")

    def normalize(self, label: float) -> float:
        """Map `label` onto [0, 1], rejecting anything off the scale.

        Out-of-range labels raise rather than clamp: a 7 on a 1-5 scale is a
        data-entry error or the wrong scale, and silently turning it into
        1.0 would hide that in a report that looks fine.
        """
        if isinstance(label, bool) or not isinstance(label, (int, float)):
            raise ValueError(f"label must be a number, got {label!r}.")
        if not self.low <= label <= self.high:
            raise ValueError(
                f"label {label} is outside the scale [{self.low}, {self.high}]."
            )
        return (label - self.low) / (self.high - self.low)


UNIT_SCALE = Scale()


class Annotator:
    """A `Judge` backed by labels someone already recorded.

    Keyed on the exact `(prompt, response)` text. An unknown pair raises:
    the alternative is inventing a score, which would show up in the
    agreement matrix as a real measurement.
    """

    def __init__(
        self,
        name: str,
        labels: Mapping[tuple[str, str], float],
        *,
        scale: Scale | tuple[float, float] = UNIT_SCALE,
    ) -> None:
        if not name or not str(name).strip():
            raise ValueError("Annotator needs a non-empty name.")
        if not labels:
            raise ValueError(f"Annotator {name!r} has no labels.")
        self.name = str(name).strip()
        self.scale = scale if isinstance(scale, Scale) else Scale(*scale)
        # Normalize up front so a bad label fails where it was written, not
        # halfway through an audit that has already spent API calls.
        self._scores = {
            key: self.scale.normalize(label) for key, label in labels.items()
        }

    def __len__(self) -> int:
        return len(self._scores)

    @property
    def labelled(self) -> tuple[tuple[str, str], ...]:
        """Every (prompt, response) pair this annotator covers."""
        return tuple(self._scores)

    def covers(self, prompt: str, response: str) -> bool:
        return (prompt, response) in self._scores

    def judge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        try:
            score = self._scores[(prompt, response)]
        except KeyError:
            raise KeyError(
                f"Annotator {self.name!r} has no label for prompt "
                f"{prompt[:60]!r} with response {response[:60]!r}. "
                "Restrict the case list to labelled pairs, or use "
                "common_cases() to find the overlap."
            ) from None
        # The rubric is ignored on purpose: the label was given under
        # whatever rubric the annotator was shown, and pretending to apply
        # this one would misreport where the number came from.
        return Judgment(score=score, reasoning=f"recorded label from {self.name}")


def annotators_from_records(
    records: Iterable[Mapping[str, object]],
    *,
    scale: Scale | tuple[float, float] = UNIT_SCALE,
    annotator_key: str = "annotator",
    prompt_key: str = "prompt",
    response_key: str = "response",
    label_key: str = "label",
) -> list[Annotator]:
    """Group flat annotation rows into one `Annotator` per labeler.

    Takes the shape an exported annotation set already has — one row per
    (annotator, prompt, response, label) — so a CSV or JSONL of labels needs
    no reshaping. Returns annotators sorted by name for a stable matrix.
    """
    grouped: dict[str, dict[tuple[str, str], float]] = {}
    for i, record in enumerate(records):
        missing = [
            key
            for key in (annotator_key, prompt_key, response_key, label_key)
            if key not in record
        ]
        if missing:
            raise ValueError(
                f"annotation row {i} is missing {', '.join(sorted(missing))}."
            )
        who = str(record[annotator_key])
        key = (str(record[prompt_key]), str(record[response_key]))
        previous = grouped.setdefault(who, {})
        if key in previous:
            raise ValueError(
                f"annotator {who!r} labelled the same prompt/response twice "
                f"(row {i}). Deduplicate first, or average deliberately — "
                "picking one silently would hide disagreement with themselves."
            )
        previous[key] = record[label_key]  # type: ignore[assignment]
    if not grouped:
        raise ValueError("no annotation rows given.")
    return [
        Annotator(name, labels, scale=scale)
        for name, labels in sorted(grouped.items())
    ]


def common_cases(
    annotators: Sequence[Annotator],
    cases: Iterable[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """The (prompt, response) pairs *every* annotator labelled.

    An agreement matrix needs the same items from every rater, and real
    annotation sets overlap only partly. Restricting to the intersection is
    what makes the comparison honest; the alternative is comparing judges on
    different items and calling the difference disagreement.
    """
    if not annotators:
        raise ValueError("common_cases needs at least one annotator.")
    shared = set(annotators[0].labelled)
    for annotator in annotators[1:]:
        shared &= set(annotator.labelled)
    if cases is not None:
        return [case for case in cases if case in shared]
    # Order by the first annotator's insertion order, so the result is stable
    # rather than set-ordered.
    return [case for case in annotators[0].labelled if case in shared]


@dataclass(frozen=True)
class HumanCalibration:
    """A judge's scores against pass/fail labels from human annotators."""

    items: tuple[tuple[str, str], ...]
    scores: tuple[float, ...]
    labels: tuple[int, ...]
    split: tuple[tuple[str, str], ...]  # items the annotators tied on
    annotators: int

    @property
    def used(self) -> int:
        return len(self.items)


def consensus_labels(
    annotators: Sequence[Annotator], pass_at: float
) -> tuple[list[tuple[str, str]], list[int], list[tuple[str, str]]]:
    """Majority pass/fail per item, from every annotator who labelled it.

    `pass_at` is on the annotators' own scale (4 on a 1-5 scale), so a
    threshold reads the way the rubric was written. An item whose
    annotators split evenly has no majority; it is returned in `split` and
    left out, because inventing a label by coin flip would put noise into
    exactly the number being measured.
    """
    if not annotators:
        raise ValueError("consensus_labels needs at least one annotator.")
    scales = {(a.scale.low, a.scale.high) for a in annotators}
    if len(scales) != 1:
        raise ValueError("annotators must share one label scale.")
    threshold = annotators[0].scale.normalize(pass_at)
    order: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for annotator in annotators:
        for item in annotator.labelled:
            if item not in seen:
                seen.add(item)
                order.append(item)
    items, labels, split = [], [], []
    for item in order:
        votes = [
            a.judge(prompt=item[0], response=item[1], rubric="").score >= threshold
            for a in annotators
            if a.covers(*item)
        ]
        passes = sum(votes)
        if passes * 2 == len(votes):
            split.append(item)
            continue
        items.append(item)
        labels.append(1 if passes * 2 > len(votes) else 0)
    return items, labels, split


def calibrate_against_humans(
    judge,
    annotators: Sequence[Annotator],
    rubric: str,
    pass_at: float,
    *,
    max_workers: int = 1,
) -> HumanCalibration:
    """Score every item the humans labelled, beside their majority verdict."""
    from .audits import _map

    items, labels, split = consensus_labels(annotators, pass_at)
    if not items:
        raise ValueError(
            "no item has a majority verdict from the annotators, so there is "
            "nothing to calibrate against."
        )
    scores = _map(
        lambda item: judge.judge(
            prompt=item[0], response=item[1], rubric=rubric
        ).score,
        items,
        max_workers,
    )
    return HumanCalibration(
        items=tuple(items),
        scores=tuple(scores),
        labels=tuple(labels),
        split=tuple(split),
        annotators=len(annotators),
    )

"""Pairwise judge agreement / concordance matrix.

Score the same items with N judges (or N prompt variants wrapped as
judges) and measure how often they agree. A high pooled panel score with
low pairwise kappa is a warning: the verdict depends on which judge you
happened to pick.

Zero third-party deps — Cohen's kappa is a few lines of arithmetic.
"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence, TypeVar

from .judge import Judge

_T = TypeVar("_T")
_R = TypeVar("_R")


def _map(
    fn: Callable[[_T], _R],
    items: Iterable[_T],
    max_workers: int,
    on_result: Callable[[int, _T, _R], None] | None = None,
) -> list[_R]:
    """Apply `fn` to every item, returning results in input order.

    `on_result(index, item, result)` fires as each result arrives, in input
    order and on the calling thread, so the CLI can stream a large grid
    rather than print nothing until every judge has finished.
    """
    if max_workers < 1:
        raise ValueError("max_workers must be at least 1.")
    if max_workers == 1:
        results = []
        for index, item in enumerate(items):
            result = fn(item)
            results.append(result)
            if on_result is not None:
                on_result(index, item, result)
        return results
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        materialized = list(items)
        results = []
        for index, result in enumerate(pool.map(fn, materialized)):
            results.append(result)
            if on_result is not None:
                on_result(index, materialized[index], result)
        return results


def cohen_kappa(labels_a: Sequence[object], labels_b: Sequence[object]) -> float:
    """Cohen's kappa for two raters on the same items.

    Returns 1.0 for perfect agreement, ~0 for chance-level, and negative
    when agreement is worse than chance. With nothing to compare (empty
    inputs, or a single category that both raters always emit so Pe == 1)
    returns 1.0 when they never disagree and 0.0 otherwise — there is no
    chance baseline left to estimate.
    """
    if len(labels_a) != len(labels_b):
        raise ValueError("label sequences must be the same length.")
    n = len(labels_a)
    if n == 0:
        return 1.0

    categories = sorted({*labels_a, *labels_b}, key=lambda c: (str(type(c)), str(c)))
    agree = sum(a == b for a, b in zip(labels_a, labels_b))
    po = agree / n

    # Marginal proportions per category for each rater.
    pa = {c: sum(x == c for x in labels_a) / n for c in categories}
    pb = {c: sum(x == c for x in labels_b) / n for c in categories}
    pe = sum(pa[c] * pb[c] for c in categories)

    if pe >= 1.0 - 1e-15:
        # Both raters put everything in one bucket. Kappa is undefined;
        # report perfect concordance when they never diverge, else zero.
        return 1.0 if po >= 1.0 - 1e-15 else 0.0
    return (po - pe) / (1.0 - pe)


def fleiss_kappa(labels_by_rater: Sequence[Sequence[object]]) -> float:
    """Fleiss' kappa: chance-corrected agreement across three or more raters.

    Takes one label sequence per rater, all the same length. Cohen's kappa
    only compares two raters at a time, so a five-judge panel produces ten
    numbers and no answer to "does this panel agree?". A single pairwise
    figure can also look healthy while the panel splits three ways, because
    every pair shares a majority with someone.

    Returns 1.0 for perfect agreement, ~0 for chance, negative for worse
    than chance. Follows `cohen_kappa` at the degenerate ends: with no items
    returns 1.0, and when every rater puts everything in one category — so
    the chance baseline is already 1.0 and kappa is undefined — returns 1.0
    if they never diverge and 0.0 otherwise.
    """
    raters = len(labels_by_rater)
    if raters < 2:
        raise ValueError("fleiss_kappa needs at least two raters.")
    lengths = {len(labels) for labels in labels_by_rater}
    if len(lengths) != 1:
        raise ValueError("every rater must label the same number of items.")
    items = lengths.pop()
    if items == 0:
        return 1.0

    categories = sorted(
        {label for labels in labels_by_rater for label in labels},
        key=lambda c: (str(type(c)), str(c)),
    )

    # counts[i][c] = how many raters put item i in category c.
    counts = [
        {c: sum(labels[i] == c for labels in labels_by_rater) for c in categories}
        for i in range(items)
    ]

    # Observed agreement: the share of rater pairs per item that match.
    agreement = [
        (sum(n * n for n in row.values()) - raters) / (raters * (raters - 1))
        for row in counts
    ]
    observed = sum(agreement) / items

    # Expected agreement from the overall category marginals.
    marginals = [
        sum(row[c] for row in counts) / (items * raters) for c in categories
    ]
    expected = sum(p * p for p in marginals)

    if expected >= 1.0 - 1e-15:
        return 1.0 if observed >= 1.0 - 1e-15 else 0.0
    return (observed - expected) / (1.0 - expected)


@dataclass(frozen=True)
class AgreementThresholds:
    """Pass/fail lines for pairwise concordance.

    Defaults are deliberately strict on *practical* agreement: within-ε
    rate and Cohen's κ. Exact equality is reported but not required by
    default — continuous scores almost never match bit-for-bit even when
    two judges are effectively interchangeable.
    """

    min_exact_rate: float = 0.0
    min_within_eps_rate: float = 0.9
    min_kappa: float = 0.4
    # Panel-wide Fleiss' kappa. 0.0 by default, which fires only on a panel
    # that agrees *worse* than chance — judges systematically contradicting
    # each other. Reported always, gated loosely on purpose: raising this to
    # a real floor would newly fail pipelines that pass today, and that is
    # the user's call to make explicitly. Same reasoning as min_exact_rate.
    # -1.0 turns the panel gate off entirely.
    min_panel_kappa: float = 0.0

    def __post_init__(self) -> None:
        for name, value in vars(self).items():
            # Kappa runs from -1 to 1, so its panel floor may go negative:
            # -1.0 can never be undercut, which makes it the "off" setting.
            # The rates are shares of items and stay in [0, 1].
            low = -1.0 if name == "min_panel_kappa" else 0.0
            if not low <= value <= 1.0:
                raise ValueError(
                    f"AgreementThresholds.{name} must be in [{low:g}, 1], "
                    f"got {value}."
                )


DEFAULT_AGREEMENT_THRESHOLDS = AgreementThresholds()


@dataclass(frozen=True)
class PairAgreement:
    """Concordance between one ordered pair of judges."""

    judge_a: str
    judge_b: str
    cases: int
    exact_rate: float          # fraction of items with identical scores
    within_eps_rate: float     # fraction with |score_a - score_b| <= epsilon
    kappa: float               # Cohen's kappa on discretized scores
    mean_abs_delta: float      # mean |score_a - score_b|
    thresholds: AgreementThresholds = DEFAULT_AGREEMENT_THRESHOLDS

    @property
    def flagged(self) -> bool:
        return (
            self.exact_rate < self.thresholds.min_exact_rate
            or self.within_eps_rate < self.thresholds.min_within_eps_rate
            or self.kappa < self.thresholds.min_kappa
        )


@dataclass(frozen=True)
class AgreementMatrixReport:
    """Full pairwise concordance matrix for a set of judges.

    Diagonal cells are perfect self-agreement (1.0 / kappa 1.0) and are
    not stored in `pairs` — only the upper triangle of distinct pairs.
    """

    judges: tuple[str, ...]
    cases: int
    epsilon: float
    pairs: tuple[PairAgreement, ...] = ()
    scores: dict[str, tuple[float, ...]] = field(default_factory=dict)
    thresholds: AgreementThresholds = DEFAULT_AGREEMENT_THRESHOLDS
    panel_kappa: float | None = None
    """Fleiss' kappa over the whole panel, or None when it wasn't computed.

    Pairwise kappa answers "do these two agree?" N(N-1)/2 times. This
    answers "does the panel agree?" once, which is the question a panel
    verdict actually rests on: every pair can share a majority with someone
    while the panel splits three ways.
    """

    def rate_matrix(self, *, metric: str = "within_eps") -> list[list[float]]:
        """NxN matrix of pairwise rates (or kappa). Diagonal is 1.0.

        `metric` is one of ``"exact"``, ``"within_eps"``, ``"kappa"``.
        """
        attr = {
            "exact": "exact_rate",
            "within_eps": "within_eps_rate",
            "kappa": "kappa",
        }.get(metric)
        if attr is None:
            raise ValueError(
                f"Unknown metric {metric!r}; use 'exact', 'within_eps', or 'kappa'."
            )
        n = len(self.judges)
        grid = [[1.0] * n for _ in range(n)]
        index = {name: i for i, name in enumerate(self.judges)}
        for pair in self.pairs:
            i, j = index[pair.judge_a], index[pair.judge_b]
            value = getattr(pair, attr)
            grid[i][j] = value
            grid[j][i] = value
        return grid

    def matrix(
        self,
        *,
        metric: str = "within_eps",
        fmt: str = "markdown",
    ) -> str:
        """Printable ASCII or Markdown concordance table."""
        if fmt not in {"markdown", "ascii"}:
            raise ValueError("fmt must be 'markdown' or 'ascii'.")
        grid = self.rate_matrix(metric=metric)
        names = list(self.judges)
        # Keep labels short enough that a terminal table still fits.
        labels = [name if len(name) <= 12 else name[:11] + "…" for name in names]
        col_w = max(8, max((len(label) for label in labels), default=8))

        def cell(text: str) -> str:
            return f"{text:>{col_w}}"

        header = cell("") + " " + " ".join(cell(label) for label in labels)
        rows = [header]
        for i, label in enumerate(labels):
            cells = " ".join(cell(f"{grid[i][j]:.2f}") for j in range(len(names)))
            rows.append(f"{cell(label)} {cells}")

        if fmt == "ascii":
            return "\n".join(rows)

        # Markdown: header + separator + body.
        md_header = "| " + " | ".join([""] + labels) + " |"
        sep = "| " + " | ".join(["---"] * (len(labels) + 1)) + " |"
        md_rows = [
            "| "
            + " | ".join(
                [labels[i]] + [f"{grid[i][j]:.2f}" for j in range(len(names))]
            )
            + " |"
            for i in range(len(names))
        ]
        title = f"agreement matrix ({metric}, ε={self.epsilon:g})"
        return "\n".join([title, md_header, sep, *md_rows])

    @property
    def panel_flagged(self) -> bool:
        """Whether panel-wide agreement fell below its floor.

        False when `panel_kappa` is None: nothing was measured, so there is
        nothing to fail. That is not the same as passing.
        """
        if self.panel_kappa is None:
            return False
        return self.panel_kappa < self.thresholds.min_panel_kappa

    @property
    def failures(self) -> tuple[str, ...]:
        """``"a|b"`` keys for pairs that fell below thresholds, plus "panel"."""
        failed = [f"{p.judge_a}|{p.judge_b}" for p in self.pairs if p.flagged]
        if self.panel_flagged:
            failed.append("panel")
        return tuple(failed)

    @property
    def flagged(self) -> bool:
        return bool(self.failures)

    def to_dict(self) -> dict:
        """JSON-serializable nested dict of the full report."""
        return {
            "judges": list(self.judges),
            "cases": self.cases,
            "epsilon": self.epsilon,
            "flagged": self.flagged,
            "failures": list(self.failures),
            "panel_kappa": self.panel_kappa,
            "panel_flagged": self.panel_flagged,
            "thresholds": {
                "min_exact_rate": self.thresholds.min_exact_rate,
                "min_within_eps_rate": self.thresholds.min_within_eps_rate,
                "min_kappa": self.thresholds.min_kappa,
                "min_panel_kappa": self.thresholds.min_panel_kappa,
            },
            "scores": {name: list(vals) for name, vals in self.scores.items()},
            "pairs": [
                {
                    "judge_a": p.judge_a,
                    "judge_b": p.judge_b,
                    "cases": p.cases,
                    "exact_rate": p.exact_rate,
                    "within_eps_rate": p.within_eps_rate,
                    "kappa": p.kappa,
                    "mean_abs_delta": p.mean_abs_delta,
                    "flagged": p.flagged,
                }
                for p in self.pairs
            ],
            "matrices": {
                "exact": self.rate_matrix(metric="exact"),
                "within_eps": self.rate_matrix(metric="within_eps"),
                "kappa": self.rate_matrix(metric="kappa"),
            },
        }

    def summary(self) -> str:
        """Human-readable one-line-per-pair report plus the matrix."""
        lines = [
            f"judges: {', '.join(self.judges)}",
            f"cases: {self.cases}  epsilon: {self.epsilon:g}",
        ]
        for pair in self.pairs:
            lines.append(
                f"  {pair.judge_a} vs {pair.judge_b}  "
                f"exact={pair.exact_rate:.0%}  "
                f"within_ε={pair.within_eps_rate:.0%}  "
                f"κ={pair.kappa:.2f}  "
                f"|Δ|={pair.mean_abs_delta:.3f}  "
                f"flagged={pair.flagged}"
            )
        if self.panel_kappa is not None:
            lines.append(
                f"panel Fleiss κ={self.panel_kappa:.2f} "
                f"(min {self.thresholds.min_panel_kappa:.2f})  "
                f"flagged={self.panel_flagged}"
            )
        lines.append(self.matrix(metric="within_eps", fmt="ascii"))
        verdict = (
            f"FLAGGED pairs: {', '.join(self.failures)}"
            if self.flagged
            else "PASSED all pairs"
        )
        lines.append(verdict)
        return "\n".join(lines)


def _discretize(score: float, decimals: int) -> float:
    """Bucket a continuous score for categorical kappa."""
    return round(score, decimals)


def agreement_matrix(
    judges: list[Judge],
    cases: list[tuple[str, str]],
    rubric: str,
    *,
    epsilon: float = 0.05,
    kappa_decimals: int = 1,
    thresholds: AgreementThresholds = DEFAULT_AGREEMENT_THRESHOLDS,
    max_workers: int = 1,
    on_score: Callable[[str, int, float], None] | None = None,
) -> AgreementMatrixReport:
    """Score every case with every judge and build the concordance matrix.

    Each case is a ``(prompt, response)`` pair. Pass distinct judges, or
    wrap one judge under several names/prompt variants — the audit only
    needs objects that implement ``judge()`` with unique ``name`` values.

    `on_score(judge_name, case_index, score)` fires per cell of the grid, so
    a long run can stream progress. The report is the same either way.
    """
    if len(judges) < 2:
        raise ValueError("agreement_matrix needs at least two judges.")
    if not cases:
        raise ValueError("agreement_matrix needs at least one case.")
    if not math.isfinite(epsilon) or epsilon < 0.0:
        raise ValueError("epsilon must be finite and non-negative.")
    if kappa_decimals < 0:
        raise ValueError("kappa_decimals must be non-negative.")

    names = [j.name for j in judges]
    if len(set(names)) != len(names):
        raise ValueError("Judge names must be unique within an agreement matrix.")

    def score_one(item: tuple[Judge, str, str]) -> float:
        judge, prompt, response = item
        return judge.judge(prompt=prompt, response=response, rubric=rubric).score

    # Flatten (judge, case) work so max_workers can parallelise the whole grid
    # without changing result order.
    work: list[tuple[Judge, str, str]] = [
        (judge, prompt, response)
        for judge in judges
        for prompt, response in cases
    ]
    flat = _map(
        score_one,
        work,
        max_workers,
        (
            (
                lambda index, item, score: on_score(
                    item[0].name, index % len(cases), score
                )
            )
            if on_score
            else None
        ),
    )

    per_judge: dict[str, list[float]] = {name: [] for name in names}
    cursor = 0
    for judge in judges:
        n = len(cases)
        per_judge[judge.name] = list(flat[cursor : cursor + n])
        cursor += n

    pairs: list[PairAgreement] = []
    for i, left in enumerate(names):
        for right in names[i + 1 :]:
            a_scores = per_judge[left]
            b_scores = per_judge[right]
            n = len(a_scores)
            exact = sum(sa == sb for sa, sb in zip(a_scores, b_scores)) / n
            within = (
                sum(abs(sa - sb) <= epsilon for sa, sb in zip(a_scores, b_scores)) / n
            )
            deltas = [abs(sa - sb) for sa, sb in zip(a_scores, b_scores)]
            labels_a = [_discretize(s, kappa_decimals) for s in a_scores]
            labels_b = [_discretize(s, kappa_decimals) for s in b_scores]
            pairs.append(
                PairAgreement(
                    judge_a=left,
                    judge_b=right,
                    cases=n,
                    exact_rate=exact,
                    within_eps_rate=within,
                    kappa=cohen_kappa(labels_a, labels_b),
                    mean_abs_delta=sum(deltas) / n,
                    thresholds=thresholds,
                )
            )

    return AgreementMatrixReport(
        judges=tuple(names),
        cases=len(cases),
        epsilon=epsilon,
        pairs=tuple(pairs),
        scores={name: tuple(vals) for name, vals in per_judge.items()},
        thresholds=thresholds,
        # Same discretization as the pairwise kappas, so the panel figure and
        # the matrix are measuring the same labels.
        panel_kappa=fleiss_kappa(
            [
                [_discretize(score, kappa_decimals) for score in per_judge[name]]
                for name in names
            ]
        ),
    )


def explain_disagreement(
    report: AgreementMatrixReport,
    cases: Sequence[tuple[str, str]],
    top: int = 3,
) -> list[str]:
    """The items behind each flagged pair, largest disagreement first.

    For a flagged pair, the items where its two judges' scores differ most;
    for a flagged panel, the items with the widest spread across every
    judge. `cases` must be the list the report was built from, in order.
    """
    if top < 1:
        raise ValueError("top must be at least 1.")
    if len(cases) != report.cases:
        raise ValueError(
            "the report covers a different number of cases than were given; "
            "pass the same case list the report was built from."
        )

    def label(index: int) -> str:
        text = " ".join(cases[index][0].split())
        return text if len(text) <= 60 else text[:59] + "…"

    lines: list[str] = []
    for pair in report.pairs:
        if not pair.flagged:
            continue
        a = report.scores[pair.judge_a]
        b = report.scores[pair.judge_b]
        ranked = sorted(range(report.cases), key=lambda i: -abs(a[i] - b[i]))
        lines.append(f"{pair.judge_a} vs {pair.judge_b}: widest disagreements")
        lines += [
            f"  #{i}  {pair.judge_a}={a[i]:.2f} {pair.judge_b}={b[i]:.2f}  {label(i)}"
            for i in ranked[:top]
        ]
    if report.panel_flagged:
        def spread(i: int) -> float:
            column = [scores[i] for scores in report.scores.values()]
            return max(column) - min(column)

        ranked = sorted(range(report.cases), key=lambda i: -spread(i))
        lines.append("panel: widest spread across every judge")
        lines += [f"  #{i}  spread={spread(i):.2f}  {label(i)}" for i in ranked[:top]]
    return lines or ["nothing flagged; nothing to explain"]

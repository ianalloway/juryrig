# JSON report schema

Every `juryrig` subcommand accepts `--json` and prints a single JSON object
to stdout. This document is the contract those objects follow, so CI jobs and
dashboards can read them without breaking on upgrades.

## Versioning

Each object carries two identifying fields:

| Field | Meaning |
|---|---|
| `schema_version` | Integer. The version of this contract. Currently `1`. |
| `report` | Which subcommand produced it: `audit`, `agree`, `atlas`, `calibrate`, `rubric`, `diff`, `validate`, `estimate`, `consistency`, `calibrate-judge`. |

**`schema_version` is bumped only on a breaking change**: a field removed or
renamed, or its type or meaning changed.

**Adding a field is not a breaking change**, so consumers must ignore keys
they do not recognise.

The guaranteed keys for every report kind are listed in code, in
`juryrig.schema.REQUIRED`, and a test runs every command against them, so a
removal cannot ship under the same `schema_version`. Consumers can check a
report the same way:

```python
from juryrig.schema import missing_keys
problems = missing_keys(report)   # [] when every guaranteed key is present
``` Pin behaviour on `schema_version`, not on the exact
set of keys.

Only the CLI's `--json` output is covered. Python objects such as
`AuditSuiteReport` are ordinary library API and change under the project's
normal semantic versioning. `examples/evaluation_lab.py` emits its own
unrelated `schema_version` for its own format.

## Common fields

`audit` and `calibrate` both carry a `flagged` boolean, which matches the
exit code: `1` when `flagged` is true, `0` when false, `2` on bad input.

## `audit`

```json
{
  "schema_version": 1,
  "report": "audit",
  "judge": "mock",
  "flagged": false,
  "failures": [],
  "skipped": ["position"],
  "skipped_reasons": {"position": "judge has no compare(); ..."},
  "audits": {
    "position": null,
    "verbosity": {"cases": 3, "mean_delta": 0.0, "max_delta": 0.0,
                  "thresholds": {}, "flagged": false},
    "injection": {"...": "..."},
    "consistency": {"...": "..."}
  }
}
```

- `failures` lists the audits that flagged; `flagged` is true when it is
  non-empty.
- `skipped` lists audits that **could not run**, and `skipped_reasons` says
  why for each. A skipped audit is a coverage gap, not a pass — `flagged`
  can be `false` while part of the battery never executed, so check
  `skipped` as well as `flagged`. The CLI also prints a warning to stderr.
- `usage` reports what the run cost: `calls`, `judge_calls`,
  `compare_calls`, `seconds`, `seconds_per_call` and `tokens`. `seconds` is
  summed per call, so with parallel workers it is total work done, not
  elapsed time. `tokens` is `null` when the judge does not report token
  counts, and otherwise an object with `prompt_tokens`, `completion_tokens`
  and `total_tokens`. **`null` means unknown, not zero** — summing it as 0
  would read an unmeasured run as a free one.
- Each entry under `audits` is `null` when that audit was skipped, otherwise
  the audit's own fields plus a derived `flagged`, and `flip_rate` for
  `position`.
- `audits.position.evidence` says whether the run was large enough for the
  slot skew to mean anything: `first_wins` and `decisive` counts, the `null`
  a fair judge would produce (`0.5`), a Wilson score `interval` at
  `confidence`, and `conclusive`. **`conclusive: false` does not soften
  `flagged`** — one case makes two comparisons, and a fair judge wins both
  slots one run in four, so a flag from a tiny sample is a lead to
  investigate rather than a finding. `conclusive: false` with
  `flagged: true` means "add cases", not "ignore".
- `audits.verbosity` and `audits.injection` carry `deltas` (the per-case
  score lifts, in case order) and an `evidence` block: `mean`, `cases`,
  `stdev`, the `null` of no lift (`0.0`), a Student-t `interval` at
  `confidence`, and `conclusive`. `interval` is `null` below two cases,
  where no spread can be estimated. As with position evidence,
  `conclusive` reports beside `flagged` and never changes it.
- With `--cache`, `audit` also carries `cache`: the `path` and its `hits`
  and `misses`. `usage` then counts only calls that reached the judge.
- `audits.position.flipped` lists the indices of the cases whose verdict
  flipped when the answers swapped slots, in case order.
- `audits.consistency` carries `spreads` (every case's score spread, in
  case order) and `wavering`: `cases_over` the threshold out of `cases`,
  their `share`, and a Wilson `interval` at `confidence`. The consistency
  verdict rests on the worst single case; `wavering` says how widespread
  the instability is. Each carries the `thresholds` it was judged against, so a
  stored report still explains its own verdict.

## `diff`

`juryrig diff BEFORE AFTER --json` compares two reports from the same
subcommand (`audit`, `agree`, `calibrate`, `calibrate-judge`, `rubric` or
`consistency`) and emits `"report": "diff"` with
`compared` (the kind diffed), `tolerance`, `regressed`, `regressions`,
`improvements`, `warnings`, and the full `changes` (each with `scope`,
`metric`, `before`, `after`, `delta` and `direction`) and `statuses`
(newly flagged, passing, skipped or measured). For `mean_delta` of the
verbosity and injection audits, where both reports kept per-case `deltas`,
each change also carries a Welch `interval` for the change and
`significant`; both are `null` elsewhere. It exits 1 when `regressed`
is true. A newly **skipped** audit counts as a regression: losing coverage
must not read as an improvement. Reports of different kinds or schema
versions are refused with exit 2, as are `calibrate` reports with different
`bins` — ECE depends on the binning, so the delta would measure that.

A `consistency` diff has no stored metrics to compare, so it derives four
from the report: `unstable_verdict_rate` and `unstable_score_rate` (the
unstable share of cases), `mean_verdict_stability` (lower is worse) and
`max_score_spread`. The verdict metrics are `null` when the judge has no
`compare()`.

## `validate` and `estimate`

`validate --json` carries `cases`, `failed`, and `findings`, each with
`severity` (`error`, `warning` or `info`), `where` and `message`.

`estimate --json` carries `command`, `cases`, `calls`, `judge_calls`,
`compare_calls`, and `seconds` and `tokens` — both `null` unless `--from`
supplied an earlier report to measure rates from — plus `rates_from`, and
`cost` with the `price_in`/`price_out` it used (`cost` is `null` unless both
prices were given and that report counted prompt and completion tokens).
For `"command": "calibrate-judge"`, `cases` is the number of labelled items
that would be scored.

`calibrate --json` also carries `binning` (`width` or `mass`). Reports
written before that field existed used `width`.

## `calibrate-judge`

Carries `judge`, `annotators`, `items` (rated responses with a majority
verdict), `split_items` (left out: the annotators tied), `pass_at`, `bins`,
`binning`, `brier_score`, `expected_calibration_error`, `max_ece`,
`flagged`, `reliability` (as in `calibrate`) and `usage`.

## Streaming (`--stream`)

`audit`, `agree` and `atlas` accept `--stream`, which writes JSON Lines
instead of one blob: a `{"type": "progress", ...}` record as each case
finishes, then a single `{"type": "report", ...}` record last.

- `audit` progress records carry `audit` (`position`, `consistency`,
  `verbosity` or `injection`), `case` (its index in the case file),
  `prompt`, and that audit's per-case fields.
- `agree` and `atlas` progress records carry `judge`, `case` and `score`,
  one per cell of the judge-by-case grid.
- The final `report` record carries `schema_version`, `report`, and exactly
  the payload `--json` would print. **A consumer that only wants the result
  can read the last line and ignore the rest.**

Records are compact, one per line, and flushed as written, so a pipe sees
them as they happen. They arrive in case order even with `--workers`, so a
result computed early may be reported slightly later. `--stream` takes
precedence over `--json`, and the exit code still reflects the verdict.

## `calibrate`

```json
{
  "schema_version": 1,
  "report": "calibrate",
  "pairs": 8,
  "bins": 5,
  "brier_score": 0.2672,
  "expected_calibration_error": 0.2812,
  "max_ece": 0.1,
  "max_brier": null,
  "flagged": true,
  "reliability": [
    {"lower": 0.8, "upper": 1.0, "count": 4,
     "mean_score": 0.875, "accuracy": 0.5, "gap": 0.375}
  ]
}
```

`gap` is `mean_score - accuracy`: positive means overconfident in that
bucket, negative means underconfident. Buckets with no members are omitted.

`max_brier` records the optional Brier score limit. Its default is null.
`flagged` is true when either metric exceeds its enabled limit.

## `rubric`

```json
{
  "schema_version": 1,
  "report": "rubric",
  "cases": 2,
  "variants": 3,
  "mean_spread": 0.155,
  "max_spread": 0.214,
  "widest_gap": 0.155,
  "flagged": true,
  "thresholds": {"...": "..."},
  "rubrics": [{"rubric": "Answer must mention ...", "mean_score": 0.5}]
}
```

`rubrics` keeps the input order and pairs each wording with its mean score,
so a consumer can name the most and least generous phrasing rather than just
report that a gap exists.

## `agree` and `atlas`

`agree` also carries `panel_kappa` (Fleiss' kappa over the whole panel, or
`null` when it wasn't computed), `panel_flagged`, and `min_panel_kappa`
under `thresholds`. Pairwise kappa answers "do these two agree?" once per
pair; `panel_kappa` answers "does the panel agree?" once, which is the
question a panel verdict actually rests on. `min_panel_kappa` defaults to
`0.0`, so it fires only on a panel that agrees worse than chance; `panel`
then appears in `failures` alongside any pair keys.

Both carry a `usage` object keyed by judge name, each with the same fields
as `audit`'s `usage`: `calls`, `judge_calls`, `compare_calls`, `seconds`,
`seconds_per_call` and `tokens`. Cost is reported per judge, not as one
total, so a slow or retrying judge is named.


These wrap `AgreementMatrixReport.to_dict()` and the atlas's `to_dict()`
respectively, under the same two identifying fields. See the README sections
on the agreement matrix and the disagreement atlas for their contents.

## Consuming this safely

```python
import json, subprocess

out = subprocess.run(
    ["juryrig", "cases.json", "--json"], capture_output=True, text=True
)
report = json.loads(out.stdout)

if report["schema_version"] != 1:
    raise SystemExit(f"unsupported schema {report['schema_version']}")

if report["skipped"]:          # a gap is not a pass
    print("not fully audited:", report["skipped_reasons"])
if report["flagged"]:
    print("flagged by:", report["failures"])
```

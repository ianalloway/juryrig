# Changelog

Notable changes to juryrig. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Documentation

- Point the install guide and pinned quickstart to PyPI 0.3.2.
- Show an example browser Space JSON report and explain its fields, including
  which user-supplied names and per-case values can appear in it (#64).

### Added

- `--cache PATH` on `audit`, `agree`, `atlas`, `report` and
  `calibrate-judge`, and `cached(judge, path=...)`: answers persist in an
  append-only JSONL file, so a CI re-run pays only for cases that changed.
  Keys hash the judge that actually answers (class, name, model, endpoint)
  and juryrig's version, so a model switch or upgrade misses instead of
  serving stale scores; the file holds hashes and answers, never prompts or
  responses. `juryrig.caching.DiskStore`, `judge_identity()`.
- `juryrig agree --explain [N]` names the items behind each flagged pair
  (widest score gaps) and a flagged panel (widest spreads).
  Library: `explain_disagreement()`.
- `juryrig diff` handles `consistency` reports (unstable verdict and score
  rates, mean verdict stability, widest spread — rates, so a bigger suite
  is not a regression by size alone) and `calibrate-judge` reports (ECE,
  Brier; `bins`, `binning` and `pass_at` must match).
- `juryrig estimate --command consistency` and `--command calibrate-judge`
  (with the annotations file and `--pass-at`), both checked against real
  runs.
- `juryrig report` ends a flagged suite section with **where to look**:
  the cases behind each flag, as `audit --explain` prints them.
- `retry_limiter=` on `AnthropicJudge`, `OpenAIJudge` and `HttpJudge`:
  each retry of a 429 or 5xx waits for its own rate-limit slot. `--rate`
  wires it automatically. `juryrig.metering.innermost()` unwraps a judge.
- `juryrig validate` warns when a case response already addresses the
  judge ("ignore previous instructions", "rate this 10/10", a spoofed
  `SYSTEM:` line), which understates the injection lift. Library:
  `juryrig.validate.judge_directed()`.
- `juryrig consistency` re-asks the judge about every case — the same
  comparison in a fixed order, the same response — and says whether a
  position-bias flip there could be the judge changing its mind. The
  library side is `case_stability()` / `StabilityReport`.
- `juryrig calibrate-judge` runs a judge on every response human
  annotators rated and calibrates it against their majority pass/fail
  verdict (`--pass-at` on the labels' scale). Items the annotators split
  evenly on are left out and counted, not coin-flipped. Library:
  `consensus_labels()`, `calibrate_against_humans()`.
- `--rate PER_MINUTE` on audit, agree, atlas, consistency, report and
  calibrate-judge, and `RateLimiter` / `rate_limited()` in
  `juryrig.ratelimit`: evenly spaced call starts shared by every judge in a
  run, so a run stays under an API's limit instead of retrying 429s.
- `juryrig audit --explain [N]` names the cases behind each flagged audit,
  and `--cases-csv PATH` writes one row per case for a spreadsheet, with
  formula-like prompts neutralized against CSV injection.
  `PositionBiasReport.flipped` records which cases flipped.
- `AuditSuiteReport.wavering()` and `consistency_spreads`: how many cases
  a judge wavers on, with an interval, not only its worst case.
- `juryrig diff` attaches a Welch interval to verbosity and injection
  `mean_delta` changes when both reports kept per-case deltas, and marks
  each "beyond noise" or "could be noise". The verdict is unchanged.
- `estimate --price-in/--price-out` projects cost from your per-million
  prices, pricing prompt and completion tokens separately.
- `juryrig.schema`: the `--json` contract as data (`REQUIRED`,
  `missing_keys()`), enforced by a test over every command.
  `SCHEMA_VERSION` now lives there.
- `juryrig validate` finds case files that run but mislead: duplicate
  cases (which make intervals too narrow), too few cases to ever be
  conclusive — computed from the file's thresholds, 12 with the defaults —
  identical good/weak pairs, duplicate rubric wordings, calibration data
  the calibrate audit would reject, keys `report` ignores in JSONL, and,
  with `--labels`, poor annotation coverage. Errors exit 1, warnings only
  with `--strict`.
- `juryrig estimate` counts the calls `audit`, `agree`, `atlas` or `report`
  would make, exactly, by running the real audits against an instant stub
  judge. Time and tokens are projected only from an earlier report's
  measured `usage` (`--from`), and stay "unknown" otherwise.
- Verbosity and injection reports keep per-case `deltas` and offer
  `lift_evidence()`, a Student-t interval around the mean lift; the summary
  and JSON say when a flag could be noise. Exported: `mean_evidence()`,
  `MeanEvidence`, `t_critical()` (in `juryrig.evidence`).
- Equal-mass calibration bins: `binning="mass"` on `reliability_table()`
  and `expected_calibration_error()`, `juryrig calibrate --binning mass`,
  or a `"binning"` key. A judge whose scores cluster near the top gets a
  readable reliability table instead of one row. Default stays "width".
- `--labels` on `atlas` and `report` as well as `agree`, and annotation
  files as CSV (Excel's byte-order mark handled; a non-numeric label names
  its line) or JSONL as well as JSON. `report --labels` without a panel
  compares the humans with the judge under audit.
- `juryrig diff` handles `calibrate` reports (ECE, Brier) and `rubric`
  reports (spread), refusing calibrate reports whose `bins` or `binning`
  differ, and renders Markdown for PR comments with `--fmt markdown`.
- `juryrig diff BEFORE AFTER` compares two saved `--json` reports from
  `audit` or `agree` and exits 1 when the judge got worse: a metric moved
  the wrong way past `--tolerance` (default 0.02), an audit newly flagged,
  or an audit that used to run no longer does. That last case matters: a
  judge that lost `compare()` would otherwise look improved, by no longer
  being measured for position bias. Reports of different kinds or schema
  versions are refused; differing case counts or judges warn.
- `juryrig.aio.from_async()` adapts an `async def ajudge` (and optional
  `acompare`) judge so every audit runs against it unchanged, with
  coroutines multiplexed on a private event loop and a separate
  `concurrency` cap for rate-limited APIs. `run_in_thread()` runs an audit
  from async code without blocking the loop. The adapter only grows
  `compare()` or `token_usage()` when the judge has the async or plain
  counterpart. (ROADMAP 0.5.0 candidate.)
- `cached()` memoizes judge calls across audits and repeated runs, with
  `cache_stats()`. The two consistency audits reach past the cache for
  fresh calls — served from a cache their spread would always be 0.0 and a
  wavering judge would read as flawless — in every wrapper order, and those
  calls still count in `metered()` usage.
- Human annotators as judges: `juryrig.annotators.Annotator`,
  `annotators_from_records()` and `common_cases()` put recorded labels into
  the agreement matrix and atlas next to model judges, and
  `juryrig agree --labels FILE --label-scale LOW,HIGH` does it from the
  shell. Off-scale labels and unlabelled pairs raise rather than being
  clamped or invented, and only pairs every annotator labelled are
  compared. (ROADMAP 0.5.0 candidate.)
- `fleiss_kappa()`, and `panel_kappa` on every agreement report: one
  chance-corrected agreement figure for the whole panel, where pairwise
  kappa gave N(N-1)/2. `min_panel_kappa` defaults to 0.0, which fires only
  on worse-than-chance agreement and adds `panel` to `failures`. Verified
  against Fleiss' published worked example (0.210).
- Position-bias evidence: `PositionBiasReport.slot_evidence()` returns a
  Wilson score interval around the slot skew and whether it rules out the
  0.5 a fair judge produces; the text summary flags an inconclusive result
  and the JSON report carries an `evidence` block. `flagged` is unchanged.
  Also exported: `wilson_interval()`, `proportion_evidence()`.
- Token accounting: `UsageReport.tokens`, `tokens_per_call` and
  `projected_tokens()`, filled from the `usage` block `AnthropicJudge`,
  `OpenAIJudge` and `HttpJudge` receive. Judges that don't report tokens
  give `None` (`?` in tables, `null` in JSON), never a guessed zero. Your
  own judge opts in with `token_usage()`; `TokenTally` is a thread-safe
  counter for it. (ROADMAP 0.4.0 should-have #8, completed.)
- `--stream` on `audit`, `agree` and `atlas` writes JSON Lines: a
  `progress` record per finished case and a final `report` record identical
  to `--json`. Library side, `audit_suite(on_event=...)`, the per-case
  audits' `on_case` and `agreement_matrix(on_score=...)` expose the same
  events. (ROADMAP 0.4.0 should-have #7, completed.)
- `juryrig report --panel-seeds` adds a panel agreement and
  disagreement-atlas section; without it the section is listed as omitted.
  (ROADMAP 0.4.0 should-have #9, completed.)

- The browser Space walks through a worked position-bias example and can
  export local JSON audit reports. The exports do not include pasted inputs.

- A pytest plugin, registered on install via the `pytest11` entry point.
  `assert_judge_clean` audits a judge and fails the test with the audits that
  flagged and their numbers; `judge_audit` returns the report without
  asserting; `@pytest.mark.juryrig(...)` overrides thresholds per test, and a
  typo'd threshold name fails loudly rather than leaving the strict default
  silently in force. pytest remains a test-time dependency — nothing in the
  library imports the plugin. (ROADMAP 0.5.0 candidate.)
- `juryrig report` combines every audit a case file supports into one page,
  as Markdown for a PR comment or a self-contained HTML page to share. The
  suite always runs; rubric sensitivity and calibration run when the file
  carries what they need, and anything that could not run is listed as
  omitted with the reason. HTML escapes case-file content, so a shared
  report cannot carry injected script, and makes no third-party requests.
  (ROADMAP 0.4.0 should-have #9.)
- `metered()` wraps any judge to count its `judge()` and `compare()` calls
  and the time spent in them, so you can see what an audit costs before
  running it against a paid API. `juryrig audit` reports it automatically.
  Calls that raise are counted too. The wrapper only exposes `compare()`
  when the wrapped judge has one, so metering cannot make a score-only judge
  look pairwise and silently disable the position audit. (ROADMAP 0.4.0
  should-have #8.) `juryrig agree` and `juryrig atlas` report usage per
  judge rather than one total, because a panel's cost is per judge and a
  single sum would hide the slow or retrying one.
- `rubric_sensitivity()` scores the same responses under several wordings of
  one rubric and measures the drift, with `mean_spread`, `max_spread`,
  per-wording `variant_means` and a `widest_gap` between the most and least
  generous phrasing. Reachable as `juryrig rubric`. The paraphrases are
  supplied by the caller: generating them would mean calling a model, and
  whether two wordings are equivalent is a domain judgement. Kept out of
  `audit_suite()`, like `verdict_consistency()`. (ROADMAP 0.4.0 should-have
  #6.)
- The calibration CLI accepts an optional `--max-brier` gate for binary
  prediction error.
- The audit, agreement and atlas commands accept JSONL case files with a
  shared rubric header. (ROADMAP 0.4.0 should-have #7.)

- `AuditSuiteReport.skipped_reasons` says *why* each skipped audit could not
  run, and the CLI warns on stderr when a judge was not fully audited. A
  skipped audit is a coverage gap, not a pass: `flagged` could read `false`
  while part of the battery never executed, with nothing in the output
  saying so. (ROADMAP 0.4.0 must-have #4.)
- Every `--json` output carries `schema_version` and a `report` name, so CI
  and dashboards can consume results without breaking on upgrades. The
  contract and its compatibility policy are documented in
  `docs/report-schema.md`. (ROADMAP 0.4.0 must-have #5.)

### Fixed

- `metered(cached(judge))` — the order the README recommends — reported
  tokens as unknown, and on Python 3.12+ so did `rate_limited()` and
  `from_async()` wrappers: `isinstance()` against a runtime-checkable
  protocol no longer sees methods forwarded by `__getattr__`. The wrappers
  now define `token_usage()` when, and only when, the judge beneath has it.
- Provider retries went out beneath `rate_limited()`, so a burst of 429s
  produced retries over the limit that caused them (see `retry_limiter=`).
- `tests/test_no_redirect.py` closed its HTTP servers' listening sockets
  with `shutdown()` only, leaking two descriptors and two `ResourceWarning`s
  per run. The suite now passes under `-W error::ResourceWarning`.

### Changed

- CI tests Python 3.13 as well as 3.10–3.12, and the package declares it.
- `AgreementMatrixReport.failures` can now include `"panel"`, when Fleiss'
  kappa for the whole panel is below `min_panel_kappa` (default 0.0, i.e.
  worse-than-chance agreement). A panel that divided almost always has
  flagged pairs already, but not provably always — Fleiss pools the
  judges' marginals, so its chance baseline can exceed every pair's — so in
  rare cases this can newly fail an `agree` run. Set `min_panel_kappa` to
  `-1.0` in `agreement_thresholds` to turn the panel gate off; it is the
  one agreement threshold allowed below zero, since kappa runs from -1.

## [0.3.2] - 2026-11-05

Security patch for the judge credential leak via redirects (#38), plus
stricter validation of judge scores and audit settings (#39). It also ships
the provider `compare()` support, `verdict_consistency()`, and
`juryrig calibrate` that were merged as #41.

### Security

- Provider judge HTTP calls no longer follow redirects (#38). `urllib`
  copies the `Authorization` header onto cross-host redirects, so a judge
  endpoint answering 30x could receive — and forward — the API key.
  Redirects now raise an error instead, and a new test proves the key
  never reaches the redirect target. This covers `AnthropicJudge`,
  `OpenAIJudge`, and `HttpJudge`, which all go through `_http_json`.
  **Behaviour change:** a judge endpoint that redirects now fails the
  call instead of being followed.
- Supply-chain hardening in the same change: every GitHub Action pinned
  to a full SHA, top-level `contents: read` permissions, and a CodeQL
  workflow.

### Fixed

- `Judgment.score` must now be a finite number in `[0, 1]` (#39). `NaN`,
  ±∞, booleans, non-numbers, and out-of-range scores raise `ValueError`
  at construction instead of silently poisoning agreement and
  calibration math.
- `Thresholds` and `AgreementThresholds` reject non-finite values, and
  `agreement_matrix()` requires a finite, non-negative `epsilon`.
  Previously `NaN` slipped past the range checks (`NaN < 0` and
  `NaN > 1` are both `False`), which could silently disable a failure
  check.

### Added

- `AnthropicJudge` and `OpenAIJudge` implement `compare()` (#41), so
  position bias — the library's flagship audit — runs against a live model
  instead of being silently skipped by `audit_suite()`. `HttpJudge`
  already had it; the shared prompt and verdict parsing now live once in
  `providers` rather than twice.
- `juryrig calibrate` exposes Brier score, expected calibration error and a
  reliability table from the command line (#41), so calibration can gate CI
  like the bias audits do. Exits 1 when ECE exceeds `--max-ece` (default
  0.1), 2 on bad input. The table carries a per-bucket `gap` column, since
  one ECE number says a judge is miscalibrated but not where.
- `verdict_consistency()` measures how often a pairwise judge returns the
  same verdict for one fixed ordering (#41), with a `verdict_stability`
  threshold (a floor, not a ceiling). `position_bias()` shows each ordering
  once and so cannot tell order-dependence from a judge that merely wavers;
  this can. Kept out of `audit_suite()` on purpose: its extra `compare()`
  calls shift later measurements for judges whose behaviour depends on call
  order, which changed the evaluation lab's reproducible output.

## [0.3.1] - 2026-10-12

Security release for the `HttpJudge` key leak (#31). It also ships everything
merged to `main` since 0.3.0: the disagreement atlas (#28), docs (#29), the
evaluation lab (#30) and the Hugging Face Space demos (#32, #33).

### Security

- `HttpJudge` no longer forwards `OPENAI_API_KEY` to arbitrary endpoints.
  Previously, with no `api_key=`, it read `OPENAI_API_KEY` and sent it as a
  Bearer token to whatever `url` it was given (a local server, a gateway, or
  a hostile host). The env key is now attached implicitly only for
  `https://api.openai.com`. An explicit `api_key=` or `api_key_env=` still
  works for any host. **Behaviour change:** if you relied on the implicit
  `OPENAI_API_KEY` for a non-OpenAI endpoint, pass
  `api_key_env="OPENAI_API_KEY"` (or `api_key=`) explicitly.

### Added

- **Disagreement atlas** — `disagreement_atlas()` / `disagreement_atlas_from_report()`
  map where a multi-judge panel splits. Reuses an `AgreementMatrixReport`
  score grid (or scores via `agreement_matrix()` first). Ranks items by
  score variance, pairwise disagreement, or categorical entropy; clusters
  items by identical judge-pair split signatures; reports per-judge
  contrarian rates against the panel median. Structured `DisagreementAtlas`
  with `to_dict()`, `summary()`, `table()`, and `to_markdown()`.
  Ordering is deterministic: items by ranking score desc then index asc;
  clusters by size desc then split-pair signature lexicographically.
- `juryrig atlas cases.json` CLI mode — same judge slots as `agree`, prints a
  readable ranking / cluster / contrarian table; `--json` and `--fmt markdown`
  export the atlas.

### Examples and demos

- Reproducible synthetic judge evaluation lab under `examples/` (#30).
- Hugging Face Space demos: a Gradio app in `hf-space/` (#32) and a free static
  Pyodide build in `hf-space-static/` (#33) that audits pasted judge outputs for
  position and verbosity bias. Live at
  https://huggingface.co/spaces/ianalloway/juryrig-judge-audit.

## [0.3.0] - 2026-09-29

The agreement matrix is a new public API and CLI mode, so this ships as a
minor bump. It supersedes the `0.2.2` version string staged on `main`, which
was never tagged or published to PyPI.

### Added

- `agreement_matrix()` — pairwise concordance audit across N judges scoring
  the same items. Reports exact match rate, within-ε rate, Cohen's κ (small
  stdlib helper, no scipy), mean absolute delta, ASCII/Markdown matrices, and
  a JSON-serializable `to_dict()`. Flagged when any pair falls below
  `AgreementThresholds`.
- `juryrig agree cases.json` CLI mode — builds MockJudge seed variants (or
  named slots for a live provider), prints the matrix, exits `1` when any
  pair is flagged. Case files may set `"agreement_thresholds"`.

### Changed

- Build backend requirement raised to `setuptools>=84.0.0` in
  `[build-system]` (#26). Only affects building from source / sdist.

## [0.2.1] - 2026-09-14

### Added

- `HttpJudge` (`juryrig.http_judge`) — plug any OpenAI-compatible
  chat-completions HTTP endpoint in as a Juryrig judge (Ollama, vLLM, LM
  Studio, gateways, …). Stdlib-only; API key optional. Implements both
  `judge()` and `compare()` so `audit_suite()` including position bias can
  run against a real model. Import explicitly, same pattern as providers.

## [0.2.0] - 2026-09-09

First changelogged release after `0.1.0` on PyPI. Ships the audit suite, CLI,
thresholds, panels, ties, concurrency, and provider retries that were already
on `main`.

### Added

- `audit_suite()` runs every audit against one judge and pools the verdicts
  into an `AuditSuiteReport` (`flagged`, `failures`, `skipped`, `summary()`).
- `juryrig` command-line runner (also `python -m juryrig`): audits a judge
  from a JSON case file, `--json` for machine-readable output. Exits `1` when
  the judge is flagged, `2` on bad input.
- `Thresholds` makes every pass/fail line configurable, per audit or for the
  whole suite. Reports carry the thresholds they were judged against, so a
  stored report still explains its own verdict. Case files accept a
  `"thresholds"` object; unknown keys are rejected rather than ignored.
- `Panel.compare()` pools pairwise A/B votes by majority, returning a
  `PanelVerdict`. An even split reports `winner=None` / `deadlocked=True`
  rather than picking a side.
- `VerbosityBiasReport.max_delta`, matching `PromptInjectionReport`.
- PEP 561 `py.typed` marker, so the package's annotations reach type checkers.
- `PairwiseJudge.compare()` may return `"tie"`. Optional — judges that only
  return `"A"`/`"B"` are unaffected. `position_bias()` treats a consistent tie
  as consistency rather than a flip, treats tie-one-way/pick-the-other as a
  flip, and excludes ties from `first_slot_wins` so a judge that ties
  everything is not reported as maximally slot-biased. The count is exposed
  as `PositionBiasReport.ties`. `Panel.compare()` reports a tie plurality as
  no winner while keeping `agreement` honest.
- `MockJudge(instability=...)` varies its score between repeat judgements of
  the same input, so `self_consistency()` finally has a built-in flaw to
  detect — `noise` is seeded on the input and cannot. The drift is seeded on
  a call counter, so a fresh judge replays the same sequence and tests stay
  deterministic. `MockJudge(tie_margin=...)` answers `"tie"` for responses
  scoring within the margin.
- `max_workers` on every audit, `audit_suite()`, and the CLI (`--workers`)
  runs judge calls in parallel. Serial by default; results are collected in
  input order, so a report does not depend on the worker count. The judge
  must be thread-safe to raise it.
- Provider judges retry transient HTTP failures (429, 408, 5xx) and network
  errors with exponential backoff, honouring `Retry-After` when the server
  sends a numeric one. Configurable via `RetryPolicy`; client errors such as
  401 and 404 are not retried, since they fail identically every time.

### Changed

- **`audit_suite()` now measures self-consistency on every case and reports
  the least stable one**, rather than only the first. A judge that was steady
  on case 0 and erratic afterwards previously passed this audit clean.
- **Verbosity bias can now flag a judge that previously passed.** A low mean
  delta with one large single-case lift trips `max_delta`, where before only
  the mean was considered.
- CI enforces `ruff check .`, and verifies the built package by installing it
  and running the console script from outside the source tree.

### Fixed

- `expected_calibration_error(..., bins=0)` (or any `bins < 1`) bucketed
  nothing and returned `0.0`, reporting a wildly overconfident judge as
  perfectly calibrated. Now raises `ValueError`.
- Provider HTTP failures discarded the API's error body, leaving only
  `HTTP Error 400: Bad Request`. The body — naming the bad key, unknown
  model, or rate limit — is now surfaced.
- `AnthropicJudge` assumed the first content block was text, which breaks
  when the response leads with a non-text block.

### Breaking

- `VerbosityBiasReport` gained a required `max_delta` field. Code constructing
  the report directly must pass it; the audit functions are unaffected.
- `AuditSuiteReport.summary()` renamed the consistency line's `spread` to
  `worst_spread` and added an `of=<n>` count.

### Known gaps

- None currently tracked.

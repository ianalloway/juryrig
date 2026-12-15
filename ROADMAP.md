# juryrig roadmap

_Last updated 2026-12-15. This is a plan, not a promise. Items move when evidence says they should._

## Where things stand

- **PyPI:** 0.3.2 (2026-11-05): the security patch — judges refuse HTTP redirects so API keys can't leak, NaN/∞ scores and thresholds are rejected — plus provider `compare()`, `verdict_consistency()` and `juryrig calibrate`.
- **Unreleased:** everything in `[Unreleased]` in `CHANGELOG.md` — all 0.4.0 must-haves and should-haves, and both 0.5.0 candidates listed below. The version in `pyproject.toml` still reads 0.3.2; choosing the next version number and publishing are the remaining steps.
- **Open issues:** none.

## 0.3.2: security patch (ship first, small)

#38 closes a credential-leak path, so it shouldn't wait for 0.4.0 features.

- [x] Add #38 and #39 to the CHANGELOG under `[0.3.2]` (Security / Fixed).
- [x] Bump `pyproject.toml` and `juryrig/__init__.py` to `0.3.2`.
- [x] Tag and publish 0.3.2 to PyPI.
- [x] Bump the HF Space pins (`hf-space/`, `hf-space-static/`) to `0.3.2` (#62).

## 0.4.0: "every judge, every audit, from the CLI"

Theme: close the gaps where a headline feature is missing for some judges or can't be reached without writing Python.

### Must have

| # | Item | Why | Source |
|---|---|---|---|
| 1 | Provider `compare()` for `AnthropicJudge` / `OpenAIJudge`, with the pairwise prompt and parser shared with `HttpJudge` | `audit_suite()` currently skips the position audit for the named providers without saying so | #41 |
| 2 | `verdict_consistency()` | Tells run-to-run wavering apart from true position bias. Kept out of `audit_suite()` on purpose (see #41) | #41 |
| 3 | `juryrig calibrate` CLI, with an ECE gate and a per-bucket gap column | Calibration can gate CI like the bias audits do | #41 |
| 4 | ~~`audit_suite()` reports which audits it **skipped** and why, both in the report and as a CLI warning~~ **done** | No more silent coverage gaps (the bug #41 found) | new |
| 5 | ~~Stable JSON report schema, versioned with a `schema_version` field and documented in `docs/report-schema.md`~~ **done** | Lets CI and dashboards consume results without breaking on upgrades | new |

### Should have

| # | Item | Why |
|---|---|---|
| 6 | ~~Rubric-sensitivity audit: paraphrase the rubric and measure score drift~~ **done** | Rubric wording is a hidden degree of freedom in most judge setups |
| 7 | ~~JSONL input for `audit` / `agree` / `atlas`~~ **done** (#55); ~~streaming output~~ **done** as `--stream` | Real eval sets are large, and line-delimited data is what scoring runs emit |
| 8 | ~~Cost and latency accounting per judge (`calls`, `seconds`, tokens)~~ **done** via `metered()`, per judge for `agree`/`atlas`, tokens from the provider's own `usage` block | Lets you see what an audit costs before running it on a paid API |
| 9 | ~~Markdown/HTML one-page report that combines the suite, rubric sensitivity, calibration and the atlas~~ **done** as `juryrig report`, atlas via `--panel-seeds` | Something to drop into a PR comment or share with stakeholders |

### Could have (0.5.0 candidates)

- ~~A pytest plugin exposing fixtures and a marker that fail a test when a judge crosses thresholds~~ **done** as `juryrig.pytest_plugin`.
- ~~Async judges (`ajudge` / `acompare`) for high-throughput panels~~ **done** as `juryrig.aio.from_async()`.
- ~~An inter-annotator view that treats human labelers like judges in the agreement matrix and atlas~~ **done** as `juryrig.annotators` and `agree --labels`.

### Added beyond the plan

Shipped alongside the 0.4.0 work, each closing a gap that produced a wrong
or unhelpful answer rather than a missing feature:

- **Panel-wide agreement** — Fleiss' kappa, since N(N-1)/2 pairwise kappas
  gave no single answer to "does this panel agree?".
- **Evidence on position bias** — a Wilson interval that says when a flag is
  consistent with chance at the sample size run.
- **`cached()`** — memoized judge calls that still give the consistency
  audits fresh calls, so a cache cannot make a wavering judge look stable.
- **`juryrig diff`** — fails CI when a judge got worse between two saved
  reports, including when an audit silently stopped running.

- **`juryrig validate`** — catches case files that run but mislead, such
  as duplicates that make intervals too narrow.
- **`juryrig estimate`** — exact call counts before a paid run.
- **Equal-mass calibration bins** — a readable reliability table for judges
  whose scores cluster.

### Done from the previous candidates list

- ~~Evidence intervals for the verbosity and injection audits~~ **done**
  (Student-t, `lift_evidence()`).
- ~~A `--labels` option for `report`~~ **done**, plus `atlas --labels` and
  CSV/JSONL annotation files.
- ~~`diff` for `atlas` and `calibrate` reports~~ `calibrate` and `rubric`
  **done**. `atlas` is deliberately not diffed: it ranks items rather than
  scoring the judge, so there is no single "worse" to gate on — diff the
  `agree` report from the same panel instead.

### Third round

- ~~An evidence interval for self-consistency~~ **done** as
  `AuditSuiteReport.wavering()`: the share of cases past the threshold,
  with an interval, beside the worst case the verdict rests on.
- ~~`estimate --price`~~ **done** as `--price-in` / `--price-out`, pricing
  prompt and completion tokens separately; still no shipped price list.
- `juryrig consistency` — the CLI path for `verdict_consistency()`, to tell
  a position flag from a judge changing its mind.
- `--explain` and `--cases-csv` — which cases are behind a flag, on screen
  or in a spreadsheet (formula-injection safe).
- Evidence in `juryrig diff` — Welch intervals on per-case lifts.
- `--rate` / `rate_limited()` — stay under an API's rate limit.
- `juryrig calibrate-judge` — calibrate a live judge against human labels.
- `juryrig.schema` — the `--json` contract as a registry, enforced by a test.

### Fourth round

- ~~`--explain` for `agree`~~ **done**: the widest gaps behind each flagged
  pair, and the widest spreads behind a flagged panel.
- `--cache PATH` — answers persist across runs, keyed on the judge that
  actually answers and juryrig's version.
- `diff` and `estimate` cover `consistency` and `calibrate-judge`.
- `report` names the cases behind a flagged suite.
- Provider retries take rate-limit slots (`retry_limiter=`).
- `validate` warns on responses that already address the judge.
- Token counts survive `cached()`, `rate_limited()` and `from_async()` on
  Python 3.12+; CI runs 3.13.

### Next candidates

- A version bump and release. Everything since 0.3.2 is unreleased, and the
  README marks the APIs not yet on PyPI; this is the item with the most
  user-visible value left, and it is the maintainer's call.
- Rate limiting for `juryrig.aio` judges: `--rate` covers sync judges, and an
  async judge's own concurrency cap is the only limit today.
- Cache housekeeping: the `--cache` file only grows. A `juryrig cache
  prune` that drops entries from older juryrig versions (which can never
  hit again) would keep it small without risking a stale answer.
- Rate limiting by tokens as well as requests: providers cap both, and
  `--rate` only spaces requests.

### Explicitly out of scope

- Hosting, telemetry, or any network call the user didn't configure.
- Runtime dependencies. juryrig stays zero-dependency, and provider SDKs remain optional.

## Release checklist (0.4.0)

- [ ] All Must-have items merged, with tests offline (mock HTTP only).
- [ ] The evaluation lab's documented numbers are unchanged, or deliberately updated with a note.
- [ ] README capability table updated, and the CHANGELOG `[0.4.0]` section written.
- [ ] Version bumped in both places, tagged, published, and the HF Spaces repinned.

## Triage proposal

There are no open issues to triage today. Proposed label set (none created yet):

| Label | Use |
|---|---|
| `audit` | New or changed bias/consistency audits |
| `provider` | Judge adapters (OpenAI, Anthropic, HTTP) |
| `cli` | `juryrig` command-line modes |
| `report` | Output formats and schema |
| `security` | Key handling, redirects, supply chain |
| `release` | Version bumps, changelog, publishing |
| `0.4.0` | Milestone (better as a GitHub milestone than a label) |

Cleanup suggestions for the existing labels (not applied): `aardvark` and `codex` look like bot or tool labels. Keep them only if an integration uses them. The `invalid` and `wontfix` defaults can stay.

To file as issues once approved, one per row: Must-have items 4 and 5, Should-have items 6 to 9, and the 0.3.2 patch release.

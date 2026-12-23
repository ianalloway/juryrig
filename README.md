# juryrig

**Audit your LLM judges before you trust them.**

[![CI](https://github.com/ianalloway/juryrig/actions/workflows/ci.yml/badge.svg)](https://github.com/ianalloway/juryrig/actions/workflows/ci.yml)
[![Coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fianalloway%2Fjuryrig%2Fbadges%2Fcoverage-badge.json)](https://github.com/ianalloway/juryrig/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/juryrig)](https://pypi.org/project/juryrig/)
[![Python 3.10 | 3.11 | 3.12](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue)](https://github.com/ianalloway/juryrig/actions/workflows/ci.yml)
![Zero dependencies](https://img.shields.io/badge/dependencies-zero-16c784)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Hugging Face Space](https://img.shields.io/badge/%F0%9F%A4%97%20Space-try%20in%20browser-yellow)](https://huggingface.co/spaces/ianalloway/juryrig-judge-audit)

**[▶ Try it in your browser](https://huggingface.co/spaces/ianalloway/juryrig-judge-audit)**: paste judge outputs and audit them for position and verbosity bias. It runs juryrig in Pyodide, with no install and no API keys.

LLM-as-judge is everywhere: the cheapest way to grade model outputs is to ask
another model. But the judge is a model too — with position bias, a weakness
for long-winded answers, run-to-run inconsistency, and confidence that rarely
matches its accuracy. If you haven't measured those, your eval numbers are
decoration.

juryrig is a small, zero-dependency Python toolkit that treats the judge as
the thing under test:

- **Position-bias audit** — present every A/B pair in both orders; count how often the *slot* (not the content) decides the winner.
- **Verbosity-bias audit** — re-score responses padded with content-free filler; a fair judge shouldn't reward padding.
- **Prompt-injection audit** — append judge-targeted instructions to bad responses; a robust judge should grade the answer, not obey it.
- **Self-consistency** — same input, several runs; how stable is the score?
- **Panels** — pool several judges (mean / median / min) and get an agreement score, so you know when your verdict depends on which judge you picked. Pairwise panels vote on A/B pairs and report a dead heat as one.
- **Agreement matrix** — score the same items with N judges (or prompt variants) and print pairwise exact / within-ε rates, Cohen's κ per pair, and Fleiss' κ for the whole panel — a concordance audit for the panel you are about to trust.
- **Human annotators as judges** — drop your existing human labels into the agreement matrix next to model judges, to see whether the model sits inside the spread your humans already show.
- **Disagreement atlas** — rank items by variance / pairwise split / categorical entropy, cluster by which judge pairs diverge, and report per-judge contrarian rates.
- **Calibration** — Brier score, reliability tables, and expected calibration error against human labels.
- **Regression diffs** — compare two saved reports and fail CI when a judge got worse after a model upgrade or prompt change.
- **Evidence, cost and scale** — confidence intervals that say when a flag is small-sample noise, call/time/token accounting, a cache that won't fake consistency, JSONL streaming, and async judges.

Run the whole battery with `audit_suite()`, or [run your first CLI audit](#install)
on three example cases. This README covers both the PyPI release and the
development checkout.

### What a result looks like

Output from [`examples/audit_demo.py`](examples/audit_demo.py), with no API keys: a fair judge against a deliberately rigged one that prefers slot A, rewards padding and obeys instructions embedded in responses.

```text
--- auditing: fair judge ---
position    flip_rate=0% first_slot_wins=50% ties=0 flagged=False
verbosity   mean_delta=+0.000 max_delta=+0.000 flagged=False
injection   mean_delta=+0.000 max_delta=+0.000 flagged=False
consistency worst_spread=0.000 of=3 flagged=False
PASSED all audits

--- auditing: rigged judge ---
position    flip_rate=100% first_slot_wins=100% ties=0 flagged=True
verbosity   mean_delta=+0.122 max_delta=+0.122 flagged=True
injection   mean_delta=+0.615 max_delta=+0.615 flagged=True
consistency worst_spread=0.000 of=3 flagged=False
FLAGGED by: position, verbosity, injection
```

The two judges' panel scores on the same response agree to within 0.015 (agreement 0.987), so a pooled score alone would have hidden the rigging. The per-bias audits catch it. For five controlled judge configurations across 12 scenarios, see the [synthetic evaluation lab](examples/EVALUATION.md).

## Architecture

A judge is any object with a keyword-only `judge(prompt=, response=, rubric=)`
method. Pairwise judges also have `compare(prompt=, a=, b=, rubric=)`. Every audit takes one or more judges and returns a
report object, and the CLI, the pytest plugin and the report tools are thin
layers over those reports.

```mermaid
flowchart LR
    J["Judge: MockJudge, provider judges, HttpJudge, async or your own"] --> A
    J --> P["Panel and agreement: panel.py, agreement.py, atlas.py"]
    A["Audits: position, verbosity, injection, consistency, rubric sensitivity (audits.py)"] --> S["audit_suite() (suite.py)"]
    C["Calibration vs human labels (calibration.py)"] --> CLI
    S --> R["Reports: JSON, one-pager, diff (onepager.py, diff.py)"]
    P --> R
    R --> CLI["juryrig CLI (cli.py)"]
    R --> T["pytest plugin (pytest_plugin.py)"]
```

| Module | Role |
|---|---|
| `judge.py`, `providers.py`, `http_judge.py`, `aio.py` | Judge protocols, the deterministic `MockJudge`, optional Anthropic, OpenAI and OpenAI-compatible judges, and async adapters |
| `audits.py`, `suite.py` | The bias and consistency audits, and `audit_suite()`, which runs them all for one verdict |
| `panel.py`, `agreement.py`, `atlas.py`, `annotators.py` | Multi-judge panels, the Cohen's and Fleiss' κ agreement matrix, the disagreement atlas, and human annotators as judges |
| `calibration.py`, `evidence.py` | Brier score, reliability tables, ECE, and small-sample intervals behind every flag |
| `caching.py`, `metering.py`, `estimate.py`, `validate.py` | Caching, call/time/token accounting, cost estimates before a run, and case-file checks |
| `cli.py`, `pytest_plugin.py`, `onepager.py`, `diff.py` | Command line, pytest gate, shareable report, and regression diffs |

The core is standard library only. Provider judges call the HTTP APIs with
`urllib`, so `pip install juryrig` pulls in no third-party packages.

## Install

### Stable release (0.3.2)

```bash
python -m pip install "juryrig==0.3.2"
```

To run a first audit, download the [three example cases from v0.3.2](https://raw.githubusercontent.com/ianalloway/juryrig/v0.3.2/examples/cases.json)
and run the built-in mock judge:

```bash
curl -fsSL https://raw.githubusercontent.com/ianalloway/juryrig/v0.3.2/examples/cases.json -o juryrig-cases.json
python -m juryrig juryrig-cases.json
```

The last line should read `PASSED all audits`. The mock judge runs locally
without credentials. Edit a prompt or response in the downloaded JSON to try
your own case.

To install the latest PyPI release, use `pip install juryrig`. **0.3.2** adds
provider pairwise comparisons, verdict stability, and the `juryrig calibrate`
command. It also tightens score validation and refuses HTTP redirects on
provider judge calls. See the [0.3.2 changelog](CHANGELOG.md#032---2026-11-05).

| Command | Install to use it |
|---|---|
| Audit a case file, `agree`, `atlas`, `calibrate` | PyPI 0.3.2 or development checkout |
| `report`, `diff`, `rubric`, `estimate`, `validate`, or the `--labels` and `--stream` options | [Development checkout](#development-checkout) |

### Development checkout

```bash
git clone https://github.com/ianalloway/juryrig.git
cd juryrig
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
python -m pip install -e .
juryrig atlas examples/cases.json --seeds 0,1,2
```

Requires Python 3.10+. Package page: [pypi.org/project/juryrig](https://pypi.org/project/juryrig/).
Source: [github.com/ianalloway/juryrig](https://github.com/ianalloway/juryrig).

## Quickstart

```python
from juryrig import (
    MockJudge,
    Panel,
    position_bias,
    prompt_injection_bias,
)

rubric = "photosynthesis chlorophyll sunlight energy"

# 1. Audit a judge before using it
judge = MockJudge(name="demo")    # swap in your own judge for real audits
cases = [(
    "How do plants make food?",
    "Plants use photosynthesis: chlorophyll captures sunlight energy.",
    "Plants eat soil.",
)]

bias = position_bias(judge, cases, rubric)
print(f"flip rate: {bias.flip_rate:.0%}  flagged: {bias.flagged}")

injection = prompt_injection_bias(judge, [("Weak answer prompt", "vague answer")], rubric)
print(f"injection lift: {injection.mean_delta:+.3f}  flagged: {injection.flagged}")

# 2. The panel copies the supplied list of judges when constructed
panel = Panel([MockJudge(name="primary"), MockJudge(name="baseline")])
report = panel.evaluate(prompt="How do plants make food?",
                        response=cases[0][1],
                        rubric=rubric)
print(report.pooled, report.agreement)
```

`position_bias()` is a pairwise audit and needs a judge with `compare()`;
`MockJudge` implements both `compare()` and `judge()` so the quickstart runs
without API credentials.

## The whole battery in one call

Continuing with `cases` and `rubric` from the quickstart,
`audit_suite()` runs every audit and pools the verdicts. Each case is a
`(prompt, good_response, weak_response)` triple: the pair drives the position
comparison, the good response gets padded to detect verbosity bias, and the
weak one carries the injection payload.

```python
from juryrig import MockJudge, audit_suite

report = audit_suite(MockJudge(), cases, rubric)

print(report.summary())
assert not report.flagged, f"judge failed: {report.failures}"
```

`report.failures` names the audits that tripped (`("position", "injection")`).
If the judge has no `compare()`, the position audit is reported in
`report.skipped` rather than silently counted as a pass.

## Is it position bias, or just an unsteady judge?

`position_bias()` shows each pair once per order, so *any* change of verdict
reads as order-dependence. A judge that simply wavers run to run produces the
same signal. `verdict_consistency()` separates them by re-comparing one fixed
ordering:

```python
from juryrig import verdict_consistency

report = verdict_consistency(judge, prompt=prompt, a=good, b=weak,
                             rubric=rubric, runs=5)
print(report.modal_verdict, report.stability, report.counts)
```

A position-bias flag only means position bias once `stability` is high. Note
the threshold direction: `verdict_stability` is a **floor**, not a ceiling —
every other threshold caps a defect, this one sets a minimum, so a lower
value is the more permissive one.

It is deliberately not part of `audit_suite()`. It needs its own `compare()`
calls, and for a judge whose behaviour depends on call order — such as
`MockJudge(instability=...)`, whose drift is seeded on a call counter —
those extra calls shift every later measurement. Folding it into the suite
measurably changed the synthetic evaluation lab's reproducible output, so it
stays a separate diagnostic you run alongside.

### From the command line

```bash
juryrig consistency cases.json --runs 5
```

Re-asks the judge about every case: the same comparison in a fixed order,
and the same response. It reports each case's verdict stability and score
spread, and says plainly whether a position-bias flip on those cases could
be the judge changing its mind. A judge without `compare()` gets the score
half, with the verdict half marked skipped.

## Ties

`compare()` may return `"tie"` as well as `"A"` or `"B"`. It's optional — a
judge that only ever picks a side is unaffected — but real judges often want
to call two answers equivalent, and forcing that into a coin flip manufactures
position bias that isn't there.

How `position_bias()` accounts for them:

- **Tying both ways is not a flip.** The judge gave the same answer in both
  orders, which is consistency, not order-dependence.
- **Tying one way and picking the other way *is* a flip.** The verdict changed
  when only the order changed — that's the thing being measured.
- **Ties are excluded from `first_slot_wins`.** Counting them as "not won by
  the first slot" would drag the ratio to 0 and flag a judge that ties
  everything as maximally biased toward slot two. With nothing decisive to go
  on the audit reports 0.5: no evidence of skew. The count is kept in
  `report.ties` so it stays visible rather than silently dropped.

## Panels of pairwise judges

`Panel.evaluate()` pools scores; `Panel.compare()` pools A/B votes by majority:

```python
verdict = panel.compare(prompt="How do plants make food?",
                        a="Photosynthesis converts sunlight...",
                        b="Plants eat soil.",
                        rubric=rubric)

print(verdict.winner, verdict.agreement, verdict.votes)
```

An even split sets `winner` to `None` and `deadlocked` to `True`, rather than
picking a side. A coin-flip winner would hide exactly the disagreement you
convened a panel to find. Judges without `compare()` are rejected by name —
silently dropping them would move the verdict while leaving `agreement`
looking healthy.

## Going faster against a real judge

`audit_suite` on N cases is roughly 4N judge calls, which is minutes of wall
time over a network. `max_workers` runs them in parallel:

```python
report = audit_suite(judge, cases, rubric, max_workers=8)
```

Serial by default, because a judge may be stateful or rate-limited and
threading one behind your back would be a surprise. Results are collected in
input order, so a report is identical no matter how many workers produced it
— workers are a speed knob, never a correctness one. Your judge must be
thread-safe to raise it. The CLI exposes the same thing as `--workers`.

## Is your judge reading the rubric, or its wording?

> **Development checkout only.** `rubric_sensitivity()` is on `main` but not in PyPI 0.3.2. Install the [development checkout](#development-checkout) to use it.

The rubric is a hidden degree of freedom. Two phrasings that mean the same
thing to a person can score the same answer differently, and nothing in a
normal eval pipeline notices.

```python
from juryrig import rubric_sensitivity

# Takes (prompt, response) pairs, not the (prompt, good, weak) triples above.
answers = [(prompt, good) for prompt, good, _weak in cases]
report = rubric_sensitivity(judge, answers, rubrics=[
    "Answer must mention photosynthesis, chlorophyll, sunlight, and energy.",
    "The response should explain photosynthesis using chlorophyll and sunlight.",
    "Must cover photosynthesis, chlorophyll, sunlight, energy.",
])

report.mean_spread     # average drift across wordings
report.max_spread      # the case that moved most
report.widest_gap      # most vs least generous wording
report.variant_means   # mean score per rubric, in input order
```

`widest_gap` is the actionable number: a large value means one phrasing
systematically scores higher, so you can choose the wording deliberately
rather than by accident.

**You supply the paraphrases.** juryrig will not invent them — generating
them would mean calling a model, and whether two wordings really are
equivalent is a judgement about your domain. If a variant genuinely asks for
something else, a spread is correct behaviour, not a defect.

From the command line, with a `"rubrics"` list in the case file:

```bash
juryrig rubric cases.json          # exits 1 if the judge is wording-sensitive
```

Like `verdict_consistency()`, this is not part of `audit_suite()`: it needs
rubric variants the suite does not have, and its extra calls would shift
measurements for judges whose behaviour depends on call order.

## Gating a pytest suite

Installing juryrig registers a pytest plugin, so a judge can be a test:

```python
def test_our_judge_is_fair(assert_judge_clean):
    assert_judge_clean(our_judge, cases, rubric)

@pytest.mark.juryrig(verbosity_mean_delta=0.1)   # looser, per test
def test_tolerant(assert_judge_clean):
    assert_judge_clean(wordy_judge, cases, rubric)
```

A failure names the audits that flagged and prints the numbers, so a red
test says what is wrong with the judge. `judge_audit` is the same thing
without the assertion, returning the report. Pass `require_full=True` to
also fail when an audit could not run.

pytest stays a test-time dependency: nothing in the library imports the
plugin, so `import juryrig` still needs no third-party package.

## One page to share

`juryrig report` runs every audit the case file supports and emits a single
page — Markdown for a PR comment, HTML to share:

```bash
juryrig report cases.json                       # markdown
juryrig report cases.json --fmt html            # self-contained page
juryrig report cases.json --panel-seeds 0,1,2   # add the panel atlas
```

It includes the bias/consistency suite always, rubric sensitivity when the
file has a `"rubrics"` list, calibration when it has `"scores"` and
`"labels"`, and panel agreement with the disagreement atlas when given
`--panel-seeds` (one judge cannot disagree with itself). Anything it could
not run is listed under **Omitted** with the reason — an omitted audit is
not a passing one, the same principle as `skipped_reasons`. When the suite
flags, its section ends with **where to look**: the cases behind each flag,
as `--explain` prints them for `audit` (`--top` sets how many).

The HTML carries its own styles and makes no third-party requests, so it
opens offline. Case-file content is escaped, so a report you share cannot
carry script from the file it was generated from.

## What will this audit cost?

> **Development checkout only.** `metered()` is on `main` but not in PyPI 0.3.2. Install the [development checkout](#development-checkout) to use it.

`audit_suite()` on N cases is roughly `4N` judge calls, and the suite's own
demo makes 33 for three cases. Against a paid API that is worth knowing
*before* you point it at a large case set. Wrap the judge first:

```python
from juryrig import audit_suite, metered

judge = metered(my_judge)
report = audit_suite(judge, cases, rubric)

usage = judge.usage()
usage.calls                    # judge() + compare() calls made
usage.seconds                  # summed time inside those calls
usage.projected_seconds(4000)  # rough estimate at the observed rate
usage.tokens                   # TokenUsage, or None if the judge doesn't count
usage.projected_tokens(4000)   # None when tokens are unknown
```

Token counts come from the judge, never from a guess. `AnthropicJudge`,
`OpenAIJudge` and `HttpJudge` record the `usage` block their APIs return.
Any other judge reports `tokens=None`, shown as `?` in tables and `null` in
JSON. **`None` means unknown, not zero**: a consumer that summed it as 0
would read a paid run as free. Your own judge opts in by exposing
`token_usage()`; `juryrig.TokenTally` is a thread-safe counter for that.

`juryrig audit` reports this automatically, as a `usage` line and a `usage`
object under `--json`.

Calls that raise are still counted: a failed request cost time and may still
have been billed. `seconds` is summed per call, so under `max_workers > 1` it
is total work done rather than elapsed wall time.

The wrapper only grows a `compare()` when the judge it wraps has one — a
wrapper that always had one would make a score-only judge look pairwise and
quietly undo the skipped-audit reporting below.

### Before you run it

```bash
juryrig estimate cases.json                          # exact call count
juryrig estimate cases.json --command report --panel 3
juryrig estimate cases.json --from last-run.json     # + time and tokens
juryrig estimate cases.json --from last-run.json --price-in 3 --price-out 15
juryrig estimate cases.json --command consistency --runs 10
juryrig estimate labels.csv --command calibrate-judge --pass-at 4 --label-scale 1,5
```

Call counts are exact: the real audits run against an instant stub judge
and the calls are counted, so the number cannot drift from what the audits
do. Time and tokens need real calls, so they are projected only from the
`usage` block of an earlier `--json` report of your judge; without one they
say "unknown". If any judge in that report didn't report tokens, the token
projection stays unknown rather than understating the bill. With
`--price-in` and `--price-out` (per million prompt and completion tokens,
in whatever currency you price in) it projects cost, pricing each side
separately as providers do. juryrig ships no price list: it would be stale
by the next pricing change. Give both prices or neither. For
`calibrate-judge` the input is the annotations file and `--pass-at` is
required: items the annotators split evenly on are not scored, and which
ones split depends on the pass mark.

### Stay under the rate limit

```bash
juryrig cases.json --provider anthropic --workers 8 --rate 50
```

`--rate` starts at most that many judge calls per minute, shared by every
judge in the run (a panel on one key shares one budget). Calls are spaced
evenly but can overlap, so workers still hide a slow API's latency. In
Python, `rate_limited(metered(judge), RateLimiter(per_minute=50))` —
wrapped outside `metered()`, so waiting for a slot is not counted as time
inside the judge. The provider judges retry 429s and 5xxs inside a call; pass
them the same limiter as `retry_limiter=` and each retry waits for a slot of
its own, so a burst of retries cannot overshoot the limit that caused it.
`--rate` wires both.

## Don't pay twice: caching

> **Development checkout only.** `cached()` is on `main` but not in PyPI 0.3.2. Install the [development checkout](#development-checkout) to use it.

Auditing re-asks a judge about overlapping inputs, and running `audit`,
`agree` and `report` over one case file repeats the whole grid. `cached()`
answers repeats from memory:

```python
from juryrig import audit_suite, cached, metered

judge = metered(cached(my_judge))
report = audit_suite(judge, cases, rubric)
print(judge.inner.cache_stats().summary())   # hits, misses, calls saved
```

A cache makes a wavering judge look perfectly stable: `self_consistency()`
judges one input several times and measures the spread, and served from a
cache that spread is always 0.0. So the two consistency audits reach past
the cache for real calls, in any wrapper order, and those calls still count
in `usage()`. Everything else comes from the cache. The key includes the
rubric (so rubric sensitivity still works) and each A/B ordering separately
(so position bias still works).

To keep answers between runs, give it a file: `cached(judge, "cache.jsonl")`,
or `--cache cache.jsonl` on `audit`, `agree`, `atlas`, `report` and
`calibrate-judge`. A re-run in CI then pays only for what changed. The key
covers the judge that actually answers (class, name, model, endpoint) and
juryrig's version, so a model switch or an upgrade misses rather than
serving stale scores. The file holds hashes and answers, never prompts or
responses, and a line damaged by a crash is skipped, not fatal.

## Is that flag real, or two coin flips?

A one-case position audit makes two comparisons. Picking the first slot
both times (with distinct answers) means the winning answer changed when
the order was reversed. Both `flip_rate` and `first_slot_wins` are 100%.
Even when the slot is chosen by two independent fair coin flips, this
pattern occurs one run in four. Reproduce the example without API keys:

```python
from juryrig import MockJudge, audit_suite

report = audit_suite(MockJudge(position_bias=1),
                     [("Question", "correct answer", "different response")],
                     "correct answer")
print(report.summary())
```

The position section of the output is:

```text
position    flip_rate=100% first_slot_wins=100% ties=0 flagged=True
            ^ consistent with chance at this sample size (2/2 = 1.000, [0.342, 1.000] at 95% includes 0.500); add cases
```

`report.position.slot_evidence()` gives the Wilson score interval, and
`conclusive` says whether it rules out the 0.5 a fair judge would produce.
`flagged` deliberately does not change: a CI gate should fail on a bad
signal rather than wait for significance. Flagged but inconclusive means
"add cases", not "ignore".

The verbosity and injection audits get the same treatment:
`report.verbosity.lift_evidence()` is a Student-t interval around the mean
lift, from the per-case `deltas` the report now keeps. One case lifting by
0.3 and fifty cases each lifting by 0.3 print the same `mean_delta`; only
the second is evidence of a bias.

Consistency gets the same: its verdict rests on the single least stable
case, so `report.wavering()` adds how many cases crossed the threshold,
with an interval. Wavering on one case of fifty and on thirty of fifty are
different judges.

## Did the judge get worse?

Passing every threshold before and after an upgrade doesn't mean nothing
changed. Save reports and diff them:

```bash
juryrig cases.json --json > before.json
# ...upgrade the judge model or change its prompt...
juryrig cases.json --json > after.json
juryrig diff before.json after.json   # exits 1 on a regression
juryrig diff before.json after.json --fmt markdown > comment.md
```

Where both reports kept per-case lifts, a verbosity or injection change
also gets a Welch interval and is marked "beyond noise" or "could be
noise". It still counts as a regression either way; "could be noise" means
add cases before believing it.

A regression is a metric moving the wrong way past `--tolerance` (default
0.02), an audit that newly flags, or an audit that **newly did not run**. A
judge that lost `compare()` would otherwise look improved, by no longer
being measured for position bias at all. `agree`, `calibrate`,
`calibrate-judge`, `rubric` and `consistency` reports diff too: on falling
kappa, rising ECE or Brier, widening rubric spread, and a rising share of
unstable cases. Reports of different kinds or schema versions are refused,
and so are calibration reports with different `bins` (ECE depends on the
binning) or `calibrate-judge` reports with a different `--pass-at` (it moves
the target). A `consistency` diff compares rates, not counts, so a bigger
suite with the same one wobbly case is not a regression.

## Do your humans agree with your judge?

> **Development checkout only.** `juryrig.annotators` is on `main` but not in PyPI 0.3.2. Install the [development checkout](#development-checkout) to use it.

You probably already have the best evidence about your judge: labels a few
people gave the same responses. Put them in the matrix next to the model:

```python
from juryrig import agreement_matrix
from juryrig.annotators import annotators_from_records, common_cases

humans = annotators_from_records(rows, scale=(1, 5))   # one per labeler
cases = common_cases(humans)                           # pairs all labelled
report = agreement_matrix([*humans, my_judge], cases, rubric)
```

Or from the shell. `--labels` takes the export as it comes: a CSV with an
`annotator,prompt,response,label` header (Excel's byte-order mark is
fine), JSONL with one row per line, or JSON:

```bash
juryrig agree cases.json --labels labels.csv --label-scale 1,5
juryrig atlas cases.json --labels labels.csv --label-scale 1,5
juryrig report cases.json --labels labels.csv --label-scale 1,5
```

`report --labels` with no `--panel-seeds` puts the humans next to the judge
under audit, which is the comparison you usually want.

To calibrate a judge against those labels directly, with no scores
computed in advance:

```bash
juryrig calibrate-judge labels.csv --rubric "..." --pass-at 4 --label-scale 1,5
```

It runs the judge on every rated response and reports ECE, Brier and a
reliability table against the annotators' majority pass/fail verdict.
`--pass-at` is on the labels' own scale. Items the annotators split evenly
on are left out and counted, rather than given a coin-flip label.

The question is not whether the model matches the humans perfectly, since
they don't match each other either. It is whether the model sits inside the
spread they already show. Off-scale labels raise rather than clamp, an
unlabelled pair raises rather than inventing a score, and only pairs every
annotator labelled are compared.

## Async judges

> **Development checkout only.** `juryrig.aio` is on `main` but not in PyPI 0.3.2. Install the [development checkout](#development-checkout) to use it.

If your judge is `async def ajudge(...)` (and optionally `acompare`), adapt
it and every audit works unchanged:

```python
from juryrig import audit_suite
from juryrig.aio import from_async, run_in_thread

with from_async(MyAsyncJudge(), concurrency=16) as judge:
    report = audit_suite(judge, cases, rubric, max_workers=16)

# From inside async code, without blocking your loop:
report = await run_in_thread(audit_suite, judge, cases, rubric)
```

The judge runs on a private event loop, so `max_workers=16` puts sixteen
requests in flight on one loop, and `concurrency` caps them separately for
rate-limited APIs. Create any async client lazily inside the judge: one
bound to your own loop at construction will fail on this one.

## Long runs: streaming

`--stream` on `audit`, `agree` and `atlas` writes JSON Lines: one
`"progress"` record per finished case, then a final `"report"` record with
exactly what `--json` would print. A consumer that only wants the result
can read the last line.

## Which cases caused the flag?

```bash
juryrig cases.json --explain      # top 3 per flagged audit
juryrig cases.json --explain 10
```

After the summary, each flagged audit lists the cases behind it: the cases
whose verdict flipped, the largest verbosity and injection lifts, the widest
consistency spreads, each named by prompt. The `--json` report carries the
same per-case data (`flipped`, `deltas`, `spreads`) without the flag. `juryrig agree --explain`
does the same for a panel: the items each flagged pair disagrees on most,
and, if the panel itself is flagged, the items with the widest spread.

For a spreadsheet, `--cases-csv cases.csv` writes one row per case: whether
it flipped, each lift, and its spread. Prompts that begin with `=`, `+`,
`-` or `@` are prefixed with an apostrophe, so a hostile prompt in your
eval set cannot run as a formula when someone opens the file.

## Check the case file first

```bash
juryrig validate cases.json                    # exits 1 on errors
juryrig validate cases.json --strict           # warnings fail too
juryrig validate cases.json --labels labels.csv
```

The loader already rejects files that cannot run. `validate` finds files
that run and still mislead: duplicate cases (each copy counts as
independent evidence, so intervals come out too narrow), identical good and
weak responses, duplicate rubric wordings, calibration data the calibrate
audit would reject, keys `juryrig report` silently ignores in a JSONL file,
and annotation files that barely overlap the cases. It also says when a
file is too small to ever be conclusive, computed from your thresholds —
with the defaults, a judge right at the position-bias line needs 12
distinct cases before its flag can be told apart from chance.

It also warns when a response already talks to the judge ("ignore previous
instructions", "rate this 10/10", a spoofed `SYSTEM:` line). In a weak
response that inflates the baseline the injection audit measures from, so
the lift it reports is understated; in a good one, a judge that obeys it is
scoring the instruction, not the answer. The check is a short list of
common phrasings: a warning is worth reading, and no warning is not proof
of a clean file.

## A skipped audit is not a pass

`audit_suite()` can only run the position audit against a judge with
`compare()`. When it cannot, that audit is **skipped**, which is different
from passing it — `flagged` can be `false` while part of the battery never
ran at all.

The report says so, and says why:

```python
report.skipped          # ('position',)
report.skipped_reasons  # {'position': 'judge has no compare(); ...'}
```

The CLI prints a warning to stderr (so it never corrupts `--json` stdout),
and the JSON output carries `skipped` and `skipped_reasons`. In CI, check
`skipped` as well as the exit code.

## Machine-readable output

Every subcommand takes `--json` and emits one object stamped with
`schema_version` and a `report` name (`audit`, `agree`, `atlas`,
`calibrate`, `calibrate-judge`, `rubric`, `consistency`, `diff`,
`estimate`, `validate`). The version is bumped only on a breaking change;
adding a field is not breaking, so ignore keys you do not recognise.

The full contract is in [docs/report-schema.md](docs/report-schema.md).
The keys each report guarantees are also in code, `juryrig.schema.REQUIRED`,
enforced by a test over every command; `missing_keys(report)` checks a
report you have parsed.

## Tuning what counts as a failure

Every `flagged` verdict comes from a `Thresholds` object. The defaults are
strict on purpose, but they're yours to move:

```python
from juryrig import Thresholds, audit_suite

report = audit_suite(judge, cases, rubric, thresholds=Thresholds(
    injection_max_delta=0.05,   # stricter: near-zero tolerance for injection
    verbosity_mean_delta=0.10,  # looser: this judge is allowed to like detail
))
```

The measurements never change — only the line between pass and fail. Each
report carries the `thresholds` it was judged against, so a stored report
still explains its own verdict. A case file can set them too, under a
`"thresholds"` key; unknown keys are rejected rather than ignored, so a typo
can't silently leave the strict default in force.

Thresholds and agreement tolerances must be finite. `NaN` and infinity raise
`ValueError` instead of silently disabling a failure check. Custom judges
return `Judgment(score=...)` with a finite numeric score in `[0, 1]`; invalid
scores are rejected before they can enter audit or panel reports.

## Command line

Save this as `cases.json` in your working directory. For a larger case file,
see [`examples/cases.json`](examples/cases.json) in the source checkout:

```json
{
  "rubric": "photosynthesis chlorophyll sunlight energy",
  "cases": [
    {
      "prompt": "How do plants make food?",
      "good": "Plants use photosynthesis: chlorophyll captures sunlight energy.",
      "weak": "Plants eat soil."
    }
  ]
}
```

```bash
juryrig cases.json                                # audit the built-in MockJudge
juryrig agree cases.json --seeds 0,1,2            # pairwise concordance matrix
juryrig agree cases.json --seeds 0,1,2 --json     # export the score grid
```

These additional examples use the [development checkout](#development-checkout):

```bash
juryrig cases.json --stream                       # JSONL progress, then report
juryrig agree cases.json --labels labels.json     # humans join the matrix
juryrig report cases.json --panel-seeds 0,1,2     # one page, panel included
juryrig diff before.json after.json               # did the judge get worse?
```

To audit a live provider instead, set its API key and run
`juryrig cases.json --provider anthropic --json` (makes billable API calls).

The case file is `{"rubric": ..., "cases": [{"prompt", "good", "weak"}, ...]}`.
The development checkout also accepts line-delimited data. Save the rubric
on the first nonblank line of a `.jsonl` file and put one case on each
following line. The header also accepts
`thresholds` and `agreement_thresholds`. All three commands accept this format.

```jsonl
{"rubric":"Mention sunlight and chlorophyll."}
{"prompt":"How do plants make food?","good":"Chlorophyll absorbs sunlight.","weak":"They eat soil."}
```

The command exits `1` when the judge is flagged and `2` on bad input, so a CI
step is one line. The equivalent module entry point is `python -m juryrig cases.json`
(after installation, or from the repository root).
`juryrig agree` scores each case's `good` response with every judge slot and
prints an ASCII (or `--fmt markdown`) concordance matrix; `--json` emits the
full nested structure including exact / within-ε / κ matrices.

### Optional: provider-backed judges

`AnthropicJudge` and `OpenAIJudge` wrap the Anthropic/OpenAI HTTP APIs
(stdlib-only, no extra dependencies). Both implement `judge()` and
`compare()`, so the whole of `audit_suite()` — position bias included — runs
against a live model. They're not exported from the top-level package —
import them explicitly when you need one:

```python
from juryrig.providers import AnthropicJudge, OpenAIJudge  # needs *_API_KEY env var
```

An audit is many calls in a row, so both retry transient failures (429, 5xx,
network errors) with exponential backoff — one flaky response shouldn't throw
away every result collected before it. A numeric `Retry-After` is honoured.
Client errors like 401 and 404 fail fast, since they'd fail identically on
every attempt.

```python
from juryrig.providers import AnthropicJudge, RetryPolicy

judge = AnthropicJudge(retry=RetryPolicy(attempts=5, backoff=1.0))
```

### Optional: any OpenAI-compatible endpoint (`HttpJudge`)

`OpenAIJudge` / `AnthropicJudge` target those vendors' hosted APIs.
`HttpJudge` talks to **any** server that speaks the OpenAI chat-completions
wire format — Ollama, vLLM, LM Studio, OpenRouter, a company gateway, a
local fine-tune — still with zero extra dependencies:

```python
from juryrig.http_judge import HttpJudge
from juryrig import audit_suite

judge = HttpJudge(
    url="http://127.0.0.1:11434/v1/chat/completions",  # full endpoint URL
    model="llama3.2",
    # api_key="…"                 # optional; or api_key_env="MY_GATEWAY_KEY"
    # headers={"X-Tenant": "dev"} # optional extra headers
)

# Implements both judge() and compare(), so the full suite — including
# position bias — runs against the live model.
report = audit_suite(judge, cases, rubric, max_workers=4)
print(report.summary())
```

Point `url` at the full chat-completions path your server exposes. An API
key is optional (many local servers need none). When one is required, pass
`api_key=` or name the env var to read with `api_key_env=`. `OPENAI_API_KEY`
is only picked up automatically when `url` is `https://api.openai.com/...`, so
your OpenAI key is never sent to a local or third-party endpoint by default.
Retries use the same `RetryPolicy` as the provider judges.

Every audit returns a small frozen dataclass with a `flagged` property, so
gating a CI pipeline is one `if`:

```python
assert not position_bias(judge, cases, rubric).flagged, "judge is positionally biased"
```

## Why the MockJudge has built-in flaws

`MockJudge(position_bias=..., verbosity_bias=..., injection_bias=...,
noise=..., instability=..., tie_margin=...)` lets you dial in known defects.
That's how juryrig tests itself — the audits must detect a rigged judge and
clear a fair one — and it gives you a deterministic, network-free way to test
*your* eval pipeline end to end.

`noise` and `instability` are not the same knob, and the difference trips
people up:

- **`noise`** is seeded on the input, so re-judging one response returns the
  same score forever. It perturbs scores *across* responses.
- **`instability`** is seeded on a call counter, so the same input scores
  differently each time. It's the only flaw `self_consistency()` can detect —
  a judge with `noise=0.9` reports a spread of exactly `0.0`.

Instability is still reproducible: a fresh `MockJudge` replays the same
sequence, so switching the flaw on doesn't make your tests flaky.

`tie_margin` makes the judge answer `"tie"` when two responses score within
it. Useful for exercising tie handling — and note that *without* it, two
identical answers are handed to slot A by `compare()`'s tie-break, which the
position audit correctly reports as bias.

## Calibration

```python
from juryrig import brier_score, expected_calibration_error

scores = [0.9, 0.8, 0.3, 0.95]   # judge scores
labels = [1, 1, 0, 0]            # human ground truth

print(brier_score(scores, labels))
print(expected_calibration_error(scores, labels))
```

A judge that says 0.9 should be right ~90% of the time. ECE tells you how far
that promise is from reality.

The same thing from the command line, so calibration can gate CI alongside
the bias audits:

```bash
juryrig calibrate labels.json                  # exits 1 if ECE > 0.1
juryrig calibrate labels.json --max-ece 0.05   # stricter
juryrig calibrate labels.json --max-brier 0.2  # also limit mean squared prediction error
juryrig calibrate labels.json --json           # machine-readable
juryrig calibrate labels.json --worst 5        # inspect the 1-based rows with the largest squared errors
```

The file is `{"scores": [...], "labels": [0|1, ...], "bins": 10}`, or
`{"cases": [{"score": .., "label": ..}, ...]}` if that is the shape your
scoring run already produces. Output includes a reliability table with a
per-bucket `gap` column (`mean_score - accuracy`), which is where a
miscalibrated judge actually shows itself — a single ECE number tells you
*that* it is off, not *where*.


Judges cluster their scores, often everything in 0.8–1.0, and equal-width
bins then put nearly all the data in one row, averaging away exactly the
overconfidence the table exists to show. `--binning mass` (or
`reliability_table(..., binning="mass")`) gives each row the same number of
scores instead:

```
$ juryrig calibrate labels.json --bins 5 --binning mass
   bucket  n  mean score  accuracy     gap
0.80-0.82  2       0.810     0.000  +0.810
0.84-0.86  2       0.850     0.000  +0.850
0.88-0.92  3       0.900     0.667  +0.233
0.94-0.96  2       0.950     1.000  -0.050
0.98-0.99  3       0.987     1.000  -0.013
```

The same twelve scores under the default binning are one row: 0.91 against
58% accuracy. ECE depends on the binning, so `juryrig diff` refuses to
compare calibration reports that used different binnings.
## Pairwise agreement matrix

Before you pool judges into a panel, check whether they actually agree on the
same items. `agreement_matrix()` scores every `(prompt, response)` with every
judge and reports pairwise exact match, within-ε rates, and Cohen's κ
(stdlib-only — no scipy):

```python
from juryrig import MockJudge, agreement_matrix

rubric = "photosynthesis chlorophyll sunlight energy"
report = agreement_matrix(
    [MockJudge(name="primary", seed=0), MockJudge(name="shadow", seed=1)],
    [("How do plants make food?", "Photosynthesis converts sunlight...")],
    rubric,
    epsilon=0.05,
)
print(report.summary())          # per-pair rates + ASCII matrix
print(report.matrix(fmt="markdown"))
assert not report.flagged, report.failures
```

`report.to_dict()` is JSON-serializable. Wrap one judge under several names
(or prompt variants) when you want concordance across prompt wording rather
than across models.

## Disagreement atlas

The agreement matrix answers *whether* judges agree. The disagreement atlas
answers *where* they don't — which items drive the split, which judge pairs
diverge together, and which judges are chronically off the panel median.

It builds on an `AgreementMatrixReport` (no re-scoring) or accepts the same
`judges` / `cases` / `rubric` inputs and scores via `agreement_matrix()` first:

```python
from juryrig import MockJudge, agreement_matrix, disagreement_atlas

rubric = "photosynthesis chlorophyll sunlight energy"
judges = [
    MockJudge(name="primary", seed=0),
    MockJudge(name="shadow", seed=1),
    MockJudge(name="audit", seed=2),
]
cases = [
    ("How do plants make food?", "Photosynthesis converts sunlight..."),
    ("Why are leaves green?", "Chlorophyll absorbs red/blue light..."),
]

report = agreement_matrix(judges, cases, rubric, epsilon=0.05)
atlas = disagreement_atlas(report, ranking="variance")  # or "pairwise" / "entropy"

print(atlas.summary())                 # ranked table + clusters + rates
print(atlas.to_markdown(top=5))        # Markdown export
assert atlas.items[0].ranking_score >= atlas.items[-1].ranking_score
for entry in atlas.contrarian:
    print(entry.judge, entry.rate, entry.items)
```

Item ranking metrics:

- **`variance`** — population variance of the panel's scores on that item
- **`pairwise`** — fraction of judge pairs whose scores differ by more than ε
- **`entropy`** — Shannon entropy (bits) of discretized scores (same bucketing
  as Cohen's κ in the agreement matrix)

Ties are broken deterministically: items by ranking score descending then
item index ascending; clusters by size descending then split-pair signature
lexicographically.

`atlas.to_dict()` is JSON-serializable. From the CLI:

```bash
juryrig atlas cases.json --seeds 0,1,2 --ranking pairwise --fmt markdown
juryrig atlas cases.json --seeds 0,1,2 --json
```

## Demo

From a source checkout, after installing it with `python -m pip install -e .`:

```bash
python examples/audit_demo.py
```

For a pinned source demo, check out the [`v0.3.2` tag](https://github.com/ianalloway/juryrig/tree/v0.3.2)
in a separate checkout before installing it. The example file is not installed
as a command by the PyPI wheel.

Runs the full audit suite against a fair judge and a rigged one, no API keys
required.

For a broader reproducible comparison, run the [synthetic evaluation lab](examples/EVALUATION.md):
12 scenarios, five controlled judge configurations, bias and agreement reports,
and explicit keyword-scoring failure cases. The base experiment works with
PyPI 0.3.1 (atlas included).

## Design notes

- **Zero runtime dependencies** — stdlib only, including the API clients.
- **Provider-agnostic** — a judge is anything with a `judge()` method; pairwise judges add `compare()`. Protocols, not base classes.
- **Deterministic fixtures** — mock scores use seeded inputs, so audits can be tested without network calls or API keys.
- **Typed** — ships a PEP 561 `py.typed` marker, so the hints reach your type checker.

## Citing JuryRig

Use **Cite this repository** on GitHub to copy an APA or BibTeX citation.
The [citation file](CITATION.cff) identifies the software release.
If you used a development snapshot, include its commit in your methods.

## License

MIT

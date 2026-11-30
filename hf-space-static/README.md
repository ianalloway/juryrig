---
title: juryrig Judge Audit
emoji: ⚖️
colorFrom: indigo
colorTo: blue
sdk: static
app_file: index.html
pinned: false
license: mit
short_description: Audit an LLM judge for position & verbosity bias, offline
tags:
  - llm-as-a-judge
  - evaluation
  - bias
  - calibration
  - position-bias
  - verbosity-bias
  - offline-demo
  - pyodide
---

# ⚖️ juryrig Judge Audit (static, runs in your browser)

Check an **LLM judge** for **position bias** and **verbosity bias** (plus calibration and cross-judge agreement) using the real
audit functions of [**juryrig**](https://github.com/ianalloway/juryrig). Paste the verdicts or scores your judge already
produced; the Space replays them through juryrig and flags bias against its (deliberately strict) thresholds.

**Offline, zero keys.** No judge API is called and nothing leaves your browser tab: juryrig runs locally via Pyodide. Live audits that query a judge model are available in
the library and CLI with your own keys.

## What's inside

| Tab | juryrig function | You paste |
|---|---|---|
| One-click demo | `audit_suite` on 5 built-in `MockJudge`s | nothing |
| Position bias | `position_bias` | verdicts for each pair in both orders |
| Verbosity bias | `verbosity_bias` | scores before and after padding |
| Calibration | `brier_score`, `expected_calibration_error`, `reliability_table` | scores + 0/1 human labels |
| Judge agreement | `agreement_matrix` + `disagreement_atlas_from_report` (new in 0.3.1) | one score column per judge |

The one-click demo shows the same pair in both orders and explains why the mock judge picked a different answer. The audit tabs accept CSV with a header or a JSON list of objects. After a run, save a local JSON report with the version, settings, sample size, and derived results. Pasted inputs are excluded, but user-supplied case IDs or judge names can appear. Review a report before sharing it. A passing audit is not evidence of human agreement.

### JSON report example

The report is built locally when you download it. This abbreviated example uses synthetic values and the built-in demo; actual result rows and summaries depend on the audit:

```json
{
  "schema_version": 1,
  "juryrig_version": "0.3.2",
  "audit": "demo",
  "sample_size": 3,
  "settings": {
    "mock_data": true
  },
  "results": {
    "judges": [
      ["fair", "0% / 50%", "+0.00", "+0.00", "0.00", "✅ passed"]
    ],
    "summary": "Summary text for the built-in mock judges.",
    "worked_example": {
      "prompt": "How do plants make food?",
      "response_x": "Plants use photosynthesis: chlorophyll captures sunlight energy.",
      "response_y": "Plants use sunlight energy to make sugar.",
      "choices": [
        ["Original", "Response X", "Response Y", "A", "Response X"],
        ["Swapped", "Response Y", "Response X", "A", "Response Y"]
      ]
    }
  }
}
```

`schema_version` identifies the export format; `juryrig_version` is the library version used. `audit` names the selected audit (`demo`, `position`, `verbosity`, `calibration`, or `agreement`), and `sample_size` is its number of cases. `settings` records the run options, while `results` contains that audit's derived metrics and any displayed summary or worked example. In the demo, `judges` contains one row per mock judge; other audit result shapes vary.

### Input formats

Position bias: judge verdict for the same pair shown in both orders (A, B or tie):

```csv
case_id,verdict_original,verdict_swapped,len_first,len_second
q1,A,B,420,380
```

Verbosity bias: score for a response, and for the same response padded with filler:

```csv
case_id,score_original,score_padded
q1,0.62,0.71
```

Calibration: judge score in [0,1] and the human label (1 = good, 0 = bad):

```csv
score,label
0.9,1
```

Agreement: one column per judge:

```csv
case_id,judge_a,judge_b
q1,0.90,0.85
```

`len_first`/`len_second` are optional; they add a simple "does the longer answer win?" statistic that this Space computes itself
(it is not a juryrig audit).

## How it works

- `index.html` + `app.js` + `style.css`: plain static page, no build step.
- On load it fetches [Pyodide](https://pyodide.org) (CPython compiled to WebAssembly) from the official jsDelivr CDN,
  then installs the pure-Python `juryrig` wheel from PyPI with `micropip` (pinned: `juryrig==0.3.2`).
- `space.py` holds the same logic as the Gradio version in [`../hf-space/app.py`](../hf-space/app.py), with the gradio UI
  removed; `app.js` calls it through a tiny JSON bridge and renders the results.
- Network: only Pyodide assets (`cdn.jsdelivr.net`) and the wheel (`pypi.org`, `files.pythonhosted.org`). No keys, no server,
  and nothing you type is uploaded. First visit downloads Pyodide (several MB, cached by the browser afterwards).

**Offline wheel (optional fallback):** if PyPI is unreachable, `app.js` first looks next to `index.html`, then tries `wheels/juryrig-0.3.2-py3-none-any.whl`.
Drop that file from `pip download juryrig==0.3.2 --no-deps -d wheels` into a `wheels/` folder to use it.

## Run locally

```bash
cd hf-space-static
python -m http.server 8000   # then open http://localhost:8000
```

(Opening `index.html` straight from disk will not work: browsers block `fetch("space.py")` on `file://`.)

## Deploy this Space (maintainers)

Create a Space with SDK **Static** (free, no hardware) and upload `README.md`, `index.html`, `app.js`, `style.css` and
`space.py` (`ruff.toml` is only for the GitHub repo's CI) to its root. No secrets are needed; do not add API keys. Bump the version pin in `app.js` when a new release ships.

## Links

GitHub: <https://github.com/ianalloway/juryrig> · PyPI: <https://pypi.org/project/juryrig/> · `pip install juryrig` · License: MIT

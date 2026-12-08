# PRism: evidence-grounded code review assistant

Status: work in progress. The static-analysis MVP and a draft synthetic benchmark exist; the benchmark labels are AI-generated and not human-reviewed. No real-world evaluation has been done.

Research question: *How can code-review suggestions be made more evidence-grounded, useful, and measurable, while controlling false positives?*

## What is implemented (Milestones 1-4 MVP + Milestone 6 draft)
- Paste Python code or upload a `.py` file in a Streamlit UI.
- Deterministic analysis with **Ruff** (rules `E,F,W,B`) and **Bandit** (security patterns).
- Findings normalized to one schema (`src/prism/models.py`) with evidence: tool, rule id, file, line range, code snippet, reference URL, CWE (Bandit).
- Filters by source, severity, category. Markdown and JSON report downloads.
- Failures (missing tool, timeout, bad output, unparseable file) are shown in the UI and reports, never hidden.
- Unit tests with fixtures that are real tool output, plus a headless UI smoke test.
- **Human feedback:** mark each finding Useful / Not useful / Incorrect in the UI and download a feedback JSON
  (rule ids, lines, verdicts only; no source code and no tool message text).
- **Benchmark v0.1 (draft):** 31 synthetic labeled cases and a reproducible evaluation script
  (`python -m prism.evaluation`) reporting precision, recall, false-positive proxies, per-category results,
  Wilson intervals, latency, and reviewer agreement (when a second label file exists).
  **The labels were written by an AI and are not human-reviewed.** Read `benchmark/README.md` before quoting any number.

## What is NOT implemented (planned, see `docs/roadmap.md`)
- Diff input
- Using feedback verdicts for analysis (they are only collected and exported)
- AI review suggestions (no model code exists; the app has no network calls)
- Human-reviewed labels, a second reviewer, a larger or real-world benchmark
- GitHub Action / PR integration

## Safety properties (and how they are checked)
- Submitted code is **never executed or imported**; tools only read it. Test: `test_submitted_code_is_never_executed`.
- Tools run via argument lists, no `shell=True`, with timeouts, using `python -I`. Test: `test_subprocess_uses_argv_list_without_shell`.
- Input limits: 200 KB, UTF-8 text, `.py` uploads only, no NUL bytes.
- Code is written to a temp directory that is deleted after analysis. PRism does not log or save source. Streamlit usage stats are disabled in `.streamlit/config.toml`. While you use the app, results (including code snippets) stay in your browser session's memory.
- Not covered: this is a local tool, not a hardened multi-user service. Do not expose it publicly as-is.

## Setup and run
Requires Python (declared `>=3.10`; **only 3.12.3 has been tested**).
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
streamlit run app.py          # opens http://localhost:8501
pytest                         # run the tests
```
Try `samples/vulnerable_sample.py` (synthetic, deliberately flawed; it is never executed).

## Verified so far (run in the build environment, Python 3.12.3, ruff 0.17.6, bandit 1.9.4, streamlit 1.67.0; Pydantic is no longer a dependency)
- `pytest`: 51 passed.
- `streamlit run app.py --server.headless true`: server responded `200 ok` on the health endpoint.
- Sample file yields 6 findings (1 Ruff, 5 Bandit).
- `python -m prism.evaluation` ran on all 31 cases with both tools `ok`. Static-only baseline on this draft
  benchmark (details and caveats in `benchmark/results/static_baseline.md`): precision 14/21, recall 13/19;
  with only medium/high-severity findings, precision 11/11 but recall 10/19. 95% intervals are wide
  (roughly +/-20 points). These are not claims about real code.
- **- ** unverified:** behavior on macOS and other Python versions, large inputs near the limit, and real-world codebases.
### Local Windows verification (Python 3.12.10)
- `pytest -q`: 60 passed.
- Streamlit app started locally; the pasted sample produced 3 Bandit findings and 0 Ruff findings.
- Other platforms and real-world repositories have not been verified.

## Known limitations
- Static analysis yields false positives and false negatives. No findings != safe.
- Ruff has no severity field; the severity/category for Ruff rules is a PRism heuristic (`docs/architecture.md`).
- Single-file analysis only; no cross-file context.

## Before linking this in an application
Run it yourself from a clean clone, confirm the commands above work, keep the WIP label until the benchmark exists, and only describe what you can demonstrate. This project does not guarantee any admission or hiring outcome.

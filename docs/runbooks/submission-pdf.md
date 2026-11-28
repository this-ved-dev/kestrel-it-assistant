# Runbook: rebuild the Week 7 submission PDF

The submission PDF is rebuilt from live evidence, so it stays current as development goes
on. Rebuild it at the end of every milestone, or whenever the agent, the MCP server or the
tests change.

## Rubric to evidence

| Rubric line | Where the evidence comes from |
|---|---|
| Requirements and policy rules | `PROJECT_BRIEF.md`, `policy/`, the engine's tests |
| One-tool server and client | `scripts/submission/one_tool_check.py` |
| MCP server, four tools | `src/kestrel/mcp_server/tools.py` and the Inspector check |
| Unit tests per tool | `tests/mcp/`, `tests/contract/`, `tests/unit/`, `tests/orchestration/` |
| Agent and ReAct traces | `scripts/submission/run_four_requests.py` (paid), Phoenix |
| Reflection | the critic's verdicts in that run, and `test_react_reflect.py` |
| Pipeline | `gh run`, `gh pr checks`, the CI suite run locally |

## Steps

1. Start Phoenix. The command is in `CLAUDE.md`. Screenshots need it at
   <http://127.0.0.1:6006>.
2. Only if the agent changed, rerun the four requests. This makes paid model calls, so
   get the owner's OK first.

   ```bash
   uv run python scripts/submission/run_four_requests.py                 # plan and estimate
   uv run python scripts/submission/run_four_requests.py --offline       # free wiring check
   uv run python scripts/submission/run_four_requests.py --confirm-paid  # about $0.12
   ```

   The result goes to `.data/submission/runs/latest-foundry.json`. The traces go to the
   Phoenix project `kestrel-submission`.
3. Build the PDF. It's free: no model calls, and it reuses the latest paid run.

   ```bash
   uv run --with playwright==1.58.0 --with pypdf python scripts/submission/build_pdf.py
   ```

   Output: `.data/submission/kestrel-week7-submission.pdf`.

## What the build guarantees

- **Terminal images.** Each is captured from its command during the build. A long output
  is cut in the middle, and the cut is marked.
- **Code.** Excerpts are read from the files, with real paths and line numbers.
- **Page limit.** The build fails if the PDF is over 50 pages.
- **Trace screenshots.** These are skipped, with a warning, if Phoenix isn't running. Use
  `--skip-phoenix` to skip them on purpose.

Playwright drives the system Chrome (`channel="chrome"`), so no browser is downloaded.
Playwright and pypdf are passed with `--with`, so the lockfile doesn't change.

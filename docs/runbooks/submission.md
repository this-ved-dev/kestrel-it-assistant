# Runbook: the Week 7 submission

The submission is one PDF of evidence, in the order of `PROJECT_BRIEF.md` section 9. Two
scripts make it: one runs the four demo requests, the other builds the PDF from that run.

## 1. Run the four requests

```bash
uv run python scripts/submission/run_four_requests.py             # the plan and cost ceiling; free
uv run python scripts/submission/run_four_requests.py --offline   # the offline model; free
uv run python scripts/submission/run_four_requests.py --confirm-paid   # Claude on Foundry
```

Each run sends the four requests, and Lena's private one, through `Service`, the same path as
the Request page: intake reads the text, the employee's fields are confirmed, the agent runs
over MCP, the critic reviews and the gate decides. Dana then signs off Marcus's denial.

- Each run gets a fresh seeded database, a throwaway MCP signing key and the tools on a free
  loopback port. The clock is pinned to the seed data's date (`2026-11-27`).
- Results go to `.data/submission/runs/<stamp>-<mode>/` (`result.json` and the run's
  `kestrel.db`), and to `.data/submission/latest-<mode>.json`.
- It exits 0 only when every case reaches its expected outcome and the ledger verifies.
- `--confirm-paid` needs `ANTHROPIC_FOUNDRY_API_KEY` and `ANTHROPIC_FOUNDRY_RESOURCE` in
  `.env`. Run the plan first and get the owner's OK: the 2026-11-28 live run cost $0.14,
  and the hard ceiling is about $2.06.

## 2. Build the PDF

```bash
uv run --with playwright==1.58.0 --with pypdf python scripts/submission/build_pdf.py
```

- It uses the newest live run (`--run <folder>` picks another). Offline runs are never shown.
- It reruns the free commands (one-tool check, tool tests, reflection tests, the CI suite),
  reads the code excerpts from the files, and asks `gh` for the latest CI run on `main` of
  `this-ved-dev/kestrel-it-assistant` (`--repo` changes it).
- The screenshots come from the app, started offline on a copy of the live run's database: the
  pages show what the live run stored, and nothing calls the model.
- It needs the system Chrome. Playwright and pypdf stay out of the lockfile.
- Output: `.data/submission/kestrel-week7-submission.pdf`. It fails above 45 pages.

Rebuild after the CI run on `main` goes green, so section 8 shows it.

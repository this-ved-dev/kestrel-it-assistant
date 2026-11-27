# 0002. Python 3.12 with uv; ruff, mypy (strict on the domain) and pre-commit

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M0

## Context

The brief asks for `uv` and Python 3.12 to match Week 6, pinned dependencies, and pre-commit
hooks for formatting, linting, type checking, secret scanning and YAML/Markdown linting.

Verified on this machine: `uv` 0.12.24; no system Python 3.12 (3.14 and 3.15 are
installed), but `uv` already has a managed CPython 3.12. Verified on PyPI: every planned
dependency supports 3.12 (Phoenix 3.11–3.15, Streamlit ≥3.11, MCP SDK ≥3.10, LangGraph
≥3.10, `openinference-instrumentation-langchain` <3.15).

## Decision

- `requires-python = ">=3.12,<3.13"`, `.python-version` = `3.12`, `uv.lock` committed and CI
  installs with `uv sync --frozen`.
- `src/` layout, package `kestrel`.
- Ruff (Week 6 rule set: E, F, I, B, UP, SIM, D with Google docstrings; line length 100),
  run from the uv-locked version in hooks and CI so results always agree.
- mypy over `src/kestrel`, with `strict = true` for `kestrel.domain.*` (the pure core).
- Pre-commit: ruff, ruff-format and mypy from uv; `gitleaks`; `detect-private-key`;
  `yamllint`; `markdownlint-cli2`; whitespace and large-file checks.

## Alternatives considered

- **pyright instead of mypy:** equally valid; mypy is chosen because it runs as a plain uv
  dev dependency with no Node runtime in the type-check hook.
- **Python 3.13+:** Week 6 parity was requested, and 3.12 is supported by every dependency.

## Consequences

Contributors need only `uv`; pre-commit fetches gitleaks and markdownlint into its own
environments (gitleaks and pre-commit are not installed globally on this machine).

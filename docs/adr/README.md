# Architecture decision records

What we decided along the way, and why. The process is in [0001](0001-record-decisions-as-adrs.md); new records start
from [template.md](template.md). Superseded records stay, with their status pointing to the
record that replaced them.

| # | Decision | Status | Milestone |
|---|---|---|---|
| [0001](0001-record-decisions-as-adrs.md) | Record significant decisions as ADRs, when they are made | Accepted | M0 |
| [0002](0002-python-tooling.md) | Python 3.12 with uv; ruff, mypy (strict on the domain), pre-commit | Accepted | M0 |
| [0003](0003-phoenix-and-trace-conventions.md) | Run Phoenix 22.1.0 locally with uvx; trace with OpenInference conventions | Accepted | M0 |
| [0004](0004-prompt-caching-on-foundry.md) | Prompt caching on Foundry with a stable-to-volatile prompt layout | Accepted | M0 |
| [0005](0005-no-branch-protection.md) | No branch protection on main; PR per slice, rebase-merged once CI is green | Accepted | M0 |

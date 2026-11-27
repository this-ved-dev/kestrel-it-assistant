# 0005. No branch protection on main; one PR per slice, rebase-merged once CI is green

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M0

## Context

Brief section 9 asks for branch protection on `main` (PR required, CI green, linear
history). On 2026-11-27 the owner chose the previous attempt's agreement instead: they are
the sole developer and do not want branch protection.

Verified with `gh api`:

- The repository lives in the `Coforge-LMS` organisation, which is on GitHub's free plan.
- The owner's account is an org admin.

## Decision

- No branch protection rules on `main`.
- The workflow still follows the brief's intent:
  - Every change goes through a short-lived `feat/…`, `fix/…`, `chore/…` or `docs/…`
    branch and a PR.
  - Claude merges its own PR only once CI is green.
  - Merges are rebase merges (never squash), so the history stays linear and keeps each
    `test:` (red) commit before its `feat:` (green) commit.
- The first commit (`chore: start the repository with the project brief`) went directly to
  `main` to create the branch. That is the only direct commit.

## Alternatives considered

- **Branch protection as in the brief:** the owner declined it.
- **Squash merges:** they would erase the red-then-green TDD history the brief wants to see.

## Consequences

- Nothing technical stops a direct push to `main`. The rule lives in `CLAUDE.md` and in this
  ADR.
- If more people join, supersede this ADR and enable protection: PR required, the CI checks
  required, linear history.

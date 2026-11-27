# 0001. Record significant decisions as ADRs, at the moment they are made

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M0

## Context

The brief (section 3) asks for a running record of what we decided and why, written when a
decision is made rather than planned or written in bulk afterwards. The previous attempt at
this project lost the owner's trust partly through unverified claims, so each record must
say what was verified and what was not.

## Decision

- ADRs live in `docs/adr/`, numbered `NNNN-short-title.md`, using `template.md`: context,
  decision, alternatives, consequences.
- One ADR per significant decision, committed with the change it explains.
- A decision that changes gets a **new** ADR that supersedes the old one; the old ADR's
  status is updated to point at it, and its body is never rewritten.
- `docs/adr/README.md` is the index.
- Facts are marked verified (ran it, read it in code, or read current docs in that session)
  or unverified.

## Alternatives considered

- **Decision log in the README:** loses the per-decision context and history.
- **Writing ADRs at the end of each milestone:** the brief rules this out, and it invites
  rationalising after the fact.

## Consequences

Each PR that makes a decision carries its ADR; the PR template checks for it.

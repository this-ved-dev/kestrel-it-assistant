# 0013. Pin the clock to the dataset date for the demo and every evaluation run

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M2 (resolves the open question in ADR 0011)

## Context

Asset ages, refresh dates and warranty checks are computed from "today". The seed data,
the reference conversations and the frozen golden set all describe 2026-11-27, which is
the dataset's `as_of` date in `data/seed/employees.json` and `assets.json`.

With the system clock, outcomes drift as real days pass. For example, Grace's laptop
refresh falls due on 2026-11-28, so from that day her case would be decided differently,
and an evaluation run would score correct decisions as wrong. ADR 0011 left the choice
open. The owner decided it on 2026-11-27.

## Decision

- **The demo pins `KESTREL_AS_OF=2026-11-27`** in `config/demo.env`. M6's `make up` loads
  that file.
- **Every evaluation run fails** if `KESTREL_AS_OF` is unset or differs from the dataset's
  `as_of`.
  - `kestrel.evaluation.clock.require_pinned_clock(settings, dataset_as_of)` raises
    `UnpinnedClockError`, a `ConfigurationError`, with a message that names the variable
    and the required date.
  - Each evaluation script calls it first, before retrieval, any model call or a cost
    estimate, and exits 1. Today that is `scripts/answerability_eval.py`; M7's runner will
    call it too.
  - A test checks that every `scripts/*eval*.py` calls it.
- **Everywhere else it stays unset:** the default settings, `.env.example` (as a comment
  only), and tests that don't need a fixed day. Unset means the system clock.
- The date comes from the dataset, not from a constant in the guard. If the dataset is
  regenerated for a new date, the guard follows it.

## Alternatives considered

- **Always pin it (a default of 2026-11-27).** Rejected: the owner wants it unset
  otherwise, and a hidden default would make a real deployment think it is always
  2026-11-27.
- **Pin it inside the evaluation code and ignore the setting.** Rejected: a run must fail
  loudly when it is misconfigured, not quietly fix itself. The results also record the
  settings they ran with.
- **Shift the dataset dates to follow the system clock.** Rejected: the golden set is
  frozen, and its labels depend on exact dates.

## Consequences

- Demo and evaluation results are reproducible on any day.
- Running an evaluation now needs `KESTREL_AS_OF=2026-11-27`. CLAUDE.md lists the command
  with it.
- Unit tests that call the evaluation scripts set it explicitly. A test also proves that
  leaving it unset, or setting another date, fails before any work is done, for both the
  fake and Foundry providers.
- The demo profile is a file of settings with no credentials. It is loaded alongside
  `.env`, never in place of it.

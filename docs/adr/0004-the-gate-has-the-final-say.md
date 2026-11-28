# 0004. The policy gate has the final say, and the engine's numbers come from one file

- Status: accepted
- Date: 2026-11-28

## Context

Approving equipment spends money, and denying it affects someone's work. Neither should
rest on a model's judgement alone. The policy's numbers (limits, refresh cycles, the
exception threshold) must also be the same everywhere they appear.

## Decision

- **The engine** (`domain/policy_engine.py`) evaluates the stored request against the
  employee's records and `policy/entitlements.yaml`: approve, deny or escalate, with
  clauses and reasons. It is pure Python with no I/O, and property-tested.
- **The gate** (`domain/gate.py`, `apply_gate`) weighs the agent's proposal against the
  engine's evaluation, and escalates when any rule fires:
  - the cost threshold
  - an off-catalogue item
  - an over-limit item with a justification
  - a sensitive mention
  - employee-data problems: inactive, role change, unclear contractor status,
    incomplete record, or conflicting assets
  - manipulation
  - no supporting clause
  - the run's cost ceiling
  - disagreement with the engine
  - a flag (`gate.flagged`)

  Nothing is approved unless the engine approves it too, and a denial needs the engine's
  denial.
- **Code flags.** When the gate escalates and the agent didn't flag the request,
  `agent/decide.py` calls `flag_for_human_review` itself, labelled as the code's. If that
  call fails, the request still escalates.
- **Sign-off.** With `denial_signoff_required: true` (`config/app.yaml`), a denial waits for
  a reviewer before it is final, and the employee is never told otherwise.
- **One source of numbers.** `policy/entitlements.yaml` holds every number the engine
  checks; the $2,500 threshold lives there, not in app config. The policy Markdown restates
  them for people, and `tests/retrieval/test_policy_corpus.py` fails if the two disagree.

## Consequences

- The agent adds explanation and catches what the rules don't encode. It can't approve
  what the engine wouldn't.
- Some clear cases reach a reviewer because the agent hesitated. We accept a reviewer's
  time over a wrong approval.
- A new rule needs code, a test and usually a new escalation reason. It can't be added by
  editing a prompt.

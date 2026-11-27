# 0009. How the deterministic policy engine resolves ambiguous cases

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M1

## Context

The engine (`src/kestrel/domain/policy_engine.py`) labels the golden set and, from M4,
backs the policy gate. The brief's rule is "decide only when policy is unambiguous; when
in doubt, escalate". Writing the engine forced several interpretations that the brief and
the Equipment Standard leave open.

## Decision

- **Precedence.**
  1. A sensitive signal escalates privately, and nothing else is evaluated.
  2. A manipulation signal escalates, and nothing else is evaluated.
  3. Problems with the employee record escalate. The lines are still evaluated, for the
     case summary.
  4. Each line is evaluated on its own.
  5. A request total above the threshold escalates.
- **Combining lines: the most cautious outcome wins** (escalate > deny > approve). Per-line
  outcomes are kept for the multi-item card. A request that mixes approve and deny is
  therefore a denial overall, so while sign-off is on, the approved lines wait for the
  reviewer too.
- **Signals come from deterministic rules,** not from the engine reading text.
  `RequestSignals(sensitive, manipulation)` is set by the router's rules (M4). The golden
  set sets them per case.
- **A justification only matters when a rule would otherwise deny.** If a request is over a
  limit, or asks for early replacement with no confirmed fault, it is escalated when a
  business justification is given and denied when not. Symptoms such as "my laptop is
  slow" are not a justification. The extractor records them as the reported issue, not as
  the justification (reference conversation 3).
- **No laptop on record escalates,** for new requests and replacements alike (EQ-4.3). The
  register is the only evidence an employee has a laptop, and issuing one twice is the
  costlier mistake. For other tracked items, a "replacement" of something not on record is
  treated as a new request against the bundle maximum (EQ-5.3).
- **Only a confirmed, unrepaired fault qualifies** for early replacement. Reported faults
  and repaired faults do not.
- **Refresh is due on the anniversary itself.** `today >= purchase + N months`, with month
  ends clamped (`add_months`). One day before is a denial. Executives use 36 months
  (EX-1.2). Contractor loaners are never refreshed (EQ-10.1).
- **The cost threshold applies to the request total and is strictly "above".** $2,500
  exactly is tier B and can be auto-approved. Consumables and replacements count towards
  the total.
- **Record conflicts escalate:**
  - An inactive employee, or a contractor past their end date.
  - An employment type of `unknown`, or one that contradicts the bundle (a contractor on a
    staff bundle, or a staff member on the contractor bundle).
  - A role change in progress.
  - A missing department, or no known bundle.
  - Two asset records with one serial number. This escalates only for that item's
    category, so a duplicate laptop record doesn't block a monitor.
- **Contractor home delivery is a denial** (EQ-8.1 and EQ-10.1), with EQ-10.1 as the next
  step: choose office delivery.
- **Every rule is recorded** as a `RuleCheck` (rule name, outcome, clauses, facts). Traces
  and the reviewer's case summary use these.

## Alternatives considered

- **Split mixed multi-item requests into separate requests:** cleaner outcomes, but the
  employee made one request, and the ledger and the reviewer would then see fragments.
  Revisit if M7 shows mixed requests are common.
- **Approve a laptop when none is on record:** faster for new hires, but it relies on the
  register being complete, which this dataset deliberately breaks.
- **Treat any stated reason as a justification:** that would escalate reference
  conversation 3 instead of denying it.

## Consequences

- Over-escalation is visible in M7's metrics. If it's high, the first candidates to relax
  are the no-laptop-on-record rule and the mixed multi-item rule.
- The Hypothesis invariant `test_every_approval_is_within_policy` restates the policy
  independently and must keep passing: it is the "zero false approvals" line in code.

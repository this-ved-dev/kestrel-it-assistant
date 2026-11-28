# 0021. Denial sign-off is one configuration flag, applied in code at two points

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M4

## Context

- Brief section 4.5: "Denials require human sign-off by default in v1. Make this a
  configuration flag, not prompt wording."
- Reference conversation 3: while sign-off is required, Marcus sees **Awaiting
  sign-off**, which isn't presented as final and says roughly when a reviewer will act.
  When a reviewer confirms, or when the flag is off, he sees **Denied**. Both cards give
  the early-replacement next step.

## Decision

- **One flag:** `gate.denial_signoff_required` in `config/app.yaml`, `true` by default.
  No prompt mentions it.
- **It is applied in two places, both read from that one value:**
  - The **policy gate** (`GateLimits.signoff_required`): a final denial gets status
    `awaiting_signoff` and the Awaiting sign-off card.
  - The **MCP server's `record_decision`** (`ToolDeps.signoff_required`): it sets the
    request status from the outcome (`status_for`), so a client can't write a final
    denial while sign-off is required.
- `tests/orchestration/test_wiring.py` checks the two values agree.
- **With the flag on:**
  - the decision run assigns the request to "IT Equipment Review" and pauses
    (ADR 0019)
  - a reviewer's `sign_off` makes it Denied (`signoff` ledger row), and `approve`
    overturns it (`override` row)
- **"Roughly when"** is `gate.review_within` in `config/app.yaml` ("2 working days"),
  shown on the Awaiting sign-off card as `data.review_within`.
- **Next steps** come from the gate and are kept in the decision run. Both the Awaiting
  sign-off and the Denied card show them, with an "Open a diagnostic ticket" action.

## Verified (2026-11-27)

- **Flag on:** reference conversation 3 through the API
  (`tests/api/test_reference_conversations.py`). It shows Awaiting sign-off with
  EQ-4.1, next step EQ-4.2 and a review time. Then Dana signs off, and it shows Denied
  with EQ-4.2.
- **Flag off:** `tests/orchestration/test_signoff_flag.py`. The server and the gate run
  with the flag off. The same request is denied at once and never assigned or paused.
  The ledger row says `denied`, and the card is Denied with EQ-4.2.
- Earlier: the gate and `status_for` unit tests cover both values.

## Alternatives considered

- **Only the gate applies it.** Rejected. `record_decision` would then trust whatever
  status a client sent, and a bug or another client could write a final denial.

## Consequences

- Turning the flag off needs no code change, and the golden set's `signoff-off` cases
  expect Denied.
- Paused denials already waiting stay waiting after the flag is turned off; a reviewer
  still acts on them.

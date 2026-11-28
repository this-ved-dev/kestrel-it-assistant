# 0022. A versioned card schema, built in code from replies and request records

- **Status:** Superseded by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M4

## Context

- The brief's Cards section lists every employee card, what it shows and its actions.
  The golden set records the expected card for every case.
- The UI (M6) renders cards. It must not depend on prompt wording or on fields that
  change without notice.

## Decision

- `kestrel.api.cards.Card` (Pydantic, extra fields refused) with
  `card_schema_version: "1"` on every card. The fields are `type` (`CardType`), `text`,
  `clauses`, `next_steps`, `request_number`, `status`, `data`, `actions` (`id`, `label`)
  and `trace_url`.
- **Two builders:**
  - `card_for_reply`: the conversation graph's reply to a turn or a Submit
  - `card_for_request`: a request's current state, from `get_my_request`, plus the
    decision run's next steps
- **Actions follow the brief:**

  | Card | Actions |
  |---|---|
  | Confirm request | `submit`, `edit`, `cancel` |
  | Request received, Approved, Escalated | `view_request` |
  | Denied, Awaiting sign-off | `open_diagnostic_ticket`, `view_request` |
  | Can't do that here | `view_request` |
  | Something went wrong | `try_again` |
  | Private hand-off | none |

- **Status to card:**
  - received or checking policy: Request received
  - approved: Approved
  - denied: Denied
  - awaiting sign-off: Awaiting sign-off
  - escalated: Escalated
- **Two request types override the status:**
  - sensitive is always Private hand-off: the fixed neutral text, no trace link, no
    actions, no data
  - suspected manipulation is always Can't do that here
- **Trace links:** a decided request's card links its trace
  (`/redirects/traces/{trace_id}`, ADR 0003), except a private case.
- **Changes:** adding a field or card type keeps version `"1"`. Removing or renaming a
  field, or changing a field's meaning, makes it `"2"`, and the UI checks the version.

## Verified (2026-11-27)

- `tests/api/test_cards.py`:
  - the version is on every card
  - each status's card and actions
  - trace links, and none for a private case
  - the manipulation override
  - the review time on Awaiting sign-off
  - the reply cards' actions
- Reference conversations 1, 2, 3 and 6 through the API match their golden dev cases'
  card type, clauses and next steps.

## Consequences

- The Approved card's text is the gate's fixed template ("Approved under EQ-3.1,
  EQ-5.1."). The brief's reference 2 also wants a note that Priya's home-office monitor
  counts toward her total. That needs the explainer role (M5).
- The Multi-item outcome, Request status and Diagnostic ticket cards are defined, but
  nothing builds them until M5 and M6.

## Follow-up (2026-11-27, M5): the Multi-item outcome card

- **The gap.** All 10 golden dev multi-item cases expect `multi_item_outcome` with an
  outcome per row (`expected_line_outcomes`). The gate already chose that card, but
  `card_for_request` picked cards by status alone, and nothing stored per-line
  outcomes.
- **Rows are stored with the decision.**
  - `LineDecision` (outcome, clauses, reasons) lives in `domain/requests.py`, and
    `DecisionRecord.lines` holds one per request line, in order.
  - `GateResult.lines` carries the engine's row for each line, which is what the
    golden set labels. A pipeline that combines its own rows (decompose, ADR 0028)
    sets `PipelineResult.lines`, which wins over the gate's.
  - Without a gate, every row must escalate (`UngatedDecisionError`).
- **Writing and reading.**
  - `record_decision` takes an optional `lines`, and when given there must be one per
    request line (`[invalid_argument]` otherwise). `get_my_request` shows them back.
  - SQLite keeps them in the existing `decision_json`. Older decisions have none, need
    no migration, and keep their status card.
- **The card.** A decided request with more than one line and stored rows gets the
  Multi-item outcome card.
  - Each row in `data.rows` has: item ID, name, quantity, description, outcome,
    clauses, reasons, and actions (a denied row offers a diagnostic ticket).
  - The card's own action is View request.
  - Awaiting sign-off says a reviewer will confirm it, with `review_within` and the
    next steps. The private and manipulation cards still win.
- **After a review.** `row_outcomes` applies the same rule to every row:
  - confirming a denial keeps the rows
  - any other reviewer decision applies to every row, so no row contradicts the final
    status
- **Schema version.** The card schema stays `"1"`: this adds `data.rows`, and
  removes or renames nothing.
- **Verified:** all 10 golden dev multi-item cases through the API
  (`test_a_multi_item_request_shows_one_row_per_item`): the card, each row's outcome,
  and the clauses. Also unit, contract, MCP, decision-graph and shared-suite tests, and
  the Inspector plan (24/24) with a row sent.

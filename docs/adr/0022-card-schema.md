# 0022. A versioned card schema, built in code from replies and request records

- **Status:** Accepted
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

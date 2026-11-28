# 0024. The clarification loop: the model asks, code counts, and a reviewer takes over

- **Status:** Superseded by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M5

## Context

- Brief, reference conversation 5: "I need better equipment." The assistant asks what's
  not working and what item they have in mind before creating anything.
- Brief, clarification loop: a multi-turn conversation that fills the missing fields
  before routing again.
- EQ-11.2 and the brief's escalation list: a request still unclear after the assistant
  has asked about it goes to a reviewer.
- The golden set already fixes the limit: 2 questions (`CLARIFY_MAX_TURNS`), then
  escalate with reason `still_vague` (G-0200). G-0192, G-0193 and G-0196 clarify once,
  then decide.
- Brief, cards: "Code builds cards; the model doesn't". The model provides only the
  clarifying question, shown as plain text.

## Decision

- **Who asks.** The clarifier (`orchestration/clarifier.py`, prompt `clarifier.v1`, the
  `conversation` role: Sonnet 5.5 at low effort) writes one plain-text question. Its
  inputs are the turns, what's missing, the role's item names, and "question n of m".
  - Whitespace is collapsed to one line.
  - An empty reply, one over 300 characters, or a model error falls back to a fixed
    question. A vague turn always gets a question, never an error.
- **What the card carries** (built in code, `data`):
  - `question` and `of`
  - `missing_fields`
  - reply `chips`, from what the role includes and holds: "My laptop is slow or
    faulty" when a laptop is held, "An extra monitor" when one is left, and always
    "Something else"
  - the item picker `items`: the role bundle's catalogue items, from
    `get_my_entitlements`
  - its one action is Cancel; a chip is sent as the next turn
- **When it asks.** A turn the router sends to `clarify`, or a request whose extraction
  is incomplete (no item, or no quantity), counts as one question.
- **Routing again.** No special path: the next turn goes through the router with every
  turn so far, as every turn does. A clarified request reaches `draft` and its Confirm
  card, and the count starts again after a Confirm card.
- **Still vague.** Once `clarify.max_questions` (2, `config/app.yaml`) questions have been
  asked, the next still-vague turn:
  - opens a case of type `vague` ("Request still unclear after clarification"). The line
    description gives the reviewer what the employee wrote. Idempotency key:
    `<conversation id>:unclear`.
  - queues its decision run, and shows an Escalated card citing EQ-11.2, with the
    review time
- **The decision run** is rules-first, as for every type that isn't drafted or flagged
  (ADR 0023). `check_policy` sets `RequestSignals.still_vague` from the stored type, and
  the engine short-circuits it like the manipulation signal: escalate, `still_vague`,
  EQ-11.2. Sensitive and manipulation signals still win.
- **A drift test** keeps `clarify.max_questions` equal to the golden set's
  `CLARIFY_MAX_TURNS`.

## Verified (2026-11-27)

- `tests/orchestration/test_clarifier.py`: the prompt, the plain line, and the fallbacks.
- `tests/orchestration/test_conversation_graph.py::TestClarification`:
  - the card's chips and role items
  - routing again with every turn
  - the count restarting after a Confirm card
  - an incomplete extraction counting as a question
  - G-0200's clarify, clarify, escalate, with a `vague` request created and its
    decision queued
  - the fallback when the model fails
- Engine and `check_policy`: a `vague` request escalates with `still_vague` under
  EQ-11.2, and manipulation wins over it.
- Through the API (`tests/api/test_reference_conversations.py`):
  - reference 5 gets a Clarification card, creates nothing, and its span tree is
    checked
  - G-0200 runs through the worker and ends Escalated, citing EQ-11.2 with reason
    `still_vague`
- Offline only: no Foundry call was made. The real clarifier's wording is **unverified**
  until the M5 cassettes are recorded.

## Alternatives considered

- **A fixed question only.** Rejected. The brief asks the model to write the clarifying
  question. A fixed question stays as the fallback.
- **The decision graph deciding `still_vague` itself.** Rejected. EQ-11.2 is policy, so
  the engine decides it, and the decision graph needs no special case.
- **Counting turns rather than questions.** Rejected. An answered policy question in the
  middle shouldn't use up a clarification.

## Consequences

- Each clarifying question costs one `conversation`-role call (about $0.001 offline by
  the fake model's simulated usage; a real figure comes with the cassettes).
- The UI (M6) renders the chips and the item picker, and sends a chosen one as a turn.

# 0019. Decision runs as a LangGraph graph with a SQLite checkpointer; reviewers resume it

- **Status:** Superseded by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M4

## Context

- Brief section 4.5:
  - a submitted request is decided, written back, then either finished or paused for a
    person
  - an escalation, or a denial while sign-off is required, pauses the graph, and the
    reviewer's action resumes it from that point
  - restarting the worker resumes a run instead of starting over
  - a request processed twice must not produce two decisions
- The queue (ADR 0018) already runs one `decide:<request number>` job per request, and
  the ledger (ADR 0017) records each decision and reviewer action.
- Reviewers are people. Their action must not pass through the agent's own credentials.

## Decision

- **One graph thread per request,** with thread ID `decide:<request number>` (the queue
  key). It lives in `orchestration/decision_graph.py` and has three nodes:
  1. `decide`: reads the request with `get_request_context`. A sensitive or manipulation
     request gets the guarded hand-off (no engine, no model). Everything else goes to
     rules-first and the policy gate.
  2. `write_back`: calls `record_decision`. An escalation or a pending sign-off is
     assigned to "IT Equipment Review". Then it appends one `decision` or `handoff`
     ledger row.
  3. `await_review`: runs only for those two statuses. It calls `interrupt()`.
- **The checkpointer** is LangGraph's `SqliteSaver` in `.data/checkpoints.db` when
  records are in SQLite, and `InMemorySaver` otherwise. The factory provides it
  (`open_checkpointer`). Writes use `durability="sync"`.
- **Reviewers resume through `DecisionGraph.resume`:**
  1. It calls `record_review` with a `Reviews.Write` token whose subject is the
     reviewer (ADR 0016 follow-up). The server checks the reviewer, self-review and the
     transition.
  2. Only after the server accepts does it resume the graph with the review's result.
  3. The resumed node appends the review row: `signoff` when the reviewer kept the
     outcome, `override` when they changed it. Approving an escalation counts as a
     change. The reviewer's reason goes in the row's `override_reason`.
- **Idempotency:**
  - `start` on a paused or finished run does nothing. On a run that failed, it resumes
    from the failed step (`invoke(None)`), so the decision isn't made again.
  - `record_decision` and `record_review` treat a repeat as a no-op.
  - Each request gets at most one `decision` or `handoff` row and one `signoff` or
    `override` row.
- **Tracing:**
  - A `decision.run` or `decision.resume` span contains one span per node
    (`decision.decide`, `decision.write_back`, `decision.await_review`), all correlated
    with the request number and thread ID.
  - The node spans are written by hand and carry no graph state.
  - The request context is read with content off, so the requester's records never
    reach the client span.
  - The ledger row's trace ID is the one `record_decision` stored on the request.

## Verified (2026-11-27)

- **In a throwaway environment and then installed (langgraph 1.2.24,
  langgraph-checkpoint-sqlite 3.1.3):**
  - `interrupt()` returns `__interrupt__`, and `get_state().next` names the paused node.
  - On resume the paused node runs again from its start, and a second `SqliteSaver` on
    the same file resumes the run.
  - After a failed node, `next` still names it, and `invoke(None)` runs only that node.
  - **A resume value survives a failure after it.** Resuming again with a new value
    still returns the old one. This is why the review is checked by the server before
    the graph resumes.
- **Tests** (`tests/orchestration/test_decision_graph.py`, against a live MCP server):
  - approval
  - denial awaiting sign-off, then sign-off or overturn
  - a refused reviewer leaves the run waiting, and a valid reviewer then succeeds
  - a run that isn't waiting can't be reviewed
  - starting twice and reviewing twice each record once
  - a failed write-back resumes without calling `check_policy` again
  - a private case is handed off without the engine
  - a paused run survives a new graph on the same SQLite file
  - the worker's `decide` handler runs the graph
  - one trace per run, and no private-case content in any span
- **Wiring** (`tests/orchestration/test_wiring.py`): the factory-built graph decides
  with the agent's token and takes a review with Dana's.

## Alternatives considered

- **Call `record_review` inside the resumed node.** Rejected. A refusal (wrong person,
  wrong state) would be stored as the resume value, and the run could never take a
  different review.
- **The OpenInference LangChain instrumentor for node spans.** Rejected for now. It
  patches LangChain globally, and it records graph state, which holds employee records,
  unless every input and output is hidden. Hand-written spans give the same tree with
  our redaction rules. Reconsider in M8.
- **One graph for the conversation and the decision.** Rejected. A conversation turn
  replies at once, and a decision run is queued, retried and paused for days.
  Separate threads keep each checkpoint small and give each its own thread key. The
  conversation graph comes next (M4 slice 4c).

## Consequences

- A reviewer's action needs the API (slice 5) to check the signed-in person is a
  reviewer before calling `resume`.
- Private cases and manipulation cases are escalated, assigned and recorded as
  `handoff` rows. The private case's line is a neutral "Private case"; the employee's
  text is never stored on the request.
- Decision runs today only use rules-first. M5 adds the other decision pipelines in the
  `decide` node, chosen by request type.
- Signals come only from the request type. A sensitive justification on a form-submitted
  request isn't detected yet (open for M5).

## Follow-up (2026-11-27, M4 slice 4c): the conversation graph

- **One thread per conversation** (`conv:<conversation id>`), in
  `orchestration/conversation_graph.py`. A turn is routed, then goes to one node:
  - `answer`: grounded answer
  - `lookup`: entitlement, equipment or status
  - `draft`: extracts the request for the Confirm card. Nothing is created.
  - `handoff`: a sensitive or manipulation case is created at once and its `decide` job
    queued
  - `clarify`, `fault` or `out_of_scope`: a fixed reply
- **Submit is an input to the same graph.** It creates the drafted request with the key
  `<conversation id>:draft:<turn>` and queues `decide:<request number>`. Submitting
  twice gives the same request. A missing delivery location must be chosen on Submit.
- **Hand-off cases:**
  - one per conversation and kind, keyed `<conversation id>:private` or `:exception`
  - the line is neutral ("Private case", "Exception requested in chat"), and delivery
    is `office`, since a request needs one
- **Sensitive text never reaches a checkpoint.** LangGraph keeps every checkpoint, so a
  graph input stays on disk. The router (rules, then the classifier) runs on the turn
  before the graph does, and the route goes in as input. A turn that either one finds
  sensitive keeps no turns at all, and the conversation stays private after that, with
  no more routing (fixed 2026-11-27 at the owner's request; first version caught only
  the rules' finds).
- **On a sensitive route, the router span records only rule families** (`sensitive`),
  not the rule names (`sensitive.injury`), which would say what kind of need was
  mentioned.
- **Tracing:** `conversation.turn` or `conversation.submit` is the root span, with one
  span per node. Every Kestrel span and every tool call carries `session.id`.

**Open items:**

- The MCP SDK's server-side protocol spans (`server/discover`, `tools/list`) have no
  `session.id`, because they run before any tool knows the conversation. They are in
  the turn's trace. They go away if the gateway reuses one connection per run.
- No pseudonymised `user.id` yet. The raw employee ID is never put on spans.
- Over-limit, off-catalogue and multi-item requests take the Confirm path and are then
  decided by rules-first with the gate (which escalates them) until M5 adds their
  pipelines. Vague turns get a fixed clarification, and fault reports a fixed offer.

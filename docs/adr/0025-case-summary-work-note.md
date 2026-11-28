# 0025. Give reviewers the pipeline's case summary as one work note

- **Status:** Superseded by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M5

## Context

Reference conversation 4 escalates Aisha's request with a summary that covers four things:
her role and current equipment, the relevant clauses, why the case is ambiguous, and a
suggested next step. The plan-and-execute and ReAct pipelines work out the last two. In
M4, `DecisionGraph._result` kept only the explanation text, and `PipelineResult.data` never
left the graph, so a pipeline had no way to hand a reviewer anything more. Both pipelines
are being built in parallel, and the only place to add this is the decision graph. I
verified this by reading `decision_graph.py` at `22c3ac5`.

The request record already holds role and equipment (through its employee) and the cited
clauses. The M6 Review queue card can read those from records.

## Decision

- `PipelineResult` gains `case_summary: CaseSummary | None`, with two fields: `why` (why a
  reviewer is needed) and `next_step` (the suggested next step). Both are plain text,
  whitespace-collapsed, capped at 500 characters, and must not be empty.
- When a run stops for a reviewer (escalated, or a denial awaiting sign-off) and the
  pipeline gave a summary, a new `note_case` step runs between `write_back` and
  `await_review`.
  - It calls `add_work_note` once, with a fixed-format note: why, next step, clauses.
  - The note is signed by the agent's token subject.
- A private case never gets the step, even if a pipeline sets a summary.
- The summary is kept in graph state as plain JSON. Node spans never carry it.

## Alternatives considered

- **Write the note inside `write_back`:** a failure after the note (assignment or ledger)
  would re-run the step and add the note twice. In its own node, the checkpoint after
  `write_back` means a retry repeats only the note.
- **A new `record_decision` field for the summary:** that changes the MCP tool schema, the
  Inspector plan and the ticketing port. The work notes already exist, are shown to
  reviewers and are written through MCP.
- **Let the pipeline call `add_work_note` itself:** write-back would then be split between
  pipelines and the graph. A rules-first or guarded run would also behave differently
  from a model-based one when retried.

## Consequences

- A pipeline gets a reviewer note by setting `case_summary`; no graph change is needed.
- `add_work_note` has no idempotency key. If the server writes the note and the reply is
  lost, a retry adds a second copy. This is unverified in practice, and the impact is
  limited to a duplicate note, never a second decision. Revisit if the work-note tool gains
  a key.
- The model may write `why` and `next_step`. They are plain text in a work note and never
  build a link or a citation. The M6 card must render them as text.

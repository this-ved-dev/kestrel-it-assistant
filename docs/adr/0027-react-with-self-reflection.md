# 0027. Decide off-catalogue requests with ReAct, a separate critic and the gate

- **Status:** Proposed;
  amended by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M5

## Context

Brief section 6 asks for one pipeline that is ReAct with self-reflection: a tool-using
loop with a critique step and a revision cap. It is meant for open-ended requests, where
the tools needed aren't known up front. Off-catalogue requests are the first type routed
to it. Reference conversation 4 (Aisha's GPU workstation, golden dev `G-0153`) must end
escalated to "IT Equipment Review", with a summary of her role and equipment, the
clauses, why it is ambiguous, and a suggested next step.

Verified by reading the code at `6ee9ecf`:

- The model port already supports tool loops: `ToolSpec`, `ToolUseBlock`,
  `ToolResultBlock` and `Prompt.with_turn`, which moves breakpoint 3 forward.
- `search_policy` takes a `conversation_id`. A decision run has only a request number,
  and `get_request_context` doesn't return the request's conversation, so the pipeline
  can't call `search_policy` for the request without a new MCP tool or a schema change.
- `domain.policy_context` already builds the policy text a visibility class may see,
  which is segment 3 of the ADR 0004 layout.
- The worker retries `LLMUnavailableError` and treats `LLMRefusalError` and
  `LLMTruncatedError` as permanent (`worker.is_retryable`). A job that runs out of
  attempts ends up dead, and the request stays in "checking policy".
- The decision graph calls `run(number, signals=...)` without `run_cost_usd`, so spend
  from earlier attempts isn't carried over.

**Not verified** (offline only, no Foundry call was made):

- That Foundry accepts a strict tool whose schema has no properties.
- How much the first live run will cost. The fake model counts 4 characters per token,
  and with that, reference 4 costs about $0.027 at the configured Sonnet prices: two
  decider calls and one critic call, with the policy prefix written once and read once.

## Decision

**Pipeline.** `react_reflect` (`orchestration/pipelines/react_reflect.py`), using
`prompts/react.v1.md` on the `decider` role. `PIPELINE_FOR[OFF_CATALOGUE]` now points
at it.

**Tools and binding.**

- Before the loop, the pipeline makes its own calls: `mark_checking_policy`,
  `get_request_context` and `check_policy`. These give the gate the engine's evaluation,
  and they make the request context and the policy context.
- The model sees four strict tools, and none of them takes a scope argument:
  - `get_requester_entitlements` and `list_requester_equipment`, answered from
    `get_request_context`
  - `check_policy`
  - `propose_decision`
- The pipeline binds each read tool to `{"request_number": <the request>}` and calls it
  through `SyncTools` with `sensitive=signals.sensitive`.
- An unknown tool name (`[unknown_tool]`) or any argument at all (`[invalid_argument]`)
  becomes an error tool result and is never sent to MCP. An MCP error goes back to the
  model as an error result with its code.
- `search_policy` isn't offered. Instead, the policy sections the requester's
  visibility class may see are the cached policy context (breakpoint 2). The decider and
  the critic share it, and so do all requesters in that class.
- The decider gives its final answer as a strict `propose_decision` tool call (with
  `tool_choice` left as `auto`), not as structured output. That keeps one mechanism, tool
  use, for the whole loop. A turn with no tool call gets one plain nudge, and that turn
  counts as a step.

**Checks before the critic.** Code checks every proposal first:

- The outcome is approve, deny or escalate.
- The reasons are known and aren't gate-only, and an escalation has at least one.
- There are no unknown fields.
- `why`, `next_step` and `rationale` are plain text: Markdown, HTML and links are
  stripped, each field is one line of at most 400 characters, and none may be empty.

A check that fails returns `[invalid_argument]` to the model. Clause IDs are kept only
if they exist for the requester's visibility class: the entitlements' clauses, the bundle
and refresh clauses of visible bundles, and the coded sections of visible documents. Any
other ID is dropped and listed in `data["dropped_clauses"]`. If no valid clause is left,
the proposal goes back as a revision without asking the critic.

**Critic, not self-reflection in the same thread.**

- A separate call on the `critic` role, with `prompts/react_critic.v1.md` and
  structured output (`accept` or `revise`, problems, feedback).
- It sees the same policy context, the request facts, the employee's words (wrapped as
  untrusted), the engine's evaluation, every tool result from the loop, and the checked
  proposal.
- A `revise` goes back to the decider as the `propose_decision` tool result, so the
  transcript only grows and the cached prefix stays valid.
- Why a separate critic: the brief asks for a check against what the tools returned, and
  a reviewer outside the decider's transcript doesn't build on its own reasoning. M7
  can compare a Haiku critic (`config/models.yaml` already says so).

**Caps.**

- At most 8 decider calls (`MAX_STEPS`), revisions included.
- At most 2 revisions (`MAX_REVISIONS`). A third `revise` stops the run.
- Before every decider call, the run checks `run_cost_usd + spent` against the gate's
  run-cost ceiling and stops if it's over.
- Every call carries its role's `max_tokens` (`CallSettings`).

**Failures.** These all stop the loop, and the run escalates:

- any `LLMError` on either role (unavailable, truncated, refused)
- a critic answer that can't be read
- either cap, or the cost ceiling

The pipeline doesn't raise. It proposes an escalation on the engine's clauses, with the
engine's reasons plus `no_supporting_policy`, and passes `supported=False`. The case
summary says why the assistant stopped. The pipeline's own MCP calls still raise
`ToolCallError` as rules-first does, so the graph and queue retry them.

**Gate and result.**

- `apply_gate` runs exactly as in rules-first, with the engine's evaluation,
  `supported` (an accepted proposal with at least one valid clause) and
  `run_cost_usd + spent`.
- The result's outcome, card, clauses and reasons are the gate's.
- The employee text is a fixed sentence written in code. It names the review queue and
  `review_within` from `config/app.yaml`.
- On an escalation, `case_summary` is two parts:
  - `why`: the requester's role and current equipment, taken from the records by code,
    followed by the model's checked `why`
  - `next_step`: the model's checked next step
- The graph writes the summary to the work notes (ADR 0025).

**Spans.**

- `react_reflect` (CHAIN): steps, revisions, how the run stopped, cost.
- `react_reflect.decide` and `react_reflect.critique` (LLM): role, template ID and
  version, step, revision, token counts including cache reads and writes, cost, and the
  verdict on critique spans.
- `react_reflect.tool` (TOOL): tool name, step, revision, whether it was refused, and
  the MCP tool. The client span `mcp.call <tool>` is its child.

These spans carry no prompt or result content. That content stays on the MCP spans,
which redact it for sensitive calls.

## Alternatives considered

- **Offer `search_policy` through a request-scoped variant:** this needs a new MCP tool
  or `conversation_id` in `RequestRecordView`. Both change `mcp_server/`, which this
  slice may not touch. It's left to the owner (see Consequences).
- **Structured output for the final answer, together with tools:** this would work
  without a special tool, but it mixes two output mechanisms in one loop. A strict tool
  keeps the model's arguments in a schema.
- **Self-reflection in the decider's own thread:** cheaper, with one model and one
  cache. But the check would anchor on the decider's own reasoning.
- **Raise on `LLMUnavailableError` so the queue retries:**
  - Each retry starts the loop again from the beginning, and spend from earlier attempts
    isn't counted.
  - If every attempt fails, the request is stuck in "checking policy".
  - For off-catalogue requests, the gate escalates whatever the model says, so
    escalating straight away loses only the model's summary.
  - Revisit this if a type where a model's answer can change the outcome is routed
    here.
- **Trust the model's clause IDs, or reject the whole proposal over one bad ID:** the
  first breaks the citation rule. The second wastes a revision when the rest of the
  proposal is sound.

## Consequences

- An off-catalogue request now makes 2 or more model calls where it made none. It still
  always escalates, because the gate's `gate.off_catalogue` rule fires. What the model
  adds is the reviewer's summary.
- Plan-and-execute (ADR 0026) met the same `search_policy` gap. Its answer is a fixed
  policy context built from the public sections. This pipeline uses
  `domain.policy_context`, built per visibility class from the documents that remain
  after superseded versions are quarantined. The two could share one builder later.
- The ledger's `prompt_versions` is still empty, because the graph writes it. The
  template versions are on the spans. Recording them in the ledger needs a graph change.
- **Owner's call:** should the decider be able to search policy? That needs a
  request-scoped search tool (an MCP change), or the request's conversation ID in
  `get_request_context`.
- **Before the first paid run:** check that Foundry accepts the strict no-argument
  tools, and measure real token counts against the estimate above.

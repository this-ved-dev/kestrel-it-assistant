# 0032. Ask the ReAct decider for a Thought each turn (react.v2)

- **Status:** Proposed;
  amended by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-28
- **Milestone:** M5

## Context

ReAct is a loop of Thought, Action and Observation. ADR 0027's `react.v1` asks for tool
calls only. On 2026-11-28 I ran `react_reflect` on Foundry (Sonnet 5.5 as decider and
critic) for four golden dev cases: G-0062, G-0109, G-0153 and G-0074. Total cost was
$0.1137. What I verified on that run:

- **Results.** Every decider turn was tool calls with no text. Each run was two decider
  calls and one critic call. The API returned no readable thinking, so the transcript
  has actions and observations but no thoughts.
- **ADR 0027's open checks.** Foundry accepted the strict tools that take no
  arguments. Real cost was $0.017 to $0.047 per run, against the $0.027 estimate.
- **Outcomes.** All four ended where the golden set says: approved, awaiting sign-off
  (a proposed denial), escalated and escalated.

A reviewer, or an auditor reading the transcript, can't see why the model chose its tools
in that order.

## Decision

- **Prompt.** `react.v2` keeps `react.v1` and adds one instruction: start every turn
  with one or two plain sentences beginning "Thought:", then make the tool calls in the
  same turn. A thought never replaces a tool call. `REACT_TEMPLATE_ID` is now
  `react.v2`, and `react.v1` stays in `prompts/` as history.
- **Pipeline.** Nothing else changes. The loop already replays the assistant turn,
  thought included, to the next call. A turn with text but no tool call is still nudged,
  and counts as a step.
- **Spans.** These still carry no content (ADR 0027). The thought is on the model's
  transcript and in the response, not on the spans. A test pins this.

## Alternatives considered

- **Put the thought on the `react_reflect.decide` span (`output.value`):** this would
  show thoughts in Phoenix. But it reverses ADR 0027's rule that these spans carry no
  model or employee content. Left for the owner.
- **Rely on adaptive thinking:** the API returned no readable thinking on this run, and
  thinking blocks aren't a stable audit record.
- **A separate `think` tool:** it adds a step against the 8-step cap, and the same text
  fits in the turn for free.

## Consequences

- Each decider turn gains about 30 to 60 output tokens. That's well under a cent per run
  at Sonnet 5.5 prices (unverified until the next paid run measures it).
- M7's ReAct measurements must use `react.v2`, and say so.
- Revisit if thoughts start to contain employee text the policy context doesn't need.

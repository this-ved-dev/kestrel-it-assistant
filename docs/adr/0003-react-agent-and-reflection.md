# 0003. A ReAct agent with reflection, over model roles and a cache-friendly prompt

- Status: accepted
- Date: 2026-11-28

## Context

The lab asks for an agent that reasons in Thought, Action and Observation steps over the
MCP tools, and that checks its own answer before it stands. A model can propose a
decision the tool results don't support, cite a clause that doesn't exist, or promise
something policy doesn't allow.

## Decision

- **The loop** (`agent/loop.py`, `DecisionAgent`, prompt `agent.v1`). Each turn starts
  with a short `Thought:` line, then tool calls; the code runs them and returns the
  results as observations. `propose_decision` is refused until the request itself has been
  checked with `check_request_eligibility`. Limits live in `config/app.yaml` under
  `agent:`: 8 steps, 2 revisions, a 90-second model timeout with one retry, a 15-second
  tool timeout and a 300-second run deadline.
- **Reflection** (`agent/reflection.py`). A proposal is checked in code first: the
  outcome, its reasons, plain text, and clause IDs that exist for this requester. Clause
  IDs that don't exist are dropped. The `critic` role (`agent_critic.v1`) then accepts it
  or sends it back with a reason, at most twice. A failure of any kind ends the run, and
  the request escalates.
- **The gate decides,** not the agent (ADR 0004).
- **Show steps.** The request page lists each Thought, tool call and result, and labels
  what the code did itself. The model's short `Thought:` line may be stored and shown.
  Prompts, system text and thinking blocks never are, and a private run stores no steps.
- **Model roles** (`config/models.yaml`, `kestrel/model_registry.py`). Code names a role,
  never a deployment: `intake` on Haiku 4.5, and `decider`, `critic` and `answerer` on
  Sonnet 5.5. Haiku 4.5 rejects `output_config.effort`, so its role sends none
  (`supports_effort: false`). Sonnet 5.5 requests set `effort` explicitly and send no
  `thinking`, `temperature`, `top_p`, prefill or forced `tool_choice`.
- **Prompt order** (`domain/prompts.py`): tools, then the system template, then the policy
  context for the requester's visibility class, then the request facts (the employee's
  words wrapped as untrusted), then the loop turns. Stable parts come first, so they can
  be cached; there are at most 4 cache breakpoints. Cost comes from four per-token prices
  (`domain/cost.py`), and a run above `run_cost_ceiling_usd` escalates.

## Consequences

- The agent can only propose. A model that goes wrong produces an escalation, not a wrong
  decision.
- Each request costs a few model calls. The offline model (`adapters/fake/offline.py`)
  follows the real tool results, so tests and the offline demo exercise the same loop for
  free.
- Live behaviour, such as escalating a case that would have been clear, shows only in a
  paid run.

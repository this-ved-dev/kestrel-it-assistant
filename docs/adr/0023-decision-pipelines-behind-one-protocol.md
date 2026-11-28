# 0023. Put decision pipelines behind one protocol, chosen by name

- **Status:** Superseded by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M5 (before the first M5 pipeline)

## Context

M5 adds three decision pipelines: plan-and-execute with a critic, ReAct with reflection,
and decompose-and-route. In M4, `DecisionGraph._decide` chose between `guarded_handoff` and
`RulesFirstPipeline` in code, and the constructor took `rules_first` as a parameter, so
every new pipeline would have edited the same function. The conversation graph also looked
up the routed pipeline name in its own node map (`"rules_first": "draft"`), so repointing
`PIPELINE_FOR` at a new pipeline would have raised `KeyError` in chat. Verified by reading
the M4 code (`b56c8c3`).

The M5 exit criterion is that every pipeline passes the shared graph tests.

## Decision

- `orchestration.pipelines.DecisionPipeline` is the protocol:
  `run(request_number, *, signals, run_cost_usd=0.0) -> PipelineResult`. The result's
  `pipeline` is the pipeline's registered name.
- `factory.build_pipelines` returns the pipelines by name. `DecisionGraph` takes that
  mapping, and `domain.routing.decision_pipeline(request_type)` picks one:
  - The chat drafts these types for the Confirm card: in-bundle, replacement,
    over-limit, off-catalogue and multi-item (`DRAFTED_TYPES`). Each is decided by its
    `PIPELINE_FOR` pipeline.
  - Sensitive and suspected-manipulation requests go to the guarded hand-off.
  - Any other type goes to rules-first, which is the engine plus the gate and no model.
    The chat never submits those types, except a clarification loop that gives up on a
    vague request.
- The graph refuses to build if a type's pipeline isn't registered.
- A result that proposes approve or deny with no gate result raises
  `UngatedDecisionError` before anything is written. A pipeline without a gate may only
  escalate.
- The conversation graph sends `DRAFTED_TYPES` to its draft node by type, not by
  pipeline name.
- `tests/orchestration/test_decision_pipelines.py` runs every case in
  `tests/orchestration/pipeline_cases.py` against the pipelines from `build_pipelines`. It
  checks four things:
  - the result names its pipeline and cites a clause
  - a gate result is present, or the result only escalates
  - the graph decides once, with one ledger row
  - node spans hold no request content
- A registered pipeline with no case fails the suite.

## Alternatives considered

- **Keep the `if` in `_decide` and add branches:** every M5 branch would conflict in one
  function, and nothing would make a new pipeline pass the shared tests.
- **A separate decision routing table next to `PIPELINE_FOR`:** the router span would name
  one pipeline and the decision run another. A single table keeps the routing trace true.
- **Fail a run whose type has no decision pipeline:** the job would retry and then go dead
  while the employee waits. Rules-first gives the engine and the gate the decision, and
  they escalate what they can't support.
- **Apply the gate in the graph instead of in each pipeline:** the gate needs the
  pipeline's evaluation and proposal, which only the pipeline has. The graph checks that
  the gate ran; it doesn't run it.

## Consequences

- An M5 pipeline needs three things: its own module, one entry in `build_pipelines`, and
  a case in `pipeline_cases.py`. Repointing a type is a one-line change to `PIPELINE_FOR`.
- `RulesFirstPipeline` is still built twice: once in `build_pipelines` and once in
  `build_orchestration`, where only the wiring test reads it. Removing the second copy is
  left for later.
- The conversation graph's Confirm-card reply still labels its pipeline `rules_first`.
  Once M5 repoints types, it should use the routed name.
- Revisit this if a pipeline needs graph-level steps of its own, such as its own interrupt.
  That would call for a subgraph rather than a `run()` call.

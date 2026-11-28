# 0028. Decide multi-item requests by decomposing them and routing each line

- **Status:** Superseded by [0035](0035-mvp-scope-for-the-client-demo.md)
- **Date:** 2026-11-28
- **Milestone:** M5

## Context

Multi-item requests were the last M5 type still on the rules-first stand-in
(`PIPELINE_FOR`, ADR 0023). The brief (section 6) expects a multi-item request to need
more than one kind of reasoning. One line may be an in-bundle monitor, another an
off-catalogue item, and a third an overage with a justification. ADR 0022's follow-up
already stores one row per line (`LineDecision`) and lets a pipeline set
`PipelineResult.lines`, which wins over the gate's rows.

What I verified by reading the code at `c5fe835` and running the tests:

- The engine evaluates every line in one pass. Limits add up across lines: two monitor
  lines count together, and so do consumables. So a line's result only holds when it is
  evaluated as part of the whole request.
- Some checks are about the request, not a line: the employee record (inactive, role
  change, contractor status unclear, incomplete record), delivery and the cost threshold
  on the request total. The gate's cost rule reads `evaluation.total_cost_usd`. If a
  sub-pipeline gated a line with the request's total, the rule would fire once per
  sub-run and escalate rows the engine approves (G-0177).
- All 10 golden dev multi-item cases (`eval/golden/dev.jsonl`) need no fixture. None of
  them has an item missing from the catalogue or a justified overage, so all their lines
  go to rules-first. G-0177 escalates on the total and G-0185 on a role change, while
  every row approves. G-0171's dock is in the service catalogue but outside the Sales
  bundle.
- The existing API test for those cases scripts only the router and the extractor. An
  unscripted FakeModel call raises `FakeModelScriptError`.

Every run in this session used the fake model. Nothing was sent to Foundry.

## Decision

**Line-scoped runs.** `DecisionPipeline.run` gains `lines: Sequence[int] | None = None`.
`None` decides the whole request, as before, and the graph never passes `lines`.

- With `lines`, a pipeline decides only those request lines. Its gate's rows come back in
  the order of `lines`.
- The projection is pure domain code: `policy_engine.line_scoped(evaluation, lines)`.
  - It keeps the engine's results for those lines, which were evaluated on the whole
    request, so limits still add up.
  - It drops every request-level check.
  - It sets `total_cost_usd` to 0 and `cost_tier` to empty, so the gate's cost rule
    can't fire on a line-scoped run.
  - The outcome is the most cautious outcome of the kept lines.
  - It refuses an empty, repeated or out-of-range line list.
- `pipelines.scope` applies the same projection to the `check_policy` view.
  `pipelines.scoped_request` keeps only those lines on the request context.

| Pipeline | With `lines` |
|---|---|
| `rules_first` | Evaluates the whole request, then decides the projection |
| `plan_execute_critic` | Planner and critic see only those lines and their engine checks, plus a note that the rest is decided separately |
| `react_reflect` | Request facts, line descriptions and every `check_policy` result the model or critic reads cover only those lines. Entitlements and equipment are about the employee and stay whole |
| `guarded_handoff` | Ignores `lines`: a private or manipulation hand-off is about the whole request and what the employee wrote, never about one line |
| `decompose_route` | Routes only those lines, and leaves out the request-level checks like the others |

The employee's own summary and justification stay in a model's prompt, wrapped as
untrusted text. The justification decides an overage. For an off-catalogue line, the
summary is often the only description of the item.

**Request-level and line-level.** A check is line-level when its rule is `line[i].…`
(`policy_engine.line_index`). That includes duplicate asset records and no laptop on
record, which the engine scopes to the item's category (ADR 0009). Every other check is
request-level and is decompose's job: `employee.*`, `request.delivery` and
`request.cost_threshold`.

**Routing.** `decompose_route` (`orchestration/pipelines/decompose.py`) calls
`mark_checking_policy` and `check_policy` once, through `SyncTools`, with only its request
number. `route_for` then sends each line by code, from the engine's evaluation of it.
No model takes part.

- A line with no catalogue item goes to `react_reflect`.
- A line whose reasons include `over_limit_with_justification` goes to
  `plan_execute_critic`.
- Every other line goes to `rules_first`. That includes a catalogued item outside the
  role's bundle: the engine and the gate escalate it with no model call.

Lines are grouped per pipeline, and each sub-pipeline runs once, with its group, in a
fixed order: rules-first, then plan-and-execute, then ReAct. It runs through the
mapping `build_pipelines` returns, by name, so decompose uses the instances the graph
uses. It never imports a pipeline class.

**Combining.**

- Each row is its own sub-run's row as the gate let it stand (`gate.gated_rows`).
  - A row keeps the engine's outcome when the gate kept the proposal, or escalated it
    for the engine's reasons.
  - When the gate overrode the sub-run to an escalation, every row that wasn't already
    escalated escalates too, with the gate's reasons. Examples: the run-cost ceiling, no
    supporting policy, or the engine disagreeing.
  - A sub-run with no gate may only escalate its rows.
  - The wrong number of rows raises `RuntimeError`.
- `gate.combine_rows` builds the request's proposal. It puts each row in place of its
  line's check, keeps the request-level checks, and applies the engine's rule: escalate
  beats deny, and deny beats approve. Clauses come from whatever decided the outcome, and
  reasons from every escalation, in the engine's check order. So rows equal to the
  engine's reproduce the engine's decision exactly. A Hypothesis test checks this.
- `apply_gate` runs once more, on the whole evaluation, with `multi_item=True` when there
  is more than one line. Its result is the request's outcome, card and clauses.
  `PipelineResult.lines` carries the combined rows.
- `supported=True` on that final gate, because each row was already gated with its own
  support. A proposal with no clause still escalates.

**Cost.** Each sub-run starts from `run_cost_usd` plus what the earlier sub-runs spent.
The final gate gets the full total, and `PipelineResult.cost_usd` is the sum. The
run-cost ceiling therefore covers the whole request, not each sub-run alone.

**Case summary.** A summary is written only when the request stops for a reviewer
(escalated, or a denial awaiting sign-off).

- Request-level escalations come first, in code-written text. For example, G-0177:
  "Every item is within entitlement; the request total ($2,535) is over the $2,500
  exception threshold." The next step names the request-level clauses.
- Each sub-run's summary follows, labelled with its lines ("Line 3:", or "Lines 1, 2
  and 3:").
- Parts are joined within the 500-character cap. The longest parts are shortened first,
  at a word boundary, and end in "...".
- Otherwise no summary is written. A rules-first denial or row escalation gets none, as
  rules-first never gives one itself.

**Flags.** A sensitive or manipulation signal goes to `guarded_handoff` before anything
is read. The graph never sends those types here; this is a second line of defence.

**Spans.** `decompose_route` (CHAIN) carries:

- `kestrel.decompose.routes`, for example `rules_first=0,3;plan_execute_critic=1`
- `kestrel.decompose.lines`
- `kestrel.cost_usd`
- `kestrel.gate.proposed` and `kestrel.gate.final`

It carries no request content. The sub-pipelines' spans are its children.

## Alternatives considered

- **Route catalogued items outside the bundle to ReAct as well.** The gate already calls
  them off-catalogue. But their outcome is a certain escalation, the model would add only
  a reviewer summary, and G-0171 would then spend Sonnet calls for no change in outcome.
  The design also says "no catalogue item". This is left to the owner (see
  Consequences).
- **Evaluate each sub-pipeline's lines as a request of their own.** Limits that add up
  across lines would be lost (two monitor lines), and the engine would disagree with
  itself.
- **Pass the cost threshold the line subtotal.** The threshold is defined on the request
  total (ADR 0009). A subtotal over it would escalate a row the golden set approves.
- **Split a multi-item request into separate requests.** Rejected in ADR 0009: the
  employee made one request, and the ledger and the reviewer would see fragments.
- **Let a model pick the sub-pipeline.** Routing is deterministic everywhere else (the
  router's rules, `PIPELINE_FOR`), and the engine's line evaluation already says what
  each line needs.
- **Give the evaluation to the sub-pipelines instead of letting them call
  `check_policy` again.** That changes the protocol for one caller. A repeat
  `check_policy` is a cheap, deterministic read, and `mark_checking_policy` is already
  idempotent.

## Consequences

- No golden dev multi-item case makes a model call: all their lines go to rules-first.
  All 10 match their labels end to end through the API, checked in
  `tests/api/test_multi_item_decisions.py`. The model sub-pipelines are covered with
  scripted FakeModel replies in `tests/orchestration/test_decompose_route.py` and the
  shared suite.
- A request with off-catalogue or justified lines makes the sub-pipelines' model calls:
  2 to 6 for plan-and-execute and 2 or more for ReAct (ADRs 0026 and 0027), under one
  run-cost ceiling. Real cost is **unverified** (no Foundry run).
- Each sub-run repeats `mark_checking_policy` and `check_policy`, so a request with all
  three routes makes 4 policy checks instead of 1. ReAct also reads
  `get_request_context`, and plan-and-execute too.
- `PipelineCase` gained `more_lines` (with a `lines` property). The shared suite has
  `TWO_LINE_CASES` and `REQUEST_LEVEL`, and checks that every pipeline's `run(lines=[1])`
  returns row 1 of its whole run.
- **Owner's call:** should a catalogued item outside the role's bundle go to ReAct for a
  reviewer summary? Doing so means a model call for an outcome that is already decided.
- Revisit the fixed sub-run order if M7 shows that the run-cost ceiling often stops
  ReAct after plan-and-execute.

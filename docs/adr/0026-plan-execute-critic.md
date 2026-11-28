# 0026. Decide over-limit requests by plan-and-execute with a separate critic

- **Status:** Superseded by [0035](0035-mvp-scope-for-the-client-demo.md)
- **Date:** 2026-11-27
- **Milestone:** M5

## Context

The brief (section 6) expects plan-and-execute with a separate critic to suit
justification-heavy cases. The flow is: gather context deterministically, draft a
structured decision with citations, have a critic check it against the clauses, then
revise or escalate. In the taxonomy that type is `over_limit_with_justification`. Until
now it went to rules-first (`PIPELINE_FOR`, ADR 0023).

What I verified by reading the code at `10d013c`:

- For this type, the engine always escalates a justified overage with
  `over_limit_with_justification`, and the gate's `gate.over_limit_justified` rule forces
  an escalation whatever the proposal says. So the model can't change the outcome here.
  Its job is the reviewer's case summary (ADR 0025): why a person must look, and a
  suggested next step.
- `search_policy` takes a `conversation_id`. Neither `get_request_context` nor any other
  request-scoped tool returns one, so **a decision run can't call `search_policy`**. The
  brief for this slice asked for it, and changing `mcp_server/tools.py` was out of scope.
- The 7 dev cases of this type in `eval/golden/dev.jsonl` all expect `escalate`, the
  `escalated` card, the engine's clauses (the limit plus EQ-11.1) and the one reason
  `over_limit_with_justification`. Four of them need no fixture (G-0143, G-0148, G-0150,
  G-0152). The tests run those four and pass.

Every run in this session used the fake model only. Nothing here was tried on Foundry, so
how well the prompts work on Sonnet 5.5 is **unverified**.

## Decision

`PlanExecuteCriticPipeline` (`orchestration/pipelines/plan_execute_critic.py`) is
registered as `plan_execute_critic` and decides `over_limit_with_justification`.

1. **Gather (no model):** `mark_checking_policy`, `get_request_context` and
   `check_policy`, through `SyncTools`, each with only the request number the pipeline
   was given.
   - The client span for `get_request_context` is always content-off, as in the decision
     graph, because it holds the requester's records.
   - The other two calls pass `signals.sensitive`.
2. **Policy context:** the coded sections of the current documents with visibility
   `all`, which today means the Equipment Standard v3.1.
   - The factory builds it once from `policy/`, with `quarantine_superseded`, as the
     index does.
   - It is the same for every employee and every request, so it sits before breakpoint 2
     for both roles and is read from the cache. Restricted (executive) text is never in
     it.
   - This replaces retrieval until a request-scoped search exists (see Consequences).
3. **Draft:** role `decider`, `prompts/planner.v1.md`, structured output. The draft
   schema is a strict object with:
   - `outcome`: approve, deny or escalate
   - `clauses`: a list of strings
   - `rationale`, `why`, `next_step`: strings
4. **Critique:** role `critic`, `prompts/critic.v1.md`, a separate single-turn prompt.
   - The critic sees the same facts and policy context, the draft (inside `<draft>`
     tags), and the clause IDs the code removed.
   - The critique schema is a strict object with `verdict` (accept, revise or escalate)
     and `issues` (a list of strings).
5. **Revise:** at most **2 revisions** (`MAX_REVISIONS`), so at most 3 drafts and 3
   critiques per run. A revision is a loop turn on the planner's prompt (the previous
   draft, then the critic's issues), so it extends the cached prefix
   (`Prompt.with_turn`). If the third critique still says revise, the run escalates.
6. **Gate:** a `Proposal` and the engine's evaluation go to `apply_gate`, exactly as in
   rules-first. `run_cost_usd` is the caller's spend plus this run's.
   - **Supported** means the critic accepted the draft and it cites at least one real
     clause.
   - Any other ending proposes escalate, with the engine's reasons plus
     `no_supporting_policy`, and `supported=False`. Those endings are: the critic
     escalates, the revision cap, a model error, unusable output, or the cost ceiling.

**Clause IDs.** A cited ID counts only if it is one of these:

- a section in the policy context
- a clause anywhere in the engine's evaluation (outcome, lines, checks or next steps)
- the requester's bundle clause from their entitlements

IDs are trimmed and upper-cased. Anything else is dropped and recorded in
`data["dropped_clauses"]`, and the critic is told about it. If nothing valid is left,
the gate escalates with `no_supporting_policy`. The result's clauses are always the
gate's, which adds the engine's own clauses, so an escalation still cites EQ-11.1.

**Model failures.**

- `LLMUnavailableError`, `LLMTruncatedError` and `LLMRefusalError` on either call
  escalate without raising. So does a reply that isn't the schema's object.
- The result records `status` (`model_error` or `malformed_output`) and the error type.
  The spend so far is kept.
- Nothing is retried. The gate escalates this type anyway, so a retry, which could also
  fail, would only delay the reviewer.
- Tool failures still raise, as in rules-first, so the work queue retries them.

**Run-cost ceiling.** Before each model call, the pipeline checks the run's spend so far
against `gate.run_cost_ceiling_usd`. If it is over, it stops, and the gate adds
`run_cost_ceiling`.

**Text.**

- Every model text field is reduced to plain text: no Markdown, HTML tags, links or
  emoji, whitespace collapsed, and capped (rationale 600 characters, why and next step
  400, each issue 300, at most 5 issues).
- The employee's card text is the fixed `explain(gate)` from rules-first. Model text
  reaches only the reviewer's case summary.
- The employee's words (summary, justification, item descriptions) go only inside
  `wrap_untrusted`, after the trusted facts. The facts leave out the requester's name
  and fault descriptions.

**Case summary.**

- If the critic accepted the draft and the gate kept its outcome, the summary is the
  draft's `why` and `next_step`.
- If the gate changed the outcome, `why` says so and quotes the gate's `override_reason`.
- Otherwise `why` and `next_step` are fixed sentences that name the engine's reasons,
  how the run ended, and the exceptions clause.

**Spans.**

- Each model call gets its own LLM span, named `plan_execute_critic.draft`, `.revise` or
  `.critique`. It carries:
  - the template ID and version
  - the role and the attempt number
  - the model name
  - OpenInference token counts. `llm.token_count.prompt` counts all prompt tokens,
    cached ones included, and the cache details are recorded separately.
  - `kestrel.cost_usd`
  - the critic's verdict, on critique spans
- The CHAIN span `plan_execute_critic` records how the run ended, the number of
  revisions, how many clauses were dropped, the total cost, and the proposed and final
  outcomes.
- No span carries request content. In a sensitive context everything runs inside
  `sensitive_content()`.

## Alternatives considered

- **Call `search_policy` with the requester's conversation ID:** not possible, since
  the decision run never sees that ID. A new request-scoped search tool, or adding
  `conversation_id` to `RequestRecordView`, is a change to the MCP server, which this
  slice was told not to make.
- **Read the policy through the retriever port directly:** that would bypass MCP for
  something the brief routes through it. The static, public policy text is
  configuration-like, as `entitlements.yaml` is. Per-request retrieval is not.
- **Retry a failed model call:** the outcome here is escalate regardless, so a retry
  only adds latency and spend.
- **Count a malformed reply as a revision:** structured outputs make it rare, and
  feeding a broken reply back costs another call for no change in outcome.
- **Show the model's rationale on the employee's card:** model text would reach the UI,
  and a prompt-injected justification could put words in front of the employee. The
  reviewer gets the summary instead.
- **Let the model pick escalation reasons:** reasons drive the gate and the evaluation.
  They come from the engine, plus `no_supporting_policy` when nothing checked supports
  the draft.

## Consequences

- A run makes 2 to 6 model calls, all Sonnet 5.5 (from `config/models.yaml`). The
  policy context is 12,533 characters (26 sections), about 3k tokens at four characters a
  token, and shared by both roles, so it should be a cache read after the first call.
  The token figure is an estimate, so it is **unverified**, and M7 should measure the
  real hit rate and cost per request.
- `PipelineCase` gained an optional `justification`, because the engine needs a
  justification to call an overage justified.
- The hand-built pipeline maps in `test_decision_graph.py` and `test_signoff_flag.py`
  now start from `build_pipelines`, so a newly registered pipeline doesn't break them.
- **Owner's call:** expose a request-scoped policy search, or `conversation_id` on the
  request context, so this pipeline (and ReAct) can retrieve clauses for the
  justification. Retrieved passages would then go in the request context (they are
  volatile), and their section codes would join the valid set.
- Revisit the revision cap and the critic's model (Haiku is listed as an M7 comparison)
  once the M7 dev runs show how often revisions happen and whether they help.

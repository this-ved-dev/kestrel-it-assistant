# 0035. Cut the project to an MVP: the six reference conversations, live, plus the Week 7 rubric

- **Status:** Accepted;
  amended by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-28
- **Milestone:** M6 (MVP)

## Context

The owner judged the scope "way blown out of proportion". There are about 17.7k lines of
source, 20k of tests, 3.6k of scripts and 34 ADRs. What's left on the roadmap is mostly
not product:

- M7: offline experiments, about $60–80 in tokens, plus a router-model comparison against
  Kev (ADR 0015)
- M8: hardening documents

Two audiences remain:

- **A client demo.** The brief's six reference conversations (§1), run through the
  Streamlit app.
- **The Week 7 course rubric** (`scripts/submission/build_pdf.py`, `RUBRIC`). It asks for an
  MCP server with four tools and unit tests, a ReAct agent with reflection, correct
  approve/deny/escalate decisions, and a passing pipeline. It doesn't need the experiments,
  plan-and-execute, decompose, the golden-set tooling or cassettes.

What we verified this session:

- **Not on the demo path.** `git grep` on main (3b8e56f) finds no importers of these
  outside themselves, `factory.py`, `domain/routing.py` and `domain/gate.py`:
  - `pipelines/plan_execute_critic.py` and `pipelines/decompose.py`
  - `src/kestrel/evaluation/`, which only scripts import
  - `data/seed.py`, which only generator scripts import
  - `data/policy_sync.py`, which only a test imports
  - `worker/safety_net.py`
  - `adapters/cassette/`
- **Multi-item requests.** Rules-first gives the golden outcome for all 10 golden
  multi-item cases (verified 2026-11-27, before ADR 0028).
- **Live recordings** of 27 dev cases against Foundry (2026-11-28, $0.234).
  References 2, 4, 5 and 6 reach their golden card live. Two references don't:
  - **Reference 1** ("How often can I get a new laptop?"): the Haiku router classifies it as
    an entitlement query, so it gets a lookup card instead of a cited answer.
  - **Reference 3** ("My laptop is slow"): the extractor's context holds only the role bundle
    and the work arrangement, never the employee's current equipment. It can't draft a
    replacement of the laptop, so the chat asks for clarification.

## Decision

The MVP is the six reference conversations, live against Foundry, through the Streamlit
app, each viewable in Phoenix, plus everything the rubric grades. Unused code is
**deleted**, not frozen:

| Removed | Replacement |
|---|---|
| Plan-and-execute with a critic (ADR 0026), and `planner.v1` / `critic.v1` | Over-limit requests go to `rules_first`; the gate escalates an over-limit item with a justification |
| Decompose-and-route (ADR 0028) | Multi-item requests go to `rules_first`; the Multi-item outcome card is built from the gate's rows |
| The evaluation package and its scripts, the answerability set, the golden and seed generators, policy sync | The frozen golden JSONL stays as test fixtures; `eval/results/` stays as evidence |
| The safety net (part of ADR 0018) | The queue and worker stay |
| Recorded model responses (ADR 0031) | The demo runs live only, CI uses the fake model |
| Kev (ADR 0015) | Nothing; the router stays on Haiku 4.5 |

ReAct with self-reflection (ADRs 0027 and 0032) stays. Reference 4 and the rubric need it,
and the brief (§6) requires one.

Two fixes go in so the demo works live:

- The extractor is given the employee's current equipment, through MCP
  `list_my_equipment` (`extractor.v2`).
- The router prompt separates questions about policy rules from lookups of the employee's
  own entitlements (`router.v2`).

`scripts/demo_check.py` runs the six conversations live, but only after an estimate and
`--confirm-paid`.

Dropped from the brief:

- the M7 experiments and the routed-vs-baseline report (§6)
- golden-set maintenance (§5)
- the cassette test layer (§8.8)
- M8: the threat model, the remaining runbooks and the success-measure views

## Alternatives considered

- **Freeze and disconnect, keep the code.** This is reversible, but every later change
  still pays for 4k lines of tests on code that nothing runs. The owner chose deletion.
  Git history keeps everything.
- **Freeze only.** The demo would keep running pipelines nobody will explain to a client.
- **Replay a recorded demo offline.** It's repeatable, but the owner wants the demo live.

## Consequences

- ADRs 0015, 0026, 0028 and 0031 are superseded by this one. The safety-net part of ADR
  0018 is withdrawn.
- About 3k fewer lines of source and 4k fewer lines of tests (estimates; the PRs report the
  real numbers).
- A live demo depends on the network and on the model's answers on the day.
  `scripts/model_smoke.py` and `scripts/demo_check.py` are the checks to run before it.
- Revisit if the client wants the cost-versus-accuracy evidence. That needs the evaluation
  harness back, from git history.

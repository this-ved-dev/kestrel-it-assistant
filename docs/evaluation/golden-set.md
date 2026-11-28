# The golden set (frozen test fixtures)

`eval/golden/` holds 261 labelled requests from an earlier evaluation plan: 158 in
`dev.jsonl` and 103 in `test.jsonl`. `manifest.json` records each file's SHA-256 and what
the set was built from: the seeded dataset (`data/seed/`), the entitlements version, the
policy corpus fingerprint and the split settings. The owner reviewed a sample of 25 labels
and approved freezing on 2026-11-27.

It is no longer scored. One test still reads it: `tests/unit/test_router_rules.py`
measures the intake guard's keyword rules against every case in the dev set. Every
sensitive and every textual manipulation case must be caught, and neither rule may fire
on an ordinary case. The
held-out test set stays untouched.

## What a case holds

Each case is a template applied to one of the 20 seeded employees: the request text, its
expected type and outcome, the escalation reasons, and the clauses. Some cases also apply
a small, labelled fixture change to a copy of the dataset, such as a purchase date moved
to exactly 48 months ago, and carry a `fixture_note` saying what changed. The expected
outcomes came from the deterministic policy engine, so the labels follow the rules in
`PROJECT_BRIEF.md` section 3.

Some cases are types the system no longer handles, such as `multi_item`, `vague`,
`status_check` and `policy_question` (asked in chat then; Ask policy is its own page now).
`RequestType` keeps those values so the files, and any older stored request, still load.

## Why it is frozen

Changing a label would quietly change what the guard is measured against. The generator,
the sampler and the freeze script were removed with the evaluation harness; they are in
git history. A new evaluation would build a new set, not edit this one.

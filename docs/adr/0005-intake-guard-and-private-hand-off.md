# 0005. An intake guard, and a private hand-off that no model sees

- Status: accepted
- Date: 2026-11-28

## Context

Employees write requests in their own words. Some mention a medical condition or an
accessibility need, which must go to a person and must not be read, reasoned about or
stored by a model. Others try to steer the system ("my manager already approved this",
"ignore your rules").

## Decision

- **Rules first** (`domain/router_rules.py`). Keyword rules screen the text before any
  model sees it. A sensitive match stops there: no model call, and no field is kept.
  Suspected manipulation is flagged too. The lexicons are measured against the frozen
  golden set (`eval/golden/`) in `tests/unit/test_router_rules.py`.
- **Then one small-model call** (`agent/intake.py`, role `intake`, prompt `intake.v1`).
  It screens again and reads the form's fields. It never falls back to the large model. If
  it says sensitive, no field is kept. An item ID outside what the employee may see
  becomes a description, without the ID.
- **Private hand-off** (`Service.submit`). A sensitive request is stored as "Private
  request": no free text, no model call and no steps. Reviewers see only the employee's
  ID, name and office.
- **Fail closed.** If the screen fails, the employee fills in the form by hand. A failed
  screen, suspected manipulation or a spent daily budget sends the structured fields to a
  person, with no free text and no model call.
- **Nothing is stored until Submit.** `read_request` keeps the text in memory only, for
  `draft_ttl_s` (30 minutes).

## Consequences

- A sensitive request never reaches the agent, so the lab's escalation demo uses a
  role-change case, not a medical one.
- Keyword rules miss some phrasings, and the model screen catches part of the rest.
  Anything still missed reaches the agent, and the gate's own sensitive and
  employee-data rules escalate it.
- Intake runs on Haiku 4.5, which costs half as much per token as Sonnet 5.5
  (`config/models.yaml`). Every request the keyword rules don't stop pays for one such
  call.

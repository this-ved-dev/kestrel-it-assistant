# 0036. Offer five demo personas in the picker, and split the policy into seven documents

- **Status:** Accepted
- **Date:** 2026-11-28
- **Milestone:** M6 (MVP)

## Context

The owner asked for two changes to the client demo (ADR 0035):

- **A shorter "Sign in as" picker.** It listed all 20 seeded employees, and the owner
  wants five personas.
- **A better policy corpus.** It should be about seven documents that read like real
  company policy, with example questions for each persona.

The demo script uses six people:

- Marcus for references 1 and 3
- Priya for reference 2
- Aisha for reference 4
- Raj for reference 5
- Lena for reference 6
- Dana, who reviews

The golden cases (`eval/golden/dev.jsonl`, frozen) fix each reference's employee.
Reference 5 (G-0186, "I need better equipment") is Raj's.

What was verified this session:

- `app/session.py` builds the picker from the whole seed. `signed_in()` and the reviewer
  check look employees up in the same mapping.
- Only `tests/ui` signs in through the picker. The API tests start conversations
  directly.
- Nothing reads `eval/golden/manifest.json`. It records the corpus fingerprint and
  entitlements version that the golden set was frozen against.

## Decision

### Personas

The picker offers five personas, in this order (`app.session.PERSONAS`):

| Persona | Record | Demo |
|---|---|---|
| Priya Raman (KES-1001) | engineering, New York, hybrid | 2, 5 |
| Marcus Bell (KES-1002) | sales, Austin, onsite | 1, 3 |
| Aisha Karim (KES-1003) | design and UX, Dublin, hybrid | 4 |
| Lena Fischer (KES-1006) | finance, Dublin, hybrid | 6 |
| Dana Whitfield (KES-1004) | IT, reviewer | 3b, and the queue for 4 |

- The seed keeps all 20 employees. The engine, the API, the MCP server and the tests use
  them, and `session.employees()` is still the directory for lookups.
- The picker is the only thing that narrows. The API still serves any seeded employee.
- Reference 5 runs as Priya in `scripts/demo_check.py` (`EMPLOYEE_FOR`) and in its UI
  test. The expected card, a clarification with no clauses, doesn't depend on the
  employee. The golden case is not edited.
- Nobody in the picker is an executive or inactive. Two UI tests changed:
  - The executive-policy UI test now checks Dana only. The API test still checks
    Samuel.
  - "A leaver cannot open the Review queue" became "the picker never offers a leaver".
    The page-level reviewer check is still tested with a leaver.

### Policy documents

This part is added by the policy-corpus PR.

## Alternatives considered

- **Keep Raj and drop Lena:** reference 6 would then move instead. Lena adds a second
  Dublin employee and finance; Raj adds a fully remote employee. The owner chose Lena.
- **Add the CEO to show the restricted policy:** Dana, as IT staff, already sees it.
- **Edit golden case G-0186 to Priya:** the golden set is frozen (ADR 0035). Overriding
  who the demo signs in as keeps it unchanged.
- **A configurable persona list:** nothing needs another list, so a constant is enough.

## Consequences

- The demo is run with five sign-ins. `docs/runbooks/demo.md` row 5 is Priya.
- A demo reference whose golden employee isn't a persona needs an `EMPLOYEE_FOR` entry
  and a matching UI test.
- Revisit if the client wants to see an executive's or a contractor's view in the UI.

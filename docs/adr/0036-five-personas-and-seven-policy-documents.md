# 0036. Offer five demo personas in the picker, and split the policy into seven documents

- **Status:** Accepted;
  amended by [0038](0038-lean-production-ready-core.md)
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

The corpus is now seven documents. There were two, plus a planted superseded copy.

| File | Document | Sections |
|---|---|---|
| `equipment_standard.md` | KES-IT-EQ-001 v3.2, the core | EQ-1.1–1.4, EQ-2.1–2.2, EQ-6.1, EQ-11.1–11.3 |
| `role_bundles.md` | KES-IT-EQ-003 | EQ-3.1–3.8, EQ-5.1–5.2, EQ-7.1 |
| `refresh_and_replacement.md` | KES-IT-LC-001 | EQ-4.1–4.3, EQ-5.3, LC-1.1–1.4 |
| `remote_and_travel.md` | KES-IT-WP-001 | EQ-8.1–8.2, WP-1.1–1.4 |
| `accessibility_and_ergonomics.md` | KES-IT-AC-001 | EQ-9.1, AC-1.1–1.4 |
| `joiners_movers_leavers.md` | KES-IT-PE-001 | PE-1.1–1.4, EQ-10.1 |
| `executive_equipment.md` | KES-IT-EQ-002 v1.3, restricted | EX-1.1–1.4 |

What stays the same:

- **Every existing section ID, and its title.** Sections moved between files; none was
  renumbered. The engine's clause map, the golden fixtures and the cards cite the same
  IDs. Sections the tests quote, such as "Laptops are refreshed every 48 months" and
  "The exception threshold is $2,500.", keep that wording.
- **Every entitlement.** No number changed. `entitlements.yaml` only moves to version 3.2
  and effective date 2026-11-01, to match the restructured core document.

What's new:

- **Twenty new sections, written as process.** They cover:
  - roles and definitions
  - how to write a justification
  - diagnostic tickets, loaners, returns and accidental damage
  - moving home, office collections, travel and lost devices
  - private adjustments and a comfortable setup
  - joiners, role changes, leavers and extended leave
  - delegated executive requests and the travel kit
- **No new automatic outcome.** A new section either describes a person's process or
  leads to an existing rule. For example, a lost laptop leaves no laptop on record, so
  its replacement is reviewed under EQ-4.3.
- **The planted copy is deleted** (`equipment_standard_2023.md`). The brief only said to
  "consider" one, and the owner wants nothing irrelevant in the repository. The
  quarantine gate stays in `retrieval/corpus.py`, and its tests build a stale copy in a
  temporary folder.
- **A guard replaces the drift check ADR 0035 removed.** `tests/retrieval/test_policy_corpus.py`
  checks these against `entitlements.yaml`:
  - the catalogue table
  - each bundle table, its `Roles:` line and its document's visibility
  - the threshold sentence and the tier rows
  - the consumable limit
  - each refresh cycle
  - every cited clause existing

  It also checks the size limits below.
- **Size limits.**
  - Each section fits one 180-word chunk. EQ-2.1, the catalogue table, is the only
    exception.
  - The corpus stays under 6,000 words, because ReAct puts the whole visible corpus in
    its cached prompt (ADR 0004). It is 4,721 words now, against 2,470 before, across 57
    chunks (31 before).

Measured with the real local models (free):

- Every persona question in the demo runbook retrieves its section in the top five.
- The original off-topic calibration set stays below `min_score` -10. Three early drafts
  failed it, and the wording was fixed rather than the threshold:
  - "reset" matched "How do I reset my VPN password?"
  - "meeting rooms" matched "How do I book a meeting room?"
  - an Austin office section matched "What's the weather in Austin?". The New York and
    Austin desk sections were merged into one general WP-1.2.
- A section named after a city clears -10 on that city's name. "Weather in Dublin"
  scores -7.26 on EQ-8.2, which is unchanged from v3.1. The threshold doesn't screen
  this out. It's unchanged here, and it's only a cost check before the model, which
  still has to quote a passage.

## Alternatives considered

- **Keep Raj and drop Lena:** reference 6 would then move instead. Lena adds a second
  Dublin employee and finance; Raj adds a fully remote employee. The owner chose Lena.
- **Add the CEO to show the restricted policy:** Dana, as IT staff, already sees it.
- **Edit golden case G-0186 to Priya:** the golden set is frozen (ADR 0035). Overriding
  who the demo signs in as keeps it unchanged.
- **A configurable persona list:** nothing needs another list, so a constant is enough.
- **Renumber sections into fewer, longer ones:** this breaks the clause map, the golden
  fixtures and about 300 test lines (ADR 0008: section IDs are API).
- **Keep the planted copy:** it only shows the gate working, and the owner wants nothing
  irrelevant in the repository. A copy built in the test does the same job.
- **Raise `min_score` to screen out the city-name matches:** the Dublin case would still
  pass at -8, and on-topic margins shrink. The threshold is a calibrated decision
  (ADR 0010), so the wording was fixed instead.

## Consequences

- **The golden manifest is out of date.** `eval/golden/manifest.json` still records
  corpus fingerprint 749a747c5d60 and entitlements 3.1, the inputs the frozen set was
  built from. Nothing reads it. The golden cases cite only section IDs, and those are
  unchanged.
- **Live behaviour on the new text is unverified** until `scripts/demo_check.py
  --confirm-paid` runs again. Reference 4's ReAct prompt grows by about 3k cached
  tokens.
- **A policy change still touches two places.** The Markdown and `entitlements.yaml`
  change together, and the guard test fails if they disagree.
- The demo is run with five sign-ins. `docs/runbooks/demo.md` row 5 is Priya.
- A demo reference whose golden employee isn't a persona needs an `EMPLOYEE_FOR` entry
  and a matching UI test.
- Revisit if the client wants to see an executive's or a contractor's view in the UI.

# 0008. Structured entitlements are the source of truth; a drift test keeps the Markdown in step

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M1

## Context

The brief (section 4.2) asks for policy in two forms:

- **structured entitlement records**, which the deterministic engine checks
- **the readable Equipment Standard** in Markdown, with stable section IDs, used for
  grounding and citations

It asks us to decide which form is the source of truth and how the two stay in sync, and
it requires a test that fails if they drift. Week 6's corpus format has doc-level
`Audience`/`Region` headers and undotted section codes (`RW-7`).

## Decision

- **`policy/entitlements.yaml` is the source of truth for every fact the engine checks:**
  - the catalogue: ID, name, category, unit cost, tracked or not
  - role bundles: allowed items, maximum per category, consumables
  - laptop refresh months per bundle
  - the $2,500 exception threshold and the cost tiers
  - the per-request consumable limit
  - the clause ID the engine cites for each rule
  - the visibility classes
- **The Markdown is the source of truth for wording.** Employees read it, retrieval indexes
  it, and citations link to it.
- **Sync is checked, not generated.**
  - `kestrel.data.policy_sync.find_drift()` compares the two forms: the version and
    effective date; every cited clause existing in a current document; the catalogue
    table; each bundle's table, `Roles` line and visibility; the refresh months; the
    threshold; and the consumable limit.
  - `tests/unit/test_policy_drift.py` asserts there is no drift. Its negative tests prove
    a changed monitor limit, price, refresh cycle, threshold, version, missing clause or
    misplaced restricted bundle is caught.
  - The re-index command (M2) refuses to index while there is drift.
- **The policy owner changes both files together, in one PR.** CI fails if they don't.
- **Corpus format, adapted from Week 6:**
  - Dotted section IDs (`EQ-4.1`), one clause per `##` heading.
  - `Visibility: all | executive` at document level replaces `Audience`/`Region`, and is
    validated.
  - Optional `Roles:` and `Locations:` lines at the top of a section narrow who it applies
    to. They feed the `policy_for_role` profile in M2.
- **Restricted visibility:** the executive bundle and its 36-month refresh live in
  `executive_equipment.md` (`Visibility: executive`). The visibility class comes from the
  employee record (executive bundle → `executive`; IT department → `it_staff`; everyone
  else → `standard`), never from the UI or the model.
- **Planted data-quality issue:** `equipment_standard_2023.md` claims the same document ID
  with version 2.0. It states a 36-month refresh, one engineering monitor and a $2,000
  threshold. `quarantine_superseded()` leaves it out by name. The drift test also shows it
  would fail the sync check.

## Alternatives considered

- **Generate the Markdown from the YAML:** the two can never drift. But the readable policy
  would become templated text that the policy owner can't edit directly, and the
  explanations around the numbers would have to live in the YAML.
- **Parse the numbers from the Markdown, with no YAML:** one file, but a wording edit could
  silently change what the engine approves, and tables in prose are fragile to parse as
  the primary source.
- **The Markdown as the source of truth, with the YAML checked against it:** this has the
  same drift test, but the engine would depend on parsing prose. We keep the parse in the
  test only.

## Consequences

- Two files change for any policy change; the drift test makes forgetting one a CI failure.
- The drift check covers the facts above. Prose that restates a number elsewhere (for
  example the example in EQ-5.1) isn't checked. Keep numbers in tables and in the clauses
  the check reads.
- Section IDs are now API: citations, golden labels and the engine all use them. Renaming
  one is a breaking change that needs a golden-set update.
- ADR 0036 splits the Markdown into seven documents, keeping every section ID, and
  deletes the planted 2023 copy. ADR 0035 removed `find_drift()`;
  `tests/retrieval/test_policy_corpus.py` now checks the facts above.

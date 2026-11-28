# 0017. Record every decision in an append-only, hash-chained ledger in SQLite

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M4

## Context

- The brief's third problem is auditability: 18% of past approvals didn't match policy,
  and nobody could show why a decision was made. Every decision must trace to a clause
  and to a trace.
- Spans in Phoenix are the "how" (every step of a run). They can be deleted, and Phoenix
  keeps them only as long as its database. The "what was decided, by whom, under which
  clause" record needs to be durable, append-only and checkable without Phoenix.
- The request record holds only the latest decision. Reviewer sign-offs and overrides
  change it, and the history has to survive that.

## Decision

- **One table, `decision_ledger`,** in the records database (`.data/kestrel.db`), or in
  memory when records are in memory. It holds one row per event:
  - `decision`: the gate's result
  - `signoff` and `override`: a reviewer's action
  - `handoff`: a guarded hand-off
- **Every row records:**
  - the request number and trace ID
  - when, and the actor (`kestrel-agent` or the reviewer's employee ID)
  - the pipeline and strategy
  - the proposed and final outcomes, and the status
  - the clauses, the reasons and the gate rules that fired
  - the override reason
  - every prompt's `template_id@version`, and the run's model cost
- **The hash chain** (`domain/ledger.py`, pure): `row_hash = SHA-256(seq, prev_hash,
  canonical JSON of the fields)`. The first row's `prev_hash` is 64 zeros.
  - Changing a field breaks that row's hash.
  - Recomputing the hash breaks the next row's link.
  - Removing or reordering rows breaks the sequence and the links.
- **Append is atomic:**
  - Each append opens its own connection and takes the write lock (`BEGIN IMMEDIATE`)
    before reading the last row, so concurrent workers can't fork the chain.
  - Triggers make SQLite refuse `UPDATE` and `DELETE`.
- **`scripts/verify_ledger.py`** checks the chain:
  - exit 0 when it is intact
  - exit 1 with each problem's row and kind
  - exit 2 when there is no database
- **Port and adapters:** `DecisionLedger` has `append`, `entries` and `for_request`. Both
  adapters (memory, SQLite) pass `tests/contract/test_decision_ledger.py` unchanged.

## Verified (2026-11-27)

- The hash covers every field: changing any one of the 16 is reported at that row.
- A removed row, reordered rows, a non-genesis first row and a re-hashed forgery are all
  reported. The forgery shows up at the next row's link.
- 4 threads × 5 appends on either adapter give sequence 1 to 20 and a valid chain.
- SQLite refuses `UPDATE` and `DELETE` ("decision_ledger is append-only").
- With the trigger dropped and a row edited, `verify_ledger.py` exits 1 and names
  `seq 2: hash_mismatch`.
- The ledger survives a container restart (SQLite).

## Alternatives considered

- **Spans only (Phoenix as the audit log).** Spans can be deleted, Phoenix's retention is
  its own, and they aren't tamper-evident. They remain the detailed "how", linked by
  trace ID.
- **Signed rows (HMAC with a key).** This would stop someone with file access from
  re-hashing the whole chain. But it needs key management, and in this local setup the
  key would sit next to the database. Anchoring the head hash elsewhere (printed by
  `verify_ledger.py`) is the cheaper step if that becomes a requirement.
- **A separate database file.** No benefit locally. One file keeps backup and reset
  simple, and the ledger has its own table, triggers and connection.

## Consequences

- The graph (M4 slice 4) appends a `decision` row after the gate and before write-back.
  Reviewer actions append `signoff` or `override` rows.
- **The ledger is not a source of truth for request status;** the ticketing record is.
  A mismatch between them is a bug the tests should catch.
- **Unverified:** behaviour under many processes at once on a network filesystem (not a
  local-only concern). SQLite's locking on local disk is what the tests exercise.
- **Revisit** if the brief's audit needs grow to non-repudiation. That would mean signed
  rows, or anchoring the head hash outside the machine.

## Follow-up (2026-11-27, M4): who appends, and what a review row holds

- The decision graph (ADR 0019) appends every row. Each request gets at most one
  `decision` or `handoff` row and one `signoff` or `override` row.
- **Review rows:**
  - `signoff` when the reviewer kept the outcome; `override` when they changed it
    (overturning a denial, or deciding an escalation)
  - `actor` is the reviewer's employee ID, `pipeline` is `review` and `strategy` is
    their action
  - `override_reason` holds the reviewer's stated reason, which every reviewer action
    requires (brief, reviewer cards)

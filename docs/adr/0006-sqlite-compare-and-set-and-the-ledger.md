# 0006. SQLite with compare-and-set writes, a hash-chained ledger and two clocks

- Status: accepted
- Date: 2026-11-28

## Context

Two processes write the same database: the MCP server records flags, and the app records
runs and reviews. Two reviewers can open the same case, and an employee can press Submit
twice. Every decision and sign-off must be traceable later, and a quiet edit to a past
decision must be detectable.

## Decision

- **SQLite** at `.data/kestrel.db` (`/data` in containers), seeded from `data/seed/` on
  first start (`factory.prepare_database`). Schema changes bump `SCHEMA_VERSION` (now 3);
  older rows still load.
- **One writer for runs.** A decision run writes only through `RunStore` (`ports/runs.py`,
  `adapters/sqlite/runs.py`). Each write is one `BEGIN IMMEDIATE` transaction:
  - `start` creates a request once per idempotency key
  - `flag` escalates a running request; repeating it changes nothing
  - `finalise` writes the decision, steps, notes and ledger row together, once
  - `review` writes only if the status is still the one the reviewer saw, so a stale
    review is a conflict, not an overwrite
- **The ledger** (`domain/ledger.py`). Every decision and reviewer action is appended,
  never updated or deleted. Each row's hash covers its sequence number, the previous
  row's hash and its fields. `scripts/verify_ledger.py` checks the chain.
- **Two clocks.** Policy dates (asset age, refresh due) use the policy clock. The demo pins
  it with `KESTREL_AS_OF=2026-11-27` (`config/demo.env`, `compose.yaml`) to match the seed
  data; it is unset otherwise. Run times, deadlines and usage limits always use the real
  clock, or a pinned clock would never let a run go stale or a limit reset.
- **Unfinished runs.** A run past its deadline is escalated before the review queue loads,
  so a crash mid-run leaves a case for a person rather than a request stuck "in progress".

## Consequences

- SQLite needs no server, and WAL mode lets the two processes share it on one host. More
  than one host would need a database server.
- The chain detects edits but doesn't prevent them: someone who rewrites every later row
  isn't caught. Anchoring the latest hash outside the database would close that.
- `make reset` (and `docker compose down --volumes`) deletes local data. The ledger goes
  with it.

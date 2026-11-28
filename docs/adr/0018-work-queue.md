# 0018. Run decisions from a SQLite work queue with leases, retries and a safety net

- **Status:** Superseded by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M4

## Context

- A submitted request is decided in the background. The employee sees "Request received"
  at once, and the decision arrives when the run finishes (brief section 4.1.1).
- **Runs can fail part-way:**
  - the MCP server or Foundry is unavailable
  - a worker process dies
  - a bug
- **Constraints:**
  - No request may be lost, and none may be decided twice.
  - A burst of requests must not start unbounded concurrent model calls.
- **Local only:** no Redis or message broker. The records are already in SQLite.

## Decision

- **A `work_queue` table** in the records database. The `WorkQueue` port has memory and
  SQLite adapters, and both pass `tests/contract/test_work_queue.py`.
  - **Idempotent enqueue by key:** a request's run is `decide:<request number>`, so a
    retried submit or the safety net never starts a second run.
  - **Leases:** a worker leases a job for `lease_s` (300 s) and can renew it. If the
    worker dies, the lease lapses and another worker takes the job over as a new attempt.
    A lease that lapses on the last attempt fails the job ("lease expired").
  - **A concurrency limit:** no new lease while `concurrency` (2) are live, across every
    worker sharing the file.
  - **Retries with exponential backoff:** `base_delay_s` 2, doubling, capped at 300 s, up
    to `max_attempts` 5.
  - **SQLite:** each operation opens its own connection, and leasing reads and writes
    inside one `BEGIN IMMEDIATE`. The lease rules live in `domain/queue.py`, shared by
    both adapters.
- **The worker** (`worker/worker.py`): `run_once` leases a job and runs the handler for
  its kind inside a `worker.job` span correlated to the request number. It then completes
  the job, or fails it.
  - **Retried:** tool `unavailable` or `internal`, model unavailable, and unexpected
    exceptions (bounded by the attempt limit).
  - **Failed at once:** `not_found`, `forbidden`, `invalid_argument`, `conflict`, a model
    refusal or truncation, and `PermanentError`.
  - Nothing a handler raises escapes `run_once`.
- **The safety net** (`worker/safety_net.py`, `scripts/safety_net.py`) checks undecided
  equipment requests older than `safety_net_after_s` (120 s):
  - It enqueues a run for any request without one.
  - It lists, and never re-runs, requests whose run failed for good or finished without
    deciding ("stalled"). The script exits 1 when there are any, so a person looks.
- **Settings** live in `config/app.yaml` (`queue:`) and are validated on load.

## Verified (2026-11-27)

- The contract suite passes on both adapters (`FixedClock`), covering:
  - idempotent enqueue and oldest-first leasing
  - the limit (2 live leases block a third, and a completion frees one)
  - lease takeover with `LeaseLostError` for the old owner, and heartbeats
  - backoff (not leasable at 9 s, leasable at 10 s) and attempts running out
  - permanent failures, and a lapse on the last attempt
  - 4 threads leasing 20 jobs: each job leased exactly once
- **Worker:** the span attributes, a retry after a transient tool error, an immediate
  failure on `not_found`, an unknown kind, the error classification table, and the limit
  passed through to the queue.
- **Safety net:** missing runs enqueued, fresh requests left alone, a second sweep
  changes nothing, failed and stalled requests reported, diagnostic tickets ignored. The
  script enqueues against a real SQLite file and exits 1 on a failed run.

## Alternatives considered

- **A broker (Redis or RabbitMQ) and Celery or RQ.** Another local service, and
  delivery guarantees we'd still have to make idempotent. SQLite already holds the
  records, and the scale here is tens of requests.
- **FastAPI background tasks.** These are lost if the process stops, and they have no
  retries, leases or limit.
- **LangGraph's own durability alone.** The checkpointer resumes a run, but something
  still has to notice and restart a run that never started or whose process died. The
  queue does that. The checkpointer (slice 4) resumes inside the run.

## Consequences

- **A decision handler must be idempotent.** Every write already uses an idempotency key
  or is a no-op when repeated (`mark_checking_policy`, `record_decision`). The ledger
  append is the exception: slice 4 appends only after `record_decision` succeeds, and a
  repeated decision for the same request must not append twice.
- **Heartbeats are available but not yet used.** A run must finish within `lease_s`, or
  renew. M4's pipelines finish in seconds, but M5's ReAct loops may need renewals.
- **Unverified:** throughput beyond these tests, and behaviour on a network filesystem.
  Neither matters for the local demo.

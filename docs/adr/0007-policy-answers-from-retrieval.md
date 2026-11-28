# 0007. Policy answers from local retrieval, checked against the evidence

- Status: accepted
- Date: 2026-11-28

## Context

Employees ask policy questions ("what can a remote engineer get?"). A wrong answer is
worse than "I don't know", and an employee must never see a section their role may not
read. The answer must cite the sections it relies on.

## Decision

The Ask policy page answers through `GroundedAnswerer` (`retrieval/answering.py`).

1. **Retrieve** with `PolicyRetriever.retrieve(employee_id, ...)`. It takes an employee ID,
   never a scope: the access filter comes from the HR record and runs before scoring.
   Retrieval is hybrid (vectors from `sentence-transformers/all-MiniLM-L6-v2` plus keyword
   search, fused with RRF), then reranked by `cross-encoder/ms-marco-MiniLM-L-6-v2`.
   Settings live in `config/retrieval_profiles.yaml`. Below `min_score`, the code refuses
   without a model call.
2. **Ask once** with `grounded_answer.v3`. Structured output gives, for each statement, a
   passage number and an exact quote.
3. **Answer only when every quote is in the passage it names.** Otherwise the employee
   gets the fixed not-found sentence. A model error gets it too.

Chroma runs **in process only** (`PersistentClient`; `EphemeralClient` in tests).

### Accepted advisories: chromadb 1.5.9

The dependency scan reports four chromadb 1.5.9 advisories with no fixed release:

| ID | Alias | What it affects |
|---|---|---|
| PYSEC-2026-311 | CVE-2026-45829 | Pre-auth code injection through the server's collections endpoint (`trust_remote_code`) |
| PYSEC-2026-3813 | CVE-2026-45830 | Server: missing tenant authorization checks |
| PYSEC-2026-3814 | CVE-2026-45833 | Server: code injection through the collection update endpoint |
| PYSEC-2026-3815 | CVE-2026-45831 | Server: `SimpleRBACAuthorizationProvider` ignores the tenant, database and collection |

All four need Chroma's HTTP server, which this project never starts or calls. CI ignores
exactly these four IDs, and any other advisory fails the scan.
`tests/unit/test_chroma_in_process_only.py` fails if:

- any source, script, Makefile or workflow uses Chroma's HTTP client or server
- CI's ignore list and this table disagree
- chromadb is upgraded from 1.5.9. Re-run the audit then, and drop the ignores.

## Consequences

- torch and the two local models are dependencies. The first run downloads them, and
  `uv run pytest -m integration` exercises them locally (not in CI).
- `KESTREL_RETRIEVAL_MODELS=fake` runs the whole flow offline.
- Evidence-checked answers sometimes say "not found" when a looser answer would have
  helped. We accept that over an unsupported answer.

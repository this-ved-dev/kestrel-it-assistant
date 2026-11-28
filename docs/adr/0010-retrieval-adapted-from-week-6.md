# 0010. Adapt Week 6 retrieval: enforced access filter, incremental index, profiles

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M2

## Context

Brief section 4.2 asks us to reuse Week 6's retrieval and change five things:

- incremental indexing by chunk hash
- retrieval profiles in configuration
- access filtering enforced from the employee record, before scoring
- a no-answer rule
- citations by section ID

Week 6's code was copied and adapted, never imported. Verified this session:

- Week 6's measured defaults were hybrid search, RRF (k=60), a cross-encoder rerank, 5
  passages from 20 candidates, and section-first chunks of 180 words with a 40-word
  overlap and a context line. Its retrieval and chunking experiments chose these.
- Week 6's `Scope` was chosen by the asker. Its README says it was not access control.
- On this corpus, the real `cross-encoder/ms-marco-MiniLM-L-6-v2` scores (raw logits,
  top passage, `policy_all`) are:

  | Questions | Top score range |
  |---|---|
  | 11 clearly off-topic (leave, meeting rooms, weather, revenue, VPN, per diem, …) | −11.40 to −10.54 |
  | "How much PTO do I get?" | −8.05 |
  | 17 equipment questions answered by a section | −9.25 to +9.05 |
  | "Can I get a standing desk for my back problem?" | −11.32 (EQ-9.1 not retrieved) |

- With the real models, "What does EQ-4.2 say?" ranked EQ-4.2 second: the cross-encoder
  overrode the keyword match on the exact ID.
- "What is in my bundle?" from a sales employee (`policy_for_role`) did not retrieve EQ-3.4,
  because "my" names no bundle.

## Decision

| Week 6 | Here | Why |
|---|---|---|
| `Scope` picked by the asker; metadata filter on audience and region | `ChunkFilter`, built by `access_filter()` from the HR record and the entitlement data. Visibility class always applies; role (bundle) and location apply when the profile asks. The retriever takes an **employee ID**, never a scope. An unknown employee gets nothing. | Brief 4.2: enforced, not self-declared |
| Filter applied inside each stage | Same, and the contract suites prove it runs **before** the top-k cut: Chroma `where`, and the keyword index skips filtered chunks before scoring | A filter after the cut returns fewer than k allowed chunks, and scoring hidden text is the leak we're preventing |
| Rebuild the index at startup | `sync_index()` compares each chunk's content hash (text, lineage, visibility, roles, locations) with the hash stored next to it in the vector store. It embeds only new or changed chunks, in one batch, and deletes chunks whose section or document is gone. Superseded versions are quarantined first. | Brief 4.2. The store is the only record of what was indexed, so there's no separate manifest that could drift from it. The plan had a SQLite manifest; this is simpler. |
| `add`, `query`, `count` | `upsert`, `delete`, `hashes`, `query(where=…)`, `count(where=None)` | Incremental indexing, and the brief's "filtered count" span field |
| Chroma `EphemeralClient` or a rebuild | `PersistentClient` under `.data/chroma`. Roles and locations are stored as a joined string plus one boolean flag per value, because Chroma metadata can't hold lists or test "contains". | Restarts reuse the index; the integration test proves that nothing is re-embedded |
| Settings from env vars | `config/retrieval_profiles.yaml`: `policy_all`, `policy_for_role` (own bundle and office), `catalog` (catalogue groups EQ-2/EQ-3/EX-1 plus own bundle and office). Each has mode, rerank, top_n, candidate_k, max_chunks_per_doc and min_score, validated at load. | Brief 4.2. Making `catalog` role-filtered is our choice: it means "what can I order", so another role's bundle shouldn't appear (Aisha's case). |
| No threshold | **No-answer rule:** a result is unsupported when there are no passages or the top rerank score is below `min_score`. `min_score` is defined only on rerank scores, so a profile can't set it without rerank. Then `read_answer()` treats the fixed not-found sentence, **and any answer with no valid citation**, as no answer. | Brief 4.2: "never guess" |
| Keyword code boost only | Sections the question names by ID are moved to the front after reranking. Only candidates that passed the filter can move, so naming a restricted section reveals nothing (tested). Keyword terms may contain dots, so `EQ-4.1` can't partly match `EQ-4.10`. | The cross-encoder can't read IDs (measured above) |
| `[n]` citations to passages | Same parser. A `Citation` carries the section ID and lineage for the Policy page link. | Brief 4.2 |
| Prompt in code, hash as version | `prompts/grounded_answer.v1.md`, built with the ADR 0004 layout; the question sits in the `<employee_message>` block after the passages | Versioned templates; untrusted text delimited |
| JSONL `QueryTrace` | OpenInference spans `retrieve` (RETRIEVER), with children `retrieve.vector`, `retrieve.keyword`, `fuse` and `rerank` (RERANKER). The root carries profile, mode, rerank, top_n, candidate_k, access class, filtered count, corpus fingerprint, supported/reason, and per passage: ID, score, lineage, vector/keyword/pre-rerank ranks and rerank score. Inside `sensitive_content()`, no query or passage text is recorded. | Brief sections 4.2 and 7; redaction at source |
| `fixed` chunking, and the no-context-line option | Dropped | Week 6's chunking experiment rejected both |

**`min_score` = −10.0 for every profile.** It rejects all 11 clearly off-topic questions,
and keeps every equipment question whose answer is in the corpus. No threshold separates
the two sets fully: "How much PTO do I get?" (−8.05) scores above three real equipment
questions (−9.25, −8.75, −8.53). So −10.0 is a first gate, not the only one. Borderline
questions reach the model, and the not-found sentence and the citation check catch
them. We chose to refuse no equipment question rather than reject every borderline off-topic one,
because an employee who is told "not found" for a covered question has been failed.

### Accepted advisories: chromadb 1.5.9

CI's dependency scan found four advisories in chromadb 1.5.9, the latest release, with no
fixed version (checked on PyPI and OSV, 2026-11-27):

| ID | Alias | What it affects |
|---|---|---|
| PYSEC-2026-311 | CVE-2026-45829 | Pre-auth code injection through the server's collections endpoint (`trust_remote_code`) |
| PYSEC-2026-3813 | CVE-2026-45830 | Server: missing tenant authorization checks |
| PYSEC-2026-3814 | CVE-2026-45833 | Server: code injection through the collection update endpoint |
| PYSEC-2026-3815 | CVE-2026-45831 | Server: `SimpleRBACAuthorizationProvider` ignores the tenant, database and collection |

All four need Chroma's HTTP server. We use only the in-process client (`PersistentClient`,
or `EphemeralClient` in tests). There's no listener, no tenants, no auth provider, and
embeddings always come from our own embedder, never a model repository. The brief
requires Chroma (section 3). With the owner's approval, CI ignores exactly these four
IDs; any other advisory still fails the scan.
`tests/unit/test_chroma_in_process_only.py` keeps this honest:

- It fails if any source, script, Makefile or workflow uses Chroma's HTTP client or
  server.
- It fails if CI's ignore list and this table disagree.
- It fails when chromadb is upgraded from 1.5.9. At that point, re-run the audit and
  remove the ignores.

## Alternatives considered

- **Threshold 0.0:** rejects 7 of 17 real equipment questions (tablet, dock, keyboards,
  headset, chair, workstation, broken laptop).
- **A hash manifest in SQLite (the plan):** a second record of the index, which can
  disagree with the store after a crash between the two writes.
- **Post-filtering results:** fewer than k allowed results, and restricted text gets
  scored. Rejected by the brief.
- **Leaving `catalog` unfiltered by role:** shows other roles' bundles as things the
  employee can order.

## Consequences

- Every retrieval is tied to a known employee. M4's pipelines pass the conversation's
  bound employee ID; the model never chooses it.
- The −10.0 threshold is measured on 30 questions, not on the golden set. M7 re-checks it
  against the dev set and may set it per profile.
- **Update (ADR 0012):** on the 65-question answerability set, −10.0 refuses one real
  equipment question (A10, a tablet with a pen, −10.61). The threshold stays; answers now
  also pass an evidence check.
- **Open: "my bundle" questions.** Semantic retrieval can't resolve "my". Entitlement
  questions route to the direct-lookup pipeline (no retrieval). For grounded answers, M4
  should add the employee's bundle name to the retrieval query.
- **Open: accessibility questions.** EQ-9.1 wasn't retrieved for a back-problem question.
  These route to the guarded hand-off before any retrieval (brief section 4.4), so it
  doesn't reach an answer. If M7 shows grounded answers need EQ-9.1, revisit chunking for
  that section.
- Chroma's HNSW search is approximate. At this corpus size (31 chunks) the
  filtered queries are exact in practice, which the contract tests check. A much larger
  corpus would need re-checking.
- Changing a model name in the profiles file requires bumping the CI Hugging Face cache key.

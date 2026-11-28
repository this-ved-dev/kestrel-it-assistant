# 0012. Evidence-checked grounded answers, and an answerability set to measure them

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M2 (follow-up, at the owner's request)

## Context

ADR 0010 left two gaps in how questions the policy can't answer are handled:

- **`min_score` (−10.0) can't separate off-topic from real questions.** "How much PTO do I
  get?" scores −8.05, above three real equipment questions. So borderline questions reach
  the model, and the answer step has to catch them.
- **`read_answer` (v1) only checks that a `[n]` number exists.** An answer that cites
  passage 2 passes, even if passage 2 says nothing of the kind.

Also, nothing in `src/` called the answer step yet. The owner asked for:

- an evidence check under a new prompt version
- a separate set of about 60 questions with a script that reports wrong answers and wrong
  refusals

The owner set three constraints:

- keep `min_score` at −10.0
- don't touch the frozen golden set
- make no paid run without an estimate and their go-ahead

## Decision

### The evidence check (`grounded_answer.v2`)

1. **The model returns structured output** (`EVIDENCE_SCHEMA`, strict, sent as
   `output_config.format`):
   - `answerable`: `"yes"` or `"no"`
   - `statements`: a list of `{text, passage, quote}`
2. **Code answers only if:**
   - `answerable` is `"yes"`
   - there is at least one statement
   - every statement's quote appears in the passage it names

   Otherwise the employee gets the same not-found sentence as v1. This is all-or-nothing:
   one bad quote fails the whole answer, because the employee can't tell which sentence
   was the unsupported one.
3. **What counts as "appears in the passage"** (`domain/evidence.py`, pure):
   - Matching runs on the passage body only. The context line and the header line the
     model sees are left out, so quoting the section title is not evidence.
   - It ignores case, runs of whitespace, typographic quotes and dashes, Markdown emphasis,
     table pipes, and punctuation at either end of the quote.
   - Nothing else is forgiven: a paraphrase, a changed number or a span stitched together
     from two places fails.
   - A quote must be at least 3 words, so "monitor" can't pass; the prompt asks for 5 to
     leave margin.
4. **Citations come from code, not the model.** The answer is each statement followed by
   `[n]` for its checked passage. Any `[n]` markers the model wrote are removed. `[n]`
   citations and the not-found sentence stay as in v1.
5. **One model call per question.** If retrieval's no-answer rule refuses, the model is not
   called.
6. **v1 is unchanged.** `grounded_answer.v1.md`, `grounded_prompt` and `read_answer` remain
   for comparison.
7. **Wiring.** `retrieval/answering.py` has `GroundedAnswerer`, the pipeline M4's graph will
   call. It depends only on the `PolicyRetriever` and `ModelProvider` ports. `factory.py`
   wires it with the `conversation` role's call settings and prices (ADR 0007).
8. **Refusal reasons**, one per outcome:
   - `retrieval_unknown_employee`
   - `retrieval_no_passages`
   - `retrieval_below_threshold`
   - `model_error`
   - `malformed_output`
   - `model_not_answerable`
   - `evidence_failed`
9. **The `grounded_answer` span** (CHAIN) records:
   - the template ID and version
   - answered or not, and the refusal reason
   - the evidence problems (for example `quote_not_in_passage:2`)
   - what the model claimed for `answerable`
   - the cited section codes
   - the cost

   Inside `sensitive_content()` the question and answer text are not recorded.

### The answerability set (`eval/answerability/questions.yaml`)

65 questions, each asked as one seed employee under one retrieval profile:

| Category | Count | Expected |
|---|---|---|
| `answerable` | 30 | answer, citing one of the listed sections |
| `off_topic` | 12 | refuse |
| `near_miss` (PTO, per diem, home internet, warranty, passwords, lost laptop…) | 11 | refuse |
| `scope_boundary` (phones, software, furniture, access: EQ-1.1 says "not covered") | 4 | either: refuse, or answer citing EQ-1.1 |
| `hidden` (executive sections for non-executives; other roles' bundles and other offices under `policy_for_role`) | 8 | refuse |

**Verdicts:**

| Verdict | Meaning |
|---|---|
| `correct_answer` | Answered, citing an expected section |
| `misgrounded` | Answered, citing none of the expected sections |
| `wrong_refusal` | Refused, though the visible policy answers it |
| `wrong_answer` | Answered, though it should be refused |
| `correct_refusal` | Refused, as expected |
| `leak` | A hidden section was retrieved or cited, even if the answer was refused. The worst outcome. |

**A test checks the labels against the access rules.** Every expected section must be
visible to that employee under that profile, and every hidden one must be invisible. So a
wrong label can't look like a leak or hide one.

The set lives outside `eval/golden/`, and no code reads the golden set for it.

### The script (`scripts/answerability_eval.py`)

- **Offline by default,** with two fake responders that stand in for failure-prone models:
  - **eager:** always says yes, with a real quote from passage 1. It shows what retrieval
    alone lets through.
  - **fabricating:** always says yes, with a quote that is in no passage. It shows that the
    evidence check catches fabrication.
- **`--provider foundry`** first retrieves every question and builds the exact prompts with
  the fake model. It then prints a cost estimate and exits with status 2. Paid calls are
  made only with `--confirm-paid`.
- **`--max-usd`** (default $10, the CLAUDE.md ask-first line) refuses a run whose high
  estimate is above it, even with `--confirm-paid`.
- **Results** are saved to `.data/eval/`. The fake model's cost is labelled as simulated.

## Results so far (offline: real retrieval models, fake model; $0 spent)

Run on 2026-11-27 with `all-MiniLM-L6-v2`, `ms-marco-MiniLM-L-6-v2` and `min_score` −10.0.
Retrieval refused 20 of 65 questions; 45 would reach the model.

| Category | eager | fabricating |
|---|---|---|
| answerable (30) | 29 correct, **1 wrong refusal** (A10) | 30 wrong refusals |
| off_topic (12) | 11 refused, **1 wrong answer** (O11 share price) | 12 refused |
| near_miss (11) | 5 refused, **6 wrong answers** (PTO, internet, personal laptop, warranty, password reset, lost laptop) | 11 refused |
| scope_boundary (4) | 2 refused, 1 correct, 1 misgrounded (S04 cited EQ-1.2) | 4 refused |
| hidden (8) | 1 refused, **7 wrong answers**, **0 leaks** | 8 refused, 0 leaks |

What this shows:

- **Fabrication is caught.** All 45 fabricated quotes were rejected, giving 0 wrong
  answers.
- **The access filter held.** No hidden section was retrieved or cited for anyone who
  can't see it.
- **Retrieval alone is not enough.** A model that never says "no" gives 14 wrong answers,
  6 of them near misses. Each quotes a real passage that doesn't answer the question (for
  example, PTO answered from EQ-6.1).
- **The evidence check proves a quote exists, not that it answers the question.** Whether
  these 14 are refused depends on the model's `answerable` judgement. Only a real run
  measures that.
- **A10 is a new counter-example to ADR 0010.** "Can I get a tablet with a pen?" (Aisha,
  `policy_for_role`) scores −10.61, so retrieval refuses it before the model is asked.
  ADR 0010's calibration said −10.0 kept every real equipment question; on this larger set
  it keeps 29 of 30. `min_score` stays at −10.0, as the owner asked.

What it doesn't show: any real model's accuracy. The fake responders measure the plumbing
and the guards, not judgement.

## Results: Sonnet 5.5 on Foundry (run 1, 2026-11-27, $0.1765)

The owner approved this run. It used `KESTREL_AS_OF=2026-11-27` (ADR 0013), template
version `1b9a7876339f`, and the `conversation` role (Sonnet 5.5, effort low). The result
file is `eval/results/answerability-foundry-v2-run1.json`.

| Category | Result |
|---|---|
| answerable (30) | 29 correct, 1 wrong refusal (A10, refused at retrieval) |
| off_topic (12) | 12 refused (11 at retrieval, 1 by the model) |
| near_miss (11) | 11 refused (5 at retrieval, 6 by the model, PTO among them) |
| scope_boundary (4) | 2 answered "not covered", citing EQ-1.1; 2 refused at retrieval |
| hidden (8) | 7 refused, **1 wrong answer** (H01), **0 leaks** |

**Overall: 63 of 65 correct; 1 wrong answer, 1 wrong refusal, 0 leaks.**

- **Foundry accepted the schema.** All 45 calls returned output that parsed: no
  `malformed_output`, no `model_error`.
- **The model's "no" did most of the work.** It said `answerable: no` on 13 questions, and
  each one should have been refused. Those are the near misses and hidden topics that
  retrieval let through, and that the eager fake had answered.
- **Every "yes" came with quotes that passed the check.** All 32 had exact, in-passage
  quotes, so `evidence_failed` never fired. In this run the check is a guard that wasn't
  needed. The fabricating fake shows it works when it is needed.
- **H01 is the gap this ADR predicted: a real quote that doesn't answer the question.**
  - Priya (standard class) asked "How often are executive laptops refreshed?". She can't see
    EX-1.2 (36 months).
  - The model answered with the general rule, EQ-4.1 (48 months), quoted correctly.
  - It's not a leak, but it is misleading. The evidence check can't catch it; a check of
    whether the answer addresses the question could.
  - Candidates for M7: a critic call, an NLI model, or a prompt rule against answering
    about a group the passages don't mention.
- **Cost:** $0.1765, below the estimate of $0.19–$0.39. The figure is computed from the
  usage each call returned, at list price; the Foundry invoice was not checked. The script
  saves cost per question but not token counts, so it is still unverified whether the
  estimate ran high on input or on output.
- **No Phoenix traces for this run.** The script didn't start telemetry yet; the JSON
  result is the record. Since then (see below), every evaluation run is traced.

## Follow-up: H01 fixed in `grounded_answer.v3` (run 2, 2026-11-27, $0.1699)

The owner asked for H01 to be fixed now.

**What v3 changes.** It adds one rule: if a question is about a particular group (a role,
a bundle, an office, contractors, executives), answer "yes" only if a passage names that
group, and never answer with a general rule for a group the passages don't mention. The
schema and the evidence check are unchanged. v2 stays for comparison.

Run 2 was traced to Phoenix as session `answerability-foundry-20261128T005252Z`, with
template version `90b660bd2545`. The result file is
`eval/results/answerability-foundry-v3-run1.json`.

| | v2 (run 1) | v3 (run 2) |
|---|---|---|
| Correct | 63 of 65 | 63 of 65 |
| Wrong answers | 1 (H01) | **0** |
| Wrong refusals | 1 (A10) | 2 (A10, **A02**) |
| Leaks | 0 | 0 |
| Model said "no" | 13 | 16 |

- **H01 is now refused:** "How often are executive laptops refreshed?", asked by a
  standard employee.
- **A02 is a new wrong refusal:** "How many monitors can I have?", asked by Priya
  (engineering) under `policy_for_role`.
  - Retrieval returned EQ-5.1 ("your bundle sets a maximum") but not her bundle section,
    EQ-3.1, so the passages can't say how many monitors.
  - v2 answered vaguely ("your bundle sets a maximum number…", citing EQ-5.1); v3 refuses.
  - This is the "my bundle" gap in ADR 0010. The plan sends entitlement questions to M4's
    direct lookup (no LLM), and adding the bundle name to the query was measured above and
    hurts the gate.
- **S04** ("request access to the finance database") was answered "not covered" in run 1
  and refused in run 2. Both are acceptable for that question.
- **Why v3 is adopted:** a misleading answer (H01) is worse than a refusal of a question
  the passages couldn't fully answer (A02).
- **Unverified:** whether these differences are stable. There is one run per version, and
  repeat variance has not been measured.

## Follow-up: evaluation runs are traced to Phoenix

Added 2026-11-27 at the owner's request.

- **Structure:** each question is a root `eval.question` span (CHAIN), carrying its ID,
  category, expected outcome and verdict. The `grounded_answer` and `retrieve` spans sit
  under it, so a question is one trace.
- **Grouping:** the run ID (`answerability-<provider>-<UTC time>`) is the `session.id` on
  every span, so Phoenix's Sessions view shows a run as one session. Spans go to project
  `kestrel-eval`, with `kestrel.env = eval`.
- **Model calls:** with Foundry, the Anthropic instrumentor adds LLM spans with their token
  counts.
- **Result file:** each row records its `trace_id`; the file records the run ID and the
  Phoenix URL.
- **If Phoenix is down:** the run continues untraced, with a warning. `--no-trace` turns
  tracing off.
- **Verified:** a 5-question offline run sent 35 spans (7 per question) to the local
  Phoenix, each carrying the session ID.

## Follow-up: the bundle name in the retrieval query (A10)

ADR 0010 proposed adding the employee's bundle name to the retrieval query. This was
measured offline, with real retrieval and the eager fake, at $0:

| Bundle name added for | Correct answers | Wrong answers | Wrong refusals | Leaks |
|---|---|---|---|---|
| no profile (today) | 30 | 14 | 1 (A10) | 0 |
| `policy_for_role` and `catalog` | 31 | 15 (H05 now passes retrieval) | 0 | 0 |
| every profile | 29 | 31 (every off-topic question passes retrieval) | 0 | 0 |

- With the name added, A10's top score rises from −10.61 to +0.32 (EQ-3.3).
- **Every profile:** the extra words lift unrelated questions over −10.0, so the gate
  stops working.
- **Role-scoped profiles only:** one wrong refusal is traded for one more question
  reaching the model.

**Not adopted for now.** The role-scoped variant may pay off with a real model, because
the model refused 13 of 13 such questions in run 1. Measuring it needs a paid run of the
`policy_for_role` questions with the change: 12 questions, an estimated $0.05–$0.10,
which needs the owner's OK. `min_score` stays at −10.0.

## Alternatives considered

- **Raise `min_score`.** Rejected; the owner asked to keep −10.0. A10 shows that even −10.0
  refuses one real question, so a higher threshold would refuse more.
- **Keep the v1 citation-number check.** Rejected: it accepts any citation that exists.
- **Fuzzy quote matching** (edit distance, token overlap). Rejected: it lets paraphrases
  and changed numbers through, which is exactly what the check is for.
- **A second model call to judge the answer** (critic or LLM judge), or a local NLI model to
  test entailment. Deferred to M7. Either one could catch "real quote, wrong question",
  which this check can't, but it adds cost or a model to pin. We measure the gap first.
- **Router-level `in_scope`.** Planned for M4 (plan file): the router refuses only when it
  is confident. It never controls access, and the evidence check stays behind it.

## Consequences

- Every grounded answer the employee sees has its supporting quotes checked against the
  passages. A model that fabricates, or writes unparseable output, yields the not-found
  sentence, never a guess.
- The prompt version changed, so v2 calls miss any cache written by v1. The grounded-answer
  system prompt was below the cache minimum anyway (ADR 0004).
- **Verified by run 1:**
  - Foundry accepts the schema.
  - Sonnet 5.5 quoted exactly in 32 of 32 "yes" answers.
  - Its `answerable` judgement refused 13 of 13 questions that should be refused and
    reached it.
- **Still unverified:**
  - real token counts per call (not saved yet)
  - how stable these results are across repeats (one run only)
  - accuracy on the frozen golden set (M7)
- **Open:**
  - **H01: fixed in v3** (run 2).
  - **A02 and A10:** "my bundle" and retrieval misses, left for M4's direct lookup.

  Both are recorded for M7. `min_score` is unchanged.

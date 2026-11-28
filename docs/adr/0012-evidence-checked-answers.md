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
- **Unverified until a paid run:**
  - whether Foundry accepts this schema as `output_config.format`
  - how often Sonnet 5.5 quotes exactly enough to pass
  - its `answerable` accuracy on near misses and hidden topics
  - real output tokens

  Estimated cost of the full set: **$0.19–$0.39**, for 45 calls at about 61k input tokens
  in total and 150–600 output tokens per call, at list price with no caching. The estimate
  comes from the script and is rough. Not run yet; it waits for the owner's go-ahead.
- **Open:**
  - A10's retrieval miss (tablet and pen for design/UX)
  - S04 citing EQ-1.2 rather than EQ-1.1 (eager mode)

  Both are recorded here for M7, with no change to `min_score`.

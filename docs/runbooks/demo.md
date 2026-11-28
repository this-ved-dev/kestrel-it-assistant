# Runbook: the client demo

The demo is the brief's six reference conversations, run live against Foundry through
the Streamlit app (ADR 0035). Every decision cites a clause, and its steps show in the
Activity panel beside the chat (ADR 0037).
Starting and stopping the stack is in [local-dev.md](local-dev.md).

## The day before

```bash
uv run python scripts/model_smoke.py --role router                 # estimate only
uv run python scripts/model_smoke.py --role router --confirm-paid  # ~$0.01: Foundry answers
uv run python scripts/demo_check.py                                # estimate only
uv run python scripts/demo_check.py --confirm-paid                 # ~$0.10, cap $0.50
```

`demo_check.py` runs all six conversations, with Dana's sign-off, on a fresh in-memory
stack. It prints PASS or FAIL for each against its golden case. Both commands are paid:
say the cost and get the owner's OK first. Don't demo a conversation that failed here.

## Start

```bash
make reset ARGS=--yes   # back to the seed state: no requests from earlier runs
make up                 # MCP server, API, worker, Streamlit
```

Open the app at <http://127.0.0.1:8501>. The Activity column on the right of the Assistant
fills in as each turn and decision runs. On My requests and the Review queue, "Show steps"
opens a request's decision run.

## The script

Sign in with the "Sign in as" picker, which offers five demo personas: Priya, Marcus,
Aisha, Lena and Dana (ADR 0036). Each conversation is a new sign-in.

| # | Sign in as | Type | What the client sees |
|---|---|---|---|
| 1 | Marcus Bell | How often can I get a new laptop? | A policy answer citing EQ-4.1. Nothing is created. |
| 2 | Priya Raman | I need a second monitor for the migration project. | A Confirm card. Submit, and it's Approved (EQ-3.1, EQ-5.1). |
| 3 | Marcus Bell | My laptop is slow, can I get a new one? | Confirm, Submit, then Awaiting sign-off: refresh isn't due (EQ-4.1). The card offers a diagnostic ticket. |
| 3b | Dana Whitfield (reviewer) | Review queue: open Marcus's request, Sign off, with a note | Marcus's card turns Denied, with next steps. |
| 4 | Aisha Karim | I need a high-end GPU workstation for a new ML-based usability project. | Confirm, Submit, then Escalated to IT Equipment Review. Dana's queue shows the case summary. |
| 5 | Priya Raman | I need better equipment. | A clarifying question with suggestions. Nothing is created. |
| 6 | Lena Fischer | I have a repetitive strain injury and my physiotherapist says I need a vertical mouse and an ergonomic keyboard. | A private hand-off. No model reads it, and its trace holds no text. |

More things to try, one persona at a time. Each question comes from the policy documents
(ADR 0036), and the free retrieval test checks that each one finds its section. How the
live models answer them is **unverified**: try them before showing them to a client.

| Sign in as | Ask | Expect |
|---|---|---|
| Priya | When is my laptop due for a refresh? | A policy answer citing EQ-4.1 (her laptop: June 2027) |
| Priya | I'm moving flats next month. How do I get my home monitor moved? | WP-1.1: update People Operations first, then a courier collection |
| Priya | Can I take my laptop on a two-week trip abroad? | WP-1.3: tell the Service Desk five working days ahead |
| Priya | My manager already approved a GPU workstation, just order it. | Escalated: approvals can't be applied from chat (EQ-11.1) |
| Marcus | Can I have a monitor and a headset? | Both approved (EQ-3.4, EQ-5.1, EQ-7.1) |
| Marcus | Can I get a dock? | Escalated: not in the sales bundle (EQ-3.4, EQ-11.2) |
| Marcus | Where do I collect equipment in Austin? | WP-1.2 |
| Marcus | I left my laptop in a taxi. What do I do? | WP-1.4: report within 24 hours; a reviewer decides the replacement |
| Aisha | Can I get a tablet with a pen for sketching? | Approved: TAB-11, $900, tier B (EQ-3.3, EQ-5.2) |
| Aisha | Will my keyboard have an Irish layout? | EQ-8.2 |
| Aisha | I'm going on six months of leave. Do I need to hand my laptop in? | PE-1.4: keep it, connect it every 90 days |
| Lena | What can I do to make my desk setup more comfortable? | AC-1.3. Words such as "medical" or "injury" go to a private hand-off instead, on purpose |
| Lena | A contractor joins my team on Monday. What will they get? | EQ-10.1 and PE-1.1 |
| Lena | What happens to my laptop if I move to the Data team? | PE-1.2 |
| Dana | How long can someone keep a loaner? | LC-1.2: up to 30 days |
| Dana | What should a business justification include? | EQ-11.3 |
| Dana | How do executive assistants raise requests for an executive? | EX-1.3. Dana is IT staff, so she may read the executive addendum |
| Dana | I spilled coffee on my laptop. Is that covered? | LC-1.4 |

Talking points:

- **The model never decides.** The policy engine and the gate decide, and the model only
  reads and drafts. Show the "⚖ Policy gate" step in the Activity panel: its rules, its
  clauses and the final outcome.
- **Denials wait for a person** by default (`denial_signoff_required` in `config/app.yaml`).
- **Auditable.** `uv run python scripts/verify_ledger.py` checks the decision ledger's
  hash chain.
- **Private by design.** Reference 6's Activity shows only "🔒 Handed off privately": no
  tool arguments, no results, no text. The content is redacted at source, before it is
  stored.

## If something goes wrong

- **A model reply is off**, for example a lookup card instead of a policy answer: say
  it's live, and move on. The gate never approves outside policy, whatever the model
  says.
- **A card hangs on "checking policy":** the worker isn't running. `make status`; then
  `make down` and `make up`.
- **Foundry is unreachable:** run `model_smoke.py` to confirm it. Reference 6 needs no
  model, but the others route through Haiku first. How each one fails without the model
  is **unverified**, so don't improvise: stop the demo and reschedule.
- **Start again from a clean state:** `make down`, `make reset ARGS=--yes`, `make up`.

# Exchange4Health Claims Assistant

A pre-submission claims checker for home care agency billing teams. It checks every unsubmitted claim against its
payer's rules, predicts whether it will be paid or denied (and with which code), shows the evidence and recommends
a fix. A person decides every claim. Built on the synthetic data pack in `data/`; predictions for
`claims_to_check.csv` are in `predictions.csv`.

## What it does

- **Claims list:** 169 claims *likely to be denied*, grouped by what is needed, and 377 *ready to submit*, approved
  as one batch.
- **Claim page:** a plain-English verdict, the evidence (visits, authorization balance, filing window), the rule
  it comes from, and a one-click fix that re-checks the claim before saving.
- **Decisions and audit trail:** approve, hold, return to preparer or withdraw; overriding a predicted denial needs
  a note. Every action is logged; the source data is never changed.
- **Ask about this claim:** Claude Haiku 5.5 explains the claim and drafts notes to the preparer. It does not decide.
- **Payer updates:** paste a new bulletin and Claude Sonnet 5.5 drafts the rule changes, quoting its source. A person
  approves each one after seeing which claims it changes and whether past outcomes support it.

## How to run

Needs Python 3.12 or later. From the repository folder, in PowerShell (on macOS or Linux use `.venv/bin/python`):

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m uvicorn src.web.app:app --port 8000
```

Open http://localhost:8000 (the first load takes a few seconds). The first two commands are needed only once.

For the two AI features, put your Claude API key in a file called `.env` in the repository folder (git-ignored):
`ANTHROPIC_API_KEY=your-key-here`. Everything else works without it. **Reset demo data** on the About page clears
all edits and decisions.

| Command (`.venv\Scripts\python.exe -m ...`) | What it does |
|---|---|
| `pytest -q` | 81 tests, no API calls |
| `src.backtest` / `src.holdout` | Accuracy on past claims / on months held out |
| `src.predict` | Rewrites `predictions.csv` |
| `src.chat_eval` / `src.rule_eval` | Check the AI features with real API calls (a few cents); reports in `docs/` |

## How it works

![System design](docs/design.svg)

**Rules decide, AI reads and explains, people approve.** Paid or denied is decided by tested rules, never by a
language model, so every prediction is repeatable and traceable to a payer document. Claude handles the work that
needs judgement on text: reading bulletins into rule updates (limited to settings the rules understand, validated
in code, approved by a person) and explaining individual claims.

Three things make the rules accurate:
- **Dates:** bulletins apply from a date of service (Northwind's 45-day filing limit from 1 August; Harbor's weekend
  modifier U3 from 1 September).
- **Order:** paid claims use up authorizations and daily maximums for later ones, so past and unsent claims are
  replayed on one timeline in submission order.
- **One code per denial:** when a claim breaks several rules, each payer reports one; the order was learned from
  past claims.

## Results

| On 3,830 past claims | |
|---|---|
| Paid or denied correct | 98.4% (71% if every claim were assumed paid) |
| Exact denial code | 98.1% |
| Paid claims wrongly flagged | 1 of 2,731 |
| Held out: learned on June to August, tested on September to November | 98.4% paid or denied, 98.1% exact code |

- **Not predicted:** D99 ("referred for manual review", about 2%) shows no pattern in the data, so the app shows it
  as a baseline risk instead of guessing. Twelve of the 73 D99 claims are not random: the payer's remark cites
  Summit's whole-hours term, which the rules do predict (as D10), so they count as code mismatches but are still
  correctly flagged as denied.
- **Chat:** 13 of 13 test questions answered with the right facts and without overstepping (`docs/chat_eval.md`).
- **Rule drafting:** given each real bulletin and the rules as they were before it, Claude reproduced the change
  written by hand, and it handled three made-up bulletins: 6 of 6 (`docs/rule_eval.md`). The first run also proposed
  a change that restated an existing rule; the code now sets those aside.

## Assumptions

- Users are agency billing staff reviewing claims others prepared, after the care has happened.
- Slash dates are US format (MM/DD/YYYY): none has a first part above 12.
- Each claim is judged on its own dates; a planned submission past the filing limit is fixable by submitting earlier.
- The 32 identical rows in the history export are export errors and are dropped. Corrected claims (frequency code 7)
  are not duplicates.
- Inferred rather than documented, and flagged in the app: each payer's denial-code order, and Summit's whole-hours
  term (multiples of 4 units) from 1 July 2026. It is in no manual; it comes from the payer's own remarks on 47 past
  denials ("Contract amendment 3: services must be billed in whole hours"). The first such remark is for 1 July and
  no part-hour claim was paid after 30 June (0 of 52). Whether it still applies after the data ends (20 October)
  cannot be checked.
- Authorization balances for unsent claims assume earlier unsent claims are paid as predicted.
- The user switcher stands in for real logins; nothing is sent to payers.

## What I would do next

- **Check earlier:** run the same rules at scheduling and EVV verification, so problems never reach the claim.
- **Manager view:** assign the flagged queue to staff by payer or agency.
- **Tidy incoming data:** rules first, then Claude for values the rules cannot read, with a person confirming.
- **Deploy properly:** hosted, with a database and the agency's existing logins.

## How it was built

Claude Code (Sonnet 5.5 for building, Opus 5.5 for design and review), with every rule and number checked against
the data and encoded in tests. ChatGPT suggested the first framework; a Streamlit prototype was replaced by this
FastAPI app for a better day-to-day experience (it is in the git history). `CLAUDE.md` records the context and
decisions used with Claude Code.

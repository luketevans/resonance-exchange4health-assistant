# Exchange4Health Claims Assistant

A pre-submission claims checker for home care agency billing teams. It checks every unsubmitted claim against the
rules of the payer it is going to, predicts whether the payer will pay or deny it (and with which denial code),
explains why with the evidence, and recommends a fix. A person decides what happens to every claim.

Built for the Resonance case study on the synthetic data pack in `data/`.

## What it does

- **Claims list.** The 546 unsubmitted claims split into *Likely to be denied* (169) and *Ready to submit* (377).
  Clean claims are approved as one batch, so staff only work through the ones that need them. Flagged claims are
  grouped by what is needed: a fix, submitting before the filing deadline, waiting for a verified visit, or
  withdrawing a duplicate. Sortable, filterable, keyboard navigable.
- **Claim page.** A plain-English verdict ("Harbor will likely deny this claim: daily unit maximum exceeded"), the
  evidence behind it (EVV visits, authorization balance, filing window, daily total), the payer rule it comes from,
  and a one-click recommended fix that re-checks the claim live before anything is saved.
- **Decisions and audit trail.** Approve, hold, return to preparer or withdraw. Approving a claim that is expected
  to be denied needs a note. Every edit and decision is logged with who, when and what changed. The source data is
  never modified; edits are stored on top of it.
- **Ask about this claim.** A chat panel using Claude Haiku 5.5, given the claim's findings, the evidence and the
  payer documents. It explains and drafts notes to the preparer; it does not decide.
- **Payer updates.** What each bulletin or contract amendment changes: unsent claims now at risk, claims that pass
  only because of the change, and past impact.
- **About.** How it works, accuracy on past claims, a held-out check, and where each rule comes from.

`predictions.csv` has the prediction for every claim in `claims_to_check.csv` (`claim_id,status,denial_code`).

## How to run

You need Python 3.12 or later (it was built on 3.14). Check with `python --version`.

The commands below are for Windows PowerShell. On macOS or Linux, replace `.venv\Scripts\python.exe` with
`.venv/bin/python`.

### First time only: set up

1. Open PowerShell **in the repository folder** (the one containing this README). In VS Code, *Terminal > New
   Terminal* opens there automatically. Otherwise:

   ```powershell
   cd "path\to\resonance-exchange4health-assistant"
   ```

2. Create a private Python environment for the project, in a folder called `.venv`:

   ```powershell
   python -m venv .venv
   ```

3. Install the packages into it (takes a minute or two):

   ```powershell
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

4. Optional, for the chat panel: create a file called `.env` in the repository folder containing your Claude API
   key. The file is git-ignored, so the key is never committed. Do not put the key in `.env.example`, which is
   committed.

   ```
   ANTHROPIC_API_KEY=your-key-here
   ```

   Everything except the chat works without a key.

### Every time: start the app

```powershell
.venv\Scripts\python.exe -m uvicorn src.web.app:app --port 8000
```

Wait for `Uvicorn running on http://127.0.0.1:8000`, then open http://localhost:8000 in a browser. The first load
takes a few seconds while every claim is checked. Leave the terminal open while you use the app; press **Ctrl+C**
in it to stop the app.

The About page has a **Reset demo data** button that clears all edits, decisions and activity, so you can start
a demo clean.

### If it does not start

| What you see | What to do |
|---|---|
| `error while attempting to bind on address ... only one usage of each socket address` | The app (or something else) is already running on port 8000. Find the terminal running it and press Ctrl+C, or close that terminal. Or start on another port with `--port 8001` and open http://localhost:8001. |
| `No module named uvicorn` / `No module named src` | The command was run from the wrong folder, or step 3 was skipped. Run it from the repository folder and repeat step 3. |
| `.venv\Scripts\python.exe is not recognized` | Step 2 was skipped, or you are not in the repository folder. |
| `python` opens the Microsoft Store or is not found | Install Python from python.org and tick *Add python.exe to PATH*, then open a new terminal. |
| The chat says the assistant is offline | Check `.env` is in the repository folder (next to this README) and contains `ANTHROPIC_API_KEY=...`, then ask again. |

### Other commands

Run these the same way, from the repository folder:

| Command | What it does |
|---|---|
| `.venv\Scripts\python.exe -m pytest -q` | 71 tests: data cleaning, every rule, backtest thresholds, held-out check, web flows. No API calls. |
| `.venv\Scripts\python.exe -m src.backtest` | Scores the rules against all 3,830 past claims. |
| `.venv\Scripts\python.exe -m src.holdout` | Learns the inferred rules on June to August, scores on September to November. |
| `.venv\Scripts\python.exe -m src.predict` | Rewrites `predictions.csv`. |
| `.venv\Scripts\python.exe -m src.chat_eval` | Asks the chat 13 test questions and checks the answers (real API calls, under 1 cent). Report in `docs/chat_eval.md`. |

## How it works

```
data/*.csv, payer manuals ──> data.py      clean formats, join claims to EVV visits and authorizations
                              payers.py    each payer's rules as config, with effective dates and sources
                              rules.py     one check per denial code (D01-D10), each with reason, fix, evidence
                              predict.py   replay all claims in submission order; pick the code the payer reports
                                  │
              ┌───────────────────┼───────────────────────┐
         backtest.py         web/service.py             llm.py
         holdout.py          claims, edits, decisions    Claude Haiku 5.5: explains a claim,
         (accuracy)          (store.py: audit log)       grounded in the findings and documents
                                  │
                             web/app.py + templates (FastAPI, HTMX, Tailwind)
```

**Rules decide, AI explains.** Paid-or-denied is decided by deterministic, tested rules, never by a language model.
That makes each prediction explainable, repeatable and traceable to a line in a payer document. The language model
only explains findings and answers questions, using the rules' output as its context.

Key points in the rules engine:

- **Dates matter.** Bulletins change rules from a date of service: Northwind's filing limit goes from 30 to 45 days
  for services from 1 August; Harbor's weekend personal care needs modifier U3 from 1 September.
- **Order matters.** Paid claims use up authorization units and the daily maximum for the claims after them, so all
  claims, past and unsent, are replayed on one timeline in submission order. Past claims use the payer's real
  outcome; unsent claims use the prediction.
- **One code per denial.** When a claim breaks several rules the payer reports one. The order each payer uses was
  learned from past claims that broke two or more.

## Results

On all 3,830 past claims (with the 32 duplicated export rows removed):

| | |
|---|---|
| Paid or denied correct | 98.4% (assuming every claim is paid would give 71%) |
| Exact denial code correct | 98.1% |
| Paid claims wrongly flagged | 1 of 2,731 |
| Denials caught | 94.4%; 100% for every code except D99 |

**Held-out check.** The two inferred parts (denial order, Summit's start date) were learned again from June to August
claims only and tested on the 1,331 September to November claims: 98.4% paid or denied correct, 98.1% exact code,
99.8% excluding D99. That matches the learning months, and is within one or two claims of using the order learned
from all months (98.2%), so the result is not just fitting the history.

**What it gets wrong.** D99 ("referred for manual review", 73 claims, about 2%) has no pattern in the data across
payer, agency, service, units, filing delay or month, so it is never predicted and the app shows it as a baseline
risk. Twelve of those broke Summit's whole-hours term and are predicted as D10; they are still denied, so the
paid-or-denied call is right.

**Chat.** 13 of 13 test questions answered with the right key fact, without contradicting the verdict or claiming to
act, in 60 to 100 words (`docs/chat_eval.md`, every answer shown in full). The first run had the facts right but three
answers too long; the instructions were tightened and it was re-run.

## Assumptions

- **Users** are agency billing staff reviewing claims that others prepared. Care has already happened when a claim
  is checked, so fixes change what is billed, not the care.
- **Dates**: slash dates are US format (MM/DD/YYYY). 262 have a second part above 12 and none a first part above 12.
- **No "today"**: each claim is judged on its own dates. A planned submission date past the filing limit is treated
  as fixable by submitting earlier, so the fix is "submit by" a deadline.
- **Duplicates**: the 32 identical rows in the history export are export artefacts and are dropped. A real duplicate
  is a different claim for the same patient, service, date and payer. Corrected claims (frequency code 7) are not
  duplicates, as the billing guide says.
- **Inferred, not documented**, and flagged as such in the app: each payer's denial-code order, and Summit's
  whole-hours contract term (amendment 3) starting 1 July 2026. Its date comes from remarks on denied claims: the last
  part-hour claim paid is dated 30 June, the first denied 6 July.
- **Authorization balances** for unsent claims assume the unsent claims before them are paid as predicted.
- **Visits** count only when verified; same-day visits for the same service are added together; a visit belongs to
  the day it started.
- **Team and login**: the user switcher and agency filter stand in for real accounts. There are no passwords.
- **Nothing is submitted.** Approving marks a claim as approved; there is no payer integration.

## What I would do next

- **Move the checks upstream.** The same rules could run at scheduling (warn before booking past an authorization
  or the daily maximum) and at EVV (chase unverified visits the same day), so problems never reach the claim.
- **Manager view.** Assign the flagged queue to staff by payer or agency, and track throughput.
- **Real deployment.** Hosted with a database and the agency's existing logins in place of the local JSON store.
- **Confirm the inferred rules** with the payers, and keep learning the denial order from new outcomes.

## How it was built

- **Claude Code** for most of the work: Sonnet 5.5 for building, Opus 5.5 for design and review passes.
  Every rule and number was checked against the data, and the tests encode those checks.
- **Claude Haiku 5.5** inside the app for the chat.
- **ChatGPT** for the first framework suggestion (Streamlit). A Streamlit prototype was built first and replaced
  with the current FastAPI app, which gave more control over how it looks and feels for daily use; it is in the git
  history.
- `CLAUDE.md` records the project context and decisions used while working with Claude Code.

## Repository layout

```
src/            data.py, payers.py, rules.py, predict.py, backtest.py, holdout.py, actions.py, store.py, llm.py,
                chat_eval.py, web/ (app.py, service.py, templates/, static/)
tests/          pytest suite
data/           synthetic data pack (unchanged)
docs/           chat_eval.md
predictions.csv predictions for claims_to_check.csv
```

# CLAUDE.md

Guidance for Claude Code working in this repo. Keep it short; update it when decisions change.

## Context
Take-home case study for a Resonance AI interview (Exchange4Health: digital back office for US home care).
Brief and guidance are in `reference/`. Time budget is 2-4 hours of effort; judgement and clear reasoning matter more than completeness.
The user presents a live demo, so the app must run on a laptop and be easy to explain.

## Goal
An assistant for agency **billing teams** (separate from the claim authors). Before submission it checks each claim against
the payer's rules, predicts paid/denied plus the denial code, and suggests a fix. Core target: for every row in
`data/claims_to_check.csv`, output `claim_id,status,denial_code` (`predictions.csv`).

## Scope
In: rules-based verdicts, backtest against `data/claims_history.csv`, worklist of all unsubmitted claims, claim detail with evidence + suggested fix.
Later (in this order): Haiku 5.5 chat box, "what did this bulletin change" view, per-agency cash-at-risk summary.
Out: real PHI, auto-resubmission, payer integrations, anything needing data outside `data/`.

## Architecture (planned)
- `src/` Python package (run as `python -m src.x` from repo root; tests in `tests/`). Modules: `data.py` (load/clean/join), `payers.py` (per-payer params + bulletin effective dates), `rules.py` (one check per denial code), `predict.py` (run checks, apply precedence, verdict), `backtest.py` (score vs history), then `llm.py` (Haiku explain/chat) and `web/` (FastAPI UI). Build the core first; no UI/API key needed for it.
- Tune rules on `claims_history.csv` only; `claims_to_check.csv` has no outcomes. Consider holding out part of history to check we are not overfitting.
- **Verdicts are deterministic and rule-based.** The LLM never decides paid/denied; it only explains findings, suggests fixes and answers questions, using rule output as its context.
- Payer parameters (filing limits, unit rules, modifiers, daily max, effective dates) live in config, not scattered in code. Bulletins have effective dates; rules must be date-aware.
- A claim breaking several rules gets ONE reported code; the precedence order per payer must be inferred from history and tested.
- Human in the loop: suggestions only; uncertain claims go to a review queue.

## Data gotchas (synthetic, deliberately messy)
- Mixed date formats (`2026-06-09` vs `07/09/2026`); payer given as `PY01` or a name ("Northwind Health Plan"); normalise first. Slash dates look like MM/DD/YYYY (e.g. `12/29/2026`); verify against the data.
- 1 unit = 15 minutes. `billed_amount` = units x rate per service code.
- History export has 32 exact duplicate rows (dropped in `data.py`). Real duplicates (D05) are different claim_ids with same patient/service/date/payer; frequency code 7 = corrected claim (has `original_claim_id`), not a duplicate.
- Rules are date-aware: Northwind filing 30 days, 45 days for DOS >= 2026-08-01 (bulletin); Summit 60 days; Harbor none. Harbor T1019 needs U2, but U3 on weekends from 2026-09-01. Harbor daily max 32 units across services. Northwind 8-minute rounding; Harbor/Summit whole 15-min units only.
- Auth units draw down in submission order, and history and to-check claims interleave in time and share authorizations: `predict.replay` runs both on one timeline (history = actual outcome, to-check = prediction). This is what makes D02 work. Only `verified` EVV counts; same-day visits are summed; visit belongs to clock-in day.
- D10 = Summit "contract amendment 3": units must be multiples of 4 for DOS >= 2026-07-01 (learned from the payer's `remark` text on 47 past denials, "Contract amendment 3: services must be billed in whole hours"; not in any manual. Earliest remark is DOS 1 Jul; 0 of 52 part-hour claims paid since; last paid 30 Jun. The held-out check re-learns the date from D10 codes alone and gets 6 Jul, because the 1 and 4 Jul claims were coded D99.) 12 of the 73 D99 claims carry that remark (payer used the generic code); the other 61 (~1.6%) are random, with no predictive feature found: never predicted, shown as a baseline risk.
- Precedence (one code per denial) is per payer, inferred from history pairwise evidence; unseen pairs follow the cross-payer pattern.
- No "today": judge each claim on the dates it carries.
- Payers: PY01 Northwind, PY02 Harbor, PY03 Summit. Manuals and bulletins are in `data/payers/`. Denial codes in `data/denial_codes.md`.

## Commands (from repo root, venv active)
- Web app (main UI): `uvicorn src.web.app:app --reload --port 8000` -> http://localhost:8000
- Tests: `python -m pytest -q` (web flows via FastAPI TestClient; no API calls)
- Held-out check: `python -m src.holdout` · Chat check (real API, under 1 cent): `python -m src.chat_eval` -> docs/chat_eval.md
- Backtest: `python -m src.backtest` · Predictions: `python -m src.predict` -> `predictions.csv`

## Web UI (FastAPI + Jinja + HTMX + Tailwind, main UI)
- `src/web/service.py` (no web code): replays after every edit (0.2 s), buckets claims (attention / ready / done), queue, suggestions, evidence. `src/web/app.py`: routes. Templates in `src/web/templates`, htmx + Tailwind browser build vendored in `src/web/static` (works offline except the Public Sans font).
- `src/store.py`: reviewer edits, statuses and audit log in `var/store.json` (git-ignored). Source CSVs never modified; edits applied on top.
- `actions.suggest_fix`: concrete one-click changes (units, modifier, submit-by date, valid auth lookup).
- `src/llm.py`: Haiku 5.5 chat (claim context + all payer docs in a cached system prompt, effort low, answers cached per claim state). Needs ANTHROPIC_API_KEY in `.env`; shows an offline message without it. Chat history is in memory per (user, claim).
- `src/rule_drafts.py`: Claude Sonnet 5.5 (`claude-sonnet-5-5`, structured output via `client.beta.messages.parse`, server-side fallbacks on) reads a pasted bulletin into `payers.RuleUpdate`s limited to `UPDATE_KINDS`; validated in code; no-op proposals set aside. Person approves on the Payer updates page after `service.preview_update` (claims changed + agreement with past outcomes). Approved updates stored in `store.json`, applied via `payers.apply_updates`. Eval: `python -m src.rule_eval` (6/6).
- Team: demo user switcher (TEAM in `src/web/app.py`, cookie, no passwords); every edit/decision is attributed; Activity filters by person. Messages show as a fading toast.
- Design: dark default with light toggle, no emoji, colour = action (fix amber, deadline sky, EVV violet, duplicate rose, ready green). User's preferences: no checkboxes, no side-by-side list+detail, plain professional labels.

## Conventions
- Python, FastAPI + HTMX UI, pandas. A Streamlit prototype was built first and removed (see git history). Model: Haiku 5.5 (`claude-haiku-5-5`) for per-claim/chat calls; Sonnet 5.5 for dev work.
- API key only from the `ANTHROPIC_API_KEY` env var or git-ignored `.env`. Never commit or print it.
- Tests: pytest, including the backtest accuracy per denial code. Report results honestly.
- Don't over-engineer; prefer small readable modules the user can explain.
- Credit is limited ($40, key expires 21 Dec): cache LLM calls, never loop the LLM over thousands of claims.

"""Claude reads a new payer bulletin and drafts rule updates for a person to approve.

Guardrails:
- Claude can only propose changes the rules engine already understands
  (``payers.UPDATE_KINDS``): it fills in typed fields, it never writes code.
  Anything else it finds goes in ``unsupported`` for a developer.
- Every proposed change carries the exact sentence it is based on.
- Proposals are validated in code; anything malformed is shown as a problem,
  not applied.
- Nothing changes until a person approves it, after seeing which claims it
  would affect (see web/service.py).

Model: Claude Sonnet 5.5. Bulletins are rare and a wrong rule is costly, so a
stronger model than the chat's Haiku is worth the few cents per bulletin.
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import date
from typing import Literal

import anthropic
import pandas as pd
from pydantic import BaseModel, Field

from .llm import ENV_FILE
from .payers import PAYERS, UPDATE_KINDS, RuleUpdate

MODEL = "claude-sonnet-5-5"

PayerId = Literal["PY01", "PY02", "PY03"]
Kind = Literal["filing_limit_days", "daily_max_units", "unit_rounding", "whole_hours_only",
               "required_modifier", "authorization_required"]


class ProposedChange(BaseModel):
    payer_id: PayerId
    kind: Kind
    effective_from: str = Field(description="First date of service the change applies to, YYYY-MM-DD")
    days: int | None = Field(None, description="filing_limit_days: days allowed; null = no limit")
    units: int | None = Field(None, description="daily_max_units: max units per member per day; null = no maximum")
    rounding: Literal["8_minute", "whole_units"] | None = Field(None, description="unit_rounding only")
    enabled: bool | None = Field(None, description="whole_hours_only / authorization_required")
    service_code: Literal["T1019", "T1005", "S5125"] | None = Field(None, description="required_modifier only")
    modifier: Literal["U1", "U2", "U3"] | None = Field(None, description="required_modifier only")
    applies_on: Literal["all_days", "weekdays", "weekends"] | None = Field(None, description="required_modifier only")
    summary: str = Field(description="One plain-English sentence for billing staff: what changes and from when")
    quote: str = Field(description="The exact sentence(s) from the bulletin this change is based on")


class BulletinReading(BaseModel):
    payer_id: PayerId | None = Field(description="Which payer issued the bulletin; null if unclear")
    changes: list[ProposedChange] = Field(description="Only changes that differ from the current rules")
    unsupported: list[str] = Field(description="Requirements the adjustable rules cannot express, in plain English")
    questions: list[str] = Field(description="Ambiguities a person should check with the payer before approving")


def current_rules_text() -> str:
    """The rules as they stand, so Claude only proposes real changes."""
    lines = []
    for p in PAYERS.values():
        limits = ("no timely filing limit" if p.filing_limits is None else
                  "; ".join(f"{d} days" + ("" if eff == date.min else f" for dates of service from {eff}")
                            for eff, d in p.filing_limits))
        lines += [
            f"{p.payer_id} {p.name}:",
            f"- filing limit: {limits}",
            f"- unit rounding: {p.rounding}",
            f"- daily maximum: {p.daily_max_units or 'none'} units",
            f"- authorization required: {'yes' if p.auth_required else 'no'}",
            f"- whole hours only: {'from ' + str(p.whole_hours_from) if p.whole_hours_from else 'no'}",
        ]
        if p.payer_id == "PY02":
            lines.append("- required modifier: T1019 needs U2"
                         + (f"; U3 on weekends from {p.weekend_u3_from}" if p.weekend_u3_from else ""))
        for u in p.updates:
            lines.append(f"- approved update from {u.effective_from}: {u.summary}")
    return "\n".join(lines)


SYSTEM = """You turn US home care payer bulletins into rule updates for a claims checking system used by agency
billing staff. A person reviews every update you propose before it is used, and sees which claims it affects.

The system can only adjust these settings per payer, each from a first date of service:
{kinds}

Rules for your answer:
- Propose a change only where the bulletin changes a setting above compared with the current rules below. Do not
  restate rules that stay the same, including ones the bulletin merely repeats or says "continue" to apply.
- effective_from is the first date of service the change applies to. If the bulletin dates the change by
  submission date or received date instead of date of service, use that date but add a question saying so.
- Fill only the fields for the change's kind and leave the others null. For required_modifier always give
  service_code, modifier and applies_on.
- quote must be copied exactly from the bulletin.
- Anything the bulletin requires that these settings cannot express (new documents, new fields, new codes, payment
  rates, anything else) goes in unsupported, in one plain sentence each. Never squeeze it into a setting.
- If the payer, date or value is unclear, do not guess: leave the change out and ask in questions.

Current rules:
{current}"""


class DraftError(Exception):
    pass


def _squash(text: str) -> str:
    """Letters and digits only, lower case: so a quote still matches after markdown or spacing changes."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def to_update(change: ProposedChange, source: str, bulletin: str | None = None,
              payer: str | None = None) -> tuple[RuleUpdate | None, str | None]:
    """Validate one proposal in code. Returns (update, None) or (None, problem).

    With the bulletin text, the quote must really appear in it; with the payer Claude
    identified, the change must be for that payer.
    """
    if bulletin is not None and not (_squash(change.quote) and _squash(change.quote) in _squash(bulletin)):
        return None, "The quote Claude gave does not appear in the bulletin, so this change was not offered."
    if payer is not None and change.payer_id != payer:
        return None, (f"A change for {change.payer_id} was proposed, but the bulletin is from {payer}; "
                      "it was not offered.")
    try:
        eff = date.fromisoformat(change.effective_from)
    except ValueError:
        return None, f"Effective date '{change.effective_from}' is not a valid date."
    k = change.kind
    if k == "filing_limit_days":
        if change.days is not None and not 1 <= change.days <= 730:
            return None, f"Filing limit of {change.days} days is outside a plausible range."
        value = {"days": change.days}
    elif k == "daily_max_units":
        if change.units is not None and not 1 <= change.units <= 96:
            return None, f"Daily maximum of {change.units} units is outside a plausible range (1 to 96)."
        value = {"units": change.units}
    elif k == "unit_rounding":
        if change.rounding is None:
            return None, "Rounding change without a rounding method."
        value = {"rounding": change.rounding}
    elif k in ("whole_hours_only", "authorization_required"):
        if change.enabled is None:
            return None, f"{k} change without saying whether it is on or off."
        value = {"enabled": change.enabled}
    else:  # required_modifier
        if not (change.service_code and change.modifier and change.applies_on):
            return None, "Modifier change without service, modifier and days."
        value = {"service_code": change.service_code, "modifier": change.modifier, "applies_on": change.applies_on}
    return RuleUpdate(id=uuid.uuid4().hex[:8], payer_id=change.payer_id, kind=k, effective_from=eff,
                      value=value, summary=change.summary, source=source, quote=change.quote), None


def describe_setting(update: RuleUpdate, after: bool) -> str:
    """The setting an update touches, as it is now (after=False) or would be (after=True)."""
    payer = PAYERS[update.payer_id]
    dos = pd.Timestamp(update.effective_from)
    k, v = update.kind, update.value
    if k == "required_modifier":
        # find the first day on or after the effective date of the kind the update covers
        want_weekend = {"weekends": True, "weekdays": False}.get(v.get("applies_on"))
        while want_weekend is not None and (dos.day_of_week >= 5) != want_weekend:
            dos += pd.Timedelta(days=1)
        days = {"weekends": "weekends", "weekdays": "weekdays"}.get(v.get("applies_on"), "every day")
        mod = v.get("modifier") if after else payer.required_modifier(v.get("service_code"), dos)
        return f"{v.get('service_code')} on {days}: {mod or 'no modifier required'}"
    if k == "filing_limit_days":
        days = v.get("days") if after else payer.filing_limit_days(dos)
        return "No filing limit" if days is None else f"Filing limit {days} days"
    if k == "daily_max_units":
        units = v.get("units") if after else payer.daily_max(dos)
        return "No daily maximum" if units is None else f"Daily maximum {units} units"
    if k == "unit_rounding":
        r = v.get("rounding") if after else payer.rounding_on(dos)
        return "8-minute rule" if r == "8_minute" else "Whole 15-minute units only"
    if k == "whole_hours_only":
        on = v.get("enabled") if after else payer.whole_hours_only(dos)
        return "Whole hours only" if on else "Any whole 15-minute units"
    on = v.get("enabled") if after else payer.auth_needed(dos)
    return "Authorization number required" if on else "Authorization number not required"


def read_bulletin(text: str, source: str = "Pasted bulletin") -> dict:
    """Ask Claude to read a bulletin. Returns proposals plus anything needing a person."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        from dotenv import load_dotenv
        load_dotenv(ENV_FILE, override=True)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise DraftError("No ANTHROPIC_API_KEY is set. Add it to .env in the project folder.")

    client = anthropic.Anthropic()
    kinds = "\n".join(f"- {k}: {d}" for k, d in UPDATE_KINDS.items())
    try:
        response = client.beta.messages.parse(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM.format(kinds=kinds, current=current_rules_text()),
            messages=[{"role": "user", "content": f"<bulletin>\n{text.replace('</bulletin>', '')}\n</bulletin>"}],
            output_format=BulletinReading,
            output_config={"effort": "high"},  # rare, consequential task: read carefully
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # if a safety classifier declines, retry on the fallback model
        )
    except anthropic.AuthenticationError as e:
        raise DraftError("The API key was rejected.") from e
    except anthropic.RateLimitError as e:
        raise DraftError("Claude is busy (rate limited). Try again in a minute.") from e
    except anthropic.APIConnectionError as e:
        raise DraftError("Could not reach the Claude API. Check the internet connection.") from e
    except anthropic.APIStatusError as e:
        raise DraftError(f"The Claude API returned an error ({e.status_code}).") from e

    if response.stop_reason == "refusal" or response.parsed_output is None:
        raise DraftError("Claude could not read this bulletin into rule updates.")

    reading: BulletinReading = response.parsed_output
    updates, problems, unchanged = [], [], []
    for change in reading.changes:
        update, problem = to_update(change, source, text, reading.payer_id)
        if update is None:
            problems.append(problem)
        elif describe_setting(update, False) == describe_setting(update, True):
            unchanged.append(update)  # restates a rule already in force: nothing to approve
        else:
            updates.append(update)
    return {"payer_id": reading.payer_id, "updates": updates, "unchanged": unchanged,
            "unsupported": reading.unsupported, "questions": reading.questions, "problems": problems,
            "usage": response.usage}


EXAMPLE_BULLETINS = {
    "summit-filing-90": ("Summit: filing limit extended", """Summit Care Partners: Provider Update 2026-10

Subject: Timely filing for in-home services

Effective for dates of service on or after 1 October 2026, claims for in-home services must be received within
90 calendar days of the date of service (previously 60 days). Claims for earlier dates of service keep the
60-day limit. All other requirements in the Network Provider Handbook are unchanged."""),
    "harbor-daily-28": ("Harbor: lower daily maximum", """Harbor Medicaid Plan: Provider Notice 2026-10

Subject: Revised daily unit cap

Following the state's rate review, from dates of service on 1 November 2026 a member may receive no more than
28 units per day across all HCBS services combined (previously 32). Claims that would take the member's paid
total for the day above 28 units will be denied."""),
    "northwind-care-plan": ("Northwind: new care plan field", """Northwind Health Plan: Provider Bulletin 2026-11

Subject: Care plan reference on claims

From 1 December 2026, every HCBS claim must include the member's current care plan reference number in the new
CP field. Claims without a valid care plan reference will be returned unprocessed. The filing limit and all other
requirements are unchanged."""),
}

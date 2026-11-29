"""Translate verdicts into what a billing person should *do*.

Billing staff think in actions, not denial codes. Each predicted denial code
maps to one action bucket; the worklist groups and sorts by these. This module
has no Streamlit dependency so it can be tested on its own.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .payers import PAYERS
from .predict import Verdict


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    short: str
    icon: str
    help: str
    order: int  # worklist sort order: most urgent first


ACTIONS: dict[str, Action] = {
    "fix": Action("fix", "Needs a fix", "Fix", "🔧",
                  "Will be denied as it stands, but can be corrected before submission.", 0),
    "deadline": Action("deadline", "Submit by deadline", "Submit sooner", "⏰",
                       "Planned submission is after the payer's filing limit. Submit by the deadline instead.", 1),
    "hold": Action("hold", "Awaiting EVV", "Hold", "⏸",
                   "No verified visit yet. Hold until it is verified, or ask the coordinator.", 2),
    "duplicate": Action("duplicate", "Duplicate", "Duplicate", "🚫",
                        "Already submitted for this member, service and date. Withdraw it.", 3),
    "ready": Action("ready", "Ready to submit", "Ready", "✅",
                    "No rule problems found.", 4),
}

CODE_TO_ACTION = {
    "D01": "hold",
    "D03": "deadline",
    "D05": "duplicate",
    **{c: "fix" for c in ("D02", "D04", "D06", "D07", "D08", "D09", "D10")},
}

DENIAL_CODES = {
    "D01": "No verified EVV visit for the date of service",
    "D02": "Units exceed the authorization's remaining units",
    "D03": "Claim received after the payer's timely filing limit",
    "D04": "Missing or invalid modifier",
    "D05": "Duplicate claim",
    "D06": "Daily unit maximum exceeded",
    "D07": "Prior authorization number missing",
    "D08": "Authorization not valid for this patient, service or date of service",
    "D09": "Billed units exceed the EVV-verified time",
    "D10": "Payer contract-specific denial",
    "D99": "Other / referred for manual review",
}

SERVICE_NAMES = {"T1019": "Personal care", "T1005": "Respite care", "S5125": "Attendant care"}

# Share of historical claims the payer referred for manual review (D99) for no
# reason visible in the data. Shown as a baseline caveat, never predicted.
D99_BASE_RATE = 0.019


def action_for(v: Verdict) -> Action:
    return ACTIONS["ready" if v.denial_code is None else CODE_TO_ACTION[v.denial_code]]


def build_worklist(claims: pd.DataFrame, verdicts: list[Verdict]) -> pd.DataFrame:
    """One row per claim to check, with its action and headline issue."""
    by_id = {v.claim_id: v for v in verdicts}
    rows = []
    for _, c in claims.iterrows():
        v = by_id[c["claim_id"]]
        a = action_for(v)
        rows.append({
            "claim_id": c["claim_id"],
            "action": a.key,
            "action_label": f"{a.icon} {a.label}",
            "action_short": f"{a.icon} {a.short}",
            "action_order": a.order,
            "issue": v.primary.title if v.primary else "",
            "issues": len(v.findings),
            "fix": v.primary.fix if v.primary else "",
            "agency_id": c["agency_id"],
            "payer": c["payer"],
            "payer_name": PAYERS[c["payer"]].name,
            "patient_id": c["patient_id"],
            "service": SERVICE_NAMES.get(c["service_code"], c["service_code"]),
            "date_of_service": c["date_of_service"],
            "submitted_date": c["submitted_date"],
            "units": int(c["units"]),
            "billed_amount": float(c["billed_amount"]),
            "denial_code": v.denial_code or "",
        })
    wl = pd.DataFrame(rows)
    return wl.sort_values(["action_order", "billed_amount"], ascending=[True, False]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Suggested fixes: concrete field changes the reviewer can apply in one click
# --------------------------------------------------------------------------- #
@dataclass
class SuggestedFix:
    changes: dict          # field -> new value (applied to the editable claim fields)
    steps: list[str]       # plain-English description of each change
    unresolved: list[str]  # problems no field change can fix (need a person)


def find_valid_auth(c, ctx) -> tuple[str, dict] | None:
    """An authorization on file for this patient, service and payer covering the date."""
    for auth_id, a in ctx.auth_map.items():
        if (a["patient_id"] == c["patient_id"] and a["service_code"] == c["service_code"]
                and a["payer_id"] == c["payer"]
                and a["start_date"] <= c["date_of_service"] <= a["end_date"]):
            return auth_id, a
    return None


def suggest_fix(c, verdict: Verdict, ctx) -> SuggestedFix | None:
    if not verdict.findings:
        return None
    payer = PAYERS[c["payer"]]
    changes: dict = {}
    steps: list[str] = []
    unresolved: list[str] = []
    unit_caps: list[int] = []

    for f in verdict.findings:
        e = f.evidence
        if f.code == "D09":
            unit_caps.append(e["supported_units"])
        elif f.code == "D06":
            cap = e["max"] - e["already_paid"]
            (unit_caps.append(cap) if cap > 0 else
             unresolved.append("The member's daily maximum is already used up by paid claims."))
        elif f.code == "D02":
            (unit_caps.append(e["remaining"]) if e["remaining"] > 0 else
             unresolved.append("No units left on the authorization: request an extension."))
        elif f.code == "D10":
            unit_caps.append(int(c["units"]) // 4 * 4)
        elif f.code == "D04":
            changes["modifier"] = e["required"]
            steps.append(f"Set modifier to {e['required']}")
        elif f.code == "D03":
            changes["submitted_date"] = e["submit_by"]
            steps.append(f"Submit by {e['submit_by']:%d %b %Y}")
        elif f.code in ("D07", "D08"):
            found = find_valid_auth(c, ctx)
            if found:
                auth_id, a = found
                changes["auth_id"] = auth_id
                steps.append(f"Use authorization {auth_id} "
                             f"({a['start_date']:%d %b} to {a['end_date']:%d %b %Y})")
            else:
                unresolved.append("No valid authorization on file for this member, service "
                                  "and date: request one from the payer.")
        elif f.code == "D01":
            unresolved.append("No verified visit: hold until the EVV record is verified.")
        elif f.code == "D05":
            unresolved.append(f"Duplicate of {e['original_claim']}: withdraw this claim.")

    if unit_caps:
        new_units = min(unit_caps)
        if payer.whole_hours_only(c["date_of_service"]):
            new_units = new_units // 4 * 4
        if 0 < new_units < c["units"]:
            changes["units"] = new_units
            steps.insert(0, f"Reduce units from {int(c['units'])} to {new_units}")

    if not changes and not unresolved:
        return None
    return SuggestedFix(changes, steps, unresolved)
